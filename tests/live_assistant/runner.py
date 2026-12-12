"""Catalog, schedule and report on live acceptance tests. Nothing starts on import.

``main`` starts, resumes or reruns a run and hands it to ``batch`` on a frozen source snapshot; ``perform``
executes its checks in order and ``summarize`` and ``write_report`` describe the saved rows. A new ``quick``
run or unfiltered ``full`` run stops at its first failed or blocked check. Every other run continues past
failures, with one exception: when the model service itself ends ``SERVICE_FAULT_LIMIT`` checks in a row
with its own error, ``perform`` marks those checks blocked, leaves the rest pending and stops, because the
service is broken and later results would say nothing about the assistant. ``--resume`` retries them.

``measure`` is the run that says how often requests work instead of whether each passed once: it asks every
simulated-desktop request several times in its clear wording (``schema.repeat``) with the product's own
step allowance, and ``rates`` turns the rows into a rate for each request and tool, worst first.
``gate`` is the acceptance gate (docs/ROADMAP.md, "How acceptance is judged"): every request of
``gate.cases`` asked ``GATE_RUNS`` times in a fresh Plasma guest, passing when each worked at least
``GATE_BAR`` times. ``gate --model`` also accepts a hosted model the user configured by name
(``gate.hosted``) for the gate's one hosted pass; ``execute`` hands it straight to ``gate.run``, since the
local-model checks do not apply to it.
"""

import argparse
import collections
import contextlib
import datetime
import fcntl
import sys
import hashlib
import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

from . import inventory, latency, rates
from .schema import STATUSES, VARIANTS, repeat

ROOT = Path(__file__).resolve().parents[2]
ROUTED = "@routed"
SURFACE = "@app"
# How many checks in a row may end on the model service's own error before a run that continues past failures
# stops. One such check can be the model's doing (a reply the service cut off for repeating itself). Several
# different scenarios in a row mean the service is broken: on 2026-12-06 a local engine answered every request
# that restored its cached prompt with the same aborted reply until its model was reloaded.
SERVICE_FAULT_LIMIT = 3
# The gate's runs of each request and how many must work (the maintainer, 2026-12-06).
GATE_RUNS, GATE_BAR = 5, 4
SERVICE_STAGE = "model service"


def all_cases():
    from . import catalog, guest_desktop, interactions, modalities, package_cases, recovery, services, spoken, workspace_cases
    return [*services.cases(), *package_cases.cases(), *guest_desktop.cases(), *modalities.cases(),
            *interactions.cases(), *recovery.cases(), *spoken.cases(), *workspace_cases.cases(), *catalog.cases()]


def runtime():
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not base:
        raise ValueError("Set XDG_RUNTIME_DIR to a private runtime directory before running the suite.")
    folder = Path(base) / "happy-bot" / "acceptance"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


