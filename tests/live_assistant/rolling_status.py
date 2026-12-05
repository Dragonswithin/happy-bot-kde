"""Read the rolling acceptance ledger without running a check or probing the host."""

from __future__ import annotations

from collections import Counter


def _line(value):
    return " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())


def _build(source, *, full=False):
    revision = source["revision"]
    digest = source["source_digest"]
    return f"revision {revision if full else revision[:12]}, source {digest if full else digest[:12]}"


def _job_line(job):
    name, variant, model = job["job"]
    return f"#{job['position']}  {name} / {variant} / {model}  [{job['status']}]"


def _attempts(job, *, full=False):
    lines = []
    if job.get("recheck_reason") and not any("review" in a for a in job["attempts"]):
        lines.append(f"  Requested recheck — {_line(job['recheck_reason'])}")
    for attempt in job["attempts"]:
        provenance = _build(attempt["source"], full=full)
        if full and attempt.get("seed") is not None:
            provenance += f", fixture seed {attempt['seed']}"
        lines.append(f"  {attempt['status']}  {attempt['segment']}  ({provenance})")
        if attempt.get("reason"):
            lines.append(f"    {_line(attempt['reason'])}")
        lines.append(f"    {attempt['row']}")
        if review := attempt.get("review"):
            when = f" {review['created_at']}" if review.get("created_at") else ""
            lines.append(f"    Passing receipt marked for recheck{when} — {_line(review['reason'])}")
            if full:
                lines.append(f"    Reviewed receipt SHA-256 {review['sha256']}")
    if not job["attempts"]:
        lines.append("  No recorded attempt.")
    return lines


def display(view, position=None):
    """Print the effective state across builds, or full provenance for one original position."""
    jobs = view["jobs"]
    by_position = {j["position"]: j for j in jobs}
    original = view["original"]
    lines = [f"Acceptance matrix {original}"]
    if view.get("seed") is not None:
        lines.append(f"Matrix seed {view['seed']}")
    if position is not None:
        if position not in by_position:
            raise ValueError(f"Choose an original matrix position from 1 to {view['planned']}.")
        selected = by_position[position]
        lines.extend([_job_line(selected), *_attempts(selected, full=True)])
        print("\n".join(lines))
        return

    counts = Counter(view["counts"])
    remaining = view["planned"] - counts["passed"] - counts["unsupported"]
    lines.extend([f"{counts['passed']:,} passed across recorded builds, {counts['unsupported']:,} unsupported, "
                  f"{remaining:,} remaining of {view['planned']:,}.",
                  "Runner " + ("active." if view["active"] else "idle.")])
    pending = [f"{counts[s]:,} {s.replace('_', ' ')}" for s in
               ("failed", "blocked", "needs_recheck", "interrupted", "running", "pending") if counts[s]]
    if pending:
        lines.append("Remaining checks — " + ", ".join(pending))

    lines.extend(["", f"Original build  {_build(view['original_source'])}"])
    segments = view["segments"]
    for segment in segments[-3:]:
        lines.append(f"Segment {segment['id']}  {_build(segment['source'])}  "
                     f"({segment['schedule_count']:,} scheduled at start)")
        if segment.get("retry_same_build_reason"):
            lines.append(f"  Same-build retry — {_line(segment['retry_same_build_reason'])}")
    if len(segments) > 3:
        lines.append(f"{len(segments) - 3:,} earlier segments also recorded in the ledger.")

    next_position = view["next_position"]
    selected = by_position.get(next_position)
    current = next((j for j in jobs if j["status"] == "running"), None) if view["active"] else None
    if current:
        lines.extend(["", f"In progress  {_job_line(current)}", *_attempts(current)])
    if selected and selected is not current:
        label = "Continuation cursor" if current else "Next check"
        lines.extend(["", f"{label}  {_job_line(selected)}", *_attempts(selected)])
    if not remaining:
        lines.extend(["", "Matrix complete."])
    # Corrections are useful even after the cursor has advanced to an unrelated case.
    repaired = [job for job in jobs if job["status"] == "passed" and job["attempts"]
                and (job.get("recheck_reason") or
                     any(a["status"] in {"failed", "blocked"} for a in job["attempts"][:-1]))]
    if repaired:
        lines.extend(["", f"Passed on retest  {len(repaired):,}"])
        for job in repaired[-3:]:
            statuses = " → ".join(a["status"] for a in job["attempts"])
            lines.append(f"  {_job_line(job)}  {statuses}")
    lines.extend(["", f"Inspect all attempts for a check with scripts/test_assistant.py continue-matrix "
                  f"{original} --status-row N"])
    print("\n".join(lines))
