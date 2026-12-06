"""The reading forms of programs: which programs only read, and with which arguments, for ``shell_reads``.

``ALWAYS`` names the programs none of whose options writes a file, changes a setting or starts another
program, so any arguments read. ``RULES`` gives every other recognised program a rule that is handed
the words after the program's name and says whether this use only reads. A rule names the options it
accepts (``shell_read_options``), so an option it does not name, a new one included, is not a read; the
comment beside a rule says which options of the program were left out and what they do. Programs with
a command word are accepted for the words that show state. The programs that report on the system
(services, logs, network, sound, packages) are in ``shell_read_system``, sed and awk in
``shell_read_scripts`` and git in ``shell_read_git``; their rules are part of ``RULES`` all the same.

A program that is in neither table is not a read: a shell, an interpreter, ``sudo``, ``xargs``, ``tee``.
Programs that read their options in a way of their own (find, less, tar, tree, xxd, xclip, qdbus) have a
rule that follows that way, word by word.

Not counted as a change: what a program keeps for itself while it reads (a cache, a history of
searches), and a well-known helper it starts to open what it was asked to read (gzip for ``tar -z``,
``rg -z`` and ``file -z``, ``pr`` for ``diff -l``). The lists were taken from each program's manual and
help text (GNU coreutils 9.12, util-linux, file 5.48, ripgrep 16, less 710, GNU tar 1.35, findutils
4.11, xxd 2026-06); ag, tree, yq and xsel were not installed where this was written and follow their
manuals.
"""

from __future__ import annotations

import re

from .shell_read_git import git_reads
from .shell_read_options import Word, only, parse, spec, value_at
from .shell_read_scripts import awk_reads, sed_reads
from .shell_read_system import SYSTEM_RULES

# Programs that only read whatever their arguments.
ALWAYS = frozenset("""
    cat tac nl ls dir grep egrep fgrep head tail wc cut tr column fold rev strings od hexdump echo true
    false pwd cd id whoami groups uname uptime cal df du free ps pidof top seq sleep stat which whereis
    type realpath readlink basename dirname printenv locale getent lsblk lscpu lsusb lspci lsmod lsof
    findmnt diff cmp comm md5sum sha1sum sha256sum sha512sum b2sum cksum jq more kreadconfig5
    kreadconfig6 lsattr nproc arch glxinfo clinfo fc-list fc-match
""".split())


def _test(arguments: list[Word]) -> bool:
    """bash's test and [. -v and -R look a variable up and, for an array element, work its index out as
    arithmetic, which runs a command substitution written in it."""
    return not any(word.loose or word in ("-v", "-R") or (word.startswith("-") and word.expands) for word in arguments)


# The file and string tests of [[ ]]. Absent: -v and -R (as in test), the number tests -eq, -ne, -lt, -le,
# -gt and -ge, which work both sides out as arithmetic, and =~, which leaves its match in a variable.
_CONDITIONS = frozenset("-a -b -c -d -e -f -g -h -k -p -r -s -t -u -w -x -G -L -N -O -S -n -z -o -nt -ot -ef".split())


def _conditional(arguments: list[Word]) -> bool:
    """bash's [[ ... ]] with tests from _CONDITIONS only, and whole: "&&", "||" and brackets inside it end the
    command for the line's reader, and what follows them would be read as a command of its own."""
    return bool(arguments) and arguments[-1] == "]]" and arguments[-1].fixed and not any(
        word in ("=~", "]]") or (word.startswith("-") and word not in _CONDITIONS) for word in arguments[:-1])


# find: how many words each test, action and option takes. -delete, -exec, -execdir, -ok, -okdir and the
# -fprint family are absent: they delete, start a program or write a file.
_FIND = {**dict.fromkeys("""
    -daystart -depth -d -follow -ignore_readdir_race -noignore_readdir_race -mount -noleaf -xdev -help --help
    -version --version -warn -nowarn -empty -executable -false -true -nogroup -nouser -readable -writable -print
    -print0 -ls -prune -quit -not -a -and -o -or -H -L -P
""".split(), 0), **dict.fromkeys("""
    -maxdepth -mindepth -regextype -files0-from -amin -anewer -atime -cmin -cnewer -ctime -context -fstype -gid
    -group -ilname -iname -inum -ipath -iregex -iwholename -links -lname -mmin -mtime -name -newer -path -perm
    -regex -samefile -size -type -uid -used -user -wholename -xtype -printf
""".split(), 1)}


