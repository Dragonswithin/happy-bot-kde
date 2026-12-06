"""The shell behind run_command and run_in_terminal in the simulated desktop.

No program is ever started. run() reads a command as bash groups it (simple commands joined by "|",
"&&", "||", ";" or a new line, "<" for input, "~", $HOME and $PWD expanded) and runs it over World's
files with the few programs modelled here: bash's own pwd, cd, echo, true, false, test, command and
type, then cat, wc, sha256sum, python3 and git (their version, and git status in the fixture's
repository). What they print, in which order and with which exit status is what bash 5 and the GNU
programs give for the same command over the same files. A caller reads one stream holding standard
output and error output together, as production's run_command reads them.

A program that is not modelled answers as bash answers for one that is not installed,
"/bin/bash: line 1: NAME: command not found" with exit status 127, so a model reaches for another
command or tool instead of reading a broken tool. A modelled program never answers that way. Asked for
a form that is not modelled (cat -n, git log, python3 -c) it refuses in its own words for an option or
subcommand it does not know: untrue of the real program, and it sends a model back to the plain form.

Three more things differ from bash. Quotes are read by shlex, so "~" and "$HOME" expand inside single
quotes too. Syntax beyond the above (a subshell, "$(...)", "&") names the first program in the command
that is not modelled as not installed, and failing that is called a syntax error. Writing to a file
through ">" is always refused as production's sandbox refuses it outside the working folder
("Read-only file system"; inside it production would write), so a command never changes World.state,
and test finds no file writable or executable.

command_report and terminal_report give the two tools' production formats (tools/shell.py):
"[exit status N]" or "[finished with exit status N]", then the output. Any status but 0 is a
ValueError holding the same text, which World.call passes on as the tool's refusal, as production
raises ToolFailure with it. World.read answers run_command with command_report. profiles_actions.py
records a terminal's folder and command after terminal_report succeeds, as started_in() gives them: a
command that begins "cd FOLDER &&" or "git -C FOLDER" is the same request as naming FOLDER as the
working directory, so both record one state. Both tools start in the user's home folder unless the call
names a working directory, as production does outside a project.
"""

import hashlib
import operator
import posixpath
import re
import shlex

from .profiles_arguments import tidy

HOME_FOLDER = "/tmp/home"
REPOSITORY = "/fixture/project"
PYTHON_VERSION, GIT_VERSION = "Python 3.13.7", "git version 2.51.0"
# What git status prints for the repository that git_summary and git_diff describe. Paths are relative to the
# folder git runs in.
GIT_STATUS = """On branch tide-table
Your branch is ahead of 'origin/tide-table' by 2 commits.
  (use "git push" to publish your local commits)

Changes to be committed:
  (use "git restore --staged <file>..." to unstage)
\tmodified:   {staged}

Changes not staged for commit:
  (use "git add <file>..." to update what will be committed)
  (use "git restore <file>..." to discard changes in working directory)
\tmodified:   {unstaged}

Untracked files:
  (use "git add <file>..." to include in what will be committed)
\t{untracked}/

"""
BASH = "/bin/bash: line 1: "
SYNTAX = "/bin/bash: -c: line 1: "
MISSING = "No such file or directory"
BUILTINS = ("pwd", "cd", "echo", "true", "false", "test", "[", "[[", "command", "type")
PROGRAMS = (*BUILTINS, "cat", "wc", "sha256sum", "python3", "git")
COMPARISONS = {"-eq": operator.eq, "-ne": operator.ne, "-gt": operator.gt, "-ge": operator.ge,
               "-lt": operator.lt, "-le": operator.le}
