"""ls, head, tail, grep and find for the simulated shell (profiles_shell.py), and its file-name patterns.

No program is started: each one here works over World's files and prints what GNU coreutils, grep and
findutils print for the same command over the same files, in the C locale, with the same exit status.
run_program() gives a command's output as (is error output, text) chunks in the order written.
profiles_shell.py owns the reading of the command line and calls expand() for the "*", "?" and "[...]"
of a word that was not quoted (protect() marks the quoted ones before the line is cut into words).

What is modelled is the common forms: ls with -a -A -l -h -1 -d -F -p -t -S -r -R; head and tail with
-n, -c, -N, -q, -v (tail also "-n +N"); grep with -i -v -n -c -l -L -r -R -E -F -w -x -o -h -H -q -s
-e -m -A -B -C and --include / --exclude; find with -name -iname -path -ipath -type -maxdepth
-mindepth -size -mtime -mmin -newer -empty -print -print0, the operators -not ! -a -o and brackets.
Any other option is refused in the program's own words for an option it does not know, which is
untrue of the real program and sends a model back to a plain form; a program never reads as missing.

What the fixture cannot know is made up once and kept consistent: every file belongs to "tester",
a folder weighs 4096 bytes, a file without modelled bytes weighs what FILE_SIZES_MIB says (else 1 MiB)
and holds no text to show or search, and a file changed FILE_AGES_DAYS (else FILE_AGE_DAYS) days before
FIXTURE_NOW unless a tool wrote it during the check. find walks a folder in name order.
"""

import fnmatch
import posixpath
import re
from datetime import timedelta

from .profiles_arguments import tidy
from .profiles_data import FILES, FILE_AGES_DAYS, FILE_AGE_DAYS, FILE_SIZES_MIB, FIXTURE_NOW

PROGRAMS = ("ls", "head", "tail", "grep", "find")
MISSING = "No such file or directory"
# Stand-ins for characters that were quoted on the command line, so that they are neither a pattern nor grouping.
_QUOTED = {"*": "", "?": "", "[": "", "(": "", ")": ""}
_PLAIN = {stand_in: character for character, stand_in in _QUOTED.items()}
_CLASSES = {"[:alpha:]": "a-zA-Z", "[:digit:]": "0-9", "[:alnum:]": "a-zA-Z0-9", "[:space:]": r"\s",
            "[:upper:]": "A-Z", "[:lower:]": "a-z", "[:punct:]": r"!-/:-@\[-`{-~", "[:blank:]": r" \t"}


def place(directory, name):
    """The path a command means by a name: as written from the root or the home folder, else under the directory."""
    return tidy(name if name.startswith(("/", "~")) else posixpath.join(directory, name))


def text_of(world, directory, name):
    """A file's text, or the reason the system gives for not reading it."""
    path = place(directory, name)
    if world.is_directory(path):
        return None, "Is a directory"
    if not world.exists(path):
        return None, MISSING
    # The fixture holds no bytes for its pictures and documents, so they cannot be shown.
    return (None, "Input/output error") if world.is_binary(path) else (world.state["file." + path], "")


def protect(line):
    """The line with every quoted or escaped "*", "?", "[", "(" and ")" replaced by a stand-in."""
    out, quote, at = [], "", 0
    while at < len(line):
        character = line[at]
        if character == "\\" and quote != "'" and at + 1 < len(line):
            follow = line[at + 1]
            out.append(_QUOTED[follow] if follow in _QUOTED else character + follow)
            at += 2
            continue
        if character in "'\"" and not quote:
            quote = character
        elif character == quote:
            quote = ""
        elif quote and character in _QUOTED and (quote == "'" or character not in "()"):
            character = _QUOTED[character]  # "$(...)" in double quotes is still a substitution
        out.append(character)
        at += 1
    return "".join(out)


def restore(word):
    """A word with its quoted characters back in place."""
    return "".join(_PLAIN.get(character, character) for character in word)


