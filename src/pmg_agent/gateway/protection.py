"""Single-process, local gateway admission, retry and metadata logging policy."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
from pathlib import Path
import random
import re
import time
import uuid


@dataclass(frozen=True)
class GatewayPolicy:
    max_parallel_requests: int = 1
    min_interval_seconds: float = 10
    max_queue_size: int = 16
    queue_timeout_seconds: float = 120
    request_budget_seconds: float = 300
    rate_limit_retries: int = 1
    fallback_retry_seconds: float = 30
    jitter_seconds: float = 1

    @classmethod
    def from_mapping(cls, value):
        if not isinstance(value, dict):
            raise ValueError('gateway_protection must be a mapping')
        unknown = set(value) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError('Unknown gateway_protection fields: ' + ', '.join(sorted(unknown)))
        policy = cls(**value)
        for name in ('max_parallel_requests', 'max_queue_size', 'rate_limit_retries'):
            item = getattr(policy, name)
            if type(item) is not int or item < (1 if name == 'max_parallel_requests' else 0):
                raise ValueError(f'Invalid gateway_protection.{name}')
        if policy.rate_limit_retries > 1:
            raise ValueError('gateway_protection.rate_limit_retries must be 0 or 1')
        for name in ('min_interval_seconds', 'queue_timeout_seconds', 'request_budget_seconds',
                     'fallback_retry_seconds', 'jitter_seconds'):
            item = getattr(policy, name)
            if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or item < 0:
                raise ValueError(f'Invalid gateway_protection.{name}')
        if policy.queue_timeout_seconds == 0 or policy.request_budget_seconds == 0:
            raise ValueError('Gateway timeouts must be positive')
        return policy


def load_gateway_config(path):
    """Remove our custom block before handing a configuration to LiteLLM."""
    import yaml
    config = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    policy = GatewayPolicy.from_mapping(config.pop('gateway_protection', {}))
    config.setdefault('router_settings', {})['num_retries'] = 0
    return config, policy


def _identifier(value):
    # Never accept arbitrary error strings as metadata identifiers.
    if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.:/ -]{1,160}', value):
        return value
    return None


def error_metadata(exc, wall_time):
    """Extract structured fields only; never stringify an exception or body."""
    response = getattr(exc, 'response', None)
    status = getattr(response, 'status_code', None) or getattr(exc, 'status_code', None)
    headers = getattr(exc, 'headers', None) or getattr(response, 'headers', None) or {}
    retry = (headers.get('retry-after') or headers.get('Retry-After')
             or (getattr(exc, 'litellm_response_headers', None) or {}).get('retry-after'))
    seconds = None
    if retry is not None:
        try:
            seconds = float(retry)
        except (ValueError, TypeError):
            try:
                date = parsedate_to_datetime(retry)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                seconds = date.timestamp() - wall_time
            except (ValueError, TypeError, OverflowError):
                pass
        if seconds is not None:
            seconds = max(0, seconds) if math.isfinite(seconds) else None
    body = getattr(exc, 'body', None)
    parent = exc.__cause__ or exc.__context__
    seen = {id(exc)}
    while not isinstance(body, dict) and parent is not None and id(parent) not in seen:
        seen.add(id(parent))
        body = getattr(parent, 'body', None)
        parent = parent.__cause__ or parent.__context__
    if not isinstance(body, dict) and response is not None:
        try:
            body = response.json()
        except (ValueError, AttributeError):
            body = None
    error = body.get('error', body) if isinstance(body, dict) else {}
    if not isinstance(error, dict):
        error = {}
    metadata = error.get('metadata', {})
    if not isinstance(metadata, dict):
        metadata = {}
    if isinstance(body, dict) and body.get('_pmg_stream_error') is True:
        status = 200 # A provider error inside an already-open HTTP stream.
    if seconds is None:
        nested_headers = metadata.get('headers')
        if isinstance(nested_headers, dict):
            nested_retry = nested_headers.get('retry-after') or nested_headers.get('Retry-After')
            if nested_retry is not None:
                try:
                    seconds = float(nested_retry)
                    seconds = max(0, seconds) if math.isfinite(seconds) else None
                except (ValueError, TypeError):
                    try:
                        seconds = max(0, parsedate_to_datetime(nested_retry).timestamp() - wall_time)
                    except (ValueError, TypeError, OverflowError):
                        pass
    code = error.get('code')
    if isinstance(code, str) and code.isdigit():
        code = int(code)
    return {'http_status': status if type(status) is int else None,
            'provider_code': code if type(code) is int else None,
            'provider_name': _identifier(metadata.get('provider_name')),
            'retry_after_seconds': seconds}


class GatewayProtection:
    def __init__(self, policy, log_directory, *, clock=time.monotonic,
                 wall_time=time.time, sleep=asyncio.sleep, jitter=random.uniform):
        self.policy = policy
        self.log_directory = Path(log_directory)
        self.clock = clock
        self.wall_time = wall_time
        self.sleep = sleep
        self.jitter = jitter
        self.slots = asyncio.Semaphore(policy.max_parallel_requests)
        self.pacing = asyncio.Lock()
        self.waiters = 0
        self.next_start = 0
        self.pause_until = 0

    def log(self, fields):
        # The caller supplies only this fixed schema, never request/response objects.
        allowed = ('request_id', 'attempt', 'alias', 'upstream_model', 'response_model',
                   'route_provider', 'provider_name', 'http_status', 'provider_code',
                   'retry_after_seconds', 'wait_seconds', 'elapsed_seconds', 'local_reason')
        record = {key: fields.get(key) for key in allowed}
        record['timestamp'] = datetime.fromtimestamp(self.wall_time(), timezone.utc).isoformat()
        self.log_directory.mkdir(parents=True, exist_ok=True)
        with (self.log_directory / 'requests.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + '\n')

    def local_error(self, reason, fields):
        import httpx
        from litellm import RateLimitError
        self.log({**fields, 'http_status': 429, 'local_reason': reason})
        return RateLimitError(message='Local gateway protection: ' + reason,
                              llm_provider='openrouter', model=fields['upstream_model'],
                              response=httpx.Response(429, headers={'Retry-After': '30'},
                                  request=httpx.Request('POST', 'http://127.0.0.1:4000')))

    async def paced_start(self, deadline):
        async with self.pacing:
            while True:
                delay = max(self.next_start, self.pause_until) - self.clock()
                if self.clock() + max(0, delay) >= deadline:
                    return False
                if delay <= 0:
                    break
                await self.sleep(delay)
            self.next_start = self.clock() + self.policy.min_interval_seconds
            return True

    async def responses(self, operation, *, model, alias=None):
        """Buffer transformed output before replay; hold admission through final yield."""
        fields = {'request_id': uuid.uuid4().hex, 'alias': _identifier(alias),
                  'upstream_model': _identifier(model), 'route_provider': 'openrouter'}
        started = self.clock()
        deadline = started + self.policy.request_budget_seconds
        acquired = False
        if self.slots.locked() and self.waiters >= self.policy.max_queue_size:
            raise self.local_error('queue_full', fields)
        self.waiters += 1
        try:
            try:
                await asyncio.wait_for(self.slots.acquire(), timeout=min(
                    self.policy.queue_timeout_seconds, self.policy.request_budget_seconds))
                acquired = True
            except TimeoutError:
                raise self.local_error('queue_timeout', fields) from None
            finally:
                self.waiters -= 1
            for attempt in range(self.policy.rate_limit_retries + 1):
                fields['attempt'] = attempt + 1
                if not await self.paced_start(deadline):
                    raise self.local_error('request_budget', fields)
                source = None
                try:
                    async with asyncio.timeout(max(0, deadline - self.clock())):
                        source = await operation()
                        if hasattr(source, '__aiter__'):
                            output = [chunk async for chunk in source]
                        else:
                            output = [source]
                except Exception as exc:
                    meta = error_metadata(exc, self.wall_time())
                    limited = meta['http_status'] == 429 or meta['provider_code'] == 429
                    delay = 0
                    if limited:
                        delay = max(self.policy.fallback_retry_seconds,
                                    meta['retry_after_seconds'] or 0) + self.jitter(0, self.policy.jitter_seconds)
                        self.pause_until = max(self.pause_until, self.clock() + delay)
                    self.log({**fields, **getattr(operation, 'metadata', {}), **meta, 'wait_seconds': delay,
                              'elapsed_seconds': self.clock() - started})
                    if not limited or attempt == self.policy.rate_limit_retries or self.pause_until >= deadline:
                        raise
                    continue
                finally:
                    close = getattr(source, 'aclose', None)
                    if close is not None:
                        await close()
                self.log({**fields, **getattr(operation, 'metadata', {}),
                          'http_status': 200, 'elapsed_seconds': self.clock() - started})
                for chunk in output:
                    yield chunk
                return
        finally:
            if acquired:
                self.slots.release()


def install_gateway_protection(protection):
    """Install once; preserve typed errors before LiteLLM's ValueError wrapper."""
    import litellm
    from litellm.google_genai.adapters import handler
    target = handler.GenerateContentToCompletionHandler
    if getattr(target.async_generate_content_handler, '_pmg_protected', False):
        return
    # LiteLLM embeds SSE error metadata in exception text. Preserve only the
    # structured whitelist before it is lost; never parse/log that text.
    from litellm.llms.openrouter.chat.transformation import OpenRouterChatCompletionStreamingHandler
    original_parser = OpenRouterChatCompletionStreamingHandler.chunk_parser
    if not getattr(original_parser, '_pmg_metadata', False):
        def chunk_parser(self, chunk):
            try:
                return original_parser(self, chunk)
            except Exception as exc:
                error = chunk.get('error') if isinstance(chunk, dict) else None
                if isinstance(error, dict):
                    meta = error.get('metadata') or {}
                    if not isinstance(meta, dict):
                        meta = {}
                    exc.body = {'_pmg_stream_error': True,
                                'error': {'code': error.get('code'),
                                          'metadata': {'provider_name': meta.get('provider_name')}}}
                raise
        chunk_parser._pmg_metadata = True
        OpenRouterChatCompletionStreamingHandler.chunk_parser = chunk_parser

    async def protected(model, contents, litellm_params, config=None, stream=False, **kwargs):
        completion_kwargs = target._prepare_completion_kwargs(
            model=model, contents=contents, litellm_params=litellm_params,
            config=config, stream=stream, extra_kwargs=kwargs)
        completion_kwargs.update(num_retries=0, max_retries=0)
        metadata = kwargs.get('litellm_metadata') or kwargs.get('metadata') or {}

        async def operation():
            operation.metadata = {}
            response = await litellm.acompletion(**completion_kwargs)
            operation.metadata['response_model'] = _identifier(getattr(response, 'model', None))
            operation.metadata['provider_name'] = _identifier(getattr(response, 'provider', None))
            if stream and hasattr(response, '__aiter__'):
                async def transformed():
                    try:
                        async def observed():
                            async for chunk in response:
                                operation.metadata['response_model'] = _identifier(getattr(chunk, 'model', None))
                                provider = _identifier(getattr(chunk, 'provider', None))
                                if provider:
                                    operation.metadata['provider_name'] = provider
                                yield chunk
                        converted = handler.GOOGLE_GENAI_ADAPTER.translate_completion_output_params_streaming(observed())
                        async for chunk in converted:
                            yield chunk
                    finally:
                        close = getattr(response, 'aclose', None)
                        if close is not None:
                            await close()
                return transformed()
            return handler.GOOGLE_GENAI_ADAPTER.translate_completion_to_generate_content(response)

        result = protection.responses(operation, model=model,
                                      alias=metadata.get('model_group_alias') or metadata.get('model_group'))
        if stream:
            return result
        try:
            return await anext(result)
        finally:
            await result.aclose()

    protected._pmg_protected = True
    target.async_generate_content_handler = staticmethod(protected)
