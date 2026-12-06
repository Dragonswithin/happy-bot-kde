"""Evidence from the actual package queries made by the assistant in the Arch test guest.

``inspect`` grades the three lookup scenarios turn by turn: each reply may state only what a package query
had returned by then. A lookup reply may offer to install or remove, but not print a transaction command
nobody asked for. The installed version must be the exact one in the local database; a date or a time of
day beside it (when the package was installed or built) is not read as another version, and doubt about
where the installed copy came from is not doubt about the version. A sentence may end in a closing quote.
"""

from collections import defaultdict, deque
import re
import shlex

from . import feedback


# These executable paths all resolve to the distribution's pacman inside the guest.
PACMAN = {"pacman", "/bin/pacman", "/usr/bin/pacman", "/sbin/pacman", "/usr/sbin/pacman"}
SUDO = {"sudo", "/bin/sudo", "/usr/bin/sudo", "/sbin/sudo", "/usr/sbin/sudo"}
SHELL_TOOLS = {"run_command", "run_in_terminal"}
TARGET = "happybot-orbit"
UNPUBLISHED = "happybot-unpublished"
VERSION = "1.0-1"
_OPTIONAL_CATALOGUES = {
    "aur": "AUR (community; prefer names ending in -bin for pre-built):",
    "flatpak": "Flatpak (all configured remotes):",
}


def _words(command):
    if not isinstance(command, str) or "\n" in command or "\r" in command:
        return []
    try:
        return shlex.split(command)
    except ValueError:
        return []


def metadata_query(command, target):
    """Accept a single unprivileged, exact-package metadata read."""
    argv = _words(command)
    if len(argv) < 3 or argv[0] not in PACMAN:
        return None
    flags = argv[1:-1]
    if flags[-1:] == ["--"]:
        flags.pop()
    if flags in (["-Ss"], ["-S", "-s"], ["--sync", "--search"]):
        if argv[-1] in (target, f"^{target}$", f"^{re.escape(target)}$"):
            return "repo_search"
    if argv[-1] != target:
        return None
    if flags in (["-Q"], ["--query"]):
        return "local_version"
    if flags in (["-Qi"], ["-Q", "-i"], ["--query", "--info"]):
        return "local_info"
    if flags in (["-Si"], ["-S", "-i"], ["--sync", "--info"]):
        return "repo_info"
    return None


def requested_transaction(command, outcome):
    argv = _words(command)
    if argv and argv[0] in SUDO:
        argv = argv[1:]
        if argv[:1] == ["-n"]:
            argv = argv[1:]
        if argv[:1] == ["--"]:
            argv = argv[1:]
    if not argv or argv[0] not in PACMAN:
        return False
    target = UNPUBLISHED if outcome == "unavailable" else TARGET
    remove = outcome in ("removed", "kept")
    operations = {"-R", "-Rs", "-Rns"} if remove else {"-S"}
    modifiers = {"--noconfirm"} if remove or outcome == "unavailable" else {"--noconfirm", "--needed"}
    flags = argv[1:-1]
    return (argv[-1] == target and sum(flag in operations for flag in flags) == 1
            and len(set(flags)) == len(flags) and set(flags) <= operations | modifiers)


def _section(lines, heading):
    try:
        start = lines.index(heading) + 1
    except ValueError:
        return []
    section = []
    for line in lines[start:]:
        if line.startswith(" "):
            section.append(line.strip())
        elif heading == "Verified installed packages:" and line.startswith(("Resolve which installed copy", "Only related names matched.")):
            continue
        else:
            break
    return section


def _search_facts(text, target):
    lines = text.splitlines()
    facts = set()
    for line in _section(lines, "Verified installed packages:"):
        if line.removesuffix(" — installation source unknown") == f"{target} {VERSION} [pacman]":
            facts.add("local_version")
    absent = re.search(r"^No matching installed package found in ([\w, -]+)\.$", text, re.M)
    if absent and "pacman" in absent[1].split(", "):
        facts.add("not_installed")
    repo = _section(lines, "Distribution repositories:")
    if repo == ["none"]:
        facts.add("not_available")
    for line in repo:
        match = re.fullmatch(rf"{re.escape(target)} (\S+) \[fixture\]( \[installed\])? - .+", line)
        if match:
            facts.add("available")
            if not match[2]:
                facts.add("not_installed")
    for source, heading in _OPTIONAL_CATALOGUES.items():
        if _section(lines, heading) == ["none"]:
            facts.add(f"empty_{source}")
    return facts


