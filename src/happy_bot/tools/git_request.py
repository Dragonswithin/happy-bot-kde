"""Complete an explicitly requested Git comparison after a status-only read."""

from dataclasses import dataclass, field
from pathlib import Path
import re


_PATH = re.compile(r"`([^`]+)`|\"([^\"]+)\"|(?<![\w./-])((?:/?[\w.-]+/)+[\w.-]+|[\w-]*\.[\w.-]*[\w-])")
_ASK = set("what whats which show give list read check compare inspect".split())
_DETAIL = set("changed changes edits line lines diff diffs patch patches differences setting settings value values".split())
_WORDS = _ASK | _DETAIL | set("""in for from of on to at between with and versus vs the this my our selected current
                project repo repository git are is has have any both each new still currently only actual exact exactly
                their there me could can you please tell file staged unstaged worktree working tree index
                include detail details by also local""".split())


def _spellings(word):
    variants = {word}
    for i in range(len(word) - 1):
        variants.add(word[:i] + word[i:i + 2][::-1] + word[i + 2:])
    if word == "project":
        variants.update(word[:i] + word[i + 1:] for i in range(len(word)))
    return variants


_TERMS = {variant: word for word in ("staged", "unstaged", "project") for variant in _spellings(word)}


@dataclass
class RequestedDiff:
    tool_name = "git_diff"
    workspace: Path
    file: Path | None
    seen: set[str] = field(default_factory=set)
    pending: dict | None = None
    finished: bool = False

    @classmethod
    def from_question(cls, question, workspace):
        if not workspace or len(question) > 350:
            return None
        # Never expand wildcards, guess an unquoted filename, repair path spellings or
        # turn a request about commands, history, another branch or edits into a read.
        matches = list(_PATH.finditer(question))
        path = None
        if matches:
            if len(matches) != 1:
                return None
            match = matches[0]
            name = next(s for s in match.groups() if s is not None)
            if match[3]:
                name = name.rstrip(".")
            if not re.fullmatch(r"[\w./ -]+", name):
                return None
            path = Path(name)
            if ".." in path.parts or path.is_absolute() and not path.is_relative_to(workspace):
                return None
            question = question[:match.start()] + " file " + question[match.end():]
        if re.search(r"[^\w\s,.?!’']", question):
            return None
        words = {_TERMS.get(w, w) for w in re.findall(r"\w+", question.lower().replace("’", "").replace("'", ""))}
        if not path and "file" in words:
            return None
        if not ({"staged", "unstaged"} <= words <= _WORDS and words & _ASK and words & _DETAIL):
            return None
        return cls(Path(workspace), path)

    def observe(self, name, arguments, ok):
        """Use only the actual repository resolved by a successful built-in Git read."""
        if self.finished:
            return
        context = getattr(arguments, "git_context", None)
        if not ok or name not in {"git_summary", "git_diff"} or not context or context[0] != self.workspace:
            self.finish()
            return
        root = context[1]
        if not self.workspace.is_relative_to(root):
            self.finish()
            return
        relative = (self.workspace / (self.file or ".")).relative_to(root)
        options = {"repository": str(self.workspace)}
        if relative != Path("."):
            options["file"] = str(relative)
        if name == "git_diff":
            if arguments.get("file") != options.get("file"):
                if self.file is None and arguments.get("file"):
                    # A model-selected file is only partial evidence for a project-wide comparison.
                    self.pending = {**options, "scope": "both"}
                    return
                self.finish()  # Leave different model-selected paths to ordinary routing.
                return
            scope = arguments.get("scope", "unstaged")
            self.seen.update(("staged", "unstaged") if scope == "both" else (scope,))
        missing = {"staged", "unstaged"} - self.seen
        if missing:
            self.pending = {**options, "scope": "both" if len(missing) == 2 else missing.pop()}
        else:
            self.finish()

    def finish(self):
        self.finished = True
        self.pending = None
