"""Tests for the rule that tells which shell command lines only read (``happy_bot.shell_reads``).

``reads`` lets a command run unasked for a user who approves every change, so every case here names a
way a line can look like a read and not be one, or be one and not look it. The cases that go through
``classify_command`` are in ``tests/test_shell_risk.py``; here the reader of the line, the option
descriptions and the rules of single programs are held to their own contracts. Each "not a read" line
was run against the real program in a sandbox when the rule was written (it changed a file or started
a program) or is refused because the rule cannot tell; nothing is run here.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)

from happy_bot.shell_read_forms import ALWAYS, RULES  # noqa: E402
from happy_bot.shell_read_options import Word, leading, parse, spec  # noqa: E402
from happy_bot.shell_read_scripts import sed_runs  # noqa: E402
from happy_bot.shell_reads import reads  # noqa: E402

# Program -> (command lines that only read, command lines that do not).
PROGRAMS = {
    "find": (["find . -name '*.txt' -type f", "find ~ -maxdepth 2 -size -10k -mtime -7 -print", "find . -name -delete",
              r"find . \( -name a -o -name b \) -print0", "find . -newermt 2026-01-01 -printf '%p\n'", "find $HOME -empty"],
             ["find . -delete", "find . -exec rm {} ;", "find . -ok rm {} ;", "find . -fprint out", "find . -fls out",
              "find . -empty -delete", "find . -unknown", "find * -name x", "find . -name $nothing -delete"]),
    "sed": (["sed -n 5p f", "sed -n '/a/,/b/p' f", "sed 's|/usr|/opt|;s/x/y/2g' f", "sed -n '$=' f", "sed '/x/{p;q}' f",
             "sed -ne 3p f", "sed --expression=p -n f", "sed -n '\\,a,p' f", "sed 2q f", "sed 'a text; w out' f"],
            ["sed -i s/a/b/ f", "sed --in-place=.bak s/a/b/ f", "sed 'w out' f", "sed -n '/x/w out' f", "sed 's/a/b/w out' f",
             "sed -f script f", "sed 1e\\ date f", "sed 's/a/b/e' f", "sed e f", "sed -nes/a/b/w\\ out p f", "sed -n 'b x w out' f",
             "sed -n \"$script\" f", "sed -n $p 'w out' f", "sed -n 's/a/b' f", "sed -n 'k' f", "sed --debug-all p f"]),
    "awk": (["awk '{print $1}' f", "awk -F: -v n=3 'NR<=n {print $1}' /etc/passwd", "awk '$3 > 100 {print $1}' f",
             "awk '/a|b/ && !/c/' f", "awk '{ print ($3 - $2) / 2 }' f", "awk '{ printf(\"%d\\n\", $1 > 2) }' f",
             "awk '/[0-9]+/ {n++} END {print n/NR}' f", "awk 'BEGIN { print \"a > b | c\" }'", "awk -e '{print}' f"],
            ["awk '{print > \"out\"}' f", "awk '{print >> \"out\"}' f", "awk '{print | \"sh\"}' f", "awk 'BEGIN{system(\"date\")}'",
             "awk '\"date\" | getline' f", "awk -f prog f", "awk -i inplace '{print}' f", "awk -v x=1 -o '{print}' f",
             "awk '{ print $1,\n $2 > \"out\" }' f", "awk '/\"/ { print > \"out\" } /\"/' f", "awk 'if (x) /\"/ ; print > \"o\" ; /\"/'",
             "awk '{ x = getline / 2 ; print > \"out\" ; y = 1 / 2 }' f", "awk '/[/\"]/ { print > \"out\" } /[\"]/' f",
             "awk 'BEGIN { f = \"system\"; @f(\"date\") }'", "awk -e '{print' -e '> \"out\"}' f", "awk $nothing '{print > \"out\"}' f",
             "awk \"$program\" f", "awk '{ print \\\n > \"out\" }' f"]),
    "git": (["git status", "git --no-pager log --oneline -5 --since yesterday", "git log -n 3 --format=%h -- src",
             "git show --stat HEAD~1", "git diff --cached -- f", "git log @{upstream}..HEAD", "git show stash@{0}", "git branch",
             "git branch -a --contains HEAD", "git branch --list 'feature/*'", "git tag -l 'v*'", "git remote -v",
             "git remote get-url origin", "git remote show -n origin", "git stash list", "git config --get user.name",
             "git config user.name", "git config list", "git reflog show --date=iso", "git rev-list --count HEAD",
             "git shortlog -sn HEAD", "git cat-file -p HEAD", "git -c color.ui=never grep -n -e x -- src", "git describe --tags"],
            ["git diff --output=x", "git rev-list --output=x HEAD", "git log --format --output=x", "git log -n -5 --output=x",
             "git log --ext-diff", "git log -p --textconv", "git log --show-signature", "git -c core.pager=sh log",
             "git -c alias.x=!sh x", "git --exec-path=. status", "git branch new", "git branch -d old", "git branch --no-sort new",
             "git branch --unset-upstream", "git tag v1", "git tag -v v1", "git remote add o url", "git remote show origin",
             "git stash", "git stash pop", "git config user.name Zed", "git config edit", "git config --unset x.y",
             "git reflog expire --all", "git reflog delete HEAD@{1}", "git shortlog -n --output=x", "git grep -O x",
             "git cat-file --textc HEAD:f", "git $nothing status", "git commit -m x", "git help log", "git log $(cat revs)"]),
    "tar": (["tar -tf a.tar", "tar tzf a.tar.gz", "tar -tvf a.tar --wildcards '*.txt'", "tar -xOf a.tar member",
             "tar --extract --to-stdout --file=a.tar member", "tar -t -f a.tar -C /tmp", "tar --exclude x -tf a.tar"],
            ["tar -xf a.tar", "tar -cf a.tar x", "tar --exclude -O -xf a.tar", "tar -xf a.tar -C -O", "tar -tf a.tar --to-command=sh",
             "tar -I sh -tf a.tar", "tar -tf host:a.tar", "tar -tvf a.tar --index-file=out", "tar xfC a.tar /tmp"]),
    "less": (["less f", "less -N +G f", "less -p pattern f", "less -S --chop-long-lines -x4 f", "less +/needle f"],
             ["less -o out f", "less -Px$o out f", "less -b100o out f", "less '+!date' f", "less '+/a\n!date\n' f",
              "less -k keys f", "less --lesskey-src=keys f", "less --log=out f", "less -p 'a$oout' f"]),
    "nmcli": (["nmcli", "nmcli -t device status", "nmcli dev show wlan0", "nmcli -f SSID device wifi list", "nmcli c show --active",
               "nmcli general hostname", "nmcli radio wifi", "nmcli networking connectivity", "nmcli monitor"],
              ["nmcli radio wifi off", "nmcli radio wifi o", "nmcli -t connection delete Home", "nmcli c up Home",
               "nmcli general hostname new", "nmcli general reload", "nmcli device set wlan0 managed no", "nmcli d s",
               "nmcli device wifi connect X", "nmcli networking off", "nmcli -a c show", "nmcli agent"]),
    "ip": (["ip a", "ip -4 addr show dev eth0", "ip --brief link", "ip r s", "ip route get 1.1.1.1", "ip -s -s neigh ls",
            "ip monitor all", "ip -j -p addr"],
           ["ip link s eth0 down", "ip -b file", "ip -batch file", "ip --batch file", "ip m add 01:00:5e:00:00:01 dev eth0",
            "ip link set eth0 down", "ip netns exec ns sh", "ip a flush dev eth0", "ip -force route del default"]),
    "pacman": (["pacman -Q", "pacman -Qi vlc", "pacman -Qu --dbonly", "pacman -Ss vlc", "pacman -Sii vlc", "pacman -Sl core",
                "pacman -F file", "pacman -Fl vlc", "pacman --query --info vlc", "pacman -T vlc"],
               ["pacman -S vlc", "pacman -Sc", "pacman -Sy", "pacman -Syi vlc", "pacman -Sw vlc", "pacman -Fy", "pacman -Rns vlc",
                "pacman -Qi vlc -S vlc", "pacman -Sbs", "pacman -U f.pkg", "pacman -Dk", "pacman -QL vlc", "pacman -Q --sync"]),
    "systemd": (["systemctl status x", "systemctl --user --failed", "systemctl list-units --type=service --state running",
                 "systemctl show -p MainPID --value x", "journalctl -u x -n 50", "journalctl -b -1 -p err", "journalctl -fu x",
                 "loginctl show-session 2 -p Type", "hostnamectl hostname", "timedatectl show", "busctl --user tree org.x"],
                ["systemctl restart x", "systemctl -H host status x", "systemctl edit x", "systemctl status x --kill-whom=all",
                 "journalctl --rotate", "journalctl --cursor-file=c", "journalctl -n -5 --rotate", "loginctl lock-session",
                 "loginctl -H h list-sessions", "hostnamectl hostname new", "timedatectl set-ntp true",
                 "busctl call org.x /x org.x M", "busctl --address=unixexec:path=/tmp/x list"]),
    "test": (["test -f x", "[ -d x ]", "[ \"$HOME\" = /root ]", "[ 3 -eq 3 ]", "[[ -f x ]]", "[[ $x == y* ]]", "[[ ! -d x ]]"],
             ["test -v 'a[$(date)]'", "[ -v 'a[$(date)]' ]", "[[ -v x ]]", "[[ 'a[$(date)]' -eq 0 ]]", "[[ a =~ b ]]",
              "[[ a && echo -eq 'x[$(date)]' ]]", "[[ -f x", "test $(echo -v) x"]),
    "others": (["xxd f", "xxd -l 16 -c 8 f", "xxd -r f", "uniq -c f", "sort -u f", "date -d \"$(stat -c %y f)\" +%s",
                "printf '%s\n' \"$HOME\"", "command -v ls cat", "xclip -selection clipboard -o", "wl-paste -t text/plain",
                "xdg-user-dir DOWNLOAD", "qdbus6 --system org.x /x", "kscreen-doctor -o", "tree -a -L 2 src", "yq -o=json . f",
                "rg -n -e pattern -g '*.py' src", "file -b -- *", "blkid -c /dev/null", "pgrep -af bash"],
               ["xxd f out", "xxd f -u", "xxd $HOME/f", "xxd -skip -s f out", "xxd -g ./* 2", "uniq f out", "uniq -- $(ls)", "sort -o out f", "date -s now",
                "printf -v X y", "printf $(echo -v X) y", "command ls > out", "xclip f", "xclip -selection -o",
                "wl-paste -w cat", "xdg-user-dir 'A_DIR:-}; date; echo ${B'", "qdbus6 org.x /x M", "kscreen-doctor -d off",
                "tree -Lo 2 out", "tree -R -L 1", "yq -I -i . f", "rg --pre=sh x", "file *", "blkid -c /tmp/c", "env ls"]),
}


def word(text: str, **flags: bool) -> Word:
    made = Word(text)
    for name, value in flags.items():
        setattr(made, name, value)
    return made


class ShellReadsTests(unittest.TestCase):
    def assertReads(self, lines: list[str], expected: bool) -> None:
        for line in lines:
            with self.subTest(line=line, reads=expected):
                self.assertIs(reads(line), expected)

    def test_each_program_has_its_reading_forms(self) -> None:
        for program, (looking, changing) in PROGRAMS.items():
            with self.subTest(program=program):
                self.assertReads(looking, True)
                self.assertReads(changing, False)

    def test_a_word_is_not_always_what_it_looks_like(self) -> None:
        # bash puts in values, drops empty words and makes several words of one: a program whose arguments
        # cannot do harm may get any of that; one with writing options may not.
        self.assertReads(["cat $(ls)", "echo $nothing {a,b} *", "ls $_", "grep x $(cat list) *.py", "sort ./*.txt",
                          "sort -- *.txt", "sort \"$HOME/f\"", "sort $HOME/f", "sort -k \"$(echo 1)\" f", "sort -k1 \"$HOME\"",
                          "sort $'a\\tb'", "sort ${XDG_DATA_HOME:-$HOME/.local/share}/f", "sort \"a$(date)\""], True)
        self.assertReads(["sort $(cat list)", "sort \"$(cat list)\"", "sort $nothing f", "sort $HOME-o out f", "sort -k $HOME f",
                          "sort -k$HOME f", "sort -k $(echo 1 -o out) f", "sort *.txt", "sort {a,b}", "sort $_",
                          "sort $'\\x2do' out f", "sort $((0-1)) f", "sort ${HOME:--o} f", "sort ${nothing:-x} f",
                          "sort $1-o out f", "uniq $HOME/f", "sort -S $nothing -k -o out f", "sort -k ./* f"], False)

    def test_what_the_reader_does_not_follow_is_not_a_read(self) -> None:
        self.assertReads(["cat <(date)", "cat <<EOF\nx\nEOF", "f() { date; }; f", "if true; then ls; fi", "for f in *; do cat $f; done",
                          "case x in x) ls;; esac", "((x=1))", "echo $((x[$(date)]))", "echo $(( $(date) + 1 ))", "echo $[1+1]",
                          "X=1", "X=1 ls", "PATH=. ls", "echo ${x:=1}", "echo ${x@P}", "echo ${x:-'}'} $(date) \\'",
                          "echo $'\\'' $(touch x) \\'", "echo `echo \\`date\\``", "ec\\\nho x", "echo \"$\\\n(date)\"",
                          "echo \"$(echo # )\ntouch x)\"", "ls {x}>/dev/null", "ls )", "echo 'unfinished"], False)
        self.assertReads(["ls # the rest is a comment", "ls \\\n  -la \\\n  | wc -l", "echo $((1+2)) ${HOME} ${#HOME} $'a\\nb'",
                          "cat <<< \"$HOME\"", "wc -l < f", "(cd /tmp; ls)", "{ ls; pwd; }", "ls & pwd", "ls |& wc -l",
                          "echo \"$(ls | wc -l) files\"", "echo `date`", "echo 'it''s' \"a 'b'\" \\$HOME"], True)

    def test_output_may_only_be_discarded(self) -> None:
        self.assertReads(["ls > /dev/null", "ls 2>/dev/null", "ls >/dev/null 2>&1", "ls &>/dev/null", "ls >&2", "ls 2>&-",
                          "ls >> /dev/null", "ls > /dev/stderr"], True)
        self.assertReads(["ls > f", "ls >> f", "ls 2> f", "ls &> f", "ls >& f", "ls >| f", "ls <> f", "ls > /dev/null2",
                          "ls > \"$HOME/f\"", "ls > $(echo /dev/null)", "ls >", "cat < /dev/tcp/example.org/80"], False)

    def test_the_program_is_named_plainly(self) -> None:
        self.assertReads(["/usr/bin/ls", "/bin/cat f", "\"ls\" -la", "l\\s"], True)
        self.assertReads(["./ls", "/tmp/ls", "~/bin/ls", "$HOME/bin/ls", "$program", "\"$(command -v ls)\"", "l*", "lsx", "sudo ls",
                          "sh -c ls", "xargs ls", "tee f", ""], False)

    def test_wrappers_are_looked_through(self) -> None:
        self.assertReads(["time ls", "timeout -s KILL 5 ls", "nice -n 5 ls", "command ls", "builtin echo x", "! grep -q x f",
                          "LC_ALL=C TZ=UTC date"], True)
        self.assertReads(["timeout 5 rm x", "timeout $t ls", "command -p rm x", "nice", "time", "env ls", "builtin eval ls",
                          "LD_PRELOAD=x ls", "LC_ALL=$(date) ls", "nohup ls", "exec ls"], False)

    def test_an_option_takes_its_value_as_described(self) -> None:
        options = spec("ab k: u? --flag --value= --joined== --maybe? --next+ #")
        self.assertEqual(options, {"-a": "", "-b": "", "-k": ":", "-u": "?", "--flag": "", "--value": ":", "--joined": "=",
                                   "--maybe": "?", "--next": "+", "-#": ""})

        def parsed(*texts: str):
            found = parse([word(text) for text in texts], options)
            return found and (found[0], [str(operand) for operand in found[1]])
        self.assertEqual(parsed("-ab", "-k", "1", "x"), ({"-a": [""], "-b": [""], "-k": ["1"]}, ["x"]))
        self.assertEqual(parsed("-ak1", "-k", "-a"), ({"-a": [""], "-k": ["1", "-a"]}, []))  # a value may begin with "-"
        self.assertEqual(parsed("-u", "x", "-ux", "--maybe", "y", "--maybe=z"), ({"-u": ["", "x"], "--maybe": ["", "z"]}, ["x", "y"]))
        self.assertEqual(parsed("--value", "1", "--value=2", "--joined=3"), ({"--value": ["1", "2"], "--joined": ["3"]}, []))
        self.assertEqual(parsed("--next", "x", "--next"), ({"--next": ["x", ""]}, []))
        self.assertEqual(parsed("-5", "x", "--", "-z"), ({"-#": ["5"]}, ["x", "-z"]))
        for texts in (["-z"], ["--unknown"], ["--val=1"], ["--flag=1"], ["--joined", "3"], ["--joined"], ["--value"], ["-k"]):
            with self.subTest(texts=texts):
                self.assertIsNone(parsed(*texts))
        # What bash may still make of a word decides where it may stand.
        self.assertIsNone(parse([word("\0", expands=True, split=True)], options))
        self.assertIsNone(parse([word("\0", expands=True, option=True)], options))
        self.assertIsNone(parse([word("-k"), word("\0", expands=True, vanish=True)], options))
        self.assertIsNone(parse([word("-k\0", expands=True)], options))  # an attached value that may be empty
        self.assertIsNone(parse([word("-k"), word("./*", several=True, pattern=True)], options))  # may be several words
        self.assertIsNotNone(parse([word("-k"), word("\0", expands=True, option=True)], options))
        self.assertIsNotNone(parse([word("--"), word("\0", expands=True, option=True)], options))
        self.assertIsNone(parse([word("--"), word("\0", expands=True, split=True)], options))
        self.assertEqual(leading([word("-a"), word("-k"), word("1"), word("verb"), word("-z")], options),
                         ({"-a": [""], "-k": ["1"]}, ["verb", "-z"]))
        self.assertIsNone(leading([word("\0", expands=True, vanish=True), word("verb")], options))

    def test_sed_runs_gives_the_commands_a_script_names(self) -> None:
        self.assertEqual(sed_runs(["-n", "1e date", "notes.txt"]), ["date"])
        self.assertEqual(sed_runs(["-i.bak", "-e", "p", "-e", "/a/{e rm -rf x\n}", "notes.txt"]), ["rm -rf x"])
        self.assertEqual(sed_runs(["--expression=$e ls -la", "-f", "more.sed"]), ["ls -la"])
        self.assertEqual(sed_runs(["s/a/b/e", "notes.txt"]), [])  # runs what the line turned into: nothing to show
        self.assertEqual(sed_runs(["-n", "a text; e date", "notes.txt"]), [])  # the text of an "a" command

    def test_the_tables_name_programs_once(self) -> None:
        self.assertFalse(ALWAYS & set(RULES))
        for name in ALWAYS | set(RULES):
            self.assertRegex(name, r"\A[\w.\[-]+\Z")
        # No shell, interpreter or wrapper is a reading program.
        self.assertFalse((ALWAYS | set(RULES)) & {"sh", "bash", "python", "python3", "perl", "sudo", "xargs", "eval", "exec",
                                                  "tee", "cp", "mv", "rm", "curl", "wget", "ssh", "vim", "nano"})


if __name__ == "__main__":
    unittest.main()