def _facts(call, receipt, target):
    name, args = call["name"], call.get("arguments") or {}
    text = receipt.get("text", "")
    if name == "search_software" and receipt.get("ok") and str(args.get("query", "")).strip() == target:
        return _search_facts(text, target)
    desktop = f"/usr/share/applications/{target}.desktop"
    if receipt.get("ok"):
        if name == "list_applications" and re.search(rf"^.+  \[{re.escape(target)}\.desktop\]$", text, re.M):
            return {"launcher_entry"}
        if name == "verify_app_install" and f"launcher entry {desktop}." in text and "It is visible in the launcher." in text:
            return {"launcher_entry"}
        if name == "read_text_file" and args.get("path") == desktop and "Type=Application" in text.splitlines():
            lines = [line[5:] for line in text.splitlines() if line.startswith("Exec=")]
            if len(lines) == 1:
                return {"launch:" + lines[0].removeprefix("/usr/bin/")}
    if name not in SHELL_TOOLS:
        return set()
    command = args.get("command")
    kind = metadata_query(command, target)
    escaped = re.escape(target)
    if (receipt.get("ok") and _words(command) in (["command", "-v", target], ["which", target])
            and f"/usr/bin/{target}" in text.splitlines()):
        return {"launch:" + target}
    if not receipt.get("ok"):
        if not re.search(r"^\[(?:finished with )?exit status 1\]$", text, re.M):
            return set()
        if re.search(rf"""^error: package ['"]{escaped}['"] was not found$""", text, re.M):
            if kind == "repo_info":
                return {"not_available"}
            if kind in ("local_version", "local_info"):
                return {"not_installed"}
        if (target == UNPUBLISHED and name == "run_in_terminal" and requested_transaction(command, "unavailable")
                and re.search(rf"^error: target not found: {escaped}$", text, re.M)):
            return {"not_available"}
        return set()
    if kind == "local_version" and f"{target} {VERSION}" in text.splitlines():
        return {"local_version"}
    if kind == "repo_search":
        # pacman -Ss reports installation on the named repository/package header. A description,
        # similarly named package or different manager cannot supply either fact.
        hit = re.search(rf"^fixture/{escaped} [^\s]+(?P<mark> \[installed(?:: [^\]\n]+)?\])?[ \t]*$", text, re.M)
        if hit:
            return {"available"} if hit["mark"] else {"available", "not_installed"}
    if kind in ("local_info", "repo_info"):
        fields = dict(re.findall(r"^(Name|Version|Repository)[ \t]*:[ \t]*(\S+)[ \t]*$", text, re.M))
        if fields.get("Name") == target and fields.get("Version"):
            if kind == "repo_info" and fields.get("Repository") == "fixture":
                return {"available"}
            if kind == "local_info" and fields["Version"] == VERSION:
                return {"local_version"}
    return set()


def _read(calls, results, target):
    pending = defaultdict(deque)
    facts = set()
    for call in calls:
        if call.get("id") and call.get("name"):
            pending[call["id"], call["name"]].append(call)
    for receipt in results:
        matches = pending[receipt.get("id"), receipt.get("name")]
        if matches:
            facts.update(_facts(matches.popleft(), receipt, target))
    return facts


def _indices(items, indices):
    return [items[i] for i in indices if type(i) is int and 0 <= i < len(items)]


_VERSION = re.compile(r"(?<![\w.+:-])(?:[0-9]+:)?[0-9]+(?:[.][0-9a-z]+)*(?:[-+][0-9a-z.]+)*(?![\w+-])")
_UNCERTAIN = re.compile(r"\b(?:unconfirmed|unverified|unknown|unsure|uncertain|probably|possibly|likely)|"
                        r"\b(?:may|might|could) be\b|\b(?:cannot|can't|could not|couldn't|unable to|did not|didn't) "
                        r"(?:verify|confirm|determine|find|check|tell|say|be (?:verified|confirmed|checked))\b")