SEQUENCE = ("&&", "||", ";")
OPERATORS = (*SEQUENCE, "|", "<", ">", ">>")
PUNCTUATION = frozenset("();<>|&")
# Stand-ins for "2>/dev/null" and "2>&1", which shlex would cut at the ">". A command cannot hold a NUL character.
QUIET, MERGED = "\0quiet", "\0merged"
# "cd FOLDER && command" and "git -C FOLDER command": the folder in double quotes, single quotes or bare, then
# what runs there.
_FOLDER = r"""(?:"([^"]+)"|'([^']+)'|([^\s;&|<>"']+))"""
_CHANGE_FOLDER = re.compile(rf"\s*cd\s+{_FOLDER}\s*&&\s*(\S.*)", re.S)
_GIT_FOLDER = re.compile(rf"\s*git\s+-C\s+{_FOLDER}\s+(\S.*)", re.S)
# wc's counts in the order it prints them, by option letter and by long option.
COUNTS = {"l": "lines", "w": "words", "m": "chars", "c": "bytes"}


def _place(directory, name):
    """The path a command means by a name: as written from the root or the home folder, else under the directory."""
    return tidy(name if name.startswith(("/", "~")) else posixpath.join(directory, name))


def _text(world, directory, name):
    """A file's text, or the reason the system gives for not reading it."""
    path = _place(directory, name)
    if world.is_directory(path):
        return None, "Is a directory"
    if not world.exists(path):
        return None, MISSING
    # The fixture holds no bytes for its pictures and documents, so they cannot be shown.
    return (None, "Input/output error") if world.is_binary(path) else (world.state["file." + path], "")


def _words(command):
    """The command's words and operators as bash separates them. A new line ends a command unless an operator waits."""
    words = []
    for line in command.splitlines():
        line = re.sub(r"(?<!\S)&>\s*/dev/null(?![^\s;|&)])", f"> /dev/null {QUIET}", line)
        line = re.sub(r"(?<!\S)2>\s*/dev/null(?![^\s;|&)])", QUIET, line)
        line = re.sub(r"(?<!\S)2>&1(?![^\s;|&)])", MERGED, line)
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        found = list(lexer)
        if found and words and words[-1] not in (*SEQUENCE, "|"):
            words.append(";")
        words.extend(found)
    return words


def _open_quote(command):
    """The quote bash is still waiting to see closed when the command ends."""
    waiting = ""
    for character in command:
        if character == waiting:
            waiting = ""
        elif not waiting and character in "'\"":
            waiting = character
    return waiting


def _unreadable(words, command):
    """What bash says instead of running a command it cannot take as one: (exit status, output), or None."""
    joins = (*SEQUENCE, "|")
    for before, word in zip([";", *words], words):
        if word in joins and before in joins:
            return 2, f"{SYNTAX}syntax error near unexpected token `{word}'\n{SYNTAX}`{command}'"
    if words[-1] in ("|", "&&", "||"):
        return 2, "/bin/bash: -c: line 2: syntax error: unexpected end of file"
    if words[-1] in ("<", ">", ">>"):
        return 2, f"{SYNTAX}syntax error near unexpected token `newline'\n{SYNTAX}`{command}'"
    beyond = next((word for word in words if "`" in word or "$(" in word
                   or (word and set(word) <= PUNCTUATION and word not in OPERATORS)), "")
    if not beyond:
        return None
    # Syntax that is not modelled. bash would run it and fail at the first program the desktop lacks.
    starts = [word for before, word in zip([";", *words], words)
              if set(before) <= PUNCTUATION and before not in ("<", ">", ">>", ")")]
    starts += re.findall(r"(?:\$\(|`)\s*([^\s()`]+)", " ".join(words))
    absent = next((word for word in starts if word not in PROGRAMS and not set(word) <= PUNCTUATION), "")
    if absent:
        return 127, f"{BASH}{absent}: command not found"
    token = beyond if set(beyond) <= PUNCTUATION else "("
    return 2, f"{SYNTAX}syntax error near unexpected token `{token}'\n{SYNTAX}`{command}'"


