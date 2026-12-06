"""The reading forms of the programs that report on the system, for ``shell_read_forms.RULES``.

Services and logs (systemctl, journalctl, loginctl, hostnamectl, timedatectl, busctl), the network
(nmcli, ip), sound (pactl, wpctl) and packages (pacman, flatpak). Each of these both shows and changes
the system, and a command word says which, so a rule here accepts the words that show and, around them,
only the options it names. ``SYSTEM_RULES`` maps each program to its rule, which is handed the words
after the program's name.

Three of them read their words in a way of their own, and their rule follows it: nmcli and ip take a
command by its first letters (``nmcli radio wifi o`` switches the radio on, ``ip link s`` sets), and
pacman's letters say both what to do and how. An option that reaches another machine (``-H``, ``-M``)
or names a message-bus address (``busctl --address``, which can name a program to start) is in no list.

Not counted as a change: a service the message bus starts when it is asked about, and the package lists
flatpak refreshes before it searches. The lists were taken from each program's help text (systemd 262,
NetworkManager 1.58, iproute2 7.3, pacman 7.1, flatpak 1.18, PulseAudio's pactl, WirePlumber's wpctl).
"""

from __future__ import annotations

import re

from .shell_read_options import Word, first, leading, parse, spec, value_at

_SYSTEMCTL = spec("ahlqr n: o: p: P: t: --user --system --global --all --full --quiet --reverse --recursive --no-pager "
                  "--no-legend --plain --failed --value --after --before --with-dependencies --show-types "
                  "--no-ask-password --no-warn --help --version --lines= --output= --property= --type= --state= --legend= "
                  "--timestamp=")
_SYSTEMCTL_READS = frozenset(
    "status show cat is-active is-enabled is-failed is-system-running list-units list-unit-files list-timers "
    "list-sockets list-dependencies list-jobs get-default show-environment list-automounts list-paths".split())


def systemctl_reads(arguments: list[Word]) -> bool:
    """systemctl asking about units; with no command it lists them. -H and -M reach another machine."""
    found = leading(arguments, _SYSTEMCTL)
    if found is None:
        return False
    rest = found[1]
    return not rest or (rest[0].fixed and rest[0] in _SYSTEMCTL_READS and parse(rest[1:], _SYSTEMCTL) is not None)


_JOURNAL = spec(
    "aefhklmNqrxWI c: D: F: g: i: M: o: p: S: t: T: u: U: n? b? --all --catalog --dmesg --fields --follow --header --help "
    "--list-boots --list-catalog --list-invocations --list-namespaces --merge --no-full --full --no-hostname --no-pager "
    "--no-tail --pager-end --quiet --reverse --show-cursor --system --user --utc --version --disk-usage --dump-catalog "
    "--truncate-newline --verify --after-cursor= --boot? --case-sensitive? --cursor= --directory= --exclude-identifier= "
    "--facility= --field= --file= --grep= --identifier= --invocation= --lines? --machine= --namespace= --output= "
    "--output-fields= --priority= --root= --since= --until= --unit= --user-unit= --verify-key=")


def journalctl_reads(arguments: list[Word]) -> bool:
    """journalctl reading entries. --vacuum-*, --rotate, --flush, --sync, --relinquish-var, --setup-keys,
    --update-catalog and --cursor-file change the journal or write a file."""
    words, previous = [], Word("")
    for word in arguments:  # "-n 50" and "-b -1": journalctl takes the number after these as their value
        if not (previous.fixed and previous in ("-n", "--lines", "-b", "--boot") and word.fixed
                and re.fullmatch(r"[-+]?\d+|all|[0-9a-f]{32}", word)):
            words.append(word)
        previous = word
    return parse(words, _JOURNAL) is not None


# nmcli: every command of each object, to tell a shortened word from the start of another command.
_NMCLI = spec("tpsvho m: c: f: g: e: w: --terse --pretty --show-secrets --version --help --overview --mode= --colors= "
              "--fields= --get-values= --escape= --wait=")
_NMCLI_OBJECTS = "general networking radio connection device agent monitor help"
_NMCLI_GENERAL = "status hostname permissions logging reload help"
_NMCLI_CONNECTION = "show up down add modify clone edit delete monitor reload load import export migrate help"
_NMCLI_DEVICE = "status show set connect reapply modify disconnect delete monitor wifi lldp up down checkpoint help"


