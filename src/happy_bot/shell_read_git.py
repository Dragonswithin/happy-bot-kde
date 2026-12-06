"""The forms of git that only read, for ``shell_reads``.

``git_reads`` is git's rule in ``shell_read_forms.RULES``. In front of the subcommand only options that
choose the repository or the use of the pager are accepted, and ``-c name=value`` only for a few
settings that shape output: any other setting can name a program for git to start (a pager, an external
diff, an alias). The subcommand must be one that looks: ``status``, ``log``, ``show``, ``diff``,
``blame``, ``grep``, ``shortlog``, ``rev-list``, ``cat-file`` and the listing forms of ``branch``,
``tag``, ``remote``, ``stash``, ``reflog`` and ``config``, each with the options its description names
(``_WALK`` for walking commits, ``_DIFF`` for shaping a diff, taken from git's own usage text), or one of
``_ALWAYS``, which have no option that writes or starts a program.

Left out on purpose: ``--output`` (git creates the file as soon as it reads the option, in every
subcommand that walks commits), ``--ext-diff`` and ``--textconv`` (ask for the programs the
repository's configuration names), ``--show-signature`` (starts gpg), ``-O`` of grep (opens a pager),
``remote show`` without ``-n`` (asks the remote, through whatever program its address names), and every
form that creates, renames or deletes. Most long options are accepted only with their value attached
("--format=%h"): git reads some of them that way only, and one taken here as "option and value" when git
takes it as a lone option would hide the word after it. Those known to take the next word are listed so.

git still does things no option asks for: it may refresh its index file while reporting status, and it
starts the pager, a diff or text-conversion driver or a file-system monitor that the user's or the
repository's own configuration names. This module does not read configuration.
"""

from __future__ import annotations

import re

from .shell_read_options import Word, leading, only, parse, spec

# Options git takes in front of the subcommand. "-c name=value" is looked at in git_reads.
_GLOBAL = spec("pP C: c: --paginate --no-pager --no-optional-locks --literal-pathspecs --glob-pathspecs "
               "--noglob-pathspecs --icase-pathspecs --no-replace-objects --bare --version --git-dir== --work-tree== "
               "--namespace==")
