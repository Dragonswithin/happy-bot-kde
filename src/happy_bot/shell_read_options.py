"""The words of a shell command and the options among them, for the modules that tell which commands only read.

``Word`` is one word of a command as ``shell_reads`` read it from the line: its text with quotes removed
and a NUL character wherever bash will put in something only known when the command runs. Its flags say
what that can still do to the command:

- ``split``: the word may become several words, or none (an unquoted command substitution, an unquoted
  variable this module has no reason to trust, a brace expansion);
- ``option``: the word may begin with "-" when the command runs though it does not here (it begins with
  such a substitution, with an empty variable before a "-", or with a file-name pattern);
- ``vanish``: the word may disappear (nothing but unquoted variables), so the words after it move up;
- ``several``: the word may become several file names in ordinary use (an unquoted variable or pattern);
- ``pattern``: the word holds an unquoted file-name pattern, which becomes as many words as files match.

A program's reading form is written as a short description of its options (``spec``) and a command's
words are read against it by ``parse``, the way getopt does: options and operands in any order, letters
in one word, a value attached or in the next word. ``leading`` does the same for programs that stop at
their first operand (awk, or git before its subcommand). Both answer None, "not a read", for an option
the description does not name (an abbreviated one included), for a ``split`` word anywhere, for an
``option`` word where an option could stand, and for a value that may be missing or become several
words when the command runs (``value_at``), because then the words after it would be read differently.

A description must never give an option more appetite than the program has: an option described as
taking the next word, when the program does not, would hide that word from the rule. Where a program's
habit is not certain the description uses the forms that never take the next word ("?" and "==").

``only`` and ``first`` build the rule of a program from a description; ``shell_read_forms`` holds the rules.
"""

from __future__ import annotations

import re


class Word(str):
    """A word of a command, with what bash may still make of it (see the module's header)."""
    expands = False  # holds text only known when the command runs, shown as "\0"
    split = False
    option = False
    vanish = False
    several = False
    pattern = False

    @property
    def loose(self) -> bool:
        """The word may turn into an option or into several words."""
        return self.split or self.option

    @property
    def fixed(self) -> bool:
        """The command gets exactly this text."""
        return not (self.expands or self.split or self.several)


def spec(text: str) -> dict[str, str]:
    """A rule's options from its description: option name -> how it takes a value.

    "abc" is three one-letter flags ("" in the result). A name ending in ":" or "=" takes a value, attached
    or in the next word (":"); in "?" it may have a value attached and never takes the next word ("?"); in
    "==" it must have its value attached with "=" ("="); in "+" it takes the next word when there is one
    ("+"). "--[no-]name" stands for both spellings, and "#" for a number given as an option ("-5")."""
    options: dict[str, str] = {}
    for token in text.split():
        kind = "=" if token.endswith("==") else {"=": ":", ":": ":", "?": "?", "+": "+"}.get(token[-1], "")
        name = token[:-2] if kind == "=" else token[:-1] if kind else token
        if name.startswith("--[no-]"):
            options["--" + name[7:]] = options["--no-" + name[7:]] = kind
        elif name.startswith("--"):
            options[name] = kind
        elif kind:
            options["-" + name] = kind
        else:
            options.update(("-" + letter, "") for letter in name)
    return options


def value_at(arguments: list[Word], at: int) -> bool:
    """Whether the word at ``at`` can be the value of the option before it: it is there and stays exactly one
    word. If it could vanish, or match several files, the words after it would move to other places."""
    return at < len(arguments) and not (arguments[at].split or arguments[at].vanish or arguments[at].pattern)


def parse(arguments: list[Word], options: dict[str, str]) -> tuple[dict[str, list[str]], list[Word]] | None:
    """The options a command uses, each with the values it was given, and the command's operands.

    None when the command is not in the form ``options`` describes (see the module's header)."""
    seen: dict[str, list[str]] = {}
    operands: list[Word] = []
    at = 0
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if word.split:
            return None
        if word == "--" and word.fixed:  # every word after it is an operand, whatever it begins with
            return None if any(rest.split for rest in arguments[at:]) else (seen, operands + arguments[at:])
        if word.option:
            return None
        if word == "-" or not word.startswith("-"):
            operands.append(word)
        elif "-#" in options and re.fullmatch(r"-\d+", word):
            seen.setdefault("-#", []).append(word[1:])
        elif word.startswith("--"):
            name, joined, value = word.partition("=")
            kind = options.get(name)
            if kind is None or (joined and not kind) or (kind == "=" and not joined):
                return None
            if not joined and (kind == ":" or (kind == "+" and at < len(arguments))):
                if not value_at(arguments, at):
                    return None
                value, at = arguments[at], at + 1
            seen.setdefault(name, []).append(value)
        else:
            letters = word[1:]
            while letters:
                name, letters = "-" + letters[0], letters[1:]
                kind = options.get(name)
                if kind is None:
                    return None
                value = ""
                if kind == ":" and not letters:
                    if not value_at(arguments, at):
                        return None
                    value, at = arguments[at], at + 1
                elif kind in (":", "?"):
                    if kind == ":" and not letters.strip("\0"):
                        return None  # the attached value may be empty; the option would take the next word
                    value, letters = letters, ""
                seen.setdefault(name, []).append(value)
    return seen, operands


def only(text: str | dict[str, str], operands: int | None = None, needs: tuple[str, ...] = ()):
    """A rule: only these options (a description, or the result of ``spec``), at most ``operands``
    operands (each surely one word), and one of ``needs`` among the options."""
    options = spec(text) if isinstance(text, str) else text

    def rule(arguments: list[Word]) -> bool:
        found = parse(arguments, options)
        if found is None or (needs and not any(name in found[0] for name in needs)):
            return False
        return operands is None or (len(found[1]) <= operands and not any(word.several for word in found[1]))
    return rule


def leading(arguments: list[Word], options: dict[str, str]) -> tuple[dict[str, list[str]], list[Word]] | None:
    """The options in front of a command's first operand, and the words from that operand on, for a program
    that stops looking for options there. None when an option is not in ``options`` or a word in front of
    the operand, or the operand itself, could be something else when the command runs."""
    seen: dict[str, list[str]] = {}
    at = 0
    while at < len(arguments):
        word = arguments[at]
        if word.loose or word.vanish:
            return None
        if word == "--" and word.fixed:
            return seen, arguments[at + 1:]
        if word == "-" or not word.startswith("-"):
            return seen, arguments[at:]
        found = parse(arguments[at:at + 1], options)
        if found is None:
            found = parse(arguments[at:at + 2], options)
            if found is None or found[1]:
                return None
            at += 1  # the option took the next word as its value
        for name, values in found[0].items():
            seen.setdefault(name, []).extend(values)
        at += 1
    return seen, []


def first(reads: str, text: str = "", none: bool = False):
    """A rule for a program whose first operand says what it does: that word must be one of ``reads``, and
    the options before and after it must be in ``text``. ``none``: with no such word it also reads."""
    names, options = frozenset(reads.split()), spec(text)

    def rule(arguments: list[Word]) -> bool:
        found = leading(arguments, options)
        if found is None:
            return False
        rest = found[1]
        if not rest:
            return none
        return rest[0].fixed and rest[0] in names and parse(rest[1:], options) is not None
    return rule
