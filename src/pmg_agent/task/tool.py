import json
import os
from pathlib import Path
import sys

from ..rounds import records as rounds
from ..sbs import tools as sbs_tools
from ..agents.cli import existing_task_workspace
from .delivery import delivery_diagnostics, local_file
from ..paths import AGENTS, is_identifier
from .staging import safe_task_path


def _task_tool_command(agent, workspace, action):
    entrypoint = Path(__file__).resolve().parents[3] / 'scripts' / 'task_tool.py'
    # Gemini's and DSH's (pwsh tool) native Windows shell is PowerShell, which requires
    # the call operator for a quoted executable. Claude's Bash tool uses the ordinary quoted form.
    prefix = '& ' if agent in ('gemini', 'dsh') and os.name == 'nt' else ''
    command = f'{prefix}"{Path(sys.executable).as_posix()}" -I "{entrypoint.as_posix()}" {action} --agent {agent}'
    # Gemini CLI denies shell commands that repeat paths seen in earlier tool output
    # (its taint check), so Gemini commands carry no task paths; cwd is the workspace.
    return command if agent == 'gemini' else f'{command} --workspace "{workspace.as_posix()}"'


def task_check_command(agent, workspace):
    """Complete read-only delivery check command; it takes no further arguments."""
    return _task_tool_command(agent, workspace, 'check-delivery')


def task_build_command(agent, workspace):
    """Complete build command: run build.py, compile, render and deliver; no further arguments."""
    return _task_tool_command(agent, workspace, 'build-material')


def task_evaluation_command(agent, workspace):
    """Complete command that waits for and summarises the latest round's evaluation; no further arguments."""
    return _task_tool_command(agent, workspace, 'evaluation-feedback')


def _task_workspace(agent, workspace, mismatch, strict=True):
    """The task workspace for a restricted tool command: it must be this process's cwd.

    `strict` (build and evaluation commands) also requires a valid case stem and a link-free delivery manifest."""
    workspace = existing_task_workspace(agent, workspace)
    if workspace != Path.cwd().resolve():
        raise ValueError(mismatch)
    if strict:
        if not is_identifier(workspace.parent.name):
            raise ValueError('invalid task workspace')
        safe_task_path(workspace / 'delivery' / 'manifest.json')
    return workspace


def check_task_delivery(agent, workspace):
    """Read-only delivery diagnostics for the staging directory, including the round records."""
    workspace = _task_workspace(agent, workspace, 'delivery-check workspace must equal this process cwd', strict=False)
    staging = safe_task_path(workspace / 'delivery')
    manifest = json.loads(local_file(staging, 'manifest.json').read_text(encoding='utf-8-sig'))
    report = delivery_diagnostics(staging, manifest)
    report['round_records'] = rounds.problems(workspace, rounds.RoundRules.from_manifest(staging / 'manifest.json'))
    report['errors'] += [f'round records: {problem}' for problem in report['round_records']]
    return report


def build_task_material(agent, workspace):
    """Run build.py, compile, render and deliver for the current task workspace."""
    workspace = _task_workspace(agent, workspace, 'build workspace must be the current process cwd')
    return sbs_tools.build_material(workspace, workspace.parent.name, sbs_tools.load_toolchain())


def evaluation_feedback_task(agent, workspace):
    """Wait (at most sbs_tools.EVALUATION_WAIT_SECONDS) for the latest round's evaluation; return its summary."""
    workspace = _task_workspace(agent, workspace, 'evaluation workspace must be the current process cwd')
    return sbs_tools.evaluation_feedback(workspace)


def task_tool_cli():
    import argparse
    parser = argparse.ArgumentParser(description='Build the material or check delivery inside the current material task workspace',
                                     allow_abbrev=False)
    parser.add_argument('action', choices=['check-delivery', 'build-material', 'evaluation-feedback'])
    parser.add_argument('--agent', required=True, choices=AGENTS)
    parser.add_argument('--workspace', type=Path, default=None)
    options = parser.parse_args()
    workspace = options.workspace if options.workspace is not None else Path.cwd()
    # Agent shells feed this output back to the model: report briefly, never with
    # tracebacks or absolute paths that would taint later Gemini commands. ASCII
    # only: isolated Python on Windows may not have a UTF-8 console.
    try:
        if options.action == 'check-delivery':
            report = check_task_delivery(options.agent, workspace)
            print(json.dumps(report, indent=2))
            raise SystemExit(1 if report['errors'] else 0)
        if options.action == 'evaluation-feedback':
            print(evaluation_feedback_task(options.agent, workspace))
            raise SystemExit(0)
        record = build_task_material(options.agent, workspace)
        print(sbs_tools.format_build_report(record))
        raise SystemExit(0 if record['status'] == 'passed' else 1)
    except FileNotFoundError:
        print(f'{options.action} failed: build.py or manifest not found')
        raise SystemExit(1)
    except (ValueError, OSError) as error:
        message = str(error) if isinstance(error, ValueError) else type(error).__name__
        print(f'{options.action} failed: {message}'.encode('ascii', 'backslashreplace').decode('ascii'))
        raise SystemExit(1)