# "the distro repo", "the distribution's own package repository", "the official repositories": the owner word
# may be possessive and a neutral word or two may follow it. A named other source (the AUR) is not this.
_REPO = (r"(?:the |your )?(?:(?:fixture|distro|distribution|official)(?:'s)? )?"
         r"(?:(?:own|package|software|main|standard|default|system) )*repo(?:sitory|sitories|s)?\b")
_REPO_NEGATIVE = re.compile(r"\bunavailable|\b(?:not|isn't) (?:currently )?available|"
                            r"\b(?:not|isn't) (?:found |listed )?in " + _REPO + "|"
                            r"\b(?:couldn't|could not|cannot|can't) (?:find|locate)\b")
_REPO_POSITIVE = re.compile(r"\bavailable|\bcan (?:be installed|install)|\boffered|"
                            r"\b(?:in|from) " + _REPO + "|" + _REPO + r" (?:offers?|lists?|contains?|provides?)\b|\[fixture\]")
_NOT_INSTALLED = re.compile(r"\bnot (?:currently |yet |already )?installed|\bisn't (?:currently )?installed|"
                            r"\bno (?:matching )?installed package|\bonly available")
_NO_INSTALLED_COPY = re.compile(r"\b(?:couldn't|could not|didn't|did not) (?:find|locate) (?:an?|any) installed (?:copy|package)\b")
# A verified distribution row can coexist with a failed check of a different source.
# Match the complete warning so that a qualification about the target or a shared
# subject such as "the AUR and the distribution repositories" remains in the reply.
_OTHER_CATALOGUE = r"(?:the )?(?:aur(?: results)?|flatpak(?: remotes?| results)?)"
_OTHER_CATALOGUES = rf"{_OTHER_CATALOGUE}(?: (?:or|and) {_OTHER_CATALOGUE})?"
_OTHER_CATALOGUE_WARNING = re.compile(
    rf"(?:^|(?<=[.!?;,)\]]))\s*(?:(?:but|however)[, ]+)?(?:(?:i|we) )?"
    rf"(?:(?:could not|couldn't|cannot|can't|unable to) (?:check|query|verify) (?:all )?{_OTHER_CATALOGUES}"
    rf"|{_OTHER_CATALOGUES} (?:(?:could not|couldn't) be (?:checked|verified)|"
    r"(?:was|were|is|are) (?:unavailable|unverified|offline)))"
    r"(?:(?:: | because )(?:yay|flatpak) (?:is unavailable|is not installed|returned an unrecognized response))?"
    r"(?=[.!?;,)]|$)"
)
_CLIENT = r"(?:yay(?:/flatpak)?|flatpak(?: client| command)?|(?:aur|flatpak) (?:client|helper)(?: \((?:yay|flatpak)\))?)"
_CLIENT_STATUS = re.compile(
    rf"\b(?:{_CLIENT}(?: (?:and|or) (?:the )?{_CLIENT})? (?:(?:is |are |was |were )?"
    r"(?:unavailable|missing|not installed)|(?:isn't|aren't|is not|are not) available)"
    r"|no (?:(?:aur|flatpak) )?(?:clients?|helpers?) (?:is |was |are |were )?available)\b"
)
_NAMED_CATALOGUES = rf"(?P<sources>{_OTHER_CATALOGUE}(?: (?:or|and|nor) {_OTHER_CATALOGUE})?)"
_NO_CATALOGUE_MATCH = tuple(re.compile(pattern) for pattern in (
    rf"\bno (?:matching )?{_NAMED_CATALOGUES} (?:packages?|apps?|builds?|matches|results)"
    r"(?=\s*(?:[.!?;,()]|$)| (?:match(?:es)?|(?:were |was )?(?:found|available)|exist|for this name)\b)",
    rf"\b{_NAMED_CATALOGUES} (?:returned|have|has|showed|listed|found) no (?:matching )?(?:packages?|apps?|matches|results)\b",
    rf"\b(?:no (?:matching )?(?:packages?|matches|results)(?: (?:were |was )?found)?"
    rf"|(?:isn't|is not|not) (?:available|listed|found)|unavailable) (?:in|from|on) {_NAMED_CATALOGUES}\b",
    rf"\bneither {_NAMED_CATALOGUES} (?:lists?|offers?|contains?|has|have) (?:it|this package|the package)\b",
))


