"""Fail-fast continuations of one frozen schedule, with an evidence trail across corrected builds.

``continue_matrix`` snapshots the working checkout into a new immutable segment beside the original run
(``continuation-RUN/segments/N-ID`` with its own ``checkout``, manifest and ``rows``), retests outstanding
failures first and then runs pending positions, stopping at the first failed or blocked check. ``view``
combines the original rows and every segment into one status per original position without running anything.

A segment can leave work outstanding on purpose: ``defer_input_rows`` names positions that wait for a person's
decision, and ``defer_models`` names whole model selections (for example the pinned repeat of the only
configured model). Deferred checks keep their recorded status and return to the queue when the flag is omitted.
``keep_going`` (the segment's ``failure_budget``) lets an unattended segment continue past that many failed
checks instead of stopping at the first; each stays failed in the ledger for review, and a blocked check
still stops the segment.

The runtime lock (``.run.lock``) allows one acceptance run at a time. A worker stops before its next check when
the working source no longer matches the segment's snapshot, so results always belong to the build that ran them.
"""
from __future__ import annotations

import collections
import datetime
import fcntl
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

from . import runner
from .snapshot import make_snapshot


ISSUES = {"failed", "blocked"}
FINISHED = {"passed", "unsupported"}


def _chain(original):
    return original.parent / ("continuation-" + original.name)


def _digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _time():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _active_owner(folder):
    path = folder / ".run.lock"
    if not path.exists():
        return ""
    with path.open("r") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return lock.read().strip()
    return ""


def _record(row, path, source, segment, job, seed, *, active=False):
    if ([row.get(k) for k in ("case", "variant", "model")] != job
            or row.get("seed") != runner.elapsed_seed(seed, job[0])
            or row.get("status") not in {*runner.STATUSES, "running", "interrupted"}):
        raise ValueError(f"The identity, seed or status in {path} does not match its scheduled check")
    return {"segment": segment, "source": source, "row": str(path), "status": runner._row_status(row, active),
            "reason": row.get("reason", ""), "seed": row["seed"], "started_at": row.get("started_at")}


def _baseline(original, *, active=False):
    path = original / "manifest.json"
    manifest = runner.load(path)
    selection = (manifest.get("mode"), manifest.get("scope"))
    if manifest.get("format", 1) < 2 or selection not in {("full", "full"), ("quick", "quick"), ("quick", "filtered")}:
        raise ValueError("continue-matrix requires a source-frozen quick run or an unfiltered full matrix")
    jobs = manifest["jobs"]
    names = {runner._rowid(job): i for i, job in enumerate(jobs, 1)}
    if len(names) != len(jobs):
        raise ValueError("The original matrix has duplicate job identities")
    first = {}
    for rowpath in (original / "rows").glob("*.json"):
        i = names.get(rowpath.stem)
        if i is None:
            raise ValueError("An original evidence row does not belong to the frozen schedule")
        row = runner.load(rowpath)
        first[str(i)] = {**_record(row, rowpath, manifest["source"], "original", jobs[i - 1], manifest["seed"], active=active),
                         "sha256": _digest(rowpath)}
    return {"format": 1, "original": original.name, "original_manifest_sha256": _digest(path),
            "source": manifest["source"], "jobs": jobs, "models": manifest["models"],
            "configuration": manifest["configuration"], "seed": manifest["seed"], "first": first, "rechecks": {}}


def _segment_dirs(chain):
    return sorted(p for p in (chain / "segments").glob("[0-9]*") if p.is_dir())


def _priority(rows):
    # Later reviews interrupt the cursor until resolved. Initial repairs keep original matrix order.
    unsettled = [r for r in rows if r["status"] not in FINISHED]
    return sorted(unsettled, key=lambda r: (not r["later_review"], not r["historical_repair"]))


def _reviews(chain, baseline):
    """Index independent reviews by the original position and the exact segment that passed it."""
    reviews = {(int(pos), "original"): {"reason": reason, "created_at": None, "after_segment": "original",
                                        "sha256": baseline["first"][pos]["sha256"]}
               for pos, reason in baseline["rechecks"].items()}  # legacy first-continuation registrations
    for path in (chain / "rechecks").glob("*.json"):
        review = runner.load(path)
        for target in review["targets"]:
            key = (target["position"], target["segment"])
            if key in reviews:
                raise ValueError(f"Duplicate review of check {key[0]} in {key[1]}")
            reviews[key] = {"reason": review["reason"], "created_at": review["created_at"],
                            "after_segment": review["after_segment"], "sha256": target["sha256"]}
    return reviews


