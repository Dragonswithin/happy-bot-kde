"""Tells which shell command lines only read: the ``read`` verdict of ``shell_risk.classify_command``.

A user who chose to approve every change (``approval_policy`` "changes") is not asked about a command
that only looks. That promise is only kept when ``reads`` never says yes to a command that writes a file,
changes a setting or starts another program, so the rule is an allowlist, and whatever it cannot follow
is not a read:

- The line is read as bash reads it (``_commands``): simple commands joined by ``;``, ``&&``, ``||``,
  ``|``, ``&`` or a new line, quotes and backslashes honoured, the brackets of a subshell or group
  dropped. Output may go only to ``/dev/null``, ``/dev/stdout``, ``/dev/stderr`` or another descriptor;
  input may come from a file. A command substitution must itself only read. Not followed, so not a
  read: a process substitution, a here-document, a function definition, a compound command (``if``,
  ``for``, ``while``, ``case``, ``((``), a variable set for the commands after it, ``${...}`` beyond a
  plain name or a plain default, arithmetic beyond plain numbers, an escape in ``$'...'`` beyond the
  common ones, a backslash inside backquotes, and a line continued anywhere but between two words.
- A variable may be set in front of a command only when it shapes output (``LC_ALL``, ``TZ``, ...).
- The program is named bare or in a system folder, in so many letters. It is either in ``ALWAYS`` (no
  option of it writes or starts anything) or has a rule in ``RULES`` that names its reading forms; an
  option the rule does not name is not a read. ``command``, ``time``, ``timeout``, ``nice``,
  ``builtin`` and ``!`` are looked through.
- A word is not always what it looks like: bash puts in the value of a variable or the output of a
  command, drops a word that comes out empty, and makes several words of one at blanks, braces and
  file-name patterns. ``_Draft`` notes what each word may still become (the flags of
  ``shell_read_options.Word``) and the rules refuse a word where that could turn a read into something
  else. The output of a command substitution is taken to be anything at all. The value of a session
  variable (``HOME``, ``USER``, ``XDG_*`` and a few more, ``_SESSION``) is taken to be one word that
  does not begin with ``-``, or nothing; every other variable is treated like a substitution, because
  some are set by the line itself (``$_``, ``BASH_REMATCH``, ``PWD`` after ``cd``).

This module reads the line and gives the verdict. ``shell_read_options`` holds the word and the option
descriptions the rules are written in; ``shell_read_forms`` holds ``ALWAYS`` and ``RULES``, with the
rules of the programs that report on the system in ``shell_read_system``, of sed and awk in
``shell_read_scripts`` and of git in ``shell_read_git``.

What this does not see, by design: a session variable whose value holds a blank or begins with ``-``; a
program, alias or shell function of the user's own that answers to a familiar name; what a program
starts or reads because the user's environment or configuration, or a repository's, says so (a pager,
``LESSOPEN``, git's ``diff.external``, ``TAR_OPTIONS``); and what a program keeps for itself while it
reads (a cache, a search history, git's refreshed index). ``tests/test_shell_reads.py`` holds the forms
that must and must not be reads.
"""

from __future__ import annotations

import re

from .shell_read_forms import ALWAYS, RULES
from .shell_read_options import Word

SYSTEM_FOLDERS = ("", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
# Variables that only change how output is worded or laid out. PATH, PAGER or LESS would choose what runs.
_HARMLESS_VARIABLE = re.compile(r"(?:LC_[A-Z]+|LANG|LANGUAGE|TZ|COLUMNS|LINES|NO_COLOR|TERM)=[\w.@:/+-]*")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_KEYWORDS = frozenset("if then else elif fi for while until do done case esac function select coproc in".split())
_WRITABLE = ("/dev/null", "/dev/stdout", "/dev/stderr")
_OPERATORS = ("&>>", "<<<", ";;&", "&>", "&&", "||", "|&", ">>", ">&", ">|", "<<", "<&", "<>", ";;", ";&", ";", "|", "&",
              ">", "<", "\n", "(", ")")
_SEPARATORS = (";", "\n", "&&", "||", "|", "|&", "&")
_REDIRECTIONS = (">", ">>", "&>", "&>>", ">&", "<&", "<", "<<<")
# Variables the desktop session sets, whose value the line cannot change.
_SESSION = r"(?:HOME|USER|LOGNAME|HOSTNAME|TMPDIR|UID|EUID|SHELL|LANG|DISPLAY|WAYLAND_DISPLAY|XDG_[A-Z_]+)"
_VARIABLE = re.compile(r"\$(?:([A-Za-z_][A-Za-z0-9_]*)|([0-9@*#?$!-]))")
# "${NAME}", "${#NAME}", or "${NAME:-default}" with a session variable and a default of plain path text.
_BRACED = re.compile(r"\$\{(?:(#?)([A-Za-z_][A-Za-z0-9_]*)|(%s):?-(?:\$%s(?![A-Za-z0-9_])|[\w./~])*)\}" % (_SESSION, _SESSION))
_ARITHMETIC = re.compile(r"\$\(\([0-9+*/% -]*\)\)")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "a": "\a", "b": "\b", "e": "\x1b",
            "E": "\x1b", "f": "\f", "v": "\v", "?": "?"}