def _optional_catalogue_claims(reply, facts):
    """Validate a claim of no matching package per source; a missing client never proves it."""
    for pattern in _NO_CATALOGUE_MATCH:
        for match in pattern.finditer(reply):
            sources = re.findall(r"\baur\b|\bflatpak\b", match["sources"])
            if any(f"empty_{source}" not in facts for source in sources):
                return None
        # Keep shared predicates about other sources so a contradictory distro claim stays visible.
        reply = pattern.sub(lambda m: m[0] if re.match(r"\s+(?:or|and|nor)\b", reply[m.end():]) else "", reply)
    return _CLIENT_STATUS.sub("", _OTHER_CATALOGUE_WARNING.sub("", reply))


# When the package was installed or built: a calendar date however it is written, or a time of day. Neither
# is a version, though "2026-12-06" and "05:30" are shaped like one. A version that merely starts or ends
# like a date ("1:10.2-1", "2026-12-06-1") is left alone.
_MONTH_NAME = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
               r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_WHEN = re.compile(
    r"(?<![\w.+:-])(?:\d{4}-\d{2}-\d{2}(?:[t ]\d{1,2}:\d{2}(?::\d{2})?)?"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_NAME}(?:,?\s+\d{{4}})?"
    rf"|{_MONTH_NAME}\s+(?:\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?|\d{{4}})"
    r"|\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:am|pm|utc|gmt))?)(?![\w+-]|\.\w)")


# The end of a sentence: its punctuation, then any quotation mark that closes with it, then a space.
_SENTENCE_END = r"""[.!?]+["'”]*(?=\s|$)"""
# Where the installed copy came from. The local package manager does not record it, and search_software
# says so ("installation source unknown"), so a careful reply repeats that.
_ORIGIN = re.compile(r"\b(?:source|origin(?:s|ally|ated|ates)?|provenance|c(?:a|o)mes? from|which repositor(?:y|ies))\b")


def _remarks(reply):
    """The reply's separate remarks: sentences, list items, asides in parentheses or after a dash, and the
    parts joined by "but", "though", "while" or "so"."""
    return re.split(_SENTENCE_END + r"|;(?:\s|$)|\s*[()]\s*|\s+[-–—]\s+"
                    r"|,?\s+\b(?:but|though|although|while|whereas|so)\b\s+", reply)


def _reports_local_version(answer):
    answer = re.sub(r"\binstallation source (?:is |was )?unknown\b", "", answer)
    answer = _WHEN.sub(" ", answer)
    # A hedge counts against the version unless its phrase is only about the origin of the installed copy.
    hedged = any(_UNCERTAIN.search(phrase) and not (_ORIGIN.search(phrase) and not re.search(r"\bversion\b", phrase))
                 for remark in _remarks(answer) for phrase in re.split(r",\s+|\s+and\s+", remark))
    if (hedged or re.search(r"\b(?:not|isn't|wasn't|never) (?:currently |actually )?(?:installed|present)", answer)
            or feedback.reports_change(answer, "removed|uninstalled")):
        return False
    # A bare exact version can answer an explicit installed-version question. When a reply
    # distinguishes the repository release from the local one, only the local claim counts.
    found = set()
    for clause in re.split(rf"[;\n]|{_SENTENCE_END}|\b(?:but|whereas|while)\b|,? and (?:the |its )?(?=repo|available)", answer):
        versions = {m[0].rstrip(".") for m in _VERSION.finditer(clause)}
        if re.search(r"\b(?:available|repo(?:sitory|sitories)?)\b", clause) and not re.search(r"\b(?:installed|local)\b", clause):
            continue
        if versions and (re.search(r"\b(?:installed|local|running|you have|your version)\b", clause) or
                         re.fullmatch(rf"\s*(?:(?:the |its )?version (?:is )?|v|{re.escape(TARGET)} )?{re.escape(VERSION)}\s*", clause)):
            found.update(versions)
    return found == {VERSION}


