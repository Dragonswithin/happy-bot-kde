"""Shell command lines that only read: what the guest scenarios' user approves outside the scenario.

The guest runs Happy Bot with ``approval_policy`` "changes", where it asks before every shell command that
``happy_bot.shell_risk`` does not itself recognise as a read. A model that checks its work with
``command -v``, ``wl-paste`` or ``tar -t`` is therefore asked, and a person asked "may I run this?" says
yes. ``only_reads`` is that person's rule. ``guest_worker.Consent`` applies it to a shell command that is
not the scenario's own; every other action outside the scenario is still declined.

The rule is narrow on purpose, because an approved command runs unattended in the guest:

- The line is read as bash reads it: simple commands joined by ``;``, ``&&``, ``||``, ``|`` or a new line,
  with quotes and backslashes honoured. Syntax that can start something this module does not see is not
  read at all: ``$`` in any form (a variable, ``$(...)``), a backtick, a subshell or group, brace
  expansion, ``&``, a here-document, a comment.
- Output may go only to ``/dev/null`` or to another descriptor (``2>&1``). Input may come from a file.
- Every program is named bare or in a system folder, and is either in ``ALWAYS`` (it changes nothing
  whatever its arguments) or in ``FORMS`` with arguments its rule accepts: pacman's queries, find without
  an action that deletes, runs or writes, tar listing an archive or printing a member, and so on. A shell,
  an interpreter, ``sudo``, ``xargs`` and ``env`` are in neither, so nothing can be piped into one.
- Only a locale or terminal variable may be set in front of a command.

Everything else is not a read: an unknown program, an option a rule in ``FORMS`` does not name, a line
that cannot be read. ``tests/test_live_guest_reads.py`` holds the commands a local model was declined for
and checks the rule against ``shell_risk``'s own examples of dangerous commands.
"""

import posixpath
import re

