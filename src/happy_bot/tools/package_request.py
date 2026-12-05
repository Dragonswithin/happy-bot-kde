"""Match a narrowly scoped package question to the local or catalog evidence that answers it."""

from dataclasses import dataclass
import re


def _spellings(word):
    yield word
    for i in range(len(word)):
        yield word[:i] + word[i + 1:]
        if i + 1 < len(word):
            yield word[:i] + word[i:i + 2][::-1] + word[i + 2:]


_WORDS = {variant: word for word in ("installed", "available", "already", "check", "think", "version", "repository", "find")
          for variant in _spellings(word)}
_INSTALLED = r"(?:(?:already|currently|locally) )?installed(?: (?:locally|here|on (?:this|my) computer))?"
_AVAILABLE = r"(?:(?:only|just) )?available(?: (?:to install|for installation|in the repositor(?:y|ies)))?"
_ASK_STATE = (r"(?:is (?:the package )?<package> |"
              r"(?:(?:(?:can|could) you )?(?:just )?check|tell me) (?:whether|if) (?:the package )?<package> is )")
_COMPARISON = re.compile(_ASK_STATE + rf"(?:{_INSTALLED} or {_AVAILABLE}|{_AVAILABLE} or {_INSTALLED})")
_INDIRECT = {"it", "this", "that", "either", "each", "everything", "software", "anything"}
_NAME = re.compile(r"[a-zA-Z0-9_@+][a-zA-Z0-9._@+-]{0,254}")
_READ_TAIL = re.compile(r"(?:[.?!,]+| +)(?:please )?(?:(?:only|just) (?:check|look)|check only|"
                        r"(?:don't|do not) install anything)$")
_REPO = r"(?:the |my )?(?:distro|distribution)(?:'s)? (?:package )?(?:repo|repos|repository|repositories)"
_FIND_DISTRO = re.compile(rf"(?:(?:find|look up|search for|check for) (?:the package )?<package> in {_REPO}|"
                          rf"(?:search|check) {_REPO} for <package>|is <package> (?:available )?in {_REPO})")
_LOCAL = r"(?: (?:locally|here|on (?:this|my) computer))?(?: already)?"
_LOCAL_STATE = rf"(?:already |currently )?installed{_LOCAL}"
_ASK_LOCAL = re.compile(_ASK_STATE + _LOCAL_STATE + r"|do i have <package> installed(?: locally)?")
_ASSERT_LOCAL = re.compile(r"(?:(?:i (?:think|believe|suspect)|maybe|apparently) )?<package> (?:is|might be) " + _LOCAL_STATE)
_VERSION_OF = re.compile(rf"(?:what|which) version of <package> (?:is (?:currently )?installed{_LOCAL}|do i have installed)|"
                         r"(?:what is|what's|check|tell me|show me) (?:the )?installed version of <package>")
_VERSION = re.compile(rf"(?:(?:if so|if it is),? )?(?:"
                      rf"(?:what|which) version(?: is (?:currently )?installed{_LOCAL})?|"
                      r"(?:what is|what's|check(?: and tell me)?|tell me|show me) (?:its|the) (?:installed )?version)")
_FIND_ONE = re.compile(r"(?:what can you (?:find|tell me) about|tell me about|find|look up|search for) <package>")
_EXECUTABLE_OF = re.compile(r"(?:what|waht|which) (?:executable|binary|command)(?: path)? does (?:the )?<package>(?: package)? (?:install|provide)")


def _wording(text):
    text = re.sub(r"[a-z]+", lambda m: _WORDS.get(m[0], m[0]), text.lower())
    return _READ_TAIL.sub("", text.strip(".?! ")).strip(".?! ").removeprefix("please ")


def _named_forms(question):
    """Replace one literal identifier at a time; spelling repair never touches the selected package."""
    for match in _NAME.finditer(question):
        name = match[0].rstrip(".")
        if name:
            form = question[:match.start()] + "<package>" + question[match.start() + len(name):]
            yield name, _wording(re.sub(r"([`\x22'])<package>\1", "<package>", form))


@dataclass(frozen=True)
class PriorSubject:
    name: str
    verified_package: bool