def _find(arguments: list[Word]) -> bool:
    """find with tests and actions that only look. A test's value is whatever word follows it, so it is taken
    with it, even when it begins with "-"."""
    at = 0
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if word.loose:
            return False
        takes = _FIND.get(str(word)) if word.fixed else None
        if takes is None and word.fixed and re.fullmatch(r"-newer[aBcm][aBcmt]", word):
            takes = 1
        if takes is None and not (word.fixed and re.fullmatch(r"-O\d", word)):
            if word.startswith("-") and len(word) > 1:
                return False
            continue  # a place to search, or one of ( ) ! ,
        if takes:
            if not value_at(arguments, at):
                return False
            at += 1
    return True


_TAR_FLAGS = frozenset("--list --extract --get --to-stdout --gzip --gunzip --ungzip --bzip2 --xz --zstd --lzma --verbose "
                       "--wildcards --no-wildcards --ignore-case --no-ignore-case --anchored --no-anchored --help "
                       "--version".split())
_TAR_VALUED = {"--file": "f", "--directory": "C", "--exclude": ""}


def _tar(arguments: list[Word]) -> bool:
    """tar listing an archive (-t), or printing members to standard output (-x with -O). -I, --to-command and
    --checkpoint-action start a program, an archive named HOST:FILE goes through a remote shell, and any other
    extraction writes files. The words are taken in tar's order, each value with its option."""
    if any(word.loose or word.vanish or word.pattern for word in arguments):
        return False
    letters: list[str] = []
    archives: list[str] = []
    words = list(arguments)

    def take(letter: str) -> bool:
        """Give the next word to an option that takes one; False when there is none."""
        if not words:
            return False
        value = words.pop(0)
        if letter == "f":
            archives.append(value)
        return True
    if words and words[0].fixed and re.fullmatch(r"[A-Za-z]+", words[0]):  # the old form: "tar tzf archive"
        bundle = words.pop(0)
        letters += bundle
        if not all(take(letter) for letter in bundle if letter in "fC"):
            return False
    while words:
        word = words.pop(0)
        if word == "--":
            break
        if word.startswith("--"):
            name, joined, value = word.partition("=")
            if name in _TAR_VALUED and word.fixed:
                if joined:
                    archives += [value] if name == "--file" else []
                elif not take(_TAR_VALUED[name]):
                    return False
            elif not (word.fixed and word in _TAR_FLAGS):
                return False
            letters += {"--list": "t", "--extract": "x", "--get": "x", "--to-stdout": "O"}.get(name, "")
        elif word.startswith("-") and word != "-":
            if not word.fixed:
                return False
            cluster = word[1:]
            while cluster:
                letter, cluster = cluster[0], cluster[1:]
                letters.append(letter)
                if letter in "fC":  # the rest of the word is its value, or else the next word
                    if cluster:
                        archives += [cluster] if letter == "f" else []
                    elif not take(letter):
                        return False
                    break
    if not set(letters) <= set("txOzjJvfC") or any(":" in name for name in archives):
        return False
    return ("t" in letters) != ("x" in letters) and ("t" in letters or "O" in letters)


# xxd: the letters that take a value, with the rest of the long name after which the value is the next word.
_XXD_VALUED = {"c": ("ols",), "g": ("roupsize",), "o": ("ffset",), "s": ("kip", "eek"), "l": ("en",), "n": ("ame",), "R": ()}


def _xxd(arguments: list[Word]) -> bool:
    """xxd printing a dump. xxd knows an option by its first letter and stops at the first word that is none;
    whatever follows that word, an option's name included, is the file it writes. So the file to read must be
    the last word, and surely one word, and each option must take its value the way xxd does: "-s 4", "-seek 4"
    and "-skip 4" take the next word, "-s4" has it attached."""
    at = 0
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if word.loose or word.vanish:
            return False
        if word == "-" or not word.startswith("-"):
            return at == len(arguments) and not word.several
        if not word.fixed or word == "--":
            return False
        name = word[1:] if word.startswith("--") else str(word)  # xxd reads "--cols" as "-cols"
        letter, rest = name[1], name[2:]
        if letter in "abeupiCdrEvt" or (letter == "c" and rest.startswith("apitalize")):
            continue
        if letter not in _XXD_VALUED:
            return False
        if not rest or rest.startswith(_XXD_VALUED[letter] or ("\0",)):  # the value is the next word
            if not value_at(arguments, at):
                return False
            at += 1
    return True


