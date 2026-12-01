"""Remove only individually journaled call workspaces. Durable evidence stays under output/."""
from pathlib import Path
import shutil
import time

from ..paths import ROOT
from ..task.delivery import reject_links
from .state import case_lock, read


def attempt_workspace(root, attempt):
    output = (root / "output").resolve()
    path = attempt.resolve()
    if path.is_relative_to(output / "versions"):
        relative = path.relative_to(output / "versions")
    else:
        relative = path.relative_to(output)
        if relative.parts[:3] not in (("compare", "evaluator", "agent-create-sol"),
                                     ("compare", "evaluator", "agent-create-astra")):
            raise ValueError("invalid comparison attempt path")
    if len(relative.parts) != 6 or relative.parts[-2] != "evidence" or not relative.name.startswith("attempt-"):
        raise ValueError("invalid attempt path")
    return root / ".runtime/work" / relative


def clean_calls(root, attempt, *, successful_only, days=0, apply=False):
    work = attempt_workspace(root, attempt)
    work_root = (root / ".runtime/work").resolve()
    state = read(attempt / "state.json")
    removed = []
    for meta_file in sorted((attempt / "calls").glob("*/call.json")):
        call = meta_file.parent.name
        if call == state.get("pending"):
            continue
        meta = read(meta_file)
        allowed = {"ok"} if successful_only else {"ok", "timeout", "failed"}
        if meta.get("status") not in allowed:
            continue
        if meta["status"] == "ok" and not (meta_file.parent / "result.json").is_file():
            continue
        target = reject_links(work / call)
        if not target.is_dir() or not target.resolve().is_relative_to(work_root):
            continue
        if time.time() - meta_file.stat().st_mtime < days * 86400:
            continue
        if apply:
            shutil.rmtree(target)
        removed.append(target)
    return removed


def run(case, days, apply):
    case = Path(case).resolve(strict=True)
    attempt_workspace(ROOT, case / "evidence/attempt-1")
    if not (case / "manifest.json").is_file():
        raise ValueError("specify a local case containing manifest.json")
    if days < 0:
        raise ValueError("days must be non-negative")
    with case_lock(case):
        for attempt in sorted((case / "evidence").glob("attempt-*")):
            for path in clean_calls(ROOT, attempt, successful_only=False, days=days, apply=apply):
                print(path)
    return 0