def view(original):
    """Read compact provenance without model discovery, private corpus reads or any writes."""
    chain = _chain(original)
    linked = (chain / "manifest.json").is_file()
    owner = _active_owner(original.parent)
    active = (owner == chain.name or owner.startswith(chain.name + "/")) if linked else owner == original.name
    baseline = runner.load(chain / "manifest.json") if linked else _baseline(original, active=active)
    reviews = _reviews(chain, baseline)
    rows = []
    for i, job in enumerate(baseline["jobs"], 1):
        first = baseline["first"].get(str(i))
        rows.append({"position": i, "job": job, "attempts": [first] if first else [], "recheck_reason": "", "later_review": False,
                     "historical_repair": bool(first and first["status"] in ISSUES),
                     "status": first["status"] if first else "pending"})
    segments = []
    directories = _segment_dirs(chain)
    previous = "original"
    for directory in directories:
        segment = runner.load(directory / "manifest.json")
        if segment["original"] != original.name or segment["previous"] != previous or segment["id"] != directory.name:
            raise ValueError("The saved build segments are missing or out of order")
        previous = directory.name
        segments.append({k: segment[k] for k in ("id", "source", "previous", "created_at", "schedule_count",
                                                 "retry_same_build_reason")})
        expected = {runner._rowid(rows[i - 1]["job"]): rows[i - 1] for i in segment["positions"]}
        for path in (directory / "rows").glob("*.json"):
            if path.stem not in expected:
                raise ValueError("Evidence does not belong to the segment's saved schedule")
            r = expected[path.stem]
            row = runner.load(path)
            record = _record(row, path, segment["source"], directory.name, r["job"], baseline["seed"],
                             active=owner == f"{chain.name}/{directory.name}")
            r["attempts"].append(record)
            r["status"] = record["status"]
    for row in rows:
        for attempt in row["attempts"]:
            review = reviews.pop((row["position"], attempt["segment"]), None)
            if review is None:
                continue
            path = Path(attempt["row"])
            if attempt["status"] != "passed" or not path.is_file() or _digest(path) != review["sha256"]:
                raise ValueError(f"The reviewed passing evidence at {path} is missing or has changed")
            attempt["review"] = review
            row["recheck_reason"] = review["reason"]
            row["historical_repair"] = True
            row["later_review"] = review["after_segment"] != "original"
            if attempt is row["attempts"][-1]:
                row["status"] = "needs_recheck"
    if reviews:
        position, segment = next(iter(reviews))
        raise ValueError(f"The reviewed passing evidence for check {position} in {segment} is missing")
    queued = _priority(rows)
    return {"original": original.name, "planned": len(rows), "seed": baseline["seed"], "original_source": baseline["source"], "segments": segments,
            "active": active, "jobs": rows, "counts": dict(collections.Counter(r["status"] for r in rows)),
            "next_position": queued[0]["position"] if queued else None}


def current_models():
    from . import engine
    models = engine.models()
    fields = ("model", "vision", "digest", "router", "available")
    return {name: {k: entry.get(k) for k in fields} for name, entry in models.items()}, engine.config_signature()


def _check_lineup(expected):
    models, signature = current_models()

    def lineup(items):
        return [(name, {k: v for k, v in entry.items() if k != "available"}) for name, entry in items.items()]

    if expected["configuration"] != signature or lineup(expected["models"]) != lineup(models):
        raise ValueError("The configured model lineup changed since the original matrix. Restore it before continuing.")
    return models


def _review_targets(state, positions, reason):
    if bool(positions) != bool(reason):
        raise ValueError("--recheck-row and a nonempty --reason must be supplied together")
    targets = []
    for pos in dict.fromkeys(positions):
        if not 1 <= pos <= state["planned"]:
            raise ValueError(f"--recheck-row {pos} is outside the original schedule")
        row = state["jobs"][pos - 1]
        # Replaying an invocation after a crash or repair must not invalidate a newer pass.
        if any(a.get("review", {}).get("reason") == reason for a in row["attempts"]):
            continue
        if row["status"] != "passed":
            raise ValueError(f"--recheck-row {pos} must refer to a currently passing check")
        attempt = row["attempts"][-1]
        targets.append({"position": pos, "segment": attempt["segment"], "sha256": _digest(Path(attempt["row"]))})
    return targets