def expand(world, directory, word):
    """The files an unquoted pattern matches, in name order, or the word itself when it matches none."""
    if not any(character in word for character in "*?["):
        return [restore(word)]
    found = [""] if not word.startswith("/") else ["/"]
    folders_only = word.endswith("/")  # "*/" matches folders, and keeps its slash
    for part in [part for part in word.split("/") if part]:
        step = []
        for base in found:
            folder = place(directory, base or ".")
            if not any(character in part for character in "*?["):
                names = [restore(part)] if world.exists(posixpath.join(folder, restore(part))) or part in (".", "..") else []
            else:
                names = [name for name in world.directory_entries(folder)
                         if fnmatch.fnmatchcase(name, restore(part)) and (part.startswith(".") or not name.startswith("."))]
            step += [posixpath.join(base, name) if base else name for name in names]
        found = step
    if folders_only:
        found = [name + "/" for name in found if world.is_directory(place(directory, name))]
    return sorted(found) or [restore(word)]


def _stat(world, path):
    """(is a folder, size in bytes, when it last changed) for a fixture path."""
    if world.is_directory(path):
        return True, 4096, FIXTURE_NOW - timedelta(days=FILE_AGE_DAYS)
    content = world.state.get("file." + path)
    empty = content == "" and FILES.get(path) != ""  # an empty text file, not a fixture file without modelled bytes
    size = len(content.encode()) if content or empty else FILE_SIZES_MIB.get(path, 1) * 1024 ** 2
    written = path in world.created or content != FILES.get(path, content)
    return False, size, FIXTURE_NOW - timedelta(days=0 if written else FILE_AGES_DAYS.get(path, FILE_AGE_DAYS))


def _options(program, arguments, flags, valued="", long=()):
    """A command's options and operands, or the program's own refusal of an option that is not modelled.

    ``flags`` and ``valued`` are the one-letter options without and with a value; ``long`` maps a long option
    to its letter. Returns (options as {letter: value or True}, operands, refusal chunks or None)."""
    found, operands, at = {}, [], 0

    def refusal(wording):
        usage = "Usage: grep [OPTION]... PATTERNS [FILE]...\n" if program == "grep" else ""
        return {}, [], [(True, f"{program}: {wording}\n{usage}Try '{program} --help' for more information.\n")]

    def join(letter, value):
        # grep's -e may be given several times: each is one more pattern, and they are kept one to a line.
        return f"{found[letter]}\n{value}" if program == "grep" and letter == "e" and letter in found else value
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if word == "--":
            return found, operands + arguments[at:], None
        if word.startswith("--"):
            name, joined, value = word.partition("=")
            if name not in long:
                return refusal(f"unrecognized option '{word}'")
            letter = long[name]
            if letter in valued and not joined:
                if at >= len(arguments):
                    return refusal(f"option '{name}' requires an argument")
                value, at = arguments[at], at + 1
            found[letter] = join(letter, value) if letter in valued else True
        elif word.startswith("-") and len(word) > 1:
            letters = word[1:]
            while letters:
                letter, letters = letters[0], letters[1:]
                if letter in valued:
                    if not letters and at >= len(arguments):
                        return refusal(f"option requires an argument -- '{letter}'")
                    value, letters, at = (letters, "", at) if letters else (arguments[at], "", at + 1)
                    found[letter] = join(letter, value)
                elif letter in flags:
                    found[letter] = True
                else:
                    return refusal(f"invalid option -- '{letter}'")
        else:
            operands.append(word)
    return found, operands, None