def _short(word: Word, wanted: str, among: str) -> bool:
    """Whether nmcli takes the word as one of ``wanted``. It takes the first name on its list that begins with
    the word; the order of that list is not relied on, so the word may begin no name outside ``wanted``."""
    names = wanted.split()
    return word.fixed and any(name.startswith(word) for name in names) and not any(
        name.startswith(word) for name in among.split() if name not in names)


def nmcli_reads(arguments: list[Word]) -> bool:
    """nmcli showing state: the status and show commands of each object, and its monitors."""
    found = leading(arguments, _NMCLI)
    if found is None or any(word.loose or word.vanish for word in found[1]):
        return False
    rest = found[1]
    if not rest or _short(rest[0], "monitor help", _NMCLI_OBJECTS):
        return True
    thing, command, more = rest[0], rest[1] if len(rest) > 1 else None, rest[2:]
    if _short(thing, "general", _NMCLI_OBJECTS):
        return command is None or _short(command, "status permissions help", _NMCLI_GENERAL) or (
            _short(command, "hostname logging", _NMCLI_GENERAL) and not more)  # with a word more they set it
    if _short(thing, "networking", _NMCLI_OBJECTS):
        return command is None or _short(command, "connectivity help", "on off connectivity help")
    if _short(thing, "radio", _NMCLI_OBJECTS):  # a word after the kind of radio switches it, "o" for "on" included
        return not more and (command is None or _short(command, "all wifi wwan help", "all wifi wwan help on off"))
    if _short(thing, "connection", _NMCLI_OBJECTS):
        return command is None or _short(command, "show help", _NMCLI_CONNECTION)
    if _short(thing, "device", _NMCLI_OBJECTS):
        if command is not None and _short(command, "wifi", _NMCLI_DEVICE):
            return not more or _short(more[0], "list help", "list connect hotspot rescan show-password help")
        return command is None or _short(command, "status show lldp monitor help", _NMCLI_DEVICE)
    return False


_IP_FLAGS = frozenset("-4 -6 -0 -B -M -s -stats -statistics -d -details -h -human -human-readable -j -json -p -pretty -o "
                      "-oneline -r -resolve -t -timestamp -ts -tshort -br -brief -c -color -a -all -iec -N -Numeric -V "
                      "-Version".split())
_IP_SHOWS = frozenset(["", "show", "sho", "sh", "list", "lis", "li", "lst", "ls", "get", "help"])


def ip_reads(arguments: list[Word]) -> bool:
    """ip showing addresses, links, routes and the like. -batch runs commands from a file. ip takes a command
    by its first letters and the first match on its list: "s" is "show" for some objects and "set" for others."""
    words = list(arguments)
    while words and words[0].startswith("-"):
        if not words[0].fixed:
            return False
        name = words[0][1:] if words[0].startswith("--") else str(words[0])  # ip reads "--brief" as "-brief"
        if name in ("-f", "-family", "-n", "-netns", "-l", "-loops", "-rc", "-rcvbuf"):
            if not value_at(words, 1):
                return False
            words = words[2:]
        elif name in _IP_FLAGS or re.fullmatch(r"-c(?:olor)?=\w+", name):
            words = words[1:]
        else:
            return False
    if any(word.loose for word in words) or not all(word.fixed for word in words[:2]):
        return False
    thing, command = (words[0] if words else ""), (words[1] if len(words) > 1 else "")
    if len(thing) > 1 and "monitor".startswith(thing):
        return True
    if command == "s":
        return bool(thing) and any(name.startswith(thing) for name in ("address", "route", "rule", "neighbor", "neighbour"))
    return command in _IP_SHOWS


_PACMAN_OPERATIONS = {"--database": "D", "--files": "F", "--query": "Q", "--remove": "R", "--sync": "S", "--deptest": "T",
                      "--upgrade": "U", "--version": "V"}
