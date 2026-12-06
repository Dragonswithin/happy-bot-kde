"""sed scripts and awk programs: whether running one only reads, for ``shell_reads``.

sed and awk are handed a small program, and that program can write a file or start another program
although no option on the command line says so. ``sed_reads`` and ``awk_reads`` are the rules of the two
programs in ``shell_read_forms.RULES``. The script must be written out on the command line: one that
comes from a variable, a substitution or a file (``-f``) has not been seen and is not a read.

sed: no ``-i`` (edits the file in place). Each script is followed command by command (``_sed_script``):
an address, then one of sed's commands. ``w``, ``W`` and the ``w`` flag of ``s`` write a file; ``e``
runs a command. ``sed_runs`` gives the commands written after ``e`` to ``shell_risk``, which classifies
them like any command passed as a string; a bare ``e`` and the ``e`` flag of ``s`` run text sed built
itself, which cannot be seen. A script that cannot be followed is not a read.

awk: no option that loads code or writes a file (``-f``, ``-i``, ``-l``, ``-E``, ``-o``, ``-p``,
``-d``, ``-D``), and one program text. The text is read past its strings, regular expressions and
comments (``_awk_code``) and what is left may hold no ``|`` (a pipe to or from a command), no
``system``, no ``@`` (gawk loads code and calls a function by its name with it), and ``>`` only as a
comparison: outside a ``print`` or ``printf`` statement, or inside brackets within one. Whether a
``/`` divides or opens a regular expression follows awk's own rule, the token before it; where awk
versions disagree on where a regular expression ends, the program is not a read. ``--sandbox`` is not
taken as proof: only gawk has it, and another awk may ignore the option.
"""

from __future__ import annotations

import re

from .shell_read_options import Word, leading, parse, spec

_SED_OPTIONS = "nErsuz e: l: --quiet --silent --regexp-extended --separate --unbuffered --null-data --posix " \
               "--debug --sandbox --expression= --line-length= --help --version"
_SED_READS = spec(_SED_OPTIONS)
_SED_ALL = spec(_SED_OPTIONS + " i? f: --in-place? --file= --follow-symlinks")  # to find "e" in any sed command
_SED_ADDRESS = r"(?:\d+(?:~\d+)?|\$|/(?:[^/\\\n]|\\.)*/[IM]*|\\(.)(?:(?!\1)[^\\\n]|\\.)*\1[IM]*)"
_SED_PREFIX = re.compile(rf"[\s;]*(?:{_SED_ADDRESS}(?:\s*,\s*(?:{_SED_ADDRESS}|[+~]\d+))?)?\s*!?\s*")
_TO_LINE_END = re.compile(r"[^\n]*\n?")


def _sed_script(script: str) -> tuple[list[str], bool] | None:
    """What one sed script does besides editing its output: the commands it names after "e", and whether it
    writes a file or runs text it built itself. None when the script cannot be followed."""
    runs: list[str] = []
    other = False
    at = 0
    while at < len(script):
        at = _SED_PREFIX.match(script, at).end()
        if at >= len(script):
            break
        command, at = script[at], at + 1
        if command in "{}=dDgGhHnNpPxzF":
            continue
        if command in "btT:qQlv":  # a label or a number; sed ends it at a space, and so does this
            at = re.compile(r"[ \t]*[^\s;}]*").match(script, at).end()
        elif command in "aicrR#":  # text, a file to read or a comment, to the end of the line
            at = _TO_LINE_END.match(script, at).end()
        elif command in "wW":
            other = True
            at = _TO_LINE_END.match(script, at).end()
        elif command == "e":
            end = _TO_LINE_END.match(script, at).end()
            text = script[at:end].strip()
            if text:
                runs.append(text)
            other = other or not text  # a bare "e" runs the line sed has read
            at = end
        elif command in "sy":
            if at >= len(script) or script[at] in "\\\n":
                return None
            mark = re.escape(script[at])
            parts = re.compile(rf"(?:(?:(?!{mark})[^\\\n]|\\[\s\S])*{mark}){{2}}").match(script, at + 1)
            if not parts:
                return None
            at = parts.end()
            if command == "s":
                flags = re.compile(r"[gpiImMe0-9]*").match(script, at)
                at = flags.end()
                other = other or "e" in flags[0]
                if script.startswith("w", at):
                    other = True
                    at = _TO_LINE_END.match(script, at).end()
        else:
            return None
    return runs, other


def _sed_scripts(arguments: list[Word], options: dict[str, str]) -> list[Word] | None:
    """The scripts of a sed command line: every -e, or else the first operand. None when the command uses
    an option that is not in ``options``."""
    found = parse(arguments, options)
    if found is None:
        return None
    scripts = [Word(text) if not isinstance(text, Word) else text
               for name in ("-e", "--expression") for text in found[0].get(name, [])]
    return scripts or found[1][:1]


def sed_runs(arguments: list[str]) -> list[str]:
    """The commands a sed command line names after "e" in its scripts, for ``shell_risk`` to classify."""
    scripts = _sed_scripts([Word(text) for text in arguments], _SED_ALL) or []
    return [command for effect in map(_sed_script, scripts) if effect for command in effect[0]]


