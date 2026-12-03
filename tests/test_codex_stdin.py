import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from pmg_agent.agents import cli


class CodexStdinTests(unittest.TestCase):
    def test_stdin_marker_is_not_an_image_on_fresh_or_resumed_calls(self):
        config = {'openai': {'provider': 'chatgpt', 'model': 'openai/test', 'sandbox': 'read-only'}, 'timeout_seconds': 10, 'reasoning_effort': 'medium'}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            images=[root/'reference.png',root/'candidate.png']
            for image in images: image.write_bytes(b'fixture')
            for resume in (None, 'existing-session'):
                for attachments in ([], images):
                    current=dict(config)
                    if resume: current['_resume_creator']=resume
                    with patch.object(cli,'resolve_cli',return_value=['codex']), \
                         patch.object(cli,'load_runtime_environment',return_value={}), \
                         patch.object(cli,'prepare_codex',return_value=root), \
                         patch.object(cli,'run_process',return_value=0) as run:
                        cli.run_codex(current,'prompt from stdin',attachments,None,None)
                    command=run.call_args.args[0]
                    self.assertEqual(command[-2:],['--','-'])
                    self.assertEqual(command.count('--image'),len(attachments))
                    self.assertEqual(run.call_args.kwargs['input'],'prompt from stdin')
                    if resume: self.assertEqual(command[command.index('resume')+1],resume)