# pacman's operations that only look -> the letters and the long options each may have.
_PACMAN = {
    "Q": ("bcdegiklmnopqrstuv", "--changelog --deps --explicit --groups --info --check --list --foreign --native --owns "
                               "--file --quiet --search --unrequired --upgrades --verbose --color --dbonly --dbpath --root"),
    "S": ("silgpq", "--search --info --list --groups --print --print-format --quiet --color"),
    "F": ("lxqv", "--list --regex --quiet --verbose --machinereadable --color"),
    "T": ("v", "--verbose --color"),
    "V": ("", ""),
}


def pacman_reads(arguments: list[Word]) -> bool:
    """pacman asking: the local database (-Q), the file database (-F) without a refresh, a dependency test
    (-T), and the sync database (-S) only to search, describe, list or print, never with -y, -u, -c or -w."""
    letters, long = "", set()
    for word in arguments:
        if word.loose or (word.startswith("-") and not word.fixed):
            return False
        if word.startswith("--"):
            long.add(word.partition("=")[0])
        elif word.startswith("-") and word != "-":
            letters += word[1:]
    operations = {letter for letter in letters if letter.isupper()} | {_PACMAN_OPERATIONS[name] for name in long
                                                                       if name in _PACMAN_OPERATIONS}
    long -= set(_PACMAN_OPERATIONS)
    if len(operations) != 1 or not operations <= set(_PACMAN):
        return False
    operation = operations.pop()
    allowed, allowed_long = _PACMAN[operation]
    modifiers = {letter for letter in letters if not letter.isupper()}
    if not modifiers <= set(allowed) or not long <= set(allowed_long.split()):
        return False
    return operation != "S" or bool(modifiers & set("silgp") or long & {"--search", "--info", "--list", "--groups", "--print"})


def _operands(text: str, *accepted: list[str]):
    """A rule: only the options of ``text``, and operands that are exactly one of the ``accepted`` lists."""
    options = spec(text)

    def rule(arguments: list[Word]) -> bool:
        found = parse(arguments, options)
        return found is not None and all(word.fixed for word in found[1]) and found[1] in accepted
    return rule


_SYSTEMD = "h --help --version --no-pager --no-ask-password"  # options the systemd tools below share
_FLATPAK = ("hudajrcosmMelv --help --user --system --show-details --runtime --app --all --json --show-ref --show-commit "
            "--show-origin --show-size --show-metadata --show-runtime --show-sdk --show-permissions --show-extensions "
            "--show-location --verbose --ostree-verbose --show-disabled --updates --cached --sideloaded --reverse "
            "--version --default-arch --supported-arches --gl-drivers --installations --installation= --arch= "
            "--app-runtime= --columns= --file-access= --since= --until=")
SYSTEM_RULES = {
    "ip": ip_reads, "journalctl": journalctl_reads, "nmcli": nmcli_reads, "pacman": pacman_reads,
    "systemctl": systemctl_reads,
    # busctl call, set-property and emit act on a service; --address can name a program to start.
    "busctl": first("list status tree introspect get-property", "lqj --system --user --full --verbose --unique --acquired "
                    "--activatable --show-machine --xml-interface --list --quiet --no-legend --json= --timeout= --match= "
                    "--size= " + _SYSTEMD, none=True),
    "flatpak": first("list info search remotes remote-ls history ps", _FLATPAK, none=True),
    # A name after hostname, icon-name, chassis, deployment or location sets it.
    "hostnamectl": _operands("j --static --transient --pretty --json= " + _SYSTEMD, [], ["status"], ["hostname"],
                             ["icon-name"], ["chassis"], ["deployment"], ["location"]),
    "loginctl": first("list-sessions session-status show-session list-users user-status show-user list-seats seat-status "
                      "show-seat", "alj n: o: p: P: --all --full --value --no-legend --lines= --output= --property= --json= "
                      + _SYSTEMD, none=True),
    "pactl": first("stat info list get-default-sink get-default-source get-sink-volume get-source-volume get-sink-mute "
                   "get-source-mute", "h f: s: n: --help --version --format= --server= --client-name="),
    "timedatectl": _operands("a p: P: --all --value --monitor --property= " + _SYSTEMD, [], ["status"], ["show"],
                             ["list-timezones"], ["timesync-status"], ["show-timesync"]),
    "wpctl": first("status get-volume inspect list get-profile get-route", "hknra --help --nick --name --referenced "
                   "--associated"),
}
