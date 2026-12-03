"""One journaled Python loop owns an entire material attempt."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
import hashlib
import json
import re
import importlib.metadata
import importlib.util
import shutil
import subprocess
import tempfile
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError
import yaml

from .. import color_metrics
from ..agents.cli import cli_version, load_config
from ..agents.runtime import AGENT_SECTIONS
from ..evaluator import config as evaluator_config, open_rubric
from ..evaluator.session import JUDGE_AGENTS
from ..paths import ROOT, output_version
from ..rounds import judged, records
from ..settings import load_settings
from ..sbs.tools import load_toolchain
from ..task.delivery import SCHEMA_PATH, delivery_diagnostics, digest, reject_links
from ..task.run import case_directory, read_input
from .archive import archive_round, new_manifest, summarize_calls
from .cleanup import attempt_workspace, clean_calls
from .calls import launch_session, preview_draft, recover_agent_call, run_agent_call
from .stages import build_candidate, evaluate_build, prepare_card, publish_delivery
from .state import case_lock, now, read, write


_VISUAL_PROMPTS = 'prompts/visual-evaluator/'
_CARD_TEMPLATES = {
    'dynamic': ('common.md', 'rubric.md', 'evaluate-dynamic.md'),
    'frozen': ('common.md', 'rubric.md', 'reference-card.md', 'evaluate-candidate.md'),
}
_EVALUATOR_YAML = 'config/evaluator.yaml'


def _fingerprint(args, reference, brief, config, model, version, *, card_selection):
    families = ('creator', 'shared') if args.evaluator else ('creator', 'shared', 'review')
    assets = [ROOT / args.config, ROOT / _EVALUATOR_YAML, ROOT / "config/designer.yaml",
              ROOT / "docs/PYSBS-GUIDE.md",
              *sorted(p for name in families
                      for p in (ROOT / "prompts" / name).rglob("*") if p.is_file() and p.name != "README.md")]
    if card_selection is not None:
        assets.extend(ROOT / _VISUAL_PROMPTS / name for name in _CARD_TEMPLATES[card_selection])
    assets.extend(p for p in {ROOT / "config/local.yaml", (ROOT / args.config).parent / "local.yaml"} if p.is_file())
    hashes = {p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else p.name: digest(p) for p in assets}
    if args.evaluator:
        # The resolved mode is fingerprinted separately from the config default.
        settings = yaml.safe_load((ROOT / _EVALUATOR_YAML).read_bytes())
        if settings.get('open_rubric') is not None:
            settings['open_rubric'].pop('card_selection', None)
        hashes[_EVALUATOR_YAML] = open_rubric.sha256(open_rubric.canonical(settings))
    return {"agent": args.agent, "attempt": args.attempt, "model": model, "version": version,
            "provider": config[AGENT_SECTIONS[args.agent]]["provider"], "judged": bool(args.evaluator),
            "card_selection": card_selection,
            "input": {"path": reference.relative_to(ROOT).as_posix(), "sha256": digest(reference)},
            "brief": brief, "max_rounds": args.max_rounds if args.max_rounds is not None else records.DEFAULT_MAX_ROUNDS,
            "max_calls": args.max_calls, "max_repairs": args.max_repairs, "call_retries": args.call_retries,
            "max_trial_renders": (3 if getattr(args, 'max_trial_renders', None) is None
                                  else args.max_trial_renders),
            "timeout_seconds": args.timeout_seconds, "creator_experiment": config.get("_creator_experiment"),
            "assets": hashes}


def _resume_assets(saved, current, card_selection):
    # Older snapshots recorded every visual template, including the other mode's prompts.
    active = {_VISUAL_PROMPTS + name for name in _CARD_TEMPLATES.get(card_selection, ())}
    assets = {name: value for name, value in saved.items()
              if not name.startswith(_VISUAL_PROMPTS) or name in active}
    if assets.get(_EVALUATOR_YAML) != current[_EVALUATOR_YAML]:
        source = (ROOT / _EVALUATOR_YAML).read_bytes()
        # Before card selection was configurable, snapshots hashed the YAML file verbatim.
        without_selector = re.sub(rb'(?m)^  card_selection:[^\r\n]*(?:\r?\n|$)', b'', source)
        if assets.get(_EVALUATOR_YAML) in {open_rubric.sha256(source), open_rubric.sha256(without_selector)}:
            assets[_EVALUATOR_YAML] = current[_EVALUATOR_YAML]
    return assets


def _provenance(agent, config):
    try:
        version = cli_version(agent, config)
    except (ValueError, OSError, subprocess.SubprocessError):
        version = None
    def git(*args):
        try:
            out = subprocess.run(["git", "-c", f"safe.directory={ROOT.as_posix()}", *args],
                                 cwd=ROOT, capture_output=True, text=True, timeout=5)
            return out.stdout.strip() if out.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None
    try:
        pysbs = importlib.metadata.version("pysbs")
    except importlib.metadata.PackageNotFoundError:
        pysbs = None
    section = config[AGENT_SECTIONS[agent]]
    routing = {field: section[field] for field in ("provider", "model", "reference_model", "utility_model",
              "preset", "cli", "sandbox", "approval_policy", "api_key_env") if field in section}
    routing["reasoning_effort"] = config.get("reasoning_effort")
    tools = load_settings(ROOT / "config/designer.yaml", "designer")
    designer = Path(tools["designer_dir"])
    binaries = {exe: digest(designer / exe) for exe in ("sbscooker.exe", "sbsrender.exe") if (designer / exe).is_file()}
    return {"cli_version": version, "pysbs_version": pysbs, "git_commit": git("rev-parse", "HEAD"),
            "git_dirty": bool(git("status", "--porcelain")), "pipeline_version": 1,
            "model_settings": routing, "build_settings": tools, "tool_binary_sha256": binaries}


def _context(s, snap):
    rounds = s["rounds"]
    number = len(rounds)
    return {"stem": Path(snap["input"]["path"]).stem, "round": number, "max_rounds": snap["max_rounds"],
            "remaining_rounds": snap["max_rounds"] - number, "base_build": rounds[-1]["build"] if rounds else None,
            "expected": s["expected"]}


def _build_diagnostic(build, stem, record):
    diagnostic = {field: record.get(field) for field in ("build", "failed_step", "error")}
    location = re.search(r"\bline=(\d+),\s*column=(\d+)", record.get("error") or "")
    package = build / f"{stem}.sbs"
    if location and record.get("failed_step") == "compile" and package.is_file():
        line_number, column = map(int, location.groups())
        with package.open(encoding="utf-8-sig", errors="replace") as stream:
            for number, line in enumerate(stream, 1):
                if number == line_number:
                    index = max(0, column - 1)
                    diagnostic["sbs_excerpt"] = {"line": number, "column": column,
                                                 "xml": line[max(0, index - 240):index + 240]}
                    break
    return diagnostic


def _rank_self_candidates(rows):
    """Respect adjacent visual comparisons. Compare unrelated peaks by reported severity."""
    remaining = {row["round"]: row for row in rows}
    preferred = {number: set() for number in remaining}
    group = [rows[0]["round"]]
    groups = [group]
    for row in rows[1:]:
        if row["review"]["versus_previous"]["overall"] != "same":
            group = []
            groups.append(group)
        group.append(row["round"])
    for previous, current in zip(groups, groups[1:]):
        direction = remaining[current[0]]["review"]["versus_previous"]["overall"]
        higher, lower = (current, previous) if direction == "better" else (previous, current)
        for number in lower:
            preferred[number].update(higher)

    def severity_key(row):
        observations = row["review"]["observations"]
        return (row["stop_reason"] in records.ACCEPTING,
                -sum(o["severity"] == "major" for o in observations), -len(observations), row["round"])

    ranked = []
    while remaining:
        peaks = (row for number, row in remaining.items() if preferred[number].isdisjoint(remaining))
        chosen = max(peaks, key=severity_key)
        ranked.append(remaining.pop(chosen["round"]))
    return ranked


class Attempt:
    def __init__(self, case, directory, state, snapshot, config, reference, toolchain, settings):
        self.case, self.directory, self.s, self.snap = case, directory, state, snapshot
        self.config, self.reference, self.toolchain, self.settings = config, reference, toolchain, settings
        self.session = partial(launch_session, snapshot["agent"], config)
        self.work = attempt_workspace(ROOT, directory)
        self.card_future = None

    def save(self, **changes):
        self.s.update(changes)
        write(self.directory / "state.json", self.s)

    def model_call(self, action, context, **attachments):
        s, snap = self.s, self.snap
        request = {"action": action, "context": context, "input": snap["input"], "model": snap["model"],
                   "attachments": {name: digest(path) for name, path in attachments.items() if path}}
        key = hashlib.sha256(json.dumps(request, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if (action in ("revise", "repair") and s.get("retry", 0) and not s.get("pending")
                and s.get("request_sha256") == key):
            call_id = f'{s["call_count"]:04d}-{action}'
            recovered = recover_agent_call(action, self.directory / "calls" / call_id, context,
                                           self.config, replay_patch=True)
            if recovered is not None:
                # Already charged on failure. The creator commits the call ID alongside its build.
                s["pending"] = call_id
                return recovered
        for retry in range(s.get("retry", 0), snap["call_retries"] + 1):
            pending = s.get("pending")
            if pending:
                if s.get("request_sha256") != key:
                    raise ValueError("interrupted request inputs changed")
                saved = self.directory / "calls" / pending
                # Charge only evidenced work. The time until a human restarts the runner is not model time.
                meta = read(saved / "call.json") if (saved / "call.json").exists() else {}
                recovered = recover_agent_call(action, saved, context, self.config)
                if recovered is not None:
                    meta = read(saved / "call.json")
                logs = [p.stat().st_mtime for p in (saved / "events.jsonl", saved / "stderr.log") if p.is_file()]
                elapsed = max(logs) - datetime.fromisoformat(s["launched_at"]).timestamp() if logs else 0
                spent = meta.get("duration_seconds") or min(s["launch_timeout"], max(0, elapsed))
                if action != "self-review":
                    s["creator_seconds"] += spent
                if recovered is not None:
                    return recovered
                if not meta.get("status") or meta["status"] in ("running", "pending", "started"):
                    write(saved / "call.json", {**meta, "id": pending, "action": action, "role": "creator" if action != "self-review" else "self-review",
                                                "status": "indeterminate" if meta else "not_dispatched",
                                                "possible_duplicate_usage": bool(meta),
                                                "duration_seconds": spent})
                if not meta or meta.get("status") == "not_dispatched":
                    s["unused_reservations"] = s.get("unused_reservations", 0) + 1
                self.save(pending=None)
            if s["call_count"] - s.get("unused_reservations", 0) >= snap["max_calls"]:
                raise ValueError("attempt reached max-calls")
            timeout = (self.settings.session_timeout_seconds if action == "self-review" else
                       int(snap["timeout_seconds"] - s["creator_seconds"]))
            if timeout < 1:
                raise ValueError("creator time budget exhausted")
            call_id = f'{s["call_count"] + 1:04d}-{action}'
            target = self.directory / "calls" / call_id
            self.save(call_count=s["call_count"] + 1, pending=call_id, request_sha256=key,
                      launched_at=now(), launch_timeout=timeout)
            started = datetime.now(timezone.utc)
            try:
                result = run_agent_call(action, agent=snap["agent"], config=self.config,
                                        reference=self.reference, brief=snap["brief"], work_dir=self.work / call_id,
                                        call_dir=target, timeout=timeout, context=context, **attachments)
            except (OSError, ValueError, RuntimeError, ValidationError, subprocess.SubprocessError) as error:
                elapsed = (datetime.now(timezone.utc) - started).total_seconds()
                self.save(pending=None, retry=retry + 1,
                          creator_seconds=s["creator_seconds"] + (0 if action == "self-review" else elapsed))
                if retry >= snap["call_retries"]:
                    raise ValueError(f"{action} failed after {retry + 1} call(s): {error}") from error
                continue
            elapsed = (datetime.now(timezone.utc) - started).total_seconds()
            # The caller commits the pending ID and elapsed time together with the next stage.
            if action != "self-review":
                s["creator_seconds"] += elapsed
            return result
        raise ValueError(f"{action} retry budget exhausted")

    def creator(self):
        s = self.s
        action = s["action"]
        context = _context(s, self.snap)
        attachments = {}
        if action == "repair":
            failed = self.directory / "builds" / s["build"]
            record = read(failed / "build.json")
            context.update(diagnostic=_build_diagnostic(failed, self.case.name, record),
                           toolchain={k: self.snap.get(k) for k in ("pysbs_version", "cli_version")},
                           work=s["work"], failed_build=s["build"], base_build=s["build"])
            attachments["base_script"] = failed / "build.py"
        if action == "revise":
            base = s["rounds"][-1]
            attachments["base_script"] = self.directory / "builds" / base["build"] / "build.py"
            attachments["render"] = self.directory / base["render"]
            previous = next((row for row in s["rounds"]
                             if row["round"] == base.get("based_on_round")), None)
            if previous is not None:
                attachments["previous_render"] = self.directory / previous["render"]
                context["previous_revision"] = {
                    "source_build": previous["build"], "result_build": base["build"],
                    "intent": base.get("revision_intent"),
                    "changes": base["changes"], "addressed": base["addressed"]}
            context["feedback"] = {"source_build": s.get("feedback_source"),
                                   "review": s["rounds"][-1]["review"], "pending": s["expected"],
                                   "color_metrics": s["rounds"][-1].get("color_metrics",
                                       {"status": "unavailable", "reason": "legacy round has no colour measurements"})}
        result = self.model_call(action, context, **attachments)
        script = Path(result["script"])
        if not script.is_absolute():
            script = self.directory / "calls" / s["pending"] / script
        script = script.resolve(strict=True)
        if not script.is_relative_to(self.directory.resolve()):
            raise ValueError("creator did not archive its candidate in the attempt")
        work = {k: result[k] for k in ("changes", "addressed")}
        expected = sorted(x["id"] for x in s["expected"])
        if sorted(x["suggestion"] for x in work["addressed"]) != expected:
            raise ValueError("work record does not address each pending suggestion exactly once")
        if action == "revise" and script.read_bytes() == attachments["base_script"].read_bytes():
            self.save(phase="delivery",
                      unchanged_revision={"stop_reason": "unchanged_revision", "call": s["pending"],
                                          "base_build": context["base_build"],
                                          "summary": result.get("summary"), **work},
                      creator_call=s["pending"], pending=None, retry=0)
            self.write_rounds()
            return
        # Keep the visual intent through technical repairs so the next revision can assess it.
        intent = ({"base_build": context["base_build"], "summary": result.get("summary"), **work}
                  if action in ("draft", "revise") else s.get("revision_intent"))
        self.save(phase="build", candidate=script.relative_to(self.directory).as_posix(),
                  build=f'{int(s["build"]) + 1:03}', work=work, summary=result.get("summary"),
                  revision_intent=intent,
                  creator_call=s["pending"], pending=None, retry=0)

    def build(self):
        s = self.s
        result = build_candidate(self.directory, s["build"], self.directory / s["candidate"],
                                 self.case.name, self.toolchain)
        if result["status"] != "passed":
            if s["repairs"] >= self.snap["max_repairs"]:
                if s["rounds"]:
                    self.save(phase="delivery", fallback={"reason": "repair_budget_exhausted",
                              "failed_build": s["build"], "repairs": s["repairs"]})
                    return
                raise ValueError(f'technical repair budget exhausted at build {s["build"]}: {result.get("error")}')
            self.save(phase="creator", action="repair", repairs=s["repairs"] + 1)
        elif result.get("repeat_of"):
            if s["rounds"]:
                self.save(phase="delivery",
                          unchanged_revision={"stop_reason": "unchanged_revision", "call": s.get("creator_call"),
                                              "build": s["build"], "base_build": result["repeat_of"],
                                              "summary": s.get("summary"), **(s.get("work") or {})})
                self.write_rounds()
            else:
                raise ValueError(f'build {s["build"]} unexpectedly repeated {result["repeat_of"]} without prior rounds')
        else:
            self.save(phase="review")

    def review(self):
        s, snap = self.s, self.snap
        rounds = s["rounds"]
        base = rounds[-1] if rounds else None
        number, build = len(rounds), s["build"]
        record = {"round": number, "build": build, "based_on_round": base["round"] if base else None, **s["work"]}
        render = self.directory / "builds" / build / "render-rgb.png"
        if snap["judged"]:
            problems = judged.check_work_record(record, number, [build], s["expected"],
                                                 records.schema_errors(judged.WORK_SCHEMA_PATH, record))
            if problems:
                raise ValueError(", ".join(problems))
            previous = next((r["review"] for r in reversed(rounds) if r["review"]["status"] == "ok"), None)
            review = evaluate_build(self.directory, build, number, self.reference, snap["agent"], snap["model"],
                                    self.settings, self.session,
                                    None if snap.get("card_selection") == "dynamic" else self.card_future.result(),
                                    previous, snap["max_rounds"],
                                    root=ROOT, config=self.config)
            if review["status"] == "ok":
                expected, source = review["next"], build
            else:
                done = {a["suggestion"] for a in record["addressed"] if a["status"] == "done"}
                expected, source = [x for x in s["expected"] if x["id"] not in done], s.get("feedback_source")
        else:
            context = _context(s, snap)
            previous = base["review"] if base else None
            context.update(build=build, work=s["work"], summary=s.get("summary"), previous=previous)
            review = self.model_call("self-review", context, render=render,
                                     previous_render=self.directory / base["render"] if base else None)
            review = {k: review[k] for k in ("observations", "versus_previous", "decision", "stop_reason", "next")}
            if number >= snap["max_rounds"] and review["decision"] == "continue":
                review.update(decision="stop", stop_reason="round_limit", next=[])
            errors = records.check_record({**record, **review}, number, [build], previous, records.RoundRules(snap["max_rounds"]))
            if errors:
                raise ValueError(", ".join(errors))
            expected, source = review["next"], build
        decision = review.get("decision") or ("stop" if number >= snap["max_rounds"] else "continue")
        reason = review.get("stop_reason") or ("round_limit" if decision == "stop" else None)
        try:
            colour = color_metrics.measure(self.reference, render)
        except (OSError, ValueError) as error:
            colour = {"status": "unavailable", "reason": str(error)}
        colour.update(round=number, build=build)
        colour = color_metrics.feedback(colour, rounds)
        write(render.parent / "color-metrics.json", colour)
        row = {**record, "revision_intent": s.get("revision_intent"),
               "color_metrics": colour, "review": review, "decision": decision, "stop_reason": reason,
               "render": render.relative_to(self.directory).as_posix(), "creator_call": s["creator_call"],
               "feedback_source_build": s.get("feedback_source"), "script_diff": None}
        archive_round(self.directory, row, base)
        self.save(phase="delivery" if decision == "stop" else "creator", rounds=[*rounds, row],
                  expected=expected, feedback_source=source, action="revise", pending=None, retry=0)
        self.write_rounds()

    def write_rounds(self, chosen=None):
        rows = self.s["rounds"]
        write(self.directory / "rounds.json", {"rounds": rows, "max_rounds": self.snap["max_rounds"],
              **({"fallback": self.s["fallback"]} if "fallback" in self.s else {}),
              **({"unchanged_revision": self.s["unchanged_revision"]} if "unchanged_revision" in self.s else {}),
              "final_round": rows[-1]["round"] if rows else None, "delivered_round": chosen["round"] if chosen else None,
              "delivered_build": chosen["build"] if chosen else None})
        builds = [read(p) for p in sorted((self.directory / "builds").glob("[0-9]*/build.json"))]
        write(self.directory / "builds.json", {"builds": builds})

    def delivery_candidates(self):
        rows = self.s["rounds"]
        fallback = "fallback" in self.s
        if self.snap["judged"]:
            valid = [r for r in rows if r["review"]["status"] == "ok"]
            if self.snap.get("card_selection") == "dynamic":
                # Different local check sets cannot be ranked by raw defect counts.
                ranked = list(reversed(valid))
                if fallback:
                    ranked.extend(r for r in reversed(rows) if r["review"]["status"] != "ok")
                return ranked if fallback else ranked[:1]
            ranked = sorted(valid, key=lambda r: (*open_rubric.round_key(r["review"]["ranking_row"]), r["round"]),
                            reverse=True)
            if fallback:
                ranked.extend(r for r in reversed(rows) if r["review"]["status"] != "ok")
            return ranked if fallback else ranked[:1]
        # Relative improvement is not independent evidence of acceptance.
        # Keep explicitly accepted candidates ahead of unaccepted historical peaks.
        if any(r["stop_reason"] in records.ACCEPTING for r in rows):
            ranked = _rank_self_candidates(rows)
            accepted = [r for r in ranked if r["stop_reason"] in records.ACCEPTING]
            return (accepted + [r for r in ranked if r["stop_reason"] not in records.ACCEPTING]
                    if fallback else accepted[:1])
        if fallback:
            return _rank_self_candidates(rows)
        if rows and (rows[-1]["stop_reason"] not in records.ACCEPTING
                     or (rows[-1]["review"].get("versus_previous") or {}).get("overall") == "worse"):
            return _rank_self_candidates(rows)[:1]
        return rows[-1:]

    def deliver(self, manifest):
        rows = self.s["rounds"]
        candidates = self.delivery_candidates()
        if not candidates:
            raise ValueError("no valid visual evaluation to select a delivery")
        failures = []
        for chosen in candidates:
            build = chosen["build"]
            try:
                cert = publish_delivery(self.case, self.directory, self.case.name, build, self.toolchain)
                if cert["status"] == "passed":
                    break
                error = cert.get("error", cert["status"])
            except (ValueError, FileNotFoundError) as exc:
                error = str(exc)
            failures.append(f"{build}: {error}")
        else:
            raise ValueError("delivery verification failed: " + "; ".join(failures))
        if "fallback" in self.s:
            manifest["fallback"] = {**self.s["fallback"], "verification_failures": failures}
        self.write_rounds(chosen)
        visual = "passed" if chosen["stop_reason"] in records.ACCEPTING else "failed"
        if self.snap["judged"]:
            review = chosen["review"]
            visual = ("not_checked" if review["status"] != "ok"
                      else open_rubric.visual_status(review["ranking_row"],
                                                     accept_minor_max=self.settings.accept_minor_max))
        technical = read(self.directory / "builds" / build / "build.json")
        prefix = self.directory.relative_to(self.case).as_posix()
        manifest["pmg"].update(path=f"{self.case.name}.sbs", graph_id=technical["graph"])
        manifest["images"].update(render="render.png", comparison="comparison.png")
        for check, path in (("compile", "material/compile.json"), ("render", "material/render.json"),
                            ("files", "certify/certify.json"), ("visual", "rounds.json")):
            manifest["validation"][check] = {"status": visual if check == "visual" else "passed",
                                              "evidence": [f"{prefix}/{path}"]}
        manifest.update(status="completed" if visual == "passed" else "failed", final_round=rows[-1]["round"],
                        delivered_round=chosen["round"], delivered_build=build)
        if self.snap["judged"]:
            dynamic = self.snap.get("card_selection") == "dynamic"
            card_path = (self.directory / "builds" / build / "evaluation" / "card.json"
                         if dynamic else self.directory / "card.json")
            evaluator = manifest["run"]["evaluator"]
            evaluator.update(judge_model=self.snap["model"], accept_minor_max=self.settings.accept_minor_max,
                             card_selection="dynamic" if dynamic else "frozen",
                             delivery_selection="latest_valid" if dynamic else "fixed_card_rank")
            # A technical fallback can deliver an unreviewed build; never invent its selection evidence.
            if not dynamic or chosen["review"]["status"] == "ok":
                card = read(card_path) if dynamic else self.card_future.result()
                evaluator.update(rubric_sha256=card["frozen_sha256"],
                                 card=card_path.relative_to(ROOT).as_posix())
        diagnostics = delivery_diagnostics(self.case, manifest)
        if diagnostics["errors"]:
            raise ValueError("; ".join(diagnostics["errors"]))


def run_pipeline(args):
    explicit_card_selection = getattr(args, 'card_selection', None)
    if explicit_card_selection is not None and not args.evaluator:
        raise ValueError('--card-selection requires --evaluator 1')
    reference, brief = read_input(args.reference, args.prompt, args.prompt_file, root=ROOT)
    config = load_config(ROOT / args.config)
    experiment = getattr(args, 'creator_experiment', None)
    if experiment:
        if args.agent != 'codex':
            raise ValueError('creator experiments currently require Codex')
        config['_creator_experiment'] = experiment
    elif args.agent == 'codex' and not args.resume:
        experiment = config['_creator_experiment'] = 'continuous'
    model = config[AGENT_SECTIONS[args.agent]]["model"]
    version = args.output_version or output_version()
    group = getattr(args, "compare_group", None)
    if group and not args.evaluator:
        raise ValueError("--compare-group requires --evaluator 1")
    case = case_directory(args.agent, reference.stem, model, root=ROOT, version=version, compare_group=group)
    reject_links(case)
    if args.evaluator and args.agent not in JUDGE_AGENTS:
        raise ValueError(f"{args.agent} does not support visual judge sessions")
    disable_preview = getattr(args, 'no_node_preview', False)
    if disable_preview and experiment == 'node-preview':
        raise ValueError('--no-node-preview conflicts with --creator-experiment node-preview')
    initial = {"phase": "creator", "action": "draft", "rounds": [], "build": "000", "call_count": 0,
               "pending": None, "repairs": 0, "creator_seconds": 0, "expected": [], "started_at": now()}
    if args.preview_prompt:
        maximum = args.max_rounds if args.max_rounds is not None else records.DEFAULT_MAX_ROUNDS
        preview = {'input': {'path': reference}, 'max_rounds': maximum}
        print(preview_draft(args.agent, brief, reference, _context(initial, preview)))
        return 0
    attempt = case / "evidence" / f"attempt-{args.attempt}"
    with case_lock(case):
        prior = read(case / "manifest.json") if (case / "manifest.json").exists() else None
        latest = max((int(d.name[8:]) for d in (case / "evidence").glob("attempt-*") if d.name[8:].isdigit()), default=0)
        card_selection = None
        settings = None
        if args.resume:
            if latest != args.attempt or not (attempt / "state.json").is_file():
                raise ValueError("--resume requires the latest existing attempt")
            snapshot = read(attempt / "config.snapshot.json")
            saved_selection = snapshot.get('card_selection')
            if snapshot['judged']:
                if saved_selection is None:
                    saved_selection = 'frozen'
                elif saved_selection not in evaluator_config.CARD_SELECTIONS:
                    raise ValueError(f'invalid saved --card-selection mode {saved_selection!r}')
            if explicit_card_selection is not None and explicit_card_selection != saved_selection:
                raise ValueError(f'--card-selection {explicit_card_selection} conflicts with saved mode {saved_selection!r}')
            snapshot['card_selection'] = saved_selection
            if args.evaluator:
                card_selection = saved_selection
        elif args.evaluator:
            settings = evaluator_config.load().open_rubric
            card_selection = explicit_card_selection or settings.card_selection
        inputs = _fingerprint(args, reference, brief, config, model, version, card_selection=card_selection)
        inputs['node_preview'] = args.agent == 'codex' and not disable_preview
        if prior and prior["input"] != inputs["input"]:
            raise ValueError("case already belongs to a different reference")
        if args.resume:
            snapshot['assets'] = _resume_assets(snapshot['assets'], inputs['assets'], card_selection)
            if getattr(args, 'max_trial_renders', None) is None:
                inputs['max_trial_renders'] = snapshot.get('max_trial_renders', 0)
            snapshot = {**snapshot, 'max_trial_renders': snapshot.get('max_trial_renders', 0)}
            if not experiment:
                inputs['creator_experiment'] = snapshot.get('creator_experiment')
            saved_preview = snapshot.get('node_preview', snapshot.get('creator_experiment') == 'node-preview')
            if not disable_preview and experiment != 'node-preview':
                inputs['node_preview'] = saved_preview
            snapshot = {**snapshot, 'node_preview': saved_preview}
            if any(snapshot.get(k) != v for k, v in inputs.items()):
                raise ValueError("resume inputs, budget, model configuration or templates changed")
            state = read(attempt / "state.json")
            if state["phase"] == "done":
                return state["exit_code"]
        else:
            if args.attempt != latest + 1:
                raise ValueError(f"use --resume for an existing attempt or --attempt {latest + 1} for a new one")
            if latest and prior and prior["status"] == "running":
                raise ValueError("resume the interrupted active attempt before starting a new one")
            protocol = 'workspace_edit' if experiment == 'continuous' else 'unified_diff'
            snapshot = {**inputs, **_provenance(args.agent, config), 'edit_protocol': protocol}
            state = initial
            attempt.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=attempt.parent, prefix=".initializing-") as scratch:
                prepared = Path(scratch) / attempt.name
                write(prepared / "config.snapshot.json", snapshot)
                write(prepared / "state.json", state)
                prepared.rename(attempt)
        config['_creator_experiment'] = snapshot.get('creator_experiment')
        config['_node_preview'] = snapshot['node_preview']
        config['_edit_protocol'] = snapshot.get('edit_protocol', 'unified_diff')
        config['_max_trial_renders'] = snapshot.get('max_trial_renders', 0)
        manifest = new_manifest(snapshot, reference, state["started_at"])
        frozen = case / manifest["images"]["reference"]
        shutil.copyfile(reference, frozen)
        write(case / "manifest.json", manifest)
        run = None
        pool = None
        try:
            if settings is None:
                settings = evaluator_config.load().open_rubric
            toolchain = load_toolchain()
            if importlib.util.find_spec("pysbs") is None:
                raise ValueError("PySBS missing in the active Python interpreter")
            run = Attempt(case, attempt, state, snapshot, config, frozen, toolchain, settings)
            if snapshot["card_selection"] == "frozen":
                pool = ThreadPoolExecutor(max_workers=1)
            try:
                if pool is not None:
                    run.card_future = pool.submit(prepare_card, attempt, frozen, args.agent, model, settings, run.session,
                                                  root=ROOT, stem=case.name, config=config)
                while state["phase"] != "delivery":
                    if state["phase"] == "creator":
                        run.creator()
                    elif state["phase"] == "build":
                        run.build()
                    elif state["phase"] == "review":
                        run.review()
                    else:
                        raise ValueError(f'unknown persisted phase: {state["phase"]}')
                run.deliver(manifest)
            except BaseException:
                if pool is not None:
                    pool.shutdown(wait=False, cancel_futures=True)
                raise
            else:
                if pool is not None:
                    pool.shutdown(wait=True)
        except (Exception, KeyboardInterrupt) as error:
            if run and state["phase"] != "delivery":
                run.write_rounds()
            manifest.update(status="failed", errors=[f"{type(error).__name__}: {error}"])
            raise
        finally:
            manifest["run"]["ended_at"] = now()
            manifest["sessions"] = summarize_calls(case, attempt, args.usage_pricing, model)
            Draft202012Validator(read(SCHEMA_PATH)).validate(manifest)
            write(attempt / "manifest.json", manifest)
            write(attempt / "run.json", manifest["run"])
            write(case / "manifest.json", manifest)
        result = 0 if manifest["status"] == "completed" else 1
        run.save(phase="done", exit_code=result)
        clean_calls(ROOT, attempt, successful_only=True, apply=True)
        print(f'{case}: {manifest["status"]}, delivered build {manifest["delivered_build"]}')
        return result