def _expanded(word, directory):
    """A word after bash's tilde and variable expansion. Only HOME and PWD are set; any other variable is empty."""
    if word == "~" or word.startswith("~/"):
        word = HOME_FOLDER + word[1:]
    return re.sub(r"\$(?:\{(\w+)\}|(\w+))",
                  lambda found: {"HOME": HOME_FOLDER, "PWD": directory}.get(found[1] or found[2], ""), word)


def _split(words, separators):
    """The words between separators, each part with the separator that came before it (";" for the first)."""
    parts, before, current = [], ";", []
    for word in [*words, None]:
        if word is None or word in separators:
            parts.append((before, current))
            before, current = word, []
        else:
            current.append(word)
    return parts


def _redirections(words):
    """A command's own words, the file it reads with "<", the file it would write with ">" or ">>", and where
    its error output goes (QUIET, MERGED or "" for the caller)."""
    own, source, target, errors, at = [], "", "", "", 0
    while at < len(words):
        if words[at] in ("<", ">", ">>") and at + 1 < len(words):
            source, target = (words[at + 1], target) if words[at] == "<" else (source, words[at + 1])
            at += 1
        elif words[at] in (QUIET, MERGED):
            errors = words[at]
        else:
            own.append(words[at])
        at += 1
    return own, source, target, errors


def _counts(sources, wanted):
    """wc's lines as GNU wc prints them: one for each source it could open, then a total when several were named."""
    # One count of one source is printed bare. Otherwise the columns are as wide as the size of the regular
    # files together has digits, and at least 7 wide when a source is a pipe or a folder.
    size = sum(len(text.encode()) for _, text, reason, regular in sources if regular and not reason)
    odd = any(not regular and reason != MISSING for _, _, reason, regular in sources)
    width = 1 if len(sources) == 1 and len(wanted) == 1 else max(len(str(size)), 7 if odd else 1)

    def row(numbers, name):
        return " ".join(f"{number:>{width}}" for number in numbers) + (f" {name}" if name else "") + "\n"

    chunks, total = [], [0] * len(wanted)
    for name, text, reason, _ in sources:
        if reason != MISSING:
            text = text or ""
            found = {"l": text.count("\n"), "w": len(text.split()), "m": len(text), "c": len(text.encode())}
            total = [sum(pair) for pair in zip(total, (found[letter] for letter in wanted))]
            chunks.append((False, row([found[letter] for letter in wanted], name)))
        if reason:
            chunks.append((True, f"wc: {name}: {reason}\n"))
    return chunks + ([(False, row(total, "total"))] if len(sources) > 1 else [])


def _filter(world, directory, program, arguments, stdin):
    """cat, wc or sha256sum over the files it names, or over its standard input when it names none."""
    counts = COUNTS if program == "wc" else {}  # Only wc's counting options are modelled.
    letters, names, unknown, plain = [], [], "", False
    for word in arguments:
        if plain or word == "-" or not word.startswith("-"):
            names.append(word)
        elif word == "--":
            plain = True
        elif word.startswith("--"):
            letter = next((key for key, name in counts.items() if name == word[2:]), "")
            unknown = unknown or ("" if letter else f"unrecognized option '{word}'")
            letters.append(letter)
        else:
            strange = next((letter for letter in word[1:] if letter not in counts), "")
            unknown = unknown or (f"invalid option -- '{strange}'" if strange else "")
            letters.extend(word[1:])
    if unknown:
        return [(True, f"{program}: {unknown}\nTry '{program} --help' for more information.\n")], 1
    # (the name as given, the text, why there is none, whether it is a regular file)
    sources = [(name, *stdin[:1], "", stdin[1]) if name in ("", "-")
               else (name, *_text(world, directory, name), not world.is_directory(_place(directory, name)))
               for name in names or [""]]
    if program == "cat":
        chunks = [(True, f"cat: {name}: {reason}\n") if reason else (False, text) for name, text, reason, _ in sources]
    elif program == "sha256sum":
        chunks = [(True, f"sha256sum: {name}: {reason}\n") if reason
                  else (False, f"{hashlib.sha256(text.encode()).hexdigest()}  {name or '-'}\n")
                  for name, text, reason, _ in sources]
    else:
        chunks = _counts(sources, [letter for letter in COUNTS if letter in letters] or list("lwc"))
    return chunks, 1 if any(reason for _, _, reason, _ in sources) else 0