@contextlib.contextmanager
def _atomic_output(path):
    """Publish a private file only after all its contents are durable."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pending-", delete=False, mode="w") as target:
        tmp = Path(target.name)
        try:
            yield target
            target.flush()
            os.fsync(target.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    tmp.replace(path)


def save(path, data):
    with _atomic_output(path) as target:
        json.dump(data, target, ensure_ascii=False)


def load(path):
    return json.loads(path.read_text())


def stamp(root=ROOT):
    from .snapshot import source_stamp
    return source_stamp(root)


def _check_filter(wanted, valid, label):
    unknown = set(wanted) - valid
    if unknown:
        raise ValueError(f"Unknown {label}: {', '.join(sorted(unknown))}")


def schedule(cases, models, mode, areas=(), ids=(), selected_models=(), variants=(), include_surfaces=True, repeats=0,
             hosted=()):
    """The checks of a run, in order. With ``repeats`` each chosen case is asked that many times in its clear
    wording on the routed selection (or the models named): every case once, then every case again, so an
    interrupted run still holds the same number of runs of each. ``hosted`` names configured hosted models
    that may be selected besides the local ones (the gate's hosted pass)."""
    selected_models = tuple(dict.fromkeys(selected_models))
    variants = tuple(dict.fromkeys(variants))
    known = {c.id for c in cases}
    _check_filter(ids, known, "case")
    _check_filter(areas, {c.area for c in cases} | {"app"}, "area")
    _check_filter(selected_models, set(models) | set(hosted) | {ROUTED}, "local model")
    _check_filter(variants, set(VARIANTS), "variant")
    chosen = [c for c in cases if (not areas or c.area in areas) and (not ids or c.id in ids)]
    if mode == "quick" and not ids:
        first_by_area = {}
        curated = {c.area for c in chosen if c.quick}
        for c in chosen:
            if c.area not in curated:
                first_by_area.setdefault(c.area, c.id)
        chosen = [c for c in chosen if c.quick or c.id in first_by_area.values()]
    if repeats:
        if variants:
            raise ValueError("Repeated runs use the clear wording.")
        jobs = [(c.id, repeat(number), model) for number in range(1, repeats + 1)
                for model in selected_models or [ROUTED] for c in chosen]
        if not jobs:
            raise ValueError("The selected filters have no scenarios in common.")
        return jobs
    filtered = bool(ids or selected_models or variants)
    variants = variants or (VARIANTS if mode == "full" else ("clear",))
    order = selected_models or ([ROUTED, *models] if mode == "full" else [ROUTED])
    jobs = [(c.id, variant, model) for model in order for c in chosen for variant in variants]
    if include_surfaces and (not areas or "app" in areas) and not filtered:
        jobs.extend((name, mode, SURFACE) for name in ("python", "qml"))
    if not jobs:
        raise ValueError("The selected filters have no scenarios in common.")
    return jobs


def quick_first_jobs(cases, models, full_jobs):
    """Move existing routed / clear jobs and full app suites to the front of an unfiltered matrix."""
    prefix = schedule(cases, models, "quick", include_surfaces=False)
    prefix.extend(job for job in full_jobs if job[2] == SURFACE)
    claimed = set(prefix)
    if not claimed.issubset(full_jobs):
        raise ValueError("The full matrix does not include every quick model check.")
    return prefix + [job for job in full_jobs if job not in claimed], len(prefix)


def _rowid(job):
    return hashlib.sha256(json.dumps(job).encode()).hexdigest()[:24]


def run_path(name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name):
        raise ValueError("Invalid run id")
    path = runtime() / name
    if not (path / "manifest.json").is_file():
        raise ValueError(f"No acceptance run named {name}")
    return path


def elapsed_seed(seed, case):
    # Variants, pinned models and reruns see the same underlying data.
    return int.from_bytes(hashlib.sha256(f"{seed}:{case}".encode()).digest()[:4], "big")


def _run_active(folder):
    path = folder.parent / ".run.lock"
    if not path.exists():
        return False
    with path.open("r") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return lock.read().strip() == folder.name
    return False


def _row_status(row, active):
    return "interrupted" if row["status"] == "running" and not active else row["status"]


def _shipped_coverage(inventory, case_checks, successes, offered, called):
    """Join observed events to the catalog saved with this run, without loading rows again."""
    if "shipped" not in inventory or "by_tool" not in inventory:
        return None
    by_tool = {}
    for tool in sorted(set(inventory["shipped"])):
        mapped = set(inventory["by_tool"].get(tool, ()))
        scheduled = mapped.intersection(case_checks)
        case_counts = collections.Counter()
        check_counts = collections.Counter()
        successful_cases = []
        for ident in sorted(scheduled):
            statuses = case_checks[ident]
            case_counts.update(statuses.keys())
            check_counts.update(statuses)
            if tool in successes.get(ident, ()):
                successful_cases.append(ident)
        by_tool[tool] = {
            "offered": tool in offered,
            "called": tool in called,
            "succeeded_in_passing_mapped_task": bool(successful_cases),
            "successful_mapped_cases": successful_cases,
            "catalog_cases": len(mapped),
            "scheduled_cases": len(scheduled),
            "cases_by_status": dict(case_counts),
            "checks_by_status": dict(check_counts),
        }
    return {
        "total": len(by_tool),
        "offered": sum(entry["offered"] for entry in by_tool.values()),
        "called": sum(entry["called"] for entry in by_tool.values()),
        "succeeded_in_passing_mapped_task": sum(entry["succeeded_in_passing_mapped_task"] for entry in by_tool.values()),
        "by_tool": by_tool,
    }


def summarize(folder, manifest):
    counts = collections.Counter()
    by_model = collections.defaultdict(collections.Counter)
    by_profile = collections.defaultdict(collections.Counter)
    failures = collections.Counter()
    verified_tools = set()
    called_tools, offered_tools = set(), set()
    timing_samples = collections.defaultdict(lambda: collections.defaultdict(list))
    interrupted = []
    attempts = []  # each job with its saved row, for the rates of a repeated run

    case_checks = collections.defaultdict(collections.Counter)
    successful_by_case = collections.defaultdict(set)
    passed_ids = set()
    issues = []
    surfaces = {}
    active = _run_active(folder)
    # Early prototype manifests did not record which run held the lock.
    if manifest.get("format") == 1 and not active:
        old_lock = folder.parent / ".run.lock"
        if old_lock.exists() and not old_lock.read_text().strip():
            with old_lock.open() as handle:
                try:
                    fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    active = True
    for job in manifest["jobs"]:
        path = folder / "rows" / (_rowid(job) + ".json")
        if not path.is_file():
            counts["pending"] += 1
            if job[2] != SURFACE:
                case_checks[job[0]]["pending"] += 1
            continue
        row = load(path)
        attempts.append((job, row))
        status = _row_status(row, active)
        counts[status] += 1
        if job[2] != SURFACE:
            case_checks[job[0]][status] += 1
        by_model[job[2]][status] += 1
        by_profile[row["profile"]][status] += 1
        evidence = row.get("evidence", {})
        offered_tools.update(evidence.get("offered", []))
        called_tools.update(c["name"] for c in evidence.get("calls", []))
        if job[2] != SURFACE and status in ("passed", "failed"):
            timing_samples[job[2]][job[1]].extend(latency.samples(row, job[0]))
        if row.get("prior_attempts"):
            interrupted.append({"job": job, "prior_attempts": row["prior_attempts"]})
        if status == "passed" and job[2] != SURFACE:
            passed_ids.add(job[0])
            # Only attribute tool use that was observed in a completed task.
            successful = {r["name"] for r in evidence.get("results", []) if r["ok"]}
            successful.update(row.get("successful_tools", ()))
            successful_by_case[job[0]].update(successful)
            verified_tools.update(successful)
        if status in {"failed", "blocked", "interrupted"}:
            failures[row.get("stage") or status] += 1
            issues.append({"case": job[0], "variant": job[1], "model": job[2], "status": status,
                           "reason": row.get("reason", ""), "row": path.name})
        if job[2] == SURFACE:
            surfaces[job[0]] = dict(collections.Counter(t["status"] for t in row.get("evidence", {}).get("tests", [])))
    coverage = manifest["inventory"]
    if (counts["pending"] or counts["running"] or counts["blocked"] or counts["interrupted"]
            or (manifest["scope"] == "full" and (coverage["errors"] or coverage["unmapped"]))):
        verdict = "incomplete"
    elif counts["failed"]:
        verdict = "failed"
    elif not counts["passed"]:
        verdict = "incomplete"
    else:
        verdict = "passed"
    measured = rates.summary(manifest, attempts) if manifest.get("repeats") else None
    if measured is not None and verdict != "incomplete":
        # A repeated run is a measurement: runs that did not work are its result, not a failed run. Under a bar
        # it passes when every request met the bar.
        verdict = "measured" if "bar" not in measured else "failed" if measured["below_bar"] else "passed"
    timing = {model: {variant: latency.summarize(samples) for variant, samples in variants.items()}
              for model, variants in timing_samples.items()}
    first_text = {}
    for model, variants in timing_samples.items():
        median = latency.summarize([item for samples in variants.values() for item in samples])["chat_text_seconds_median"]
        if median is not None:
            first_text[model] = median
    return {"run": folder.name, "outcome": verdict, "planned": len(manifest["jobs"]), "counts": dict(counts),
            "catalog_tasks": coverage["tasks"], "tasks_with_pass": len(passed_ids),
            "by_model": dict(by_model), "by_profile": dict(by_profile), "failure_stages": dict(failures),
            "observed_successful_tools_in_passed_tasks": sorted(verified_tools), "surfaces": surfaces, "issues": issues,
            "shipped_tool_coverage": _shipped_coverage(coverage, case_checks, successful_by_case, offered_tools, called_tools),
            "offered_tools": sorted(offered_tools), "called_tools": sorted(called_tools),
            "response_timing": timing, "first_response_seconds_median": first_text,
            "previous_interruptions": interrupted, "external_coverage_gaps": manifest.get("configured_connections", {}),
            "scope": manifest["scope"], "unmapped": coverage["unmapped"], "catalog_errors": coverage["errors"],
            **({"rates": measured} if measured is not None else {})}


def execute(case, variant, model, seed, local_models, steps=None):
    if model == SURFACE:
        from . import surfaces
        return surfaces.run(case, variant)
    if case.profile == "gate" and model != ROUTED and model not in local_models:
        from . import gate
        if gate.hosted(model):
            return gate.run(case, variant, model, seed, **({"steps": steps} if steps else {}))
    if not local_models:
        return {"status": "blocked", "reason": "No runnable installed local model was discovered.", "stage": "model availability"}
    if model != ROUTED and (model not in local_models or not local_models[model].get("available", True)):
        return {"status": "blocked", "reason": "The configured local model is unavailable.", "stage": "model availability"}
    if "routing" in case.requires and model != ROUTED:
        return {"status": "unsupported", "reason": "This case exercises automatic model fallback.", "stage": "model capability"}
    if "helper" in case.requires:
        if model != ROUTED:
            return {"status": "unsupported", "reason": "An explicitly pinned chat cannot delegate.", "stage": "model capability"}
        if len(local_models) < 2 or not any(row.get("router") for row in local_models.values()):
            return {"status": "blocked", "reason": "This request needs a configured router and local helper.", "stage": "routing"}
    if "vision" in case.requires:
        eligible = list(local_models.values()) if model == ROUTED else [local_models[model]]
        if not any(m.get("vision") for m in eligible):
            status = "blocked" if model == ROUTED else "unsupported"
            return {"status": status, "reason": "This scenario requires a local vision model.", "stage": "model capability"}
    from . import engine, gate, guest
    worker = {"guest": guest.run, "gate": gate.run}.get(case.profile, engine.run)
    return worker(case, variant, "" if model == ROUTED else model, seed, **({"steps": steps} if steps else {}))


def _write_quick_checkpoint(folder, manifest, prefix_size):
    prefix = manifest["jobs"][:prefix_size]
    view = {**manifest, "jobs": prefix, "scope": "quick checkpoint"}
    result = summarize(folder, view)
    if any(result["counts"].get(state) for state in ("running", "interrupted", "pending")):
        return
    result["checkpoint"] = {
        "full_jobs_planned": len(manifest["jobs"]),
        "model_checks": sum(model != SURFACE for _, _, model in prefix),
        "app_suites": {name: variant for name, variant, model in prefix if model == SURFACE},
        "source": manifest["source"],
        "seed": manifest["seed"],
    }
    write_report(folder, result, view, filename="quick-report.md")
    save(folder / "quick-summary.json", result)
    print(f"Quick checkpoint {result['outcome'].upper()} {result['counts']}  {folder / 'quick-report.md'}", flush=True)


def service_fault(row):
    """The model service's own error that ended a failed check before an answer, or ""."""
    errors = row.get("evidence", {}).get("provider_errors") or []
    return row["reason"] if row.get("status") == "failed" and row.get("reason") in errors else ""


def perform_one(folder, job, pos, planned, seed, by_id, models, prior=(), *, require_pass=False, handoff=None,
                steps=None):
    """Write the durable start marker before running a single job in the current frozen build.

    ``steps`` is the model requests one request may make, when the run sets it; the workers' ten otherwise."""
    from time import monotonic
    ident, variant, model = job
    path = folder / "rows" / (_rowid(job) + ".json")
    case = by_id.get(ident) if model != SURFACE else ident
    profile = getattr(case, "profile", "app integration" if model == SURFACE else "missing scenario")
    started = monotonic()
    identity = {"case": ident, "variant": variant, "model": model, "profile": profile, "seed": seed,
                "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(), "prior_attempts": list(prior)}
    use_handoff = handoff and ident == "ask-helper" and model == ROUTED
    if use_handoff:
        identity["handoff"] = handoff
    save(path, {**identity, "status": "running"})
    print(f"[{pos}/{planned}] {model} {ident} {variant}", flush=True)
    try:
        if case is None:
            raise ValueError(f"Original case {ident} is missing from this build")
        if use_handoff:
            from . import engine
            row = engine.handoff(variant=variant, seed=seed, **handoff)
        else:
            row = execute(case, variant, model, seed, models, **({"steps": steps} if steps else {}))
        if row.get("status") not in STATUSES:
            raise ValueError("Worker returned an invalid status.")
    except KeyboardInterrupt:
        save(path, {**identity, "status": "interrupted", "reason": "Interrupted by operator", "stage": "interruption"})
        raise
    except Exception as error:
        row = {"status": "blocked", "reason": f"{type(error).__name__}: {error}", "stage": "test infrastructure"}
    if require_pass and row["status"] == "unsupported":
        row = {**row, "status": "blocked", "stage": "verification",
               "reason": "The previously reported issue still needs a passing verification. " + row.get("reason", "")}
    evidence = row.get("evidence", {})
    if row["status"] == "failed" and row.get("stage") in (None, "outcome"):
        if any(not entry["ok"] for entry in evidence.get("results", [])):
            row["stage"] = "tool execution or recovery"
        elif not evidence.get("calls") and getattr(case, "tools", ()):
            row["stage"] = "tool selection"
        else:
            row["stage"] = "answer or final state"
    row.update(**identity, elapsed_seconds=round(monotonic() - started, 2))
    save(path, row)
    print(f"  {row['status'].upper()} {row.get('reason', '')}", flush=True)
    return row


def perform(folder, manifest, by_id, models, *, parent_pid=None):
    prefix_size = manifest.get("quick_prefix_length", 0)
    checkpoint_written = False
    stopped = 0
    faults = []  # the rows of the checks in a row that ended on the model service's own error
    try:
        for pos, job in enumerate(manifest["jobs"], 1):
            if parent_pid is not None and os.getppid() != parent_pid:
                print("The matrix launcher stopped. The next check remains pending.", flush=True)
                stopped = 2
                break
            if prefix_size and pos == prefix_size + 1:
                _write_quick_checkpoint(folder, manifest, prefix_size)
                checkpoint_written = True
            ident, variant, model = job
            path = folder / "rows" / (_rowid(job) + ".json")
            prior = []
            if path.is_file():
                old = load(path)
                if manifest.get("stop_on_issue") and old["status"] in ("failed", "blocked"):
                    print(f"Check {pos} needs verification. Use scripts/test_assistant.py continue-matrix {folder.name}", flush=True)
                    stopped = 1 if old["status"] == "failed" else 2
                    break
                if old["status"] == "blocked" and old.get("stage") == SERVICE_STAGE:
                    # The run stopped on a broken model service. Resuming says it was restored.
                    earlier = {"status": "blocked", "stage": SERVICE_STAGE, "reason": old.get("reason", "")}
                elif old["status"] in ("running", "interrupted"):
                    earlier = {"status": "interrupted"}
                else:
                    continue
                prior = [*old.get("prior_attempts", []), {**earlier, "started_at": old.get("started_at")}]
            if (manifest.get("stop_on_issue") and manifest.get("live_root")
                    and stamp(Path(manifest["live_root"])) != manifest["source"]):
                print(f"The working source changed. Continue on the new build with scripts/test_assistant.py "
                      f"continue-matrix {folder.name}", flush=True)
                stopped = 2
                break
            row = perform_one(folder, job, pos, len(manifest["jobs"]), elapsed_seed(manifest["seed"], ident),
                              by_id, models, prior, handoff=manifest.get("handoff"), steps=manifest.get("steps"))
            if manifest.get("stop_on_issue") and row["status"] in ("failed", "blocked"):
                print(f"Stopped at check {pos}. After fixing it, run scripts/test_assistant.py continue-matrix {folder.name}", flush=True)
                stopped = 1 if row["status"] == "failed" else 2
                break
            faults = [*faults, path] if service_fault(row) else []
            if len(faults) == SERVICE_FAULT_LIMIT:
                for fault in faults:
                    save(fault, {**load(fault), "status": "blocked", "stage": SERVICE_STAGE})
                print(f"The model service ended {len(faults)} checks in a row with its own error: {row['reason']} "
                      f"They are marked blocked and the remaining checks stay pending. Restore the service, then "
                      f"run scripts/test_assistant.py {manifest.get('mode', 'full')} --resume {folder.name}", flush=True)
                stopped = 2
                break
    finally:
        if prefix_size and not checkpoint_written:
            _write_quick_checkpoint(folder, manifest, prefix_size)
        result = summarize(folder, manifest)
        save(folder / "summary.json", result)
        write_report(folder, result, manifest)
        print(f"{result['outcome'].upper()} {result['counts']}  {folder}", flush=True)
    return stopped or (0 if result["outcome"] in ("passed", "measured") else 2 if result["outcome"] == "incomplete" else 1)


def write_report(folder, result, manifest, *, filename="report.md"):
    rows = ["# Happy Bot acceptance results", "", f"**{result['outcome'].upper()}** · {result['scope']} · {folder.name}", "",
            f"Checkout {manifest['source']['revision'][:12]}, fixture seed {manifest['seed']}.",
            f"Completed {sum(n for state, n in result['counts'].items() if state not in ('running', 'pending', 'interrupted'))} "
            f"of {result['planned']} checks. {result['tasks_with_pass']} distinct tasks have a passing live-model result."]
    if checkpoint := result.get("checkpoint"):
        rows += ["", f"This checkpoint covers {checkpoint['model_checks']} routed quick model checks and the full "
                 f"Python and QML integration suites. The full run schedules {checkpoint['full_jobs_planned']} checks."]
    elif manifest.get("quick_prefix_length") and (folder / "quick-summary.json").is_file():
        rows += ["", "[Quick checkpoint report](quick-report.md) · [Quick checkpoint data](quick-summary.json)"]
    rows += ["", "| Model selection or lane | Passed | Failed | Blocked | Unsupported |",
             "|---|---:|---:|---:|---:|"]
    for model, group in result["by_model"].items():
        values = [model, *[str(group.get(s, 0)) for s in STATUSES]]
        rows.append("| " + " | ".join(values) + " |")
    if result.get("rates"):
        rows += rates.report(result["rates"])
    timing = result.get("response_timing", {})
    if timing:
        rows.extend(["", "## Response timing", "",
                     "Medians in seconds with sample counts. Each chat clock starts at its own request. "
                     "The routed selection includes any helpers used.", "",
                     "| Selection | Wording | First visible chat text | Completed rewrite reply | Other timing outcomes |",
                     "|---|---|---:|---:|---|"])
        legacy = 0
        for model, variants in timing.items():
            for variant, data in variants.items():
                counts = data["counts"]
                medians = []
                for kind in ("chat_text", "rewrite_response"):
                    median = data[kind + "_seconds_median"]
                    medians.append(f"{median:g}s ({counts[kind]})" if median is not None else "—")
                other = ", ".join(f"{n} {kind.replace('_', ' ')}" for kind, n in counts.items()
                                  if kind not in ("chat_text", "rewrite_response"))
                rows.append("| " + " | ".join([model, variant, *medians, other or "—"]) + " |")
                legacy += data["legacy_case_samples"]
        if legacy:
            rows += ["", f"{legacy} older case records contribute at most one observation apiece. "
                     "Individual follow-up times are unavailable for those records."]
    comparison_models = [name for name in result["by_model"] if name != SURFACE]
    tasks = list(dict.fromkeys((i, v) for i, v, model in manifest["jobs"] if model != SURFACE))
    if len(comparison_models) > 1 and len(tasks) <= 100:
        rows.extend(["", "## Matched requests", "", "| Task | Wording | " + " | ".join(comparison_models) + " |",
                     "|---|---|" + "---|" * len(comparison_models)])
        for ident, variant in tasks:
            cells = []
            for alias in comparison_models:
                record = "rows/" + _rowid([ident, variant, alias]) + ".json"
                file = folder / record
                if file.is_file():
                    row = load(file)
                    cells.append(f"[{row['status']}]({record}) ({row.get('elapsed_seconds', 0):g}s)")
                else:
                    cells.append("—")
            rows.append("| " + " | ".join([ident, variant, *cells]) + " |")
    rows.extend(["", "## Coverage", ""])
    tools = result.get("shipped_tool_coverage")
    if tools is None:
        rows.extend(["The saved manifest has no complete shipped-tool inventory and case mapping.", ""])
    else:
        rows.extend([f"Of {tools['total']} shipped tools, {tools['offered']} were offered to a model, "
                     f"{tools['called']} were called, and {tools['succeeded_in_passing_mapped_task']} "
                     "succeeded in a passing task mapped to that tool.", ""])
    for profile, counts in result["by_profile"].items():
        rows.append(f"- {profile}: " + ", ".join(f"{count} {status}" for status, count in counts.items()))
    for name, counts in result["surfaces"].items():
        rows.append(f"- {name} app tests: " + ", ".join(f"{count} {status}" for status, count in counts.items()))
    if result["external_coverage_gaps"]:
        rows += ["", "External connections with unverified live operations: " + ", ".join(result["external_coverage_gaps"]) + "."]
    if result["issues"]:
        rows.extend(["", "## Failures and blocked checks", ""])
        for issue in result["issues"]:
            reason = " ".join(issue["reason"].split())
            rows.append(f"- [{issue['case']} ({issue['variant']}, {issue['model']})](rows/{issue['row']}) — {issue['status']}. {reason}")
    with _atomic_output(folder / filename) as report:
        report.write("\n".join(rows) + "\n")


def get_parser():
    parser = argparse.ArgumentParser(description="Test Happy Bot using real local models and disposable fixtures.")
    subs = parser.add_subparsers(dest="action", required=True)
    handoff = subs.add_parser("handoff", help="Send a synthetic handoff to a named helper, including a paid online model.")
    handoff.add_argument("--router", required=True)
    handoff.add_argument("--helper", required=True)
    handoff.add_argument("--variant", choices=VARIANTS, default="clear")
    handoff.add_argument("--seed", type=int, default=42)
    inv = subs.add_parser("inventory", help="Audit the catalog against the shipped registry without inference.")
    inv.add_argument("--json", action="store_true")
    handoff_option = {"nargs": 2, "metavar": ("ROUTER", "HELPER"),
                      "help": "Use these configured aliases only for the synthetic ask-helper test. Online inference may incur charges."}
    for action in ("quick", "full"):
        sub = subs.add_parser(action, help=f"Start or resume a serial {action} run.")
        sub.add_argument("--handoff", **handoff_option)
        sub.add_argument("--area", action="append", default=[], help="Feature area; repeatable.")
        sub.add_argument("--case", action="append", default=[], help="Exact case id; repeatable.")
        sub.add_argument("--model", action="append", default=[], help="Installed model name or @routed; repeatable.")
        sub.add_argument("--variant", choices=VARIANTS, action="append", default=[])
        sub.add_argument("--seed", type=int)
        sub.add_argument("--resume", metavar="RUN", help="Continue the original selection and seed.")
        if action == "full":
            sub.add_argument("--quick-first", action="store_true",
                             help="Run the quick model selection and full app suites first and publish a checkpoint.")
    measure = subs.add_parser("measure", help="Ask each simulated-desktop request several times in its clear wording "
                                              "and report how often it works, by request and by tool.")
    measure.add_argument("--area", action="append", default=[], help="Feature area; repeatable.")
    measure.add_argument("--case", action="append", default=[], help="Exact case id; repeatable.")
    measure.add_argument("--model", action="append", default=[], help="Installed model name or @routed; repeatable.")
    measure.add_argument("--runs", type=int, metavar="N", help="Runs of each request. Default 3.")
    measure.add_argument("--steps", type=int, metavar="N",
                         help="Model requests one request may make. Default: the product's own default.")
    measure.add_argument("--seed", type=int)
    measure.add_argument("--resume", metavar="RUN", help="Continue the original selection, runs and seed.")
    measure.set_defaults(variant=[], handoff=None)
    gate_run = subs.add_parser("gate", help="The acceptance gate: real requests in a fresh Plasma guest, "
                                            f"{GATE_RUNS} runs each, passing at {GATE_BAR}.")
    gate_run.add_argument("--case", action="append", default=[], help="Exact gate case id; repeatable.")
    gate_run.add_argument("--model", action="append", default=[], help="Installed model name or @routed; repeatable.")
    gate_run.add_argument("--seed", type=int)
    gate_run.add_argument("--resume", metavar="RUN", help="Continue the original selection and seed.")
    gate_run.set_defaults(variant=[], handoff=None, area=[])
    for action in ("status", "rerun-failures"):
        sub = subs.add_parser(action)
        sub.add_argument("run", metavar="RUN")
    rolling = subs.add_parser("continue-matrix", help="Verify fixes and continue a quick or full schedule on the current build.")
    rolling.add_argument("run", metavar="ORIGINAL_RUN")
    rolling.add_argument("--handoff", **handoff_option)
    rolling.add_argument("--status", action="store_true", help="Show mixed-build progress without executing checks.")
    rolling.add_argument("--status-row", type=int, metavar="N", help="Inspect the attempts at original position N.")
    rolling.add_argument("--max-checks", type=int, metavar="N",
                         help="Run at most N outstanding checks in this segment. Remaining checks keep their place.")
    rolling.add_argument("--defer-input-row", action="append", type=int, default=[], metavar="N",
                         help="Leave a check requiring human input outstanding for this segment.")
    rolling.add_argument("--defer-model", action="append", default=[], metavar="MODEL",
                         help="Leave every check scheduled for this model selection outstanding for this segment, "
                              "such as the pinned repeat of the only configured model. Repeat for more selections.")
    rolling.add_argument("--keep-going", type=int, default=0, metavar="N",
                         help="Continue past up to N failed checks in this segment and review them together "
                              "afterwards. A blocked check still stops the segment.")
    rolling.add_argument("--recheck-row", action="append", type=int, default=[], metavar="N",
                         help="Recheck the current passing receipt at original position N. Repeat for additional positions.")
    rolling.add_argument("--reason", default="", help="Describe the evidence for the registered rechecks.")
    rolling.add_argument("--retry-same-build", default="", metavar="REASON",
                         help="Retry the next failed, blocked or reviewed check after a documented environment fix.")
    return parser


def main(args=None):
    options = get_parser().parse_args(args)
    if options.action == "handoff":
        from .engine import handoff
        folder = runtime()
        path = folder / f"handoff-{uuid.uuid4().hex}.json"
        with (folder / ".run.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            build = stamp()
            result = handoff(options.router, options.helper, options.variant, options.seed)
            save(path, {**result, "build": build, "router": options.router, "helper": options.helper,
                        "variant": options.variant, "seed": options.seed})
        print(result["status"], result.get("reason", ""), path)
        return 0 if result["status"] == "passed" else 1
    if options.action == "continue-matrix":
        from .rolling import continue_matrix
        return continue_matrix(run_path(options.run), status=options.status or options.status_row is not None,
                               position=options.status_row, defer_input_rows=options.defer_input_row,
                               defer_models=options.defer_model, recheck_rows=options.recheck_row,
                               reason=options.reason, retry_reason=options.retry_same_build, max_checks=options.max_checks,
                               handoff=options.handoff, keep_going=options.keep_going)
    quick_first = getattr(options, "quick_first", False)
    if quick_first and any((options.area, options.case, options.model, options.variant)):
        raise ValueError("--quick-first requires an unfiltered full run.")
    if options.action == "status":
        folder = run_path(options.run)
        summary = summarize(folder, load(folder / "manifest.json"))
        print(json.dumps(summary, indent=2))
        return 0
    resuming = bool(getattr(options, "resume", None))
    cases = [] if resuming else all_cases()
    coverage = None if resuming else inventory.audit(cases)
    if options.action == "inventory":
        if options.json:
            print(json.dumps({**coverage, "configured_connections": inventory.external_coverage(),
                              "areas": dict(collections.Counter(c.area for c in cases)),
                              "cases": {c.id: c.prompt for c in cases}}, indent=2))
        else:
            print(f"{len(cases)} tasks / {coverage['variants']} scenarios / {len(coverage['shipped'])} shipped tool names")
            print("Areas:", ", ".join(sorted({c.area for c in cases})))
            for error in coverage["errors"]:
                print(error)
            print("Unmapped tools:", ", ".join(coverage["unmapped"]) or "none")
            print("Configured third-party services (no private accounts accessed):", ", ".join(inventory.external_coverage()) or "none")
        return 2 if coverage["errors"] or coverage["unmapped"] else 0
    from .engine import models as local_inventory
    models = local_inventory()
    model_caps = {name: {k: spec.get(k) for k in ("model", "vision", "digest", "router", "available")} for name, spec in models.items()}
    lock = (runtime() / ".run.lock").open("a")
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another acceptance run is active. Use status to inspect it.") from None
        from .engine import config_signature
        signature = config_signature()
        if resuming:
            if (options.area or options.case or options.model or options.variant or options.seed is not None
                    or options.handoff or getattr(options, "runs", None) or getattr(options, "steps", None)):
                raise ValueError("Resume takes its selection and seed from the saved run.")
            folder = run_path(options.resume)
            if (folder.parent / ("continuation-" + folder.name) / "manifest.json").is_file():
                raise ValueError("This run has a continuation. Use continue-matrix " + folder.name)
            manifest = load(folder / "manifest.json")
            if quick_first and not manifest.get("quick_prefix_length"):
                raise ValueError("This run was started without --quick-first. Resume it in its original order.")
            if manifest.get("format", 1) < 2:
                raise ValueError("This early baseline predates saved source snapshots. Use status or start a fresh run.")
            if manifest["mode"] != options.action or manifest["models"] != model_caps or manifest.get("configuration") != signature:
                raise ValueError("The mode or model configuration changed. Start a fresh run.")
            checkout = folder / "checkout"
            if not checkout.is_dir() or stamp(checkout) != manifest["source"]:
                raise ValueError("The saved checkout for this run is missing or has changed.")
        else:
            parent = None
            prefix_size = 0
            if options.action == "rerun-failures":
                previous = run_path(options.run)
                old = load(previous / "manifest.json")
                jobs = []
                for job in old["jobs"]:
                    row = previous / "rows" / (_rowid(job) + ".json")
                    if row.exists() and _row_status(load(row), False) in ("failed", "blocked", "interrupted"):
                        jobs.append(job)
                if not jobs:
                    raise ValueError("No failed, interrupted or blocked cases in that run.")
                case_ids = {c.id for c in cases}
                missing = sorted({j[0] for j in jobs if j[2] != SURFACE and j[0] not in case_ids})
                if missing:
                    raise ValueError("Cases from the previous run are absent: " + ", ".join(missing))
                seed, parent, mode, scope = old["seed"], previous.name, old["mode"], "rerun"
            elif options.action == "gate":
                from happy_bot.settings import MAX_STEPS
                from . import gate
                mode = scope = "gate"
                seed = options.seed if options.seed is not None else 1
                chosen = gate.cases()
                jobs = schedule(chosen, models, mode, ids=options.case, selected_models=options.model, repeats=GATE_RUNS,
                                hosted=[name for name in options.model if name not in models and gate.hosted(name)])
                asked = {job[0] for job in jobs}
                measurement = {"repeats": GATE_RUNS, "bar": GATE_BAR, "steps": MAX_STEPS,
                               "case_tools": {c.id: list(c.tools) for c in chosen if c.id in asked}}
            elif options.action == "measure":
                from happy_bot.settings import MAX_STEPS
                mode = scope = "measure"
                seed = options.seed if options.seed is not None else 1
                repeats, steps = options.runs or 3, options.steps or MAX_STEPS
                if repeats < 1 or steps < 1:
                    raise ValueError("--runs and --steps must be at least 1.")
                # The simulated desktop is where every tool has a scenario. The gate asks the real desktop.
                simulated = [c for c in cases if c.profile == "desktop"]
                jobs = schedule(simulated, models, mode, options.area, options.case, options.model, repeats=repeats)
                asked = {job[0] for job in jobs}
                measurement = {"repeats": repeats, "steps": steps,
                               "case_tools": {c.id: list(c.tools) for c in simulated if c.id in asked}}
            else:
                mode = options.action
                seed = options.seed if options.seed is not None else 1
                jobs = schedule(cases, models, mode, options.area, options.case, options.model, tuple(options.variant))
                scope = "filtered" if any((options.area, options.case, options.model, options.variant)) else mode
                if quick_first:
                    jobs, prefix_size = quick_first_jobs(cases, models, jobs)
            run_id = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
            folder = runtime() / run_id
            (folder / "rows").mkdir(parents=True, mode=0o700)
            from .snapshot import make_snapshot
            source = stamp()
            checkout = make_snapshot(ROOT, folder / "checkout", source)
            manifest = {"format": 2, "configuration": signature, "mode": mode, "scope": scope, "source": source, "models": model_caps,
                        "seed": seed, "jobs": jobs, "inventory": coverage, "parent": parent,
                        "configured_connections": inventory.external_coverage()}
            if pair := getattr(options, "handoff", None):
                from .engine import handoff_plan
                manifest["handoff"] = handoff_plan(*pair)
            elif options.action == "rerun-failures" and old.get("handoff"):
                manifest["handoff"] = old["handoff"]
            if prefix_size:
                manifest["quick_prefix_length"] = prefix_size
            if options.action in ("measure", "gate"):
                manifest.update(measurement)
            if (mode == "full" and scope == "full") or (mode == "quick" and scope in ("quick", "filtered")):
                manifest["stop_on_issue"] = True
                manifest["live_root"] = str(ROOT)
            save(folder / "manifest.json", manifest)
        print(f"Run {folder.name} — {len(manifest['jobs'])} checks", flush=True)
        lock.seek(0)
        lock.truncate()
        lock.write(folder.name)
        lock.flush()
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(checkout / "src"), str(checkout / "tests")]))
        argv = [sys.executable, "-m", "live_assistant.batch", str(folder)]
        if manifest.get("stop_on_issue"):
            env["HAPPY_BOT_ACCEPTANCE_LAUNCHER_PID"] = str(os.getpid())
        return subprocess.call(argv, cwd=checkout, env=env, pass_fds=(lock.fileno(),))