# Recorded in the evidence's approval_details beside an approval given under this rule.
APPROVAL_REASON = "read-only command"
# Programs that change nothing whatever their arguments. shell_risk calls each of them a read as well.
ALWAYS = frozenset("""
    cat tac nl head tail wc cut tr rev grep egrep fgrep ls stat readlink realpath basename dirname pwd
    echo true false test [ type which whereis whoami id groups uname printenv strings od
    md5sum sha1sum sha256sum sha512sum cksum diff cmp comm du df ps pgrep pidof kreadconfig5 kreadconfig6
""".split())
# Where a program may be named with its folder. Another folder can hold anything under a familiar name.
SYSTEM_FOLDERS = ("", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
# Variables that only change how output is worded or laid out. PATH or PAGER would choose what runs.
_HARMLESS_VARIABLE = re.compile(r"(?:LC_[A-Z]+|LANG|LANGUAGE|COLUMNS|LINES|NO_COLOR|TERM)=[\w.@:+-]*")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
# Longest first, so "&&" is not read as "&" twice.
_OPERATORS = ("&>>", "<<<", "&>", "&&", "||", "|&", ">>", ">&", ">|", "<<", "<&", "<>", ";;", ";&",
              ";", "|", "&", ">", "<", "\n")
_JOINS = (";", "\n", "&&", "||", "|", "|&")
_REDIRECTIONS = (">", ">>", "&>", "&>>", ">&", "<")
# find's actions that delete, start a program or write a file. Every other action prints or prunes.
_FIND_ACTS = frozenset(("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"))
# One sed command that prints, deletes, numbers or stops at the lines an address names: a number, "$" or
# a pattern, alone or as a range.
_SED_ADDRESS = r"(?:[0-9$]+|/(?:[^/\\\n]|\\.)*/[IM]?)"
_SED_LINES = re.compile(rf"\s*(?:{_SED_ADDRESS}(?:\s*[,~]\s*(?:{_SED_ADDRESS}|\+[0-9]+))?)?\s*!?\s*[pdq=]\s*")
# A sed substitution with the flags that only change what is matched or printed. "w" writes a file and
# "e" runs the result as a command.
_SED_SUBSTITUTION = re.compile(r"\s*s([^\\\n\sA-Za-z0-9])(?:(?!\1)[^\\\n]|\\.)*\1(?:(?!\1)[^\\\n]|\\.)*\1[gpiIm0-9]*\s*")


def _tokens(line):
    """The line's words and operators in order, or None for syntax this module does not read.

    A word is ("word", text) with its quotes and backslashes removed. An operator is ("operator", text,
    descriptor): the descriptor is the number written straight before a redirection, as in "2>"."""
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", line):
        return None
    tokens, word, digits, at = [], None, True, 0  # digits: the word so far is an unquoted number
    while at < len(line):
        character = line[at]
        if character == "\\":
            if at + 1 >= len(line):
                return None
            if line[at + 1] != "\n":  # A backslash before a new line joins the two lines.
                word, digits = (word or "") + line[at + 1], False
            at += 2
        elif character == "'":
            end = line.find("'", at + 1)
            if end < 0:
                return None
            word, digits, at = (word or "") + line[at + 1:end], False, end + 1
        elif character == '"':
            at += 1
            text = ""
            while at < len(line) and line[at] != '"':
                if line[at] in "$`":
                    return None  # Inside double quotes these still expand or run.
                if line[at] == "\\" and line[at + 1:at + 2] in ('"', "\\", "$", "`", "\n"):
                    text += "" if line[at + 1] == "\n" else line[at + 1]
                    at += 2
                else:
                    text += line[at]
                    at += 1
            if at >= len(line):
                return None
            word, digits, at = (word or "") + text, False, at + 1
        elif character in "$`(){}" or (character == "#" and word is None):
            # An expansion, a command substitution, a subshell, a group or brace expansion, a comment. A
            # comment is refused instead of skipped: a quote inside it would otherwise hide the next line.
            return None
        elif character in " \t":
            if word is not None:
                tokens.append(("word", word))
            word, digits, at = None, True, at + 1
        elif character in ";|&<>\n":
            descriptor = ""
            if word is not None and character in "<>" and digits and word:
                descriptor = word
            elif word is not None:
                tokens.append(("word", word))
            word, digits = None, True
            operator = next(text for text in _OPERATORS if line.startswith(text, at))
            tokens.append(("operator", operator, descriptor))
            at += len(operator)
        else:
            word, digits, at = (word or "") + character, digits and character.isdigit(), at + 1
    if word is not None:
        tokens.append(("word", word))
    return tokens


def _simple_commands(line):
    """Each simple command of the line as its list of words, or None when the line is not read.

    Redirections are checked here and left out: output only to /dev/null or to another descriptor, input
    from a file."""
    tokens = _tokens(line)
    if tokens is None:
        return None
    commands, words, waiting, at = [], [], False, 0  # waiting: "&&", "||" or "|" still needs its command
    while at < len(tokens):
        token = tokens[at]
        at += 1
        if token[0] == "word":
            words.append(token[1])
            continue
        operator = token[1]
        if operator in _JOINS:
            if words:
                commands.append(words)
                words, waiting = [], operator not in (";", "\n")
            elif operator != "\n":
                return None  # Nothing stands before the operator.
            continue
        if operator not in _REDIRECTIONS or at >= len(tokens) or tokens[at][0] != "word":
            return None  # "&", a here-document, ">|" and the like, or a redirection that names nothing.
        target = tokens[at][1]
        at += 1
        if operator == ">&" and not target.isdigit():
            return None  # ">&FILE" writes both outputs to a file.
        if operator in (">", ">>", "&>", "&>>") and target != "/dev/null":
            return None  # It writes a file.
    if words:
        commands.append(words)
    elif waiting:
        return None
    return commands or None


def _options(arguments, flags="", valued=(), exact=()):
    """What a command asks for when it uses only the options its rule allows: (options, operands), else None.

    flags are the letters that may be grouped behind one dash, exact the options written out in full and
    valued the options whose value is the next word, follows "=" or is attached to a one-letter option. A
    value is never taken from a word that starts with a dash, so an option cannot hide as one."""
    seen, operands, at = set(), [], 0
    while at < len(arguments):
        word = arguments[at]
        at += 1
        name = word.split("=", 1)[0]
        if word == "--":
            return seen, operands + arguments[at:]
        if word == "-" or not word.startswith("-"):
            operands.append(word)
        elif word in valued:
            if at >= len(arguments) or arguments[at].startswith("-"):
                return None
            seen.add(word)
            at += 1
        elif (name in valued and "=" in word) or (not word.startswith("--") and word[:2] in valued):
            seen.add(name if "=" in word else word[:2])
        elif word in exact:
            seen.add(word)
        elif not word.startswith("--") and set(word[1:]) <= set(flags):
            seen.update("-" + letter for letter in word[1:])
        else:
            return None
    return seen, operands


def _allows(arguments, flags="", valued=(), exact=(), operands=None, needs=()):
    """Whether only allowed options are used, at most ``operands`` operands remain and one of ``needs`` is set."""
    found = _options(arguments, flags, valued, exact)
    if found is None or (operands is not None and len(found[1]) > operands):
        return False
    return not needs or bool(found[0] & set(needs))


def _date(arguments):
    """date prints the time. A bare operand or -s would set the clock; a "+FORMAT" only shapes the output."""
    found = _options(arguments, "uRI", ("-d", "--date", "-r", "--reference"),
                     ("--utc", "--universal", "--rfc-email", "--iso-8601"))
    return found is not None and all(word.startswith("+") for word in found[1])


def _sed(arguments):
    """sed with scripts that print, delete or substitute on its output. -i edits the file in place, "w"
    writes one and "e" runs a command; a script read from a file (-f) cannot be seen."""
    words = []
    for word in arguments:  # "-ne SCRIPT" is "-n -e SCRIPT".
        words += ["-" + word[1:-1], "-e"] if re.fullmatch(r"-[nErsuz]+e", word) else [word]
    found = _options(words, "nErsuz", ("-e", "--expression"),
                     ("--quiet", "--silent", "--regexp-extended", "--separate", "--null-data", "--unbuffered"))
    if found is None:
        return False
    scripts = [word for before, word in zip(words, words[1:]) if before in ("-e", "--expression")]
    scripts += [word.split("=", 1)[1] for word in words if word.startswith("--expression=")]
    scripts += [word[2:] for word in words if word.startswith("-e") and len(word) > 2]
    if not scripts:  # Without -e the first operand is the script.
        scripts = found[1][:1]
    commands = [part for script in scripts for part in re.split(r"[;\n]", script) if part.strip()]
    return bool(commands) and all(_SED_LINES.fullmatch(part) or _SED_SUBSTITUTION.fullmatch(part) for part in commands)


def _pacman(arguments):
    """pacman's operations that only look: query (-Q), the file database (-F) without a refresh, a
    dependency test (-T), and sync (-S) only to search, describe or list and never with -y, -u, -c or
    -w, which refresh, upgrade, clean the cache or download."""
    long_operations = {"--query": "Q", "--sync": "S", "--files": "F", "--deptest": "T", "--version": "V",
                       "--database": "D", "--remove": "R", "--upgrade": "U"}
    letters, long = "", set()
    for word in arguments:
        if word.startswith("--"):
            long.add(word.split("=", 1)[0])
        elif word.startswith("-"):
            if not re.fullmatch(r"-[A-Za-z]+", word):
                return False
            letters += word[1:]
    operations = {letter for letter in letters if letter in "DQRSTUFV"} | {long_operations[name] for name in long
                                                                           if name in long_operations}
    modifiers = {letter for letter in letters if letter.islower()}
    long -= set(long_operations)
    if operations == {"S"}:
        looks = {"s", "i", "l", "g", "p"}
        long_looks = {"--search", "--info", "--list", "--groups", "--print"}
        return (modifiers <= looks | {"q"} and long <= long_looks | {"--quiet", "--color"}
                and bool(modifiers & looks or long & long_looks))
    if operations == {"F"}:
        return modifiers <= set("lxoq") and long <= {"--list", "--regex", "--quiet", "--machinereadable", "--color"}
    return operations in ({"Q"}, {"T"}, {"V"})


def _tar(arguments):
    """tar listing an archive (-t), or printing members to standard output (-x with -O). The letters are
    those two operations, the built-in decompressors, -v, -f and -C; -I, --to-command and
    --checkpoint-action start a program, and any other extraction writes files."""
    letters, long, words = set(), set(), arguments
    if arguments and re.fullmatch(r"[A-Za-z]+", arguments[0]):  # The old form: "tar tzf archive".
        letters, words = set(arguments[0]), arguments[1:]
    for word in words:
        if word.startswith("--"):
            long.add(word.split("=", 1)[0])
        elif word.startswith("-") and word != "-":
            letters |= set(word[1:])
    allowed = {"--list", "--extract", "--get", "--to-stdout", "--gzip", "--gunzip", "--bzip2", "--xz", "--zstd",
               "--verbose", "--file", "--directory", "--wildcards", "--no-wildcards", "--exclude", "--ignore-case",
               "--anchored", "--no-anchored"}
    if not letters <= set("txOzjJvfC") or not long <= allowed:
        return False
    names = [word for word in words if not word.startswith("-")]
    names += [word.split("=", 1)[1] for word in words if word.startswith("--") and "=" in word]
    if any(":" in name for name in names):
        return False  # tar reaches an archive named HOST:FILE through a remote shell, also as --file=HOST:FILE.
    lists = "t" in letters or "--list" in long
    extracts = "x" in letters or bool(long & {"--extract", "--get"})
    return lists != extracts and (lists or "O" in letters or "--to-stdout" in long)


# Programs that only read in the forms their rule accepts. Each rule is given the words after the program.
FORMS = {
    # cd moves only the commands after it on the same line.
    "cd": lambda arguments: len(arguments) <= 2,
    # "command -v NAME" says where a program is; without -v or -V it runs NAME.
    "command": lambda arguments: (arguments[:1] in (["-v"], ["-V"]) and len(arguments) > 1
                                  and not any(word.startswith("-") for word in arguments[1:])),
    "date": _date,
    # file -C compiles a magic file.
    "file": lambda arguments: _allows(arguments, "bikLhNnrsz0", ("-m", "--magic-file"),
                                      ("--brief", "--mime", "--mime-type", "--mime-encoding", "--dereference",
                                       "--no-dereference", "--keep-going")),
    "find": lambda arguments: not _FIND_ACTS & set(arguments),
    "pacman": _pacman,
    # bash's printf -v sets a variable, PATH among them, for the commands after it on the line.
    "printf": lambda arguments: not arguments[:1] or not arguments[0].startswith("-") or arguments[0] == "--",
    "sed": _sed,
    # sort -o writes a file and --compress-program starts a program.
    "sort": lambda arguments: _allows(arguments, "bdfghiMnRrVcCmsuz", ("-k", "--key", "-t", "--field-separator"),
                                      ("--reverse", "--numeric-sort", "--human-numeric-sort", "--version-sort",
                                       "--ignore-case", "--unique", "--stable", "--check", "--zero-terminated")),
    "tar": _tar,
    # uniq's second operand is a file it writes.
    "uniq": lambda arguments: _allows(arguments, "cdDiuz", ("-f", "--skip-fields", "-s", "--skip-chars", "-w",
                                                           "--check-chars"),
                                      ("--count", "--repeated", "--unique", "--ignore-case", "--zero-terminated"),
                                      operands=1),
    # wl-paste prints the clipboard; --watch starts a program at every change.
    "wl-paste": lambda arguments: _allows(arguments, "lpn", ("-t", "--type", "-s", "--seat"),
                                          ("--list-types", "--primary", "--no-newline"), operands=0),
    # xclip and xsel print a selection only when told to; otherwise they replace it with what they read.
    "xclip": lambda arguments: _allows(arguments, "", ("-selection", "-sel", "-t", "-target", "-d", "-display"),
                                       ("-o", "-out", "-r", "-rmlastnl", "-quiet", "-silent", "-verbose", "-noutf8"),
                                       operands=0, needs=("-o", "-out")),
    "xsel": lambda arguments: _allows(arguments, "obps", (), ("--output", "--clipboard", "--primary", "--secondary"),
                                      operands=0, needs=("-o", "--output")),
}


def _reads(words):
    """Whether one simple command only reads."""
    while words and _HARMLESS_VARIABLE.fullmatch(words[0]):
        words = words[1:]
    if not words or _ASSIGNMENT.match(words[0]):
        return False
    folder, program = posixpath.split(words[0])
    if folder not in SYSTEM_FOLDERS:
        return False
    rule = FORMS.get(program)
    return program in ALWAYS or bool(rule and rule(words[1:]))


def only_reads(command):
    """Whether a shell command line only reads, by the rule in the module's header. A line that cannot be
    read, or anything that is not a string, is not one."""
    commands = _simple_commands(command) if isinstance(command, str) else None
    return bool(commands) and all(_reads(words) for words in commands)