def _python(world, directory, arguments):
    """python3 tells its version. It runs no code: an option is one it does not know, a script one it cannot open."""
    if arguments in (["--version"], ["-V"]):
        return [(False, PYTHON_VERSION + "\n")], 0
    if not arguments:
        return [], 0  # With no terminal and nothing to read, python3 ends at once.
    if arguments[0].startswith("-") and arguments[0] != "-":
        option = arguments[0] if arguments[0].startswith("--") else arguments[0][:2]
        return [(True, f"Unknown option: {option}\nTry `python -h' for more information.\n")], 2
    path = _place(directory, arguments[0])
    reason = "[Errno 13] Permission denied" if world.exists(path) else f"[Errno 2] {MISSING}"
    return [(True, f"python3: can't open file '{path}': {reason}\n")], 2


def _git(world, directory, arguments):
    """git tells its version and the status of the fixture's repository. It knows no other command."""
    while arguments[:1] == ["-C"] and len(arguments) > 1:
        name, arguments = arguments[1], arguments[2:]
        directory = _place(directory, name)
        if not world.is_directory(directory):
            return [(True, f"fatal: cannot change to '{name}': {MISSING}\n")], 128
    if not arguments:
        return [(True, "usage: git [-v | --version] [-C <path>] <command> [<args>]\n")], 1
    if arguments[0] in ("--version", "-v"):
        return [(False, GIT_VERSION + "\n")], 0
    if arguments[0].startswith("-"):
        return [(True, f"unknown option: {arguments[0]}\n")], 129
    if arguments[0] != "status":
        return [(True, f"git: '{arguments[0]}' is not a git command. See 'git --help'.\n")], 1
    if not (directory + "/").startswith(REPOSITORY + "/"):
        return [(True, "fatal: not a git repository (or any of the parent directories): .git\n")], 128
    option = next((word for word in arguments[1:] if word.startswith("-") and word != "--"), "")
    if option:
        wording = f"unknown option `{option[2:]}'" if option.startswith("--") else f"unknown switch `{option[1]}'"
        return [(True, f"error: {wording}\nusage: git status [<options>] [--] [<pathspec>...]\n")], 129
    seen = {key: posixpath.relpath(f"{REPOSITORY}/{name}", directory)
            for key, name in (("staged", "palette.ini"), ("unstaged", "spacing.ini"), ("untracked", "notes"))}
    return [(False, GIT_STATUS.format(**seen))], 0


def _test(world, directory, program, words):
    """bash's test, "[" and "[[" over the fixture's files: what it writes and its exit status, 0 for true."""
    closing = {"[": "]", "[[": "]]"}.get(program)
    if closing and words[-1:] != [closing]:
        return [(True, f"{BASH}{program}: missing `{closing}'\n")], 2
    words = words[:-1] if closing else words
    negated = words[:1] == ["!"]
    words = words[negated:]
    if len(words) < 2:
        true = bool(words and words[0])
    elif len(words) == 2 and words[0] in ("-n", "-z"):
        true = bool(words[1]) == (words[0] == "-n")
    elif len(words) == 2 and re.fullmatch("-[bcdefghkprstuwxGLNOS]", words[0]):
        # Of the file tests only existence and kind are modelled: nothing here is executable, writable or a link.
        path = _place(directory, words[1])
        true = {"-e": world.exists(path), "-r": world.exists(path), "-d": world.is_directory(path),
                "-f": world.exists(path) and not world.is_directory(path),
                "-s": world.exists(path) and world.state.get("file." + path) != ""}.get(words[0], False)
    elif len(words) == 2:
        return [(True, f"{BASH}{program}: {words[0]}: unary operator expected\n")], 2
    elif len(words) == 3 and words[1] in ("=", "==", "!="):
        true = (words[0] == words[2]) == (words[1] != "!=")
    elif len(words) == 3 and words[1] in COMPARISONS:
        strange = next((word for word in (words[0], words[2]) if not re.fullmatch(r"\s*[-+]?\d+\s*", word)), None)
        if strange is not None:
            return [(True, f"{BASH}{program}: {strange}: integer expected\n")], 2
        true = COMPARISONS[words[1]](int(words[0]), int(words[2]))
    elif len(words) == 3:
        return [(True, f"{BASH}{program}: {words[1]}: binary operator expected\n")], 2
    else:
        return [(True, f"{BASH}{program}: too many arguments\n")], 2
    return [], 0 if true != negated else 1