@dataclass(frozen=True)
class RequestedExecutable:
    name: str

    @classmethod
    def from_question(cls, question):
        if len(question) > 350:
            return None
        question = re.sub(r"^i (?:could use|need) your help(?: here)?\.\s+", "", question.strip(), flags=re.I)
        for name, form in _named_forms(question):
            if _EXECUTABLE_OF.fullmatch(form):
                return cls(name)
        return None


def previous_subject(events):
    """Keep the last user's single literal subject separate from the evidence that it was a package."""
    queries = set()
    only_package_evidence = True
    for event in reversed(events):
        if event.get("type") == "user":
            text = event.get("text", "")
            request = RequestedPackage.from_question(text) if isinstance(text, str) else None
            if request and not queries - {request.query}:
                return PriorSubject(request.query, only_package_evidence and request.query in queries)
            break
        if event.get("type") == "tool_result":
            query = event.get("package_query")
            if event.get("ok") is True and isinstance(query, str) and _NAME.fullmatch(query):
                queries.add(query)
            elif event.get("project_lookup_empty") is not True:
                only_package_evidence = False
    return None


@dataclass
class RequestedPackage:
    query: str
    scope: str = "comparison"
    pending: dict | None = None
    finished: bool = False
    needs_current_match: bool = False
    tool_name = "search_software"

    @classmethod
    def from_question(cls, question, previous=None):
        if len(question) > 350 or "<package>" in question.lower():
            return None
        question = " ".join(question.strip().replace("’", "'").split())

        def installed(name, implied):
            verified = previous and previous.name == name and previous.verified_package
            fresh = {"query": name, "installed_only": True} if verified else None
            return cls(name, "installed", pending=fresh, needs_current_match=implied and not verified)

        for name, form in _named_forms(question):
            implied = name.lower() == "it"
            if name.lower() in _INDIRECT:
                if not implied or not previous:
                    continue
                name = previous.name
                if not previous.verified_package:
                    if _ASK_LOCAL.fullmatch(form) or _VERSION_OF.fullmatch(form):
                        return installed(name, True)
                    continue
            if _COMPARISON.fullmatch(form):
                return cls(name)
            if _FIND_DISTRO.fullmatch(form):
                return cls(name, "distribution")
            if _ASK_LOCAL.fullmatch(form) or _VERSION_OF.fullmatch(form):
                return installed(name, implied)
            if _FIND_ONE.fullmatch(form):
                return cls(name, "overview")  # No preferred tool or automatic lookup for a neutral name.
            # “I believe X is installed. Which version?” is one factual request when both
            # clauses refer to that installation. Additional instructions stay with the model.
            clauses = re.split(r"[.,?!]+ +", form, maxsplit=1)
            if (len(clauses) == 2 and (_ASK_LOCAL.fullmatch(clauses[0]) or _ASSERT_LOCAL.fullmatch(clauses[0]))
                    and _VERSION.fullmatch(clauses[1].removeprefix("please "))):
                return installed(name, implied)
        wording = _wording(question)
        if previous and "installed" in wording.split() and _VERSION.fullmatch(wording):
            return installed(previous.name, True)
        return None

    def observe(self, name, arguments, ok):
        """Return True for a verified lookup that answers the question within its requested scope."""
        if self.finished:
            return False
        exact = ok and name == self.tool_name and arguments.get("query") == self.query
        if self.scope == "overview":
            if (not self.pending and ok and name == "search_project" and arguments.get("text") == self.query
                    and getattr(arguments, "project_search_empty", False)):
                self.pending = {"query": self.query, "cached_distribution_only": True}
                return False
            self.finish()
            return bool(exact and getattr(arguments, "package_found", False))
        if self.scope != "comparison":
            self.finish()
            return bool(exact and getattr(arguments, "package_read", None) == self.scope
                        and (not self.needs_current_match or getattr(arguments, "package_found", False)))
        if exact and arguments.get("installed_only") is True and getattr(arguments, "package_absent", False):
            self.pending = {"query": self.query, "cached_distribution_only": True}
            return False
        self.finish()
        return bool(exact and getattr(arguments, "combined_catalog_read", False))

    def finish(self):
        self.finished = True
        self.pending = None
