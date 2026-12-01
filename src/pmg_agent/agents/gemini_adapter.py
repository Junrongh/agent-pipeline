"""Compatibility for LiteLLM 1.105.0's lossy Gemini/OpenRouter adapter.

Keep OpenRouter reasoning_details opaque while Gemini CLI carries them in a
thoughtSignature. Buffer a streamed turn until its tool arguments and reasoning
are complete: encrypted reasoning may arrive after the tool-call chunk.
Streamed turns also request OpenAI usage and wait for its trailing chunk, so
Gemini CLI receives real usageMetadata instead of zero counters, including
the cache-read and reasoning counts the stock mapping drops.
"""
import base64
import json

_SIGNATURE_PREFIX = 'pmg-openrouter-reasoning-v1:'


def _detail(usage, group, key):
    details = getattr(usage, group, None)
    value = details.get(key) if isinstance(details, dict) else getattr(details, key, None)
    return value if isinstance(value, int) and value > 0 else 0


def install_gemini_adapter():
    """Install only in the user-managed gateway process, not site-packages."""
    import litellm
    from litellm.google_genai.adapters import handler, transformation
    from litellm.litellm_core_utils.streaming_handler import CustomStreamWrapper

    original_non_empty = CustomStreamWrapper.is_chunk_non_empty
    if not getattr(original_non_empty, '_pmg_compatible', False):
        def is_chunk_non_empty(self, completion_obj, model_response, response_obj):
            # OpenRouter can send encrypted reasoning in a standalone delta.
            # Keep it before the wrapper discards it; the Gemini adapter cannot
            # recover data filtered upstream. Leave other providers unchanged.
            if self.custom_llm_provider == 'openrouter' and any(
                    getattr(choice.delta, 'reasoning_details', None)
                    for choice in model_response.choices):
                return True
            return original_non_empty(self, completion_obj, model_response, response_obj)

        is_chunk_non_empty._pmg_compatible = True
        CustomStreamWrapper.is_chunk_non_empty = is_chunk_non_empty

    original_prepare = handler.GenerateContentToCompletionHandler._prepare_completion_kwargs
    if not getattr(original_prepare, '_pmg_compatible', False):
        def prepare_completion_kwargs(*args, **kwargs):
            completion_kwargs = original_prepare(*args, **kwargs)
            # Without include_usage the stream wrapper drops provider usage.
            if completion_kwargs.get('stream'):
                completion_kwargs['stream_options'] = {'include_usage': True}
            return completion_kwargs

        prepare_completion_kwargs._pmg_compatible = True
        handler.GenerateContentToCompletionHandler._prepare_completion_kwargs = staticmethod(prepare_completion_kwargs)

    original = transformation.GoogleGenAIAdapter
    if getattr(original, '_pmg_compatible', False):
        return

    class GeminiAdapter(original):
        _pmg_compatible = True

        def _transform_contents_to_messages(self, contents, system_instruction=None):
            messages = super()._transform_contents_to_messages([], system_instruction)
            for content in contents:
                role = content.get('role', 'user')
                parts = content.get('parts', [])
                if role == 'model':
                    converted = super()._transform_contents_to_messages([content])[0]
                    calls = [part['functionCall'] for part in parts
                             if isinstance(part, dict) and 'functionCall' in part]
                    for call, tool in zip(calls, converted.get('tool_calls', [])):
                        tool['id'] = call.get('id') or tool['id']
                    for part in parts:
                        signature = part.get('thoughtSignature', '') if isinstance(part, dict) else ''
                        if signature.startswith(_SIGNATURE_PREFIX):
                            details = json.loads(base64.b64decode(signature[len(_SIGNATURE_PREFIX):]))
                            converted['reasoning_details'] = details
                    messages.append(converted)
                    continue
                if role != 'user':
                    messages.extend(super()._transform_contents_to_messages([content]))
                    continue

                # Tool results must immediately follow their assistant calls.
                # A separate user image follows the entire parallel tool batch.
                user_parts = []
                for part in parts:
                    if isinstance(part, str):
                        user_parts.append({'type': 'text', 'text': part})
                        continue
                    if not isinstance(part, dict):
                        continue
                    response = part.get('functionResponse')
                    if response is not None:
                        messages.append({
                            'role': 'tool',
                            'tool_call_id': response.get('id') or f"call_{response.get('name', 'unknown')}",
                            'content': json.dumps(response.get('response', {})),
                        })
                        # Newer Gemini clients nest binary data in the result.
                        for binary in response.get('parts', []):
                            image = self._image_part(binary)
                            if image:
                                user_parts.append(image)
                    elif 'text' in part:
                        user_parts.append({'type': 'text', 'text': part['text']})
                    else:
                        image = self._image_part(part)
                        if image:
                            user_parts.append(image)
                if user_parts:
                    value = user_parts[0]['text'] if len(user_parts) == 1 and user_parts[0]['type'] == 'text' else user_parts
                    messages.append({'role': 'user', 'content': value})
            return messages

        @staticmethod
        def _image_part(part):
            data = part.get('inlineData', part.get('inline_data'))
            if data is None:
                return None
            mime = data.get('mimeType', data.get('mime_type', 'image/jpeg'))
            return {'type': 'image_url', 'image_url': {'url': f"data:{mime};base64,{data.get('data', '')}"}}

        def _transform_openai_message_to_google_genai_parts(self, message):
            parts = list(super()._transform_openai_message_to_google_genai_parts(message))
            tools = iter(message.tool_calls or [])
            for part in parts:
                if 'functionCall' in part:
                    tool = next(tools)
                    part['functionCall']['id'] = tool.id
            details = getattr(message, 'reasoning_details', None)
            if details:
                # Preserve every reasoning block in order, without interpreting
                # provider-specific encrypted data or manufacturing a signature.
                signature = _SIGNATURE_PREFIX + base64.b64encode(
                    json.dumps(details, ensure_ascii=False).encode('utf-8')).decode('ascii')
                target = next((part for part in parts if 'functionCall' in part), parts[0])
                target['thoughtSignature'] = signature
            return parts

        def _map_usage(self, usage):
            # The stock mapping drops cache and reasoning counters. Gemini
            # reports thoughts apart from candidates, while OpenRouter's
            # completion_tokens include reasoning; prompt includes cache reads.
            metadata = dict(super()._map_usage(usage))
            cached = _detail(usage, 'prompt_tokens_details', 'cached_tokens')
            reasoning = _detail(usage, 'completion_tokens_details', 'reasoning_tokens')
            if cached:
                metadata['cachedContentTokenCount'] = cached
            if reasoning:
                metadata['thoughtsTokenCount'] = reasoning
                metadata['candidatesTokenCount'] = max(metadata['candidatesTokenCount'] - reasoning, 0)
            return metadata

        def translate_streaming_completion_to_generate_content(self, response, wrapper):
            # The stock adapter emits a call as soon as its args parse, losing
            # its ID and any reasoning_details received later in the stream.
            # Usage arrives in a trailing chunk after finish_reason; hold the
            # assembled turn for it and flush at stream end if it never comes.
            if not hasattr(wrapper, '_pmg_chunks'):
                wrapper._pmg_chunks = []
                wrapper._pmg_reasoning = []
                wrapper._pmg_finished = False
            wrapper._pmg_chunks.append(response)
            for choice in response.choices:
                details = getattr(choice.delta, 'reasoning_details', None)
                if details:
                    wrapper._pmg_reasoning.extend(details)
            if any(choice.finish_reason for choice in response.choices):
                wrapper._pmg_finished = True
            if not wrapper._pmg_finished or not getattr(response, 'usage', None):
                return None
            return self._pmg_assemble(wrapper)

        def _pmg_assemble(self, wrapper):
            complete = litellm.stream_chunk_builder(wrapper._pmg_chunks)
            if complete is None:
                raise ValueError('Cannot assemble Gemini gateway response')
            if wrapper._pmg_reasoning:
                complete.choices[0].message.reasoning_details = wrapper._pmg_reasoning
            result = self.translate_completion_to_generate_content(complete)
            wrapper._pmg_chunks.clear()
            wrapper._pmg_reasoning.clear()
            wrapper._pmg_finished = False
            return result

        def translate_completion_output_params_streaming(self, completion_stream):
            wrapper = transformation.GoogleGenAIStreamWrapper(completion_stream=completion_stream)
            adapter = self

            async def events():
                async for event in wrapper.async_google_genai_sse_wrapper():
                    yield event
                if getattr(wrapper, '_pmg_finished', False):
                    yield f'data: {json.dumps(adapter._pmg_assemble(wrapper))}\n\n'.encode()

            return events()

    transformation.GoogleGenAIAdapter = GeminiAdapter
    handler.GOOGLE_GENAI_ADAPTER = GeminiAdapter()