def sed_reads(arguments: list[Word]) -> bool:
    """sed whose scripts are written out and neither write a file nor run anything."""
    scripts = _sed_scripts(arguments, _SED_READS)
    if not scripts or not all(script.fixed and "\0" not in script for script in scripts):
        return False
    effects = [_sed_script(script) for script in scripts]
    return all(effect is not None and not effect[0] and not effect[1] for effect in effects)


_AWK_OPTIONS = spec("bcCIMnNOPrsStVhk F: v: e: L? --characters-as-bytes --traditional --copyright --bignum --trace "
                    "--non-decimal-data --use-lc-numeric --optimize --no-optimize --posix --re-interval --sandbox "
                    "--lint-old --version --help --csv --field-separator= --assign= --source= --lint?")
# After one of these words an expression begins, so a "/" there opens a regular expression.
_AWK_BEFORE_EXPRESSION = frozenset("print printf return else do exit case".split())
_AWK_CONTROL = frozenset("if while for switch".split())


def _awk_regex(program: str, at: int) -> int:
    """The index after the regular expression that starts at ``program[at]`` ("/"), or -1 when it has no end
    on its line or when a "/" stands inside a bracket expression, which gawk reads on and other awks end at."""
    inside, opened = 0, -1  # how deep in a bracket expression, by gawk's count, and where it opened
    position = at + 1
    while position < len(program):
        char = program[position]
        if char == "\\":
            if program[position + 1:position + 2] in ("", "\n"):
                return -1
            position += 1
        elif char == "\n":
            return -1
        elif char == "[":
            if not inside or program[position + 1:position + 2] == ":":
                inside += 1
                if inside == 1:
                    opened = position
        elif char == "]" and inside:
            if not (position == opened + 1 or (position == opened + 2 and program[position - 1] == "^")):
                inside -= 1
        elif char == "/":
            return -1 if inside else position + 1
        position += 1
    return -1


def _awk_code(program: str) -> str | None:
    """The program with every string and regular expression emptied and every comment removed, so that what
    is left is only what awk runs. None when the text cannot be followed the same way by every awk."""
    code = ""
    control: dict[int, bool] = {}  # where a ")" stands in ``code`` -> whether it closes "if (", "while (" ...
    opened: list[bool] = []
    at, size = 0, len(program)
    while at < size:
        char = program[at]
        if char == "\\" or char == "\0":
            return None  # a continued line, or text only known when the command runs
        if char == "#":
            at = program.find("\n", at) if "\n" in program[at:] else size
        elif char == '"':
            end = re.compile(r'"(?:[^"\\\n]|\\[^\n])*"').match(program, at)
            if not end:
                return None
            code += '""'
            at = end.end()
        elif char == "/":
            before = code[-80:].rstrip(" \t")  # the end of the code so far is enough to tell what came before
            if (not before and code.strip(" \t")) or (len(before) > 60 and not before.strip("+-")):
                return None  # a longer run of blanks or signs than anyone writes
            word = re.search(r"[A-Za-z_]\w*$", before)
            signs = len(before) - len(before.rstrip(before[-1])) if before[-1:] in ("+", "-") else 0
            if before.endswith(")"):
                divides = not control.get(len(code.rstrip(" \t")) - 1, False)
            elif signs:
                divides = signs % 2 == 0  # "x++ / 2" divides; after "x + +" a value is still to come
            else:
                divides = before.endswith(("]", '"')) or (
                    bool(re.search(r"[\w.]$", before)) and not (word and word[0] in _AWK_BEFORE_EXPRESSION))
            if divides:
                code += char
                at += 1
                continue
            at = _awk_regex(program, at)
            if at < 0:
                return None
            code += " 0 "  # a value stands where the regular expression stood
        else:
            if char == "(":
                word = re.search(r"[A-Za-z_]\w*$", code[-80:].rstrip(" \t"))
                opened.append(bool(word and word[0] in _AWK_CONTROL))
            elif char == ")":
                control[len(code)] = opened.pop() if opened else False
            code += char
            at += 1
    return code


def _awk_writes(code: str) -> bool:
    """Whether awk code (from ``_awk_code``) can write a file or start a program."""
    if re.search(r"\||@|\bsystem\b", code.replace("||", "  ")):
        return True
    printing, depth = False, 0  # inside a print statement, and how many brackets deep within it
    for token in re.finditer(r"[A-Za-z_]\w*|[;{}()>]", code):
        text = token[0]
        if text in ("print", "printf"):
            printing, depth = True, 0
        elif text in (";", "{", "}"):
            printing = False  # a new line does not end the statement: one may follow a comma
        elif text == "(":
            depth += 1
        elif text == ")":
            depth -= 1
        elif text == ">" and printing and depth <= 0:
            return True
    return False


def awk_reads(arguments: list[Word]) -> bool:
    """awk with one program, written out, that neither writes a file nor starts anything."""
    found = leading(arguments, _AWK_OPTIONS)  # awk takes no option after its program text
    if found is None:
        return False
    options, operands = found
    given = options.get("-e", []) + options.get("--source", [])
    if given and not all(word.fixed for word in arguments[:len(arguments) - len(operands)]):
        return False
    programs = given or operands[:1]
    if len(programs) != 1 or (not given and not operands[0].fixed) or any(word.loose for word in operands):
        return False
    code = _awk_code(programs[0])
    return code is not None and not _awk_writes(code)