_SAFE_SETTING = re.compile(r"(?:color\.[\w.]+|core\.quotepath|core\.abbrev|advice\.\w+)=[\w.-]*", re.I)
# Options of the commit walk (log, show, reflog, shortlog, rev-list, stash list). "#" is "-5".
_WALK = spec("""
    giFEPrtmc # n: --all --branches? --tags? --remotes? --not --stdin --no-walk? --do-walk --reflog --walk-reflogs
    --merge --boundary --all-match --invert-grep --regexp-ignore-case --basic-regexp --extended-regexp
    --fixed-strings --perl-regexp --remove-empty --merges --no-merges --no-min-parents --no-max-parents
    --first-parent --exclude-first-parent-only --full-history --dense --sparse --simplify-merges
    --simplify-by-decoration --ancestry-path? --show-pulls --bisect --cherry-mark --cherry-pick --left-only
    --right-only --cherry --date-order --author-date-order --topo-order --reverse --parents --children --left-right
    --graph --show-linear-break? --oneline --pretty? --abbrev-commit --no-abbrev-commit --expand-tabs?
    --no-expand-tabs --notes? --no-notes --relative-date --source --no-source --log-size --count --header --timestamp
    --objects --unpacked --[no-]decorate? --clear-decorations --[no-]mailmap --[no-]use-mailmap --full-diff
    --no-diff-merges --combined-all-paths --remerge-diff --cc --dd --[no-]quiet
    --since= --after= --until= --before= --author= --committer= --grep= --max-count= --skip= --date=
    --format== --glob== --exclude== --grep-reflog== --encoding== --min-parents== --max-parents== --diff-merges==
    --[no-]decorate-refs== --[no-]decorate-refs-exclude==
""")
# Options that shape a diff (diff, show, log -p, stash show).
_DIFF = spec("""
    pusWzDwbaRq U? X? B? M? C? l? S: G: O: I: --patch --no-patch --[no-]function-context --raw --patch-with-raw
    --patch-with-stat --numstat --shortstat --cumulative --check --summary --name-only --name-status
    --[no-]compact-summary --binary --[no-]full-index --no-prefix --default-prefix --irreversible-delete
    --[no-]find-copies-harder --no-renames --[no-]rename-empty --[no-]follow --minimal --ignore-all-space
    --ignore-space-change --ignore-space-at-eol --ignore-cr-at-eol --ignore-blank-lines --[no-]indent-heuristic
    --patience --histogram --[no-]text --[no-]exit-code --[no-]quiet --no-ext-diff --no-textconv
    --ita-invisible-in-index --ita-visible-in-index --pickaxe-all --pickaxe-regex --cached --staged --merge-base
    --no-index --unified? --dirstat? --dirstat-by-file? --stat? --[no-]color? --[no-]abbrev? --break-rewrites?
    --find-renames? --find-copies? --word-diff? --color-words? --[no-]color-moved? --[no-]relative?
    --ignore-submodules? --submodule? --stat-width== --stat-name-width== --stat-graph-width== --stat-count==
    --ws-error-highlight== --src-prefix== --dst-prefix== --line-prefix== --inter-hunk-context==
    --output-indicator-new== --output-indicator-old== --output-indicator-context== --ignore-matching-lines==
    --diff-algorithm== --anchored== --word-diff-regex== --[no-]color-moved-ws== --rotate-to== --skip-to==
    --find-object== --diff-filter== --max-depth==
""")
_LOG = {**_DIFF, **_WALK, **spec("L:")}  # -L (a line range) belongs to log and show, not to rev-list
# What "git branch" and "git tag" take when they list. --contains and its like take the next word if there is one.
_LISTING = ("li --list --[no-]ignore-case --[no-]omit-empty --[no-]color? --[no-]column? --sort= --format= --points-at= "
            "--contains+ --no-contains+ --merged+ --no-merged+")
_BRANCHES = spec(_LISTING + " avqr --all --remotes --[no-]verbose --[no-]quiet --[no-]show-current --[no-]abbrev?")
_TAGS = spec(_LISTING + " n?")
_CONFIG = spec("lz f: --list --get --get-all --get-regexp --all --regexp --fixed-value --global --local --system --worktree "
               "--name-only --show-names --show-origin --show-scope --null --[no-]includes --bool --int --bool-or-int "
               "--path --expiry-date --file== --type== --default== --value== --url==")