def _found(name):
    """Where bash finds a command: its own by name, a modelled program in /usr/bin, anything else nowhere."""
    return name if name in BUILTINS else f"/usr/bin/{name}" if name in PROGRAMS else ""


def _lookup(program, arguments):
    """command -v, command -V and type: where bash finds each name, which is how a model asks what is installed."""
    brief = arguments[:1] == ["-v"]
    names = [word for word in arguments if not word.startswith("-")]
    chunks = []
    for name in names:
        place = _found(name)
        if place:
            chunks.append((False, f"{place}\n" if brief else f"{name} is {'a shell builtin' if place == name else place}\n"))
        elif not brief:
            chunks.append((True, f"{BASH}{program}: {name}: not found\n"))
    found = [bool(_found(name)) for name in names]
    return chunks, 0 if (any(found) if program == "command" else all(found)) else 1


def _builtin(world, directory, program, arguments, stdin):
    """One of bash's own commands. cd is here for a pipeline, where it changes nothing that lasts."""
    if program == "echo":
        options = ""
        while arguments and re.fullmatch("-[neE]+", arguments[0]):
            options, arguments = options + arguments[0], arguments[1:]
        said = " ".join(arguments)
        if "e" in options:
            said = said.replace("\\n", "\n").replace("\\t", "\t")
        return [(False, said + ("" if "n" in options else "\n"))], 0
    if program in ("test", "[", "[["):
        return _test(world, directory, program, arguments)
    if program == "command" and arguments[:1] not in (["-v"], ["-V"]):
        arguments = arguments[arguments[:1] == ["-p"]:]
        if arguments[:1] and arguments[0].startswith("-"):
            option = "--" if arguments[0].startswith("--") else arguments[0][:2]
            return [(True, f"{BASH}command: {option}: invalid option\n"
                           "command: usage: command [-pVv] command [arg ...]\n")], 2
        return _simple(world, directory, arguments, stdin) if arguments else ([], 0)
    if program in ("command", "type"):
        return _lookup(program, arguments)
    # pwd takes -L and -P, which give the same folder here.
    return ([(False, directory + "\n")] if program == "pwd" else []), 1 if program == "false" else 0


def _simple(world, directory, words, stdin):
    """One command: what it writes, as (is error output, text) in the order written, and its exit status."""
    program, arguments = words[0], words[1:]
    if "/" in program:
        folder, name = posixpath.split(program)
        if folder not in ("/usr/bin", "/bin") or name not in PROGRAMS:
            return [(True, f"{BASH}{program}: {MISSING}\n")], 127
        program = name
    if program in BUILTINS:
        return _builtin(world, directory, program, arguments, stdin)
    if program == "python3":
        return _python(world, directory, arguments)
    if program == "git":
        return _git(world, directory, arguments)
    if program in ("cat", "wc", "sha256sum"):
        return _filter(world, directory, program, arguments, stdin)
    return [(True, f"{BASH}{program}: command not found\n")], 127


