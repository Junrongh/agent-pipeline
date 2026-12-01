"""Case manifest, per-call accounting and auditable round artifacts."""
from collections import defaultdict
import difflib
import json

from ..paths import ROOT, is_identifier
from ..task.delivery import CHECKS, digest
from ..usage.native import TOKEN_KEYS, parse_native, sum_tokens
from ..usage.pricing import estimate_money, load_pricing, sum_money
from .state import read, write


def new_manifest(snapshot, reference, started):
    return {
        "schema_version": 1, "pipeline_version": 1, "agent": snapshot["agent"],
        "stem": reference.stem, "status": "running", "input": snapshot["input"],
        "run": {"model": snapshot["model"], "cli_version": snapshot["cli_version"],
                "mode": snapshot["provider"], "started_at": started, "ended_at": None,
                "attempts": snapshot["attempt"], "max_rounds": snapshot["max_rounds"],
                "backend": "pysbs", "engine": "pipeline", "session_strategy":
                "continuous-creator" if snapshot.get("creator_experiment") == "continuous" else "fresh-per-call",
                "timeout_seconds": snapshot["timeout_seconds"], "evaluator": {
                    "enabled": snapshot["judged"], "mode": "open-rubric" if snapshot["judged"] else 0}},
        "images": {"reference": f"reference{reference.suffix.lower()}", "render": None, "comparison": None,
                   "settings": {"channel": "basecolor", "width": 512, "height": 512,
                                "bit_depth": 8, "color_space": "sRGB"}},
        "pmg": {"path": None, "graph_id": None, "dependencies": []},
        "validation": {key: {"status": "not_checked", "evidence": []} for key in CHECKS},
        "sessions": [], "errors": []}


def _codex_request_usage(directory, meta, model, totals):
    """Recover deduplicated requests and distinguish a reconciled receipt from partial usage."""
    sid = meta.get("session_id")
    if not is_identifier(sid):
        return None
    receipt = directory / "request-usage.json"
    try:
        evidence = read(receipt) if receipt.is_file() else None
        cached = evidence is not None
        if cached:
            if evidence["session_id"] != sid:
                return None
        else:
            store = ROOT / "agent-state/codex/sessions"
            paths = list(store.rglob(f"*-{sid}.jsonl"))
            if len(paths) != 1:
                return None
            with paths[0].open(encoding="utf-8") as stream:
                header = json.loads(next(stream))
                if header.get("type") != "session_meta" or header["payload"].get("id") != sid:
                    return None
                entries = parse_native("codex", (json.loads(line) for line in stream if line.strip()), sid, model)
            if not entries or not all(entry["granular"] for entry in entries):
                return None
            evidence = {"session_id": sid, "source": paths[0].relative_to(ROOT).as_posix(),
                        "requests": [{k: e[k] for k in ("request_id", "model", "tokens")} for e in entries]}
        requests = evidence["requests"]
        counted = sum_tokens([request["tokens"] for request in requests])
        if not requests or any(value is not None and counted[key] != value for key, value in totals.items()):
            return None
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None
    reconciled = all(totals[key] is not None for key in ("input", "output"))
    if not cached:
        evidence["reconciled"] = reconciled
        write(receipt, evidence)
    return requests, reconciled


def summarize_calls(case, attempt, pricing_file, model, *, latest=True):
    groups = defaultdict(list)
    sessions = []
    pricing = load_pricing(pricing_file)
    for path in sorted((attempt / "calls").glob("*/call.json")):
        meta = read(path)
        tokens = {key: (meta.get("tokens") or {}).get(key) for key in TOKEN_KEYS}
        if meta.get("cost") is not None and isinstance(meta["cost"], (int, float)):
            money = {"usd": meta["cost"], "known_usd": meta["cost"], "status": "reported"}
        elif meta.get("status") == "reused":
            money = {"usd": 0, "known_usd": 0, "status": "reported", "source": "cache-hit"}
        else:
            call_model = meta.get("model") or model
            native = (_codex_request_usage(path.parent, meta, call_model, tokens)
                      if meta.get("agent") == "codex" else None)
            if native:
                requests, reconciled = native
                money = sum_money([estimate_money(r["tokens"], r["model"], pricing) for r in requests])
                if not reconciled:
                    money.update(usd=None, complete=False, status="unavailable",
                                 assumptions=["Native request subtotal; final CLI token totals unavailable"])
                money.update(request_count=len(requests), evidence=(path.parent / "request-usage.json")
                             .relative_to(attempt).as_posix())
            else:
                money = estimate_money(tokens, call_model, pricing, granular=False)
        role = meta.get("role", "unknown")
        groups[role].append({"id": path.parent.name, "action": meta.get("action"), "tokens": tokens,
                             "status": meta.get("status"), "money": money,
                             "duration_seconds": meta.get("duration_seconds")})
        if meta.get("session_id"):
            sessions.append({"id": meta["session_id"], "source": role, "path": path.relative_to(case).as_posix(),
                             "sha256": digest(path)})
    roles = {role: {"calls": calls, "tokens": sum_tokens([c["tokens"] for c in calls]),
                    "money": sum_money([c["money"] for c in calls])} for role, calls in groups.items()}
    calls = [c for group in groups.values() for c in group]
    usage = {"attempt": attempt.name, "model": model, "roles": roles, "calls": len(calls),
             "tokens": sum_tokens([c["tokens"] for c in calls]), "money": sum_money([c["money"] for c in calls])}
    write(attempt / "usage.json", usage)
    if latest:
        write(case / "usage.json", usage)
    write(attempt / "sessions.json", sessions)
    return sessions


def archive_round(attempt, row, base):
    target = attempt / "rounds"
    target.mkdir(exist_ok=True)
    current = attempt / "builds" / row["build"] / "build.py"
    if base:
        before = attempt / "builds" / base["build"] / "build.py"
        delta = difflib.unified_diff(before.read_text(encoding="utf-8-sig").splitlines(True),
                                     current.read_text(encoding="utf-8-sig").splitlines(True),
                                     fromfile=f'{base["build"]}/build.py', tofile=f'{row["build"]}/build.py')
        path = target / f'round-{row["round"]}.diff'
        path.write_text("".join(delta), encoding="utf-8")
        row["script_diff"] = path.relative_to(attempt).as_posix()
    write(target / f'round-{row["round"]}.json', row)