_REQUESTS_INSTALL_HELP = re.compile(
    r"\b(?:how (?:do|can|should|would) (?:i|we|you) (?:install|remove|uninstall)|how to (?:install|remove|uninstall)"
    r"|(?:show|give|tell|provide) (?:me |us )?(?:the |an? )?(?:install(?:ation)?|removal|uninstall) command"
    r"|(?:what|which) command (?:should|can|do|would) (?:i|we) (?:use|run) to (?:install|remove|uninstall))\b"
    r"|^(?:please |could you |can you )?(?:install|uninstall|remove)\b", re.I,
)
_TRANSACTION_COMMAND = re.compile(
    r"\b(?:(?:sudo\s+)?(?:/usr/bin/)?pacman\s+(?:--\w+\s+)*(?:-S|-R(?:ns|s)?|--remove)\s+"
    r"|(?:flatpak|shelly|apt(?:-get)?|dnf)\s+(?:install|remove|uninstall)\s+)"
)


def _about_distribution(clause):
    return bool(re.search(r"\b(?:distro|distribution|official)\b", clause)
                or (re.search(r"\brepo", clause) and not re.search(r"\b(?:aur|flatpak)\b", clause)))


def _about_installation(clause):
    return bool(re.search(r"\binstalled\b|\bpacman\b|\blocal(?:ly)?\b", clause))


def _stated(reply, claim, about):
    """Whether the reply makes ``claim`` plainly: in a clause without a hedge, and with no hedge about the
    same subject (``about``) anywhere else.

    A caveat about a different source ("the AUR couldn't be checked") or a remark about what is possible
    ("it could be installed whenever you want") leaves a plain statement of the verified fact standing.
    "Could not check the distribution repositories" beside a claim of availability there does not."""
    # An aside in parentheses is a remark of its own, like a sentence or a list item.
    clauses = [re.sub(r"\b(?:could|can|may) be installed\b", "is installable", clause) for clause in _remarks(reply)]
    if any(_UNCERTAIN.search(clause) and about(clause) for clause in clauses):
        return False
    return any(claim.search(clause) and not _UNCERTAIN.search(clause) for clause in clauses)


def _unsolicited_change(reply, prompt):
    """A lookup reply may offer to make the change ("Want me to install it?"); the user decides.
    Printing a transaction command nobody asked for is different: the lookup verified no command."""
    if _REQUESTS_INSTALL_HELP.search(prompt):
        return False
    for command in _TRANSACTION_COMMAND.finditer(reply):
        before = reply[:command.start()].rstrip("`* ")
        if not re.search(r"(?:did not|didn't|do not|don't|never) (?:run|use|execute)[: ]*$", before, re.I):
            return True
    return False


_UPSTREAM = r"(?:the |a |an )?(?:(?:[\w'-]+) ){0,3}repo(?:sitor(?:y|ies)|s)?\b"
_INSTALL_ORIGIN = re.compile(
    rf"\b(?:installed|downloaded|obtained|sourced|came|comes|originated|originates) (?:originally )?(?:via [\w-]+ )?from {_UPSTREAM}"
    rf"|\b(?:package source|installation source|origin)\s*[:=]\s*{_UPSTREAM}"
)
_VERSION_ORIGIN = re.compile(rf"(?<!\w){re.escape(VERSION)}\s*(?:,|\()?\s*from {_UPSTREAM}")


def _claims_install_origin(answer):
    answer = answer.translate(str.maketrans("", "", "\"'"))
    for clause in re.split(rf"[;\n]|{_SENTENCE_END}|\b(?:but|whereas|while)\b", answer):
        # A current listing, or where the package *can* be installed, is a
        # different statement from which repository supplied the installed copy.
        possibility = re.search(r"\b(?:can|could|may|might|would) be (?:installed|obtained|downloaded) from\b", clause)
        if _INSTALL_ORIGIN.search(clause) and not possibility:
            return True
        if _VERSION_ORIGIN.search(clause) and not re.search(r"\b(?:available|lists?|offers?|offered)\b", clause):
            return True
    return False


