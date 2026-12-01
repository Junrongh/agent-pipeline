"""Trusted task-tool entrypoint (build-material, check-delivery); invoke using the task interpreter with -I."""
from pathlib import Path
import sys

# Isolated Python ignores cwd and PYTHONPATH. Only add this checkout's trusted src.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from pmg_agent.task.tool import task_tool_cli


if __name__ == '__main__':
    task_tool_cli()
