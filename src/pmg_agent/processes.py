import subprocess
import time

import psutil


def run_process(command, *, cwd, env=None, input=None, timeout=None, stdout=None, stderr=None, extra_time=None):
    """Run a command; `extra_time`, when given, is called on every poll for seconds to add to `timeout`."""
    process = subprocess.Popen(command, cwd=cwd, env=env, text=True, encoding='utf-8',
                               stdin=subprocess.PIPE if input is not None else None,
                               stdout=stdout, stderr=stderr)
    parent = psutil.Process(process.pid)
    owned = {parent.pid: parent}
    started = time.monotonic()
    try:
        while True:
            try:
                for child in parent.children(recursive=True):
                    owned[child.pid] = child
            except psutil.NoSuchProcess:
                pass
            remaining = None if timeout is None else timeout - (time.monotonic() - started)
            if remaining is not None and extra_time is not None:
                remaining += max(0, extra_time())
            if remaining is not None and remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                process.communicate(input=input, timeout=min(0.2, remaining) if remaining else 0.2)
                return process.returncode
            except subprocess.TimeoutExpired:
                input = None
    finally:
        # psutil Process objects verify PID and creation time before signalling, so only this run's children are affected.
        living = [item for item in owned.values() if item.is_running()]
        for item in reversed(living):
            try:
                item.terminate()
            except psutil.NoSuchProcess:
                pass
        _, remaining = psutil.wait_procs(living, timeout=3)
        for item in remaining:
            try:
                item.kill()
            except psutil.NoSuchProcess:
                pass
        _, remaining = psutil.wait_procs(remaining, timeout=3)
        process.wait(timeout=3)
        if remaining:
            raise RuntimeError(f'child processes from this run did not exit: {[item.pid for item in remaining]}')