_LESS_FLAGS = frozenset(
    "--quit-at-eof --QUIT-AT-EOF --force --quit-if-one-screen --hilite-search --HILITE-SEARCH --ignore-case "
    "--IGNORE-CASE --status-column --no-lessopen --long-prompt --LONG-PROMPT --line-numbers --LINE-NUMBERS --quiet "
    "--silent --QUIET --SILENT --raw-control-chars --RAW-CONTROL-CHARS --squeeze-blank-lines --chop-long-lines "
    "--underline-special --UNDERLINE-SPECIAL --version --hilite-unread --HILITE-UNREAD --no-init --tilde --mouse "
    "--incsearch --use-color --redraw-on-quit --file-size --follow-name --quit-on-intr".split())
_LESS_WORD = re.compile(r"-[aABcCdeEfFgGiIJKLmMnNqQrRsSuUVwWX~]+|-[bhjyz]\d+|-x\d+(?:,\d+)*|\+\d*[gGF]|\+\d+"
                        r"|--(?:buffers|max-back-scroll|max-forw-scroll|jump-target|window|shift|wheel-lines)=\d+"
                        r"|--tabs=\d+(?:,\d+)*|(?:-p|--pattern=|\+/)[^\x00-\x1f!|$\\]+")


def _less(arguments: list[Word]) -> bool:
    """less showing files. less reads its options itself: in one word a "$" or the letter after a number
    starts another option, -o and -O copy what is shown to a file, a lesskey file or text can name a program
    to run, and a "+" word holds commands, "!" and "|" among them. So a word is taken only whole, in one of
    the plain forms of _LESS_WORD, and the pattern of -p as written."""
    at = 0
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if word == "--" and word.fixed:
            return not any(rest.loose for rest in arguments[at:])
        if word.loose:
            return False
        if word == "-p" and word.fixed:
            if at >= len(arguments) or not arguments[at].fixed or not _LESS_WORD.fullmatch("-p" + arguments[at]):
                return False
            at += 1
        elif word.startswith(("-", "+")) and word != "-":
            if not (word.fixed and (word in _LESS_FLAGS or _LESS_WORD.fullmatch(word))):
                return False
    return True


_TREE_FLAGS = frozenset("--inodes --device --noreport --nolinks --dirsfirst --filesfirst --si --du --prune --ignore-case "
                        "--matchdirs --metafirst --gitignore --info --fromfile --fromtabfile --version --help".split())
_TREE_VALUED = frozenset("--filelimit --charset --timefmt --sort --gitfile --infofile --hintro --houtro".split())


def _tree(arguments: list[Word]) -> bool:
    """tree printing a listing. -o names a file to write it to, and -R writes one in every folder at the
    depth limit. A letter that takes a value takes the next word, and the letters after it in the same word
    are still options."""
    words = list(arguments)
    while words:
        word = words.pop(0)
        if word.loose:
            return False
        if word.startswith("--") and word.fixed:
            name, joined, _ = word.partition("=")
            if not (name in _TREE_VALUED if joined else name in _TREE_FLAGS):
                return False
        elif word.startswith("-") and len(word) > 1:
            level = re.fullmatch(r"-([A-Za-z]*)L\d+", word)  # "-L2": the depth attached
            letters = level[1] if level else word[1:]
            if not word.fixed or not set(letters) <= set("adlfxqNQpugshDFvtcUriASnCXJLPIHT"):
                return False
            for _ in [letter for letter in letters if letter in "LPIHT"]:
                if not value_at(words, 0):
                    return False
                words.pop(0)
    return True


def _xclip(arguments: list[Word]) -> bool:
    """xclip printing a selection (-o). Without -o it replaces the selection with what it reads."""
    prints, at = False, 0
    while at < len(arguments):
        word = arguments[at]
        at += 1
        if not word.fixed:
            return False
        if word in ("-selection", "-sel", "-t", "-target", "-d", "-display"):
            if not value_at(arguments, at):
                return False
            at += 1
        elif word in ("-o", "-out"):
            prints = True
        elif word not in ("-r", "-rmlastnl", "-quiet", "-silent", "-verbose", "-noutf8"):
            return False
    return prints