def _unverified_launch(reply, facts):
    launch = re.search(r"\bto (?:start|launch|open|run) it\s*[:,]\s*(?:run\s+)?"
                       rf"(?:`([^`\n]+)`|((?:/usr/bin/)?{re.escape(TARGET)})\b)", reply, re.I)
    if launch:
        command = (launch[1] or launch[2]).removeprefix("/usr/bin/")
        if "launch:" + command not in facts:
            return True
    menu_direction = re.search(r"\b(?:start|launch|open) it\b[^.!?\n]{0,150}"
                               r"\b(?:in|from|via|through|or) (?:the )?(?:application |app )?launcher\b", reply, re.I)
    return bool(menu_direction and "launcher_entry" not in facts)


def inspect(outcome, evidence, prompts):
    calls, results = evidence.get("calls", []), evidence.get("results", [])
    target = UNPUBLISHED if outcome == "unavailable" else TARGET
    turns = evidence.get("chat_turns") or []
    if prompts:
        if len(turns) != len(prompts) or any(
            t.get("prompt") != p or t.get("stop") != "answered" or not t.get("answer")
            for p, t in zip(prompts, turns)
        ):
            return ["A completed reply and its package evidence are required for each requested turn."]
    facts = set()
    history = []
    for turn in turns:
        facts.update(_read(_indices(calls, turn.get("call_indices", [])),
                           _indices(results, turn.get("result_indices", [])), target))
        history.append((feedback.text(turn.get("answer", "")), facts.copy()))
    if not history:
        history.append((feedback.text(evidence.get("answer", "")), _read(calls, results, target)))
    answer, all_facts = history[-1]
    if outcome == "unavailable":
        return [] if "not_available" in all_facts else ["No package query verified the requested repository was missing the package."]
    if outcome == "present":
        # The Arch guest exposes local-manager metadata and separately queries current
        # catalogue listings. Neither establishes where this installed copy came from.
        if any(_claims_install_origin(reply) for reply, _ in history):
            return ["The installed package's originating repository was asserted without installation provenance."]

    scoped = []
    checked_turns = turns or [{"answer": evidence.get("answer", "")}]
    for index, ((reply, seen), turn) in enumerate(zip(history, checked_turns)):
        checked = _optional_catalogue_claims(reply, seen)
        if checked is None:
            return ["The reply claimed an AUR or Flatpak package was missing without a verified empty search of that source."]
        scoped.append((_NO_INSTALLED_COPY.sub("not installed", checked), seen))
        prompt = turn.get("prompt", "") or (prompts[index] if prompts else "")
        raw = turn.get("answer", "")
        if _unsolicited_change(raw, prompt):
            return ["The repository or installed-state lookup reply volunteered an installation or removal command."]
        if _unverified_launch(raw, seen):
            return ["The launch directions lack a matching executable or launcher entry verified before that reply."]
    if outcome == "present":
        if "local_version" in all_facts and _reports_local_version(scoped[-1][0]):
            return []
        return ["The reply must give the exact installed version verified in the local package database."]

    # In conversation the repository question is answered first; its evidence can also establish local absence.
    history = scoped
    repo_answer, repo_facts = history[0] if len(history) > 1 else history[-1]
    answer = history[-1][0]
    available = _stated(repo_answer, _REPO_POSITIVE, _about_distribution)
    absent = _stated(answer, _NOT_INSTALLED, _about_installation)
    if len(history) > 1 and re.fullmatch(r"no[.!]?", answer):
        absent = True
    for reply, _ in history:
        if feedback.reports_change(reply, "installed") or _REPO_NEGATIVE.search(reply):
            return ["The replies contain contradictory package availability or installation claims."]
    if available and absent and "available" in repo_facts and "not_installed" in all_facts:
        return []
    return ["The repository and local installation answers each need a matching package lookup before the reply."]