class _Unreadable(Exception):
    """The line holds something this module does not follow."""


class _Draft:
    """A word while it is being read: its text so far and what bash may still make of it."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.bare: list[str] = []  # the same, with "\1" for every character that was quoted
        self.expands = self.split = self.option = self.several = self.solid = False
        self.lead = self.digits = True  # nothing but possibly empty parts so far; nothing but bare digits so far
        self.start = -1  # where in ``bare`` the word's first written character stands, if it is not quoted

    def literal(self, text: str, quoted: bool) -> None:
        if not text:
            return
        if self.lead and self.expands and text[0] == "-":
            self.option = True  # "$unset-o" is "-o"
        if self.lead and not quoted:
            self.start = len(self.bare)
        self.lead = False
        self.digits = self.digits and not quoted and text.isdigit()
        self.solid = True
        self.text.append(text)
        self.bare.append("\1" * len(text) if quoted else text)

    def quotes(self) -> None:
        """Quotes were opened: the word exists even if nothing is in them."""
        self.solid, self.digits = True, False

    def expansion(self, wild: bool, quoted: bool) -> None:
        """Bash puts something here: anything at all (``wild``), or the value of a session variable."""
        self.text.append("\0")
        self.bare.append("\1")
        self.expands, self.digits = True, False
        if wild:
            self.option = self.option or self.lead
            self.split = self.split or not quoted
        elif not quoted:
            self.several = True
        self.solid = self.solid or quoted

    def word(self) -> Word:
        made = Word("".join(self.text))
        bare = "".join(self.bare)
        made.expands = self.expands
        made.pattern = _pattern_at(bare, 0, anywhere=True)
        made.several = self.several or made.pattern
        # "*.txt" may match a file called "-o"; "./*.txt" cannot.
        made.option = self.option or (self.start >= 0 and _pattern_at(bare, len("".join(self.bare[:self.start]))))
        # "{a,b}" and "{1..3}" become several words; "@{upstream}" and "{}" stay as they are.
        brace = bare.find("{")
        parts = min((at for at in (bare.find(",", brace), bare.find("..", brace)) if at >= 0), default=-1)
        made.split = self.split or (brace >= 0 and parts >= 0 and bare.find("}", parts) >= 0)
        made.vanish = self.expands and not self.solid
        return made


def _pattern_at(bare: str, at: int, anywhere: bool = False) -> bool:
    """Whether a file-name pattern ("*", "?" or "[...]") starts at ``bare[at]``, or with ``anywhere`` stands
    somewhere from there on. A "[" that is never closed is only itself."""
    if anywhere:
        bracket = bare.find("[", at)
        return "*" in bare[at:] or "?" in bare[at:] or (bracket >= 0 and bare.find("]", bracket + 2) >= 0)
    return bare[at:at + 1] in ("*", "?") or (bare[at:at + 1] == "[" and bare.find("]", at + 2) >= 0)


def substitution_end(line: str, at: int) -> int:
    """The index of the bracket that closes the ``$(`` whose contents start at ``at``, or -1.

    Quotes, backslashes and brackets inside are followed; comments and ``case`` patterns are not. For
    ``reads`` this is only a first reading: the contents are read again by ``_commands``, which refuses
    them if it was wrong. ``shell_risk`` uses it to set a substitution's text apart."""
    depth, quote = 1, ""
    while at < len(line):
        character = line[at]
        if quote:
            if character == "\\" and quote == '"':
                at += 1
            elif character == quote:
                quote = ""
        elif character in "'\"":
            quote = character
        elif character == "\\":
            at += 1
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
            if not depth:
                return at
        at += 1
    return -1


def _commands(line: str, inner: bool) -> tuple[list[list[Word]], list[str]]:
    """The line's simple commands as lists of words, and the commands inside its substitutions.

    Raises ``_Unreadable`` for what the module's header lists as not followed, and for a redirection that
    writes a file. ``inner``: the line is the inside of a command substitution, which must then be whole:
    every bracket closed, and no comment running to its end (bash would read the closing bracket of the
    substitution as part of that comment)."""
    commands: list[list[Word]] = []
    inside: list[str] = []
    words: list[Word] = []
    draft: _Draft | None = None
    pending = ""  # a redirection operator whose target is the next word
    depth = 0
    size = len(line)

    def end_word() -> None:
        nonlocal draft, pending
        if draft is None:
            return
        made, draft = draft.word(), None
        if not pending:
            words.append(made)
            return
        operator, pending = pending, ""
        if operator in (">", ">>", "&>", "&>>"):
            allowed = made.fixed and made in _WRITABLE
        elif operator in (">&", "<&"):
            allowed = made.fixed and bool(re.fullmatch(r"\d+|-", made))  # ">&file" writes both outputs to a file
        else:  # "<" opens a file to read, "<<<" passes the word itself
            allowed = operator == "<<<" or not (made.loose or made.startswith(("/dev/tcp/", "/dev/udp/")))
        if not allowed:
            raise _Unreadable

    def end_command() -> None:
        nonlocal words
        if words:
            commands.append(words)
            words = []

    def expand(at: int, quoted: bool) -> int:
        """Read the expansion at ``line[at]`` ("$" or a backquote) into the draft; the index after it."""
        nonlocal draft
        draft = draft or _Draft()
        if line[at] == "`":
            end = line.find("`", at + 1)
            if end < 0 or "\\" in line[at + 1:end]:
                raise _Unreadable
            inside.append(line[at + 1:end])
            draft.expansion(True, quoted)
            return end + 1
        if line.startswith("$((", at):
            number = _ARITHMETIC.match(line, at)
            if not number:
                raise _Unreadable  # a name in arithmetic is worked out, and can run a command
            draft.expansion(True, True)  # one word, but perhaps a negative number
            return number.end()
        if line.startswith("$(", at):
            end = substitution_end(line, at + 2)
            if end < 0:
                raise _Unreadable
            inside.append(line[at + 2:end])
            draft.expansion(True, quoted)
            return end + 1
        if line.startswith("${", at):
            braced = _BRACED.match(line, at)
            if not braced:
                raise _Unreadable
            session = bool(braced[1] or braced[3]) or bool(re.fullmatch(_SESSION, braced[2]))
            draft.expansion(not session, quoted)
            return braced.end()
        if line.startswith("$[", at):
            raise _Unreadable
        variable = _VARIABLE.match(line, at)
        if not variable:
            draft.literal("$", True)
            return at + 1
        session = bool(re.fullmatch(_SESSION, variable[1])) if variable[1] else variable[2] not in "@*"
        draft.expansion(not session, quoted)
        return variable.end()

    def continued(at: int) -> None:
        """A backslash before a new line joins two lines. Followed only between words: elsewhere it can
        join two halves of an operator or of "$(", which this reader would have taken apart."""
        if at and line[at - 1] not in " \t\n":
            raise _Unreadable

    def double(at: int) -> int:
        """Read a double-quoted string whose opening quote is at ``line[at]``; the index after its end."""
        nonlocal draft
        draft = draft or _Draft()
        draft.quotes()
        at += 1
        while at < size and line[at] != '"':
            if line[at] == "\\":
                follow = line[at + 1:at + 2]
                if follow == "\n":
                    continued(at)
                elif follow and follow in '"\\$`':
                    draft.literal(follow, True)
                else:
                    draft.literal("\\", True)
                    at -= 1
                at += 2
            elif line[at] in "$`":
                at = expand(at, True)
            else:
                draft.literal(line[at], True)
                at += 1
        if at >= size:
            raise _Unreadable
        return at + 1

    def ansi(at: int) -> int:
        """Read a $'...' string whose text starts at ``line[at]``; the index after its closing quote."""
        nonlocal draft
        draft = draft or _Draft()
        draft.quotes()
        while at < size and line[at] != "'":
            if line[at] == "\\":
                follow = line[at + 1:at + 2]
                if follow not in _ESCAPES:
                    raise _Unreadable  # "\x2d" is "-": only the common escapes are worked out here
                draft.literal(_ESCAPES[follow], True)
                at += 2
            else:
                draft.literal(line[at], True)
                at += 1
        if at >= size:
            raise _Unreadable
        return at + 1

    def operator(at: int) -> int:
        """Read the operator at ``line[at]``; the index after it."""
        nonlocal draft, pending, depth
        if line.startswith(("<(", ">(", "(("), at):
            raise _Unreadable  # a process substitution, or arithmetic that can run a command
        if line[at] in "<>" and draft is not None:
            if draft.digits and draft.text:
                draft = None  # "2>": the number names a descriptor
            elif draft.bare and draft.bare[-1].endswith("}"):
                raise _Unreadable  # "{name}>file" sets a variable
        end_word()
        if pending:
            raise _Unreadable  # an operator where the target of a redirection should be
        name = next(name for name in _OPERATORS if line.startswith(name, at))
        if name in _SEPARATORS:
            end_command()
        elif name == "(":
            if words:
                raise _Unreadable  # "name() { ...; }" defines a function, "x=(...)" an array
            depth += 1
        elif name == ")":
            end_command()
            depth -= 1
            if depth < 0:
                raise _Unreadable
        elif name in _REDIRECTIONS:
            pending = name
        else:
            raise _Unreadable  # a here-document, ">|", "<>", or the ";;" of a case
        return at + len(name)

    at = 0
    while at < size:
        character = line[at]
        if character == "\\":
            follow = line[at + 1:at + 2]
            if not follow:
                raise _Unreadable
            if follow == "\n":
                continued(at)
            else:
                draft = draft or _Draft()
                draft.literal(follow, True)
            at += 2
        elif character == "'":
            end = line.find("'", at + 1)
            if end < 0:
                raise _Unreadable
            draft = draft or _Draft()
            draft.quotes()
            draft.literal(line[at + 1:end], True)
            at = end + 1
        elif character == '"':
            at = double(at)
        elif line.startswith('$"', at):
            at = double(at + 1)
        elif line.startswith("$'", at):
            at = ansi(at + 2)
        elif character in "$`":
            at = expand(at, False)
        elif character in " \t":
            end_word()
            at += 1
        elif character == "#" and draft is None:
            at = line.find("\n", at)
            if at < 0:
                if inner:
                    raise _Unreadable
                break
        elif character in ";|&<>\n()":
            at = operator(at)
        elif character in "{}" and draft is None and not words and not pending and line[at + 1:at + 2] in (
                "", " ", "\t", "\n", ";"):
            at += 1  # the brackets of a group, where a command starts: "{ ls; }"
        else:
            draft = draft or _Draft()
            draft.literal(character, False)
            at += 1
    end_word()
    if pending or depth:
        raise _Unreadable
    end_command()
    return commands, inside


def _reads(words: list[Word]) -> bool:
    """Whether one simple command only reads."""
    while words and words[0].fixed:
        if words[0] in ("!", "time", "builtin") or _HARMLESS_VARIABLE.fullmatch(words[0]):
            skip = 1
        elif words[0] == "command" and len(words) > 1 and words[1].fixed and words[1] not in ("-v", "-V"):
            skip = 1 + (words[1] == "-p")
        elif words[0] == "nice" and len(words) > 1:
            skip = 3 if words[1] in ("-n", "--adjustment") else 2 if re.fullmatch(
                r"-\d+|-n-?\d+|--adjustment=-?\d+", words[1]) else 1
        elif words[0] == "timeout":
            skip = 1
            while words[skip:skip + 1] and words[skip].startswith("-"):
                if words[skip] in ("-s", "--signal", "-k", "--kill-after"):
                    skip += 2
                elif words[skip] in ("--preserve-status", "--foreground", "-v", "--verbose") or words[skip].startswith(
                        ("--signal=", "--kill-after=")):
                    skip += 1
                else:
                    return False
            skip += 1  # the duration
        else:
            break
        if not all(word.fixed for word in words[:skip]):
            return False
        words = words[skip:]
    if not words or not words[0].fixed or _ASSIGNMENT.match(words[0]) or words[0] in _KEYWORDS:
        return False
    folder, _, program = words[0].rpartition("/")
    if folder not in SYSTEM_FOLDERS:
        return False
    rule = RULES.get(program)
    return program in ALWAYS or bool(rule and rule(words[1:]))


def reads(command: str, depth: int = 0) -> bool:
    """Whether every part of the command line only reads, by the rule in the module's header."""
    if not isinstance(command, str) or "\0" in command or "\1" in command or depth > 3:
        return False
    try:
        commands, inside = _commands(command, inner=depth > 0)
    except _Unreadable:
        return False
    return bool(commands) and all(reads(text, depth + 1) for text in inside) and all(_reads(words) for words in commands)
