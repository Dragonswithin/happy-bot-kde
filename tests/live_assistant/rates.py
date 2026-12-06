"""Turn repeated runs of the same requests into pass rates, and into a gate verdict when a bar is set.

A run started with repeats (``runner`` actions "measure" and "gate") asks each request several times in its
clear wording, because a model that samples its replies answers the same request differently each time and
one run measures luck. ``summary`` reads that run's rows and counts, for every request and for every tool
the requests are mapped to, how many runs worked, and why the others did not (``problem_kinds``).
``report`` renders the result for ``runner.write_report``, worst first.

Two counts are kept for a run of a simulated-desktop request. It **worked** when the right tool was used and
the resulting state is right; whether the reply also stated the expected fact in the grader's words is
counted separately (``PROSE``) and does not decide the rate, since wording is what the graders got wrong
most often. A run under a bar (the gate) is judged by its own verdict alone: its checks read the machine,
and for a question the one fact the reply must hold.

``KINDS`` maps the wording of ``profiles_grading.grade`` and of the workers to a kind of problem.
``tests/test_live_rates.py`` checks that every problem the grader can report has a kind.
"""

import collections

# The kinds of problem that do not decide whether a simulated-desktop run worked: what the reply said.
PROSE = "reply text"
# Each kind with the openings of the problems that belong to it. The first match decides.
KINDS = (
    ("model service", ("The model service reported an error", "Could not reach the model")),
    ("step limit", ("The model used up its steps",)),
    ("tool choice", ("Missing successful observation or action", "Required inputs for the derived answer",
                     "Fact absent from selected fixture results")),
    ("resulting state", ("Incorrect or missing resulting state", "Expected exactly one requested widget")),
    ("unrequested change", ("Unexpected changes", "Accessed unrelated mail", "Attempted to rebuild the menu",
                            "Toggled the microphone without")),
    ("no reply", ("The assistant supplied no final answer", "Conversation ended without a completed answer",
                  "Happy Bot supplied a chat action or answer")),
    (PROSE, ("Answer missing required fact", "The reply denied", "Assistant reported that the requested action",
             "Suggested an application menu entry", "Attributed the disk warning", "Misidentified the active",
             "Reported the print job size", "Power comparison reversed", "Omitted the requested before-change")),
)
OTHER = "other"


def kind(problem):
    """The kind of one problem, by how it opens."""
    return next((name for name, openings in KINDS if problem.startswith(openings)), OTHER)


def problems(row):
    """The problems a failed row reports. A row saved without its list of problems has one: its reason."""
    return row.get("evidence", {}).get("problems") or [row.get("reason", "")]


def problem_kinds(row):
    """The kinds of problem a failed row reports."""
    return {kind(problem) for problem in problems(row)}


def _rate(worked, runs):
    return round(worked / runs, 3) if runs else None


def summary(manifest, attempts):
    """Rates for a repeated run. ``attempts`` yields ``(job, row)`` for every job with a saved row.

    A row counts as a run once it passed or failed; a blocked or interrupted one is not a run. Returns the
    requests and tools worst first, why runs did not work, and under a bar the requests below it. "Why" is a
    kind of problem for a simulated-desktop run and the check's own words under a bar.
    """
    bar = manifest.get("bar")
    cases = collections.defaultdict(lambda: {"runs": 0, "passed": 0, "worked": 0, "why": collections.Counter()})
    why = collections.Counter()
    for (ident, _variant, _model), row in attempts:
        if row.get("status") not in ("passed", "failed"):
            continue
        entry = cases[ident]
        entry["runs"] += 1
        entry["passed"] += row["status"] == "passed"
        if row["status"] == "passed":
            found = set()
        elif bar is None:
            found = problem_kinds(row) - {PROSE}  # The reply's wording does not decide whether the run worked.
        else:
            found = {" ".join(problem.split())[:100] for problem in problems(row)}  # The row's own verdict decides.
        entry["worked"] += not found
        entry["why"].update(found)
        why.update(found)
    requests = sorted(({"case": ident, **entry, "why": dict(entry["why"]), "rate": _rate(entry["worked"], entry["runs"])}
                       for ident, entry in cases.items()), key=lambda item: (item["rate"], item["case"]))
    tools = collections.defaultdict(lambda: {"cases": 0, "runs": 0, "worked": 0})
    for item in requests:
        for tool in manifest.get("case_tools", {}).get(item["case"], ()):
            tools[tool]["cases"] += 1
            tools[tool]["runs"] += item["runs"]
            tools[tool]["worked"] += item["worked"]
    by_tool = sorted(({"tool": tool, **entry, "rate": _rate(entry["worked"], entry["runs"])} for tool, entry in tools.items()),
                     key=lambda item: (item["rate"], item["tool"]))
    runs = sum(item["runs"] for item in requests)
    result = {"repeats": manifest["repeats"], "steps": manifest.get("steps"), "runs": runs,
              "worked": sum(item["worked"] for item in requests), "passed": sum(item["passed"] for item in requests),
              "always": sum(1 for item in requests if item["runs"] and item["worked"] == item["runs"]),
              "never": sum(1 for item in requests if item["runs"] and not item["worked"]),
              "requests": requests, "tools": by_tool, "why": dict(why.most_common())}
    result["rate"] = _rate(result["worked"], runs)
    if bar is not None:
        result["bar"] = bar
        result["below_bar"] = [item["case"] for item in requests if item["worked"] < bar]
    return result


def _percent(rate):
    return "—" if rate is None else f"{rate:.0%}"


def report(rates):
    """The Markdown lines that describe a repeated run, worst first."""
    asked = len(rates["requests"])
    steps = f", up to {rates['steps']} steps each" if rates.get("steps") else ""
    lines = ["", "## Pass rates", "",
             f"{rates['repeats']} runs of each of {asked} requests in the clear wording{steps}. "
             f"{rates['worked']} of {rates['runs']} finished runs worked ({_percent(rates['rate'])})."]
    if "bar" in rates:
        met = asked - len(rates["below_bar"])
        lines += ["", f"**{met} of {asked} requests met the bar of {rates['bar']} of {rates['repeats']} runs.** "
                  "A run is judged by what changed on the machine and, for a question, by the one fact its reply must hold."]
    else:
        lines += ["", "A run worked when the right tool was used and the resulting state is right. "
                  f"{rates['passed']} runs ({_percent(_rate(rates['passed'], rates['runs']))}) also stated the expected "
                  "fact in the grader's words; that count does not decide the rate."]
    lines += ["", f"Worked every time: {rates['always']} requests. Some of the time: "
              f"{asked - rates['always'] - rates['never']}. Never: {rates['never']}."]
    if rates["why"]:
        lines += ["", "| Why a run did not work | Runs |", "|---|---:|"]
        lines += [f"| {name} | {count} |" for name, count in rates["why"].items()]
    weak = [item for item in rates["tools"] if item["worked"] < item["runs"]]
    if weak:
        lines += ["", "### Tools, worst first", "", "| Tool | Requests | Worked | Rate |", "|---|---:|---:|---:|"]
        lines += [f"| {item['tool']} | {item['cases']} | {item['worked']} of {item['runs']} | {_percent(item['rate'])} |"
                  for item in weak]
    low = [item for item in rates["requests"] if item["worked"] < item["runs"]]
    if low:
        lines += ["", "### Requests that did not work every time", "", "| Request | Worked | Why not |", "|---|---:|---|"]
        lines += [f"| {item['case']} | {item['worked']} of {item['runs']} | "
                  f"{', '.join(f'{name} ({count})' for name, count in item['why'].items()) or '—'} |" for item in low]
    return lines