def _publish_baseline(original, targets, reason, after_segment):
    chain = _chain(original)
    baseline = _baseline(original)

    def register(folder):
        if targets:
            reviews = folder / "rechecks"
            reviews.mkdir(exist_ok=True, mode=0o700)
            runner.save(reviews / f"{uuid.uuid4().hex}.json", {"reason": reason, "created_at": _time(),
                                                              "after_segment": after_segment, "targets": targets})

    if (chain / "manifest.json").is_file():
        saved = runner.load(chain / "manifest.json")
        if baseline["original_manifest_sha256"] != saved["original_manifest_sha256"] or baseline["first"] != saved["first"]:
            raise ValueError("The original manifest or evidence changed after the continuation was created")
        register(chain)
        return saved
    with tempfile.TemporaryDirectory(dir=original.parent, prefix=".new-continuation-") as tmp:
        staging = Path(tmp) / "chain"
        staging.mkdir(mode=0o700)
        (staging / "segments").mkdir(mode=0o700)
        runner.save(staging / "manifest.json", baseline)
        register(staging)
        staging.rename(chain)
    return baseline


def launch(segment, lock_fd):
    checkout = segment / "checkout"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(checkout / "src"), str(checkout / "tests")]))
    return subprocess.call([sys.executable, "-m", "live_assistant.rolling", str(segment), str(os.getpid())],
                           cwd=checkout, env=env, pass_fds=(lock_fd,))


def continue_matrix(original, *, retry_reason="", status=False, position=None, recheck_rows=(), defer_input_rows=(),
                    defer_models=(), reason="", max_checks=None, handoff=None, keep_going=0):
    if max_checks is not None and (max_checks < 1 or status):
        raise ValueError("--max-checks requires a positive number of checks to execute")
    if keep_going < 0:
        raise ValueError("--keep-going takes the number of failed checks to continue past")
    if status:
        if retry_reason or reason or recheck_rows or defer_input_rows or defer_models or handoff or keep_going:
            raise ValueError("Inspecting status does not register rechecks or change retry authorization")
        from .rolling_status import display
        display(view(original), position=position)
        return 0
    chain = _chain(original)
    retry_reason = retry_reason.strip()
    with (original.parent / ".run.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another acceptance run is active. Use --status to inspect it.") from None
        lock.seek(0)
        lock.truncate()
        lock.write(chain.name)
        lock.flush()
        state = view(original)
        deferred = set(defer_input_rows)
        if any(pos < 1 or pos > state["planned"] for pos in deferred):
            raise ValueError("Choose input-dependent checks by position in the original schedule")
        if deferred.intersection(recheck_rows):
            raise ValueError("A check cannot be requested for both recheck and deferral")
        # A whole model selection can wait too, for example the pinned repeat of the only configured model.
        held_models = set(defer_models)
        unknown = held_models - {job["job"][2] for job in state["jobs"]}
        if unknown:
            raise ValueError(f"--defer-model {sorted(unknown)[0]} is not a model selection in the original schedule")
        reason = reason.strip()
        targets = _review_targets(state, recheck_rows, reason)
        previous = state["segments"][-1]["id"] if state["segments"] else "original"
        baseline = _publish_baseline(original, targets, reason, previous)
        if targets:
            state = view(original)
        outstanding = _priority(state["jobs"])
        queued = [job for job in outstanding
                  if job["position"] not in deferred and job["job"][2] not in held_models][:max_checks]
        if outstanding and not queued:
            print("All remaining checks are deferred: they wait for user input or belong to a deferred model selection.",
                  flush=True)
            return 1
        if not queued:
            print(f"Matrix {original.name} complete across its recorded builds.", flush=True)
            return 0
        source = runner.stamp()
        _check_lineup(baseline)
        # Only a documented environmental fix may retry a failure on identical source bytes.
        same_build = {job["position"] for job in queued if job["status"] in ISSUES | {"needs_recheck"}
                      and job["attempts"][-1]["source"]["source_digest"] == source["source_digest"]}
        first = queued[0]["position"]
        if first in same_build and not retry_reason:
            raise ValueError(f"Check {first} requires re-verification on a corrected build. Fix it, or document an "
                             "environmental fix with --retry-same-build REASON.")
        if retry_reason and first not in same_build:
            raise ValueError("--retry-same-build applies only to the next failed, blocked or reviewed check on the same build")
        segment_id = f"{len(state['segments']) + 1:06d}-{uuid.uuid4().hex[:8]}"
        positions = [j["position"] for j in queued]
        required = [j["position"] for j in queued if j["historical_repair"] or
                    any(attempt["status"] in ISSUES for attempt in j["attempts"])]
        segment = {"id": segment_id, "previous": previous, "original": original.name, "created_at": _time(),
                   "source": source, "live_root": str(runner.ROOT), "positions": positions, "schedule_count": len(positions),
                   "deferred_input_rows": sorted(deferred), "deferred_models": sorted(held_models),
                   "failure_budget": keep_going, "require_pass": required, "same_build_stops": sorted(same_build - ({first} if retry_reason else set())),
                   "retry_same_build_reason": retry_reason, "seed": baseline["seed"], "configuration": baseline["configuration"],
                   "models": baseline["models"]}
        saved_plan = runner.load(original / "manifest.json").get("handoff")
        if handoff:
            from .engine import handoff_plan
            selection = handoff_plan(*handoff)
            if saved_plan and selection != saved_plan:
                raise ValueError("The handoff configuration differs from the frozen schedule.")
            segment["handoff"] = selection
        elif saved_plan:
            segment["handoff"] = saved_plan
        destination = chain / "segments" / segment_id
        with tempfile.TemporaryDirectory(dir=chain, prefix=".new-segment-") as tmp:
            staging = Path(tmp) / "segment"
            staging.mkdir(mode=0o700)
            (staging / "rows").mkdir(mode=0o700)
            make_snapshot(runner.ROOT, staging / "checkout", source)
            runner.save(staging / "manifest.json", segment)
            staging.rename(destination)
        lock.seek(0)
        lock.truncate()
        lock.write(f"{chain.name}/{segment_id}")
        lock.flush()
        print(f"Matrix {original.name} segment {segment_id} · source {source['source_digest'][:12]} · first check {first}", flush=True)
        return launch(destination, lock.fileno())