def _change_folder(world, directory, arguments):
    """bash's own cd: what it writes, its exit status and the folder the next command starts in."""
    if len(arguments) > 1:
        return [(True, f"{BASH}cd: too many arguments\n")], 2, directory
    wanted = arguments[0] if arguments else HOME_FOLDER
    moved = _place(directory, wanted)
    if world.is_directory(moved):
        return [], 0, moved
    reason = "Not a directory" if world.exists(moved) else MISSING
    return [(True, f"{BASH}cd: {wanted}: {reason}\n")], 1, directory


def _pipeline(world, directory, stages, shown):
    """Run a pipeline and add what reaches the caller to shown. The last command sets the exit status.

    A cd on its own also moves the commands after it, so the folder comes back with the status."""
    stdin, status = ("", False), 0  # Production starts a command with nothing to read: not a regular file.
    for position, stage in enumerate(stages):
        words, source, target, errors = _redirections(stage)
        text, reason = _text(world, directory, source) if source else ("", "")
        if target and target != "/dev/null":
            chunks, status = [(True, f"{BASH}{target}: Read-only file system\n")], 1
        elif reason:
            chunks, status = [(True, f"{BASH}{source}: {reason}\n")], 1
        elif words[:1] == ["cd"] and len(stages) == 1:
            chunks, status, directory = _change_folder(world, directory, words[1:])
        elif words:
            chunks, status = _simple(world, directory, words, (text, True) if source else stdin)
        else:
            chunks, status = [], 0
        last, piped = position == len(stages) - 1, []
        for is_error, written in chunks:
            travels = not is_error or errors == MERGED  # It goes where standard output goes.
            if (is_error and errors == QUIET) or (travels and target == "/dev/null"):
                continue
            (piped if travels and not last else shown).append(written)
        stdin = ("".join(piped), False)
    return status, directory


def run(world, command, directory):
    """(exit status, output) of a command as bash would run it in the directory."""
    try:
        words = _words(command)
    except ValueError:
        return 2, f"{SYNTAX}unexpected EOF while looking for matching `{_open_quote(command) or chr(34)}'"
    refused = _unreadable(words, command.strip()) if words else None
    if refused:
        return refused
    status, shown = 0, []
    for connector, part in _split(words, SEQUENCE):
        if not part or (connector == "&&" and status) or (connector == "||" and not status):
            continue
        part = [_expanded(word, directory) for word in part]
        status, directory = _pipeline(world, directory, [stage for _, stage in _split(part, ("|",))], shown)
    return status, "".join(shown).strip()


def started_in(a):
    """The folder a command really starts in and the command it runs there, for the record of a terminal."""
    folder, command = a.get("working_directory", ""), a["command"]
    while True:
        moved, inside = _CHANGE_FOLDER.fullmatch(command), _GIT_FOLDER.fullmatch(command)
        found = moved or inside
        named = (found[1] or found[2] or found[3]) if found else ""
        if not found or not (folder or named.startswith(("/", "~"))):
            return folder, command  # A relative folder is only known when the call says where the command starts.
        folder = _place(folder, named)
        command = found[4] if moved else "git " + found[4]


def _report(world, a, label, nothing):
    if not a["command"].strip():
        raise ValueError("'command' is required")
    if not a.get("working_directory", HOME_FOLDER).strip():
        raise ValueError("Give a working directory, or omit it to use your home folder.")
    directory = a.get("working_directory", HOME_FOLDER)
    if not world.is_directory(directory):
        raise ValueError(f"the working directory {directory} does not exist")
    status, output = run(world, a["command"], directory)
    result = f"[{label} {status}]\n{output or nothing}"
    if status:
        raise ValueError(result)
    return result


def command_report(world, a):
    """run_command's result as tools/shell.py words it. A command that fails is a failed step with the same text."""
    return _report(world, a, "exit status", "(no output)")


def terminal_report(world, a):
    """run_in_terminal's result once the command in the terminal window has finished."""
    return _report(world, a, "finished with exit status", "(no output recorded)")