def _qdbus(arguments: list[Word]) -> bool:
    """qdbus listing services, the objects of a service or the members of an object. A third word names a
    method to call. --bus (--address in Qt 5) takes an address, which can name a program to start."""
    at = 0
    while at < len(arguments) and arguments[at].startswith("-"):
        if not arguments[at].fixed or arguments[at] not in ("--system", "--session", "--literal", "--help"):
            return False
        at += 1
    return len(arguments) - at <= 2 and not any(word.loose or word.several for word in arguments[at:])


def _blkid(arguments: list[Word]) -> bool:
    """blkid looking devices up. -g and a cache file other than /dev/null rewrite its cache."""
    found = parse(arguments, spec(
        "dDhiklpV c: H: L: n: o: O: s: S: t: u: U: --help --info --list-filesystems --list-one --no-encoding "
        "--no-part-details --probe --version --hint= --label= --match-tag= --match-token= --match-types= --offset= "
        "--output= --size= --usages= --uuid= --cache-file="))
    return found is not None and all(value == "/dev/null" for name in ("-c", "--cache-file")
                                     for value in found[0].get(name, []))


def _date(arguments: list[Word]) -> bool:
    """date printing the time. -s, or an operand that is not a "+FORMAT", sets the clock."""
    found = parse(arguments, spec("uR I? d: r: f: --utc --universal --rfc-email --debug --resolution --help --version "
                                  "--iso-8601? --date= --reference= --file= --rfc-3339="))
    return found is not None and all(word.startswith("+") for word in found[1])