def run_segment(segment, by_id, models, *, verify_source=True, parent_pid=None):
    manifest = runner.load(segment / "manifest.json")
    baseline = runner.load(segment.parents[1] / "manifest.json")
    jobs = baseline["jobs"]
    required = set(manifest["require_pass"])
    # An unattended segment may continue past this many failed checks, to be triaged together afterwards.
    # A blocked check always stops it: the environment is wrong, and later results would not mean much.
    budget, failed = manifest.get("failure_budget", 0), []
    for pos in manifest["positions"]:
        if parent_pid is not None and os.getppid() != parent_pid:
            print("The matrix launcher stopped. The next check remains pending.", flush=True)
            return 2
        if pos in manifest["same_build_stops"]:
            print(f"Check {pos} already failed or was blocked on this build. Fix it before continuing.", flush=True)
            return 2
        if verify_source and runner.stamp(Path(manifest["live_root"])) != manifest["source"]:
            print(f"The working source changed. Check {pos} remains pending for the next build.", flush=True)
            return 2
        job = jobs[pos - 1]
        if (segment / "rows" / (runner._rowid(job) + ".json")).exists():
            raise ValueError("This immutable segment was already attempted. Start a continuation for remaining work.")
        row = runner.perform_one(segment, job, pos, len(jobs), runner.elapsed_seed(baseline["seed"], job[0]),
                                 by_id, models, require_pass=pos in required, handoff=manifest.get("handoff"))
        if row["status"] not in FINISHED:
            if row["status"] == "failed" and len(failed) < budget:
                failed.append(pos)
                print(f"Check {pos} failed; continuing ({budget - len(failed)} more allowed in this segment).", flush=True)
                continue
            print(f"Stopped on check {pos}. After the fix run scripts/test_assistant.py continue-matrix {baseline['original']}", flush=True)
            return 1 if row["status"] == "failed" else 2
    if failed:
        print("Segment finished with failed checks to review: " + ", ".join(map(str, failed)), flush=True)
        return 1
    return 0


def _worker(segment, parent_pid):
    chain = segment.parents[1]
    manifests = runner.load(segment / "manifest.json")
    expected = runner.load(chain / "manifest.json")
    if (os.getppid() != parent_pid or runner.ROOT != segment / "checkout"
            or _active_owner(chain.parent) != f"{chain.name}/{segment.name}"
            or runner.stamp(runner.ROOT) != manifests["source"]):
        raise ValueError("Run this frozen segment through scripts/test_assistant.py continue-matrix")
    models = _check_lineup(expected)
    return run_segment(segment, {c.id: c for c in runner.all_cases()}, models, parent_pid=parent_pid)


if __name__ == "__main__":
    sys.exit(_worker(Path(sys.argv[1]), int(sys.argv[2])))