def _human(size):
    """A size as ls -h shows it: one decimal below ten of a unit, rounded up."""
    for unit in ("", "K", "M", "G", "T"):
        if size < 1024 or unit == "T":
            break
        size /= 1024
    if not unit:
        return str(int(size))
    tenths = -(-size * 10 // 1)
    return f"{tenths / 10:.1f}{unit}" if tenths < 100 else f"{int(-(-size // 1))}{unit}"


def _ls(world, directory, arguments):
    options, operands, refused = _options("ls", arguments, "aAl1dhFptSrR", "", {
        "--all": "a", "--almost-all": "A", "--human-readable": "h", "--reverse": "r", "--recursive": "R",
        "--directory": "d", "--classify": "F", "--color": "1"})
    if refused:
        return refused, 2

    def ordered(names, folder):
        key = (lambda name: (-_stat(world, posixpath.join(folder, name))[2].timestamp(), name)) if "t" in options else (
            lambda name: (-_stat(world, posixpath.join(folder, name))[1], name)) if "S" in options else (lambda name: name)
        return sorted(names, key=key, reverse="r" in options)

    def rows(names, folder):
        """The lines for these names, shown as given, each standing for the path under ``folder``."""
        marks = {name: "/" if ("F" in options or "p" in options) and _stat(world, place(folder, name))[0] else ""
                 for name in names}
        if "l" not in options:
            return [name + marks[name] + "\n" for name in names]
        facts = {name: _stat(world, place(folder, name)) for name in names}
        sizes = {name: _human(facts[name][1]) if "h" in options else str(facts[name][1]) for name in names}
        width = max((len(size) for size in sizes.values()), default=1)
        lines = []
        for name in names:
            folderish, _, changed = facts[name]
            recent = FIXTURE_NOW - changed < timedelta(days=182)
            when = f"{changed:%b} {changed.day:>2} " + (f"{changed:%H:%M}" if recent else f" {changed.year}")
            lines.append(f"{'drwxr-xr-x 2' if folderish else '-rw-r--r-- 1'} tester tester {sizes[name]:>{width}} {when} "
                         f"{name}{marks[name]}\n")
        return lines

    def listing(folder):
        names = [name for name in world.directory_entries(folder) if "a" in options or "A" in options or not name.startswith(".")]
        names = ordered(names, folder)
        if "a" in options:
            names = [".", "..", *names]
        blocks = sum(-(-_stat(world, place(folder, name))[1] // 4096) * 4 for name in names)
        return ([f"total {_human(blocks * 1024) if 'h' in options else blocks}\n"] if "l" in options else []) + rows(names, folder)

    chunks, status = [], 0
    files, folders = [], []
    for name in operands or ["."]:
        path = place(directory, name)
        if not world.exists(path) and path != "/":
            chunks.append((True, f"ls: cannot access '{name}': {MISSING}\n"))
            status = 2
        else:
            (folders if world.is_directory(path) and "d" not in options else files).append(name)
    chunks += [(False, line) for line in rows(ordered(files, directory), directory)]
    queue, first = sorted(folders, reverse="r" in options), not files
    titled = len(operands) > 1 or "R" in options
    while queue:
        name = queue.pop(0)
        path = place(directory, name)
        chunks.append((False, ("" if first else "\n") + (f"{name}:\n" if titled else "") + "".join(listing(path))))
        first = False
        if "R" in options:
            inside = [posixpath.join(name, child) for child in world.directory_entries(path)
                      if world.is_directory(posixpath.join(path, child)) and ("a" in options or "A" in options or not child.startswith("."))]
            queue = sorted(inside, reverse="r" in options) + queue
    return chunks, status


def _ends(world, directory, program, arguments, stdin):
    """head and tail: the first or last lines (or bytes) of each file, or of standard input."""
    arguments = [re.sub(r"^-(\d+)$", r"-n\1", word) for word in arguments[:1]] + arguments[1:]
    options, names, refused = _options(program, arguments, "qv", "nc", {"--lines": "n", "--bytes": "c", "--quiet": "q",
                                                                        "--silent": "q", "--verbose": "v"})
    if refused:
        return refused, 1
    amount = str(options.get("c", options.get("n", "10")))
    if not re.fullmatch(r"[-+]?\d+", amount):
        kind = "bytes" if "c" in options else "lines"
        return [(True, f"{program}: invalid number of {kind}: '{amount}'\n")], 1
    count, sign = int(amount.lstrip("+-")), amount[0] if amount[0] in "+-" else ""
    chunks, status = [], 0
    titled = ("v" in options or len(names) > 1) and "q" not in options
    for position, name in enumerate(names or ["-"]):
        text, reason = (stdin[0], "") if name == "-" else text_of(world, directory, name)
        if reason:
            wording = f"cannot open '{name}' for reading: {reason}" if reason == MISSING else f"error reading '{name}': {reason}"
            chunks.append((True, f"{program}: {wording}\n"))
            status = 1
            continue
        parts = list(text) if "c" in options else text.splitlines(keepends=True)
        if program == "head":
            kept = parts[:len(parts) - count] if sign == "-" else parts[:count]
        else:
            kept = parts[max(count - 1, 0):] if sign == "+" else parts[max(len(parts) - count, 0):] if count else []
        title = f"==> {'standard input' if name == '-' else name} <==\n" if titled else ""
        chunks.append((False, ("\n" if title and any(not error for error, _ in chunks) else "") + title + "".join(kept)))
    return chunks, status


def _pattern(pattern, options):
    """A grep pattern as a Python regular expression, from basic (the default), extended or fixed syntax."""
    if "F" in options:
        expression = "|".join(re.escape(line) for line in pattern.split("\n"))
    else:
        for name, members in _CLASSES.items():
            pattern = pattern.replace(name, members)
        if "E" not in options and "P" not in options:
            # In basic syntax the operators are written with a backslash and the bare characters stand for themselves.
            pattern = re.sub(r"\\([|(){}+?])|([|(){}+?])", lambda found: found[1] or "\\" + found[2], pattern)
        expression = "|".join(f"(?:{line})" for line in pattern.split("\n"))
    if "x" in options:
        expression = f"^(?:{expression})$"
    elif "w" in options:
        expression = rf"(?<!\w)(?:{expression})(?!\w)"
    return re.compile(expression, re.I if "i" in options else 0)


def _grep(world, directory, arguments, stdin):
    globs = ("--include=", "--exclude=", "--exclude-dir=")
    wanted = [word.split("=", 1)[1] for word in arguments if word.startswith("--include=")]
    unwanted = [word.split("=", 1)[1] for word in arguments if word.startswith(globs[1:])]
    plain = [word for word in arguments if not word.startswith(globs) and not re.fullmatch("--colou?r(=.*)?", word)]
    options, operands, refused = _options("grep", plain, "ivnclLrREFPwxohHqsI", "emABC", {
        "--ignore-case": "i", "--invert-match": "v", "--line-number": "n", "--count": "c", "--files-with-matches": "l",
        "--files-without-match": "L", "--recursive": "r", "--extended-regexp": "E", "--fixed-strings": "F",
        "--word-regexp": "w", "--line-regexp": "x", "--only-matching": "o", "--no-filename": "h", "--with-filename": "H",
        "--quiet": "q", "--no-messages": "s", "--regexp": "e", "--max-count": "m", "--after-context": "A",
        "--before-context": "B", "--context": "C"})
    if refused:
        return refused, 2
    if "e" not in options:
        if not operands:
            return [(True, "Usage: grep [OPTION]... PATTERNS [FILE]...\nTry 'grep --help' for more information.\n")], 2
        options["e"], operands = operands[0], operands[1:]
    try:
        expression = _pattern(options["e"], options)
    except re.error:
        return [(True, "grep: Unmatched [, [^, [:, [., or [=\n")], 2
    recursive = "r" in options or "R" in options
    sources, chunks, failed = [], [], False

    def walk(name, path):
        for child in world.directory_entries(path):
            inside, shown = posixpath.join(path, child), posixpath.join(name, child) if name else child
            if any(fnmatch.fnmatchcase(child, glob) for glob in unwanted):
                continue
            if world.is_directory(inside):
                walk(shown, inside)
            elif not wanted or any(fnmatch.fnmatchcase(child, glob) for glob in wanted):
                sources.append(shown)
    for name in operands or ([""] if recursive else ["-"]):
        if recursive and world.is_directory(place(directory, name or ".")):
            walk(name, place(directory, name or "."))
        else:
            sources.append(name)
    named = "h" not in options and ("H" in options or len(sources) > 1 or (recursive and (not operands or any(
        world.is_directory(place(directory, name)) for name in operands))))
    for letter, what in (("A", "context length"), ("B", "context length"), ("C", "context length"), ("m", "max count")):
        if letter in options and not str(options[letter]).isdigit():
            return [(True, f"grep: {options[letter]}: invalid {what} argument\n")], 2
    before, after = int(options.get("B", options.get("C", 0))), int(options.get("A", options.get("C", 0)))
    limit = int(options["m"]) if "m" in options else None
    any_match, printed = False, False
    for name in sources:
        text, reason = (stdin[0], "") if name == "-" else text_of(world, directory, name)
        shown = "(standard input)" if name == "-" else name
        if reason == "Input/output error":
            continue  # A file without modelled bytes holds nothing a search could find.
        if reason:
            failed = True
            if "s" not in options:
                chunks.append((True, f"grep: {name}: {reason}\n"))
            continue
        lines = text.splitlines()
        hits = [index for index, line in enumerate(lines) if bool(expression.search(line)) != ("v" in options)]
        hits = hits[:limit] if limit is not None else hits
        any_match = any_match or bool(hits)
        prefix = f"{shown}:" if named else ""
        if "q" in options:
            continue
        if "c" in options:
            chunks.append((False, f"{prefix}{len(hits)}\n"))
        elif "l" in options or "L" in options:
            if bool(hits) == ("l" in options):
                chunks.append((False, shown + "\n"))
        else:
            last = -1
            for index in hits:
                start = max(index - before, last + 1)
                if (before or after) and printed and start > last + 1:
                    chunks.append((False, "--\n"))
                for context in range(start, index):
                    chunks.append((False, (f"{shown}-" if named else "") + (f"{context + 1}-" if "n" in options else "") + lines[context] + "\n"))
                number = f"{index + 1}:" if "n" in options else ""
                found = [match[0] for match in expression.finditer(lines[index]) if match[0]] if "o" in options and "v" not in options else [lines[index]]
                chunks += [(False, f"{prefix}{number}{piece}\n") for piece in found]
                last, printed = index, True
                following = [later for later in range(index + 1, min(index + after, len(lines) - 1) + 1) if later not in hits]
                for context in following:
                    if context > last:
                        chunks.append((False, (f"{shown}-" if named else "") + (f"{context + 1}-" if "n" in options else "") + lines[context] + "\n"))
                        last = context
    return chunks, 2 if failed and not ("q" in options and any_match) else 0 if any_match else 1


# find's tests and actions: how many words follow each.
_FIND = {"-name": 1, "-iname": 1, "-path": 1, "-ipath": 1, "-wholename": 1, "-type": 1, "-maxdepth": 1, "-mindepth": 1,
         "-size": 1, "-mtime": 1, "-mmin": 1, "-newer": 1, "-empty": 0, "-print": 0, "-print0": 0, "-not": 0, "!": 0,
         "-a": 0, "-and": 0, "-o": 0, "-or": 0, "(": 0, ")": 0, "-true": 0, "-false": 0}


def _compare(amount, wanted):
    """find's numeric test: "+N" more than, "-N" less than, "N" exactly."""
    number = int(wanted.lstrip("+-"))
    return amount > number if wanted.startswith("+") else amount < number if wanted.startswith("-") else amount == number


def _find(world, directory, arguments):
    starts, at = [], 0
    while at < len(arguments) and not (arguments[at].startswith("-") and len(arguments[at]) > 1) and arguments[at] not in ("(", "!"):
        starts.append(arguments[at])
        at += 1
    words = arguments[at:]
    for position, word in enumerate(words):
        if word not in _FIND and (position == 0 or _FIND.get(words[position - 1], 0) == 0 or words[position - 1] not in _FIND):
            known = word.startswith("-") or word in ("(", ")", "!")
            return [(True, f"find: unknown predicate `{word}'\n" if known else f"find: paths must precede expression: `{word}'\n")], 1
    limits = {"-maxdepth": None, "-mindepth": 0}
    tokens, position, prints = [], 0, False
    while position < len(words):
        word = words[position]
        takes = _FIND[word]
        if position + takes >= len(words) + (0 if takes else 1):
            return [(True, f"find: missing argument to `{word}'\n")], 1
        value = words[position + 1] if takes else None
        position += 1 + takes
        if word in limits:
            if not value.isdigit():
                return [(True, f"find: Expected a positive decimal integer argument to {word}, but got '{value}'\n")], 1
            limits[word] = int(value)
        else:
            tokens.append((word, value))
            prints = prints or word in ("-print", "-print0")

    def test(word, value, path, shown):
        folderish, size, changed = _stat(world, path)
        name = posixpath.basename(shown.rstrip("/")) or shown
        if word in ("-name", "-iname"):
            return fnmatch.fnmatchcase(*((name.lower(), value.lower()) if word == "-iname" else (name, value)))
        if word in ("-path", "-ipath", "-wholename"):
            return fnmatch.fnmatchcase(*((shown.lower(), value.lower()) if word == "-ipath" else (shown, value)))
        if word == "-type":
            return (value == "d") == folderish if value in ("d", "f") else False
        if word == "-empty":
            return not world.directory_entries(path) if folderish else size == 0
        if word == "-size":
            unit = {"c": 1, "w": 2, "b": 512, "k": 1024, "M": 1024 ** 2, "G": 1024 ** 3}.get(value[-1:], 512)
            return _compare(-(-size // unit), value.rstrip("cwbkMG"))
        if word in ("-mtime", "-mmin"):
            age = (FIXTURE_NOW - changed).total_seconds()
            return _compare(int(age // 86400) if word == "-mtime" else -(-age // 60), value)
        if word == "-newer":
            return world.exists(place(directory, value)) and changed > _stat(world, place(directory, value))[2]
        return word != "-false"

    def judge(path, shown, out):
        """Evaluate the expression for one path: "or" of "and" of possibly negated tests, brackets nested."""
        cursor = 0

        def either():
            nonlocal cursor
            result = both()
            while cursor < len(tokens) and tokens[cursor][0] in ("-o", "-or"):
                cursor += 1
                later = both(skip=result)
                result = result or later
            return result

        def both(skip=False):
            nonlocal cursor
            result = True
            while cursor < len(tokens) and tokens[cursor][0] not in ("-o", "-or", ")"):
                if tokens[cursor][0] in ("-a", "-and"):
                    cursor += 1
                    continue
                result = one(skip or not result) and result
            return result

        def one(skip):
            nonlocal cursor
            word, value = tokens[cursor]
            cursor += 1
            if word in ("-not", "!"):
                return not one(skip)
            if word == "(":
                result = either() if not skip else (either(), False)[1]
                cursor += 1
                return result
            if word in ("-print", "-print0"):
                if not skip:
                    out.append(shown + ("\0" if word == "-print0" else "\n"))
                return True
            return test(word, value, path, shown)
        result = either()
        if result and not prints:
            out.append(shown + "\n")

    chunks, status = [], 0
    for start in starts or ["."]:
        top = place(directory, start)
        if not world.exists(top) and top != "/":
            chunks.append((True, f"find: '{start}': {MISSING}\n"))
            status = 1
            continue
        out = []

        def walk(path, shown, depth):
            if depth >= limits["-mindepth"]:
                judge(path, shown, out)
            if world.is_directory(path) and (limits["-maxdepth"] is None or depth < limits["-maxdepth"]):
                for child in world.directory_entries(path):
                    walk(posixpath.join(path, child), shown.rstrip("/") + "/" + child, depth + 1)
        try:
            walk(top, start, 0)
        except (ValueError, IndexError):
            return [(True, "find: invalid expression\n")], 1
        chunks.append((False, "".join(out)))
    return chunks, status


def run_program(world, directory, program, arguments, stdin):
    """What one of PROGRAMS writes, as (is error output, text) chunks in the order written, and its exit status."""
    arguments = [restore(word) for word in arguments]
    if program == "ls":
        return _ls(world, directory, arguments)
    if program in ("head", "tail"):
        return _ends(world, directory, program, arguments, stdin)
    if program == "grep":
        return _grep(world, directory, arguments, stdin)
    return _find(world, directory, arguments)