_FORMS = {
    "status": only("sbvz u? M? --[no-]short --[no-]branch --[no-]long --[no-]verbose --[no-]show-stash --[no-]ahead-behind "
                   "--[no-]renames --[no-]null --[no-]porcelain? --[no-]ignored? --[no-]untracked-files? "
                   "--[no-]ignore-submodules? --[no-]column? --find-renames?"),
    "log": only(_LOG), "show": only(_LOG), "diff": only(_DIFF), "rev-list": only(_WALK),
    # In shortlog -n, -s, -e and -c are its own flags; in a walk -n takes a number.
    "shortlog": only({**_WALK, **spec("nsec w? --[no-]numbered --[no-]summary --[no-]email --[no-]committer --group==")}),
    "blame": only("bcefnlpstw L: S: C? M? --[no-]incremental --[no-]root --[no-]show-stats --[no-]progress "
                  "--[no-]score-debug --[no-]show-name --[no-]show-number --[no-]porcelain --[no-]line-porcelain "
                  "--[no-]show-email --[no-]color-lines --[no-]color-by-age --minimal --reverse --first-parent "
                  "--[no-]abbrev? --diff-algorithm== --[no-]ignore-rev== --[no-]ignore-revs-file== --[no-]contents== "
                  "--since== --encoding== --date=="),
    "grep": only("aIiwvhHEGPFnlLoczpWqr # A: B: C: e: f: m: --[no-]cached --no-index --index --[no-]untracked "
                 "--[no-]exclude-standard --[no-]recurse-submodules --[no-]invert-match --[no-]ignore-case "
                 "--[no-]word-regexp --[no-]text --no-textconv --[no-]recursive --[no-]extended-regexp "
                 "--[no-]basic-regexp --[no-]perl-regexp --[no-]fixed-strings --[no-]line-number --[no-]column "
                 "--[no-]full-name --[no-]files-with-matches --[no-]name-only --[no-]files-without-match --[no-]null "
                 "--[no-]only-matching --[no-]count --[no-]break --[no-]heading --[no-]show-function "
                 "--[no-]function-context --[no-]quiet --[no-]all-match --and --or --not --[no-]color? --max-depth== "
                 "--[no-]context== --before-context== --after-context== --[no-]threads== --[no-]max-count=="),
    "cat-file": only("eptsZ --[no-]use-mailmap --[no-]mailmap --[no-]buffer --[no-]follow-symlinks --[no-]unordered "
                     "--batch-all-objects --batch? --batch-check? --batch-command?"),
}
# Subcommands with no option that writes or starts a program: any arguments read.
_ALWAYS = frozenset("rev-parse ls-files ls-tree describe merge-base name-rev show-ref for-each-ref count-objects "
                    "check-ignore version".split())


def _lists(arguments: list[Word], options: dict[str, str]) -> bool:
    """git branch and git tag only list: with a name and no --list they create one."""
    found = parse(arguments, options)
    return found is not None and (not found[1] or any(name in found[0] for name in ("-l", "--list")))


def _config(arguments: list[Word]) -> bool:
    """git config asking for settings. A name with a value sets it, and "edit" starts an editor."""
    found = parse(arguments, _CONFIG)
    if found is None or any(word.several for word in found[1]):
        return False
    options, operands = found
    if operands[:1] in (["get"], ["list"]) and operands[0].fixed:
        return len(operands) <= 2
    if operands[:1] and (not operands[0].fixed or operands[0] in ("set", "unset", "edit", "rename-section", "remove-section")):
        return False
    asks = any(name in options for name in ("--get", "--get-all", "--get-regexp", "-l", "--list"))
    return len(operands) <= 2 if asks else len(operands) == 1


def git_reads(arguments: list[Word]) -> bool:
    """Whether the words after "git" make a command that only reads (see the module's header)."""
    found = leading(arguments, _GLOBAL)
    if found is None:
        return False
    options, rest = found
    if not all(_SAFE_SETTING.fullmatch(setting) for setting in options.get("-c", [])):
        return False  # -c can name a program to run: a pager, an external diff, an alias
    if not rest:
        return True
    command, rest = rest[0], rest[1:]
    if not command.fixed:
        return False
    if command in _ALWAYS:
        return True
    if command in _FORMS:
        return _FORMS[command](rest)
    if command == "branch":
        return _lists(rest, _BRANCHES)
    if command == "tag":
        return _lists(rest, _TAGS)
    if command == "config":
        return _config(rest)
    known = rest[:1] and rest[0].fixed  # the word after the subcommand can be read
    if command == "reflog":
        if known and rest[0] in ("expire", "delete", "drop"):
            return False
        if known and rest[0] in ("list", "exists"):
            return only("")(rest[1:])
        return only(_LOG)(rest[1:] if known and rest[0] == "show" else rest)
    if command == "stash" and known:
        if rest[0] == "list":
            return only(_LOG)(rest[1:])
        return rest[0] == "show" and only({**_DIFF, **spec("u --[no-]include-untracked --only-untracked")})(rest[1:])
    if command == "remote":
        if known and rest[0] == "show":
            return only("n", needs=("-n",))(rest[1:])
        if known and rest[0] == "get-url":
            return only("--push --all")(rest[1:])
        return only("v --verbose", operands=0)(rest)
    return False