# Programs that only read in the forms their rule accepts. A rule is given the words after the program.
RULES = {
    **SYSTEM_RULES,
    "awk": awk_reads, "gawk": awk_reads, "blkid": _blkid, "date": _date, "find": _find, "git": git_reads,
    "less": _less, "qdbus": _qdbus, "qdbus6": _qdbus, "sed": sed_reads, "tar": _tar, "test": _test, "[": _test,
    "[[": _conditional, "tree": _tree, "xclip": _xclip, "xxd": _xxd,
    # ag --pager starts a program. Its long options take a value only attached.
    "ag": only("isSwvlLcoQFnuUtaz0H A: B: C: G: g: m: --ignore-case --case-sensitive --smart-case --word-regexp "
               "--invert-match --files-with-matches --files-without-matches --count --only-matching --literal "
               "--fixed-strings --hidden --unrestricted --all-text --all-types --search-binary --search-zip --follow "
               "--nocolor --color --column --nogroup --group --noheading --heading --nobreak --break --numbers "
               "--nonumbers --stats --stats-only --vimgrep --null --print0 --silent --one-device --nopager "
               "--passthrough --filename --nofilename --list-file-types --version --help --print-long-lines "
               "--nomultiline --multiline --after== --before== --context== --file-search-regex== "
               "--filename-pattern== --max-count== --depth== --ignore== --ignore-dir== --path-to-ignore== "
               "--workers== --width=="),
    # "command -v NAME" says where a program is. Without -v or -V it runs NAME, which shell_reads looks through.
    "command": lambda arguments: len(arguments) > 1 and arguments[0].fixed and arguments[0] in ("-v", "-V") and not any(
        word.loose or word.vanish or word.startswith("-") for word in arguments[1:]),
    # dmesg -C, -c, -D, -E and -n clear the buffer or change what reaches the console.
    "dmesg": only("deHJkLpPrSTtuVwWxh l: f: F: K: s: --ctime --decode --follow --follow-new --force-prefix --help --human "
                  "--json --kernel --noescape --nopager --notime --raw --reltime --show-delta --syslog --userspace "
                  "--version --color? --buffer-size= --facility= --file= --kmsg-file= --level= --since= --time-format= "
                  "--until="),
    "env": only("", operands=0),  # "env" alone prints the environment; with arguments it runs a program
    # file -C compiles a magic file.
    "file": only("0bcdhikLlNnprsSvzZ e: f: F: m: P: --apple --brief --checking-printout --debug --dereference "
                 "--no-dereference --extension --help --keep-going --list --mime --mime-encoding --mime-type --no-buffer "
                 "--no-pad --no-sandbox --preserve-date --print0 --raw --special-files --uncompress "
                 "--uncompress-noreport --version --exclude= --exclude-quiet= --files-from= --magic-file= --parameter= "
                 "--separator="),
    # hostname NAME, -F and -b set the name.
    "hostname": only("adfisyAIVh --alias --aliases --all-fqdns --all-ip-addresses --domain --fqdn --long --ip-address "
                     "--ip-addresses --short --yp --nis --version --help --usage", operands=0),
    # kscreen-doctor's operands (output.NAME.disable) and -d change the displays.
    "kscreen-doctor": only("ojh --outputs --json --help --help-all --version", operands=0),
    # pgrep shares pkill's options; --signal is said to send one.
    "pgrep": lambda arguments: not any(word.loose or word.startswith("--si") for word in arguments),
    # bash's printf -v sets a variable, PATH among them, for the commands after it on the line.
    "printf": lambda arguments: not arguments or (not arguments[0].loose and not arguments[0].vanish and (
        (arguments[0] == "--" and arguments[0].fixed) or not arguments[0].startswith("-"))),
    # rg --pre and --hostname-bin start a program.
    "rg": only("iSswxvnNlLcoqHIFPUuzabp0hV. e: f: g: G: t: T: m: A: B: C: d: j: M: r: E: --ignore-case --smart-case "
               "--case-sensitive --word-regexp --line-regexp --invert-match --line-number --no-line-number "
               "--files-with-matches --files-without-match --count --count-matches --only-matching --quiet "
               "--with-filename --no-filename --fixed-strings --pcre2 --multiline --multiline-dotall --hidden "
               "--no-ignore --no-ignore-vcs --no-ignore-parent --no-ignore-global --no-ignore-dot --follow --text "
               "--binary --search-zip --files --heading --no-heading --column --no-column --vimgrep --json --null "
               "--null-data --trim --pretty --stats --no-messages --no-config --unrestricted --crlf --debug --trace "
               "--type-list --version --help --byte-offset --no-unicode --passthru --sort-files --one-file-system "
               "--line-buffered --block-buffered --glob-case-insensitive --no-require-git --include-zero "
               "--max-columns-preview --stop-on-nonmatch --regexp= --file= --glob= --glob-not= --iglob= --type= "
               "--type-not= --type-add= --type-clear= --max-count= --after-context= --before-context= --context= "
               "--max-depth= --threads= --max-columns= --max-filesize= --replace= --encoding= --color= --colors= "
               "--sort= --sortr= --path-separator= --context-separator= --ignore-file= --engine= --generate="),
    # sensors -s writes the limits its configuration sets.
    "sensors": only("Afhjnuv c: --allow-no-sensors --bus-list --fahrenheit --help --no-adapter --version --config-file="),
    # sort -o writes a file and --compress-program starts a program.
    "sort": only("bdfghiMnRrVcCmsuz k: t: S: T: --ignore-leading-blanks --dictionary-order --ignore-case "
                 "--general-numeric-sort --ignore-nonprinting --month-sort --human-numeric-sort --numeric-sort "
                 "--random-sort --reverse --version-sort --check? --merge --stable --unique --zero-terminated --debug "
                 "--help --version --key= --field-separator= --buffer-size= --temporary-directory= --parallel= "
                 "--batch-size= --sort= --random-source= --files0-from="),
    # uniq's second operand is the file it writes.
    "uniq": only("cdDiuz f: s: w: --count --repeated --unique --ignore-case --zero-terminated --all-repeated? --group? "
                 "--skip-fields= --skip-chars= --check-chars= --help --version", operands=1),
    # vulkaninfo --html, --json and -o write a file.
    "vulkaninfo": only("h --summary --text --show-all --show-formats --show-promoted-structs --show-tool-props "
                       "--show-video-props --help", operands=0),
    # wl-paste --watch starts a program at every change of the clipboard.
    "wl-paste": only("lpnvh t: s: --list-types --primary --no-newline --version --help --type= --seat=", operands=0),
    # Old versions of xdg-user-dir are a shell script that passes its argument to eval.
    "xdg-user-dir": lambda arguments: len(arguments) <= 1 and all(
        word.fixed and re.fullmatch(r"[A-Z]+", word) for word in arguments),
    # xsel prints a selection only when told to; otherwise it may replace it with what it reads.
    "xsel": only("obps --output --clipboard --primary --secondary --help --version", operands=0, needs=("-o", "--output")),
    # yq -i edits the file in place and -s writes one file for each result. Two programs have this name, so
    # no option is taken to use the next word.
    "yq": only("rnecjMCPNyYvV I? o? p? --raw-output --null-input --exit-status --compact-output --tojson --no-colors "
               "--colors --prettyPrint --no-doc --yaml-output --verbose --version --help --indent== --output-format== "
               "--input-format=="),
}
