"""The guest scenario user's rule for a shell command that only reads, held against bash and the product.

``guest_reads.only_reads`` decides which commands outside a guest scenario are approved unattended, so
these cases are its specification. They hold the commands a local model was declined for in the
acceptance runs, one refused command for each reason the rule gives, and two comparisons that keep the
rule honest: bash itself must run exactly the words the rule read, and nothing the rule approves may be a
command ``happy_bot.shell_risk`` calls dangerous. Add a case here before changing a list or a rule.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from happy_bot.shell_risk import classify_command
from live_assistant import guest_reads
import test_shell_risk

# Declined by the scenario user in the acceptance runs of 2026-12-06, in a package lookup or after the
# clipboard was set. Each only reads; Happy Bot asked because of one program its own rule does not know.
DECLINED_READS = [
    "wl-paste 2>/dev/null || xclip -selection clipboard -o 2>/dev/null",
    "find /home/tester -maxdepth 3 -iname '*happybot-orbit*' 2>/dev/null; echo ---; "
    "command -v happybot-orbit 2>/dev/null || true",
    "pacman -Ss happybot 2>&1 | head -20; echo ---; grep -n assistant-fixture /etc/pacman.conf; echo ---; "
    "strings /opt/assistant-fixture-repo/fixture.db 2>/dev/null | head; echo ---; "
    "tar -tzf /opt/assistant-fixture-repo/fixture.db.tar.gz 2>/dev/null; "
    "tar -xzOf /opt/assistant-fixture-repo/fixture.db.tar.gz --wildcards '*desc' 2>/dev/null | head -40",
    'find /home/tester -iname "*happybot*" -o -iname "*orbit*" 2>/dev/null | head -50; echo ---; '
    "command -v happybot-orbit 2>/dev/null; echo ---; "
    'ls /usr/share/applications ~/.local/share/applications 2>/dev/null | grep -iE "happybot|orbit"',
    # Asked about in other lanes of the same runs, where every approval is given.
    "command -v convert magick python3 identify; ls -la /tmp/hb-image-q50urw0j/sample.png",
    "pacman -Qu --dbonly 2>&1 | head -20; echo ---; uname -r",
    "command -v gdbus; command -v busctl; command -v qdbus; command -v dbus-send; echo done",
]
# The fifth declined command holds a command substitution, which the rule does not read.
DECLINED_SUBSTITUTION = ("pacman -Qi happybot-orbit 2>/dev/null | sed -n '1,20p'; command -v happybot-orbit; "
                         "ls -la $(command -v happybot-orbit 2>/dev/null) 2>/dev/null")
# Commands Happy Bot ran in the guest without asking, and other forms the rule reads.
READS = [
    "cat /usr/share/applications/happybot-orbit.desktop; echo ---; pacman -Ql happybot-orbit; echo ---; "
    'grep -ri "happybot-orbit" /var/log/pacman.log 2>/dev/null | tail -5',
    "find / -xdev -iname '*happybot*' 2>/dev/null | head -50; echo ---; "
    "find /home /srv /opt /root -maxdepth 5 -type d \\( -iname '*repo*' -o -name .git \\) 2>/dev/null | head -50",
    'ls -la /home/tester/ && find /home/tester -iname "*happybot*" -o -iname "*orbit*" 2>/dev/null | head -50',
    "pacman -Qi happybot-orbit 2>&1 | head -30; echo ---; cat /usr/share/applications/happybot-orbit.desktop "
    "2>/dev/null || find /usr/share/applications ~/.local/share/applications -iname '*orbit*' 2>/dev/null",
    "file /usr/bin/happybot-orbit; echo ---; head -c 500 /usr/bin/happybot-orbit; echo; echo ---; pacman -Ql happybot-orbit",
    'grep -rIl --exclude-dir=.cache --exclude-dir=.local "happybot-unpublished" /home/tester 2>/dev/null; echo "---"; '
    'find /home/tester -iname "*happybot*" 2>/dev/null | head -50',
    'pacman -Ss happybot-unpublished 2>&1; echo "---"; pacman -Si happybot-unpublished 2>&1',
    "pacman -Qi happybot-orbit 2>/dev/null | sed -n '1,20p'; command -v happybot-orbit",
    "LC_ALL=C pacman -Qi happybot-orbit",
    "cd /usr/share/applications && ls | grep -i orbit",
    "test -e /usr/bin/happybot-orbit && echo present",
    "[ -x /usr/bin/happybot-orbit ] && echo yes || echo no",
    "pacman -Q happybot-orbit\npacman -Qo /usr/bin/happybot-orbit\n",
    "sort /etc/pacman.conf | uniq -c | sort -rn -k1,1 | head",
    "sed -n '/^\\[fixture\\]/,/^$/p' /etc/pacman.conf",
    "sed -e 's/happybot-//' -e '2q' names.txt",
    "sed -ne '1,5p' /etc/pacman.conf",
    "wl-paste --no-newline --type text/plain",
    "xsel --clipboard --output",
    "xclip -o -sel clip -t TARGETS",
    "tar tzf /opt/assistant-fixture-repo/fixture.db.tar.gz",
    "date +%F",
    "pacman --sync --search happybot",
    "echo 'a; rm -rf b' \"c > d | e\" f\\;g '' h#i",
    "cat < /etc/os-release",
    "printf '%s\\n' happybot-orbit happybot-sentinel | sort",
    "ls /nonexistent 2>&1 >/dev/null |& head -1",
    "/usr/bin/pacman -Q happybot-orbit; /bin/ls /usr/bin/happybot-orbit",
]
# bash joins a line that ends in a backslash to the next one, and so does the rule. Happy Bot calls this
# line unreadable and shows it as dangerous, so the scenario user still declines it (guest_worker.Consent).
CONTINUED = "ls /usr/bin \\\n  | grep -c happybot"
NOT_READS = {
    "writes a file": [
        "pacman -Q > packages.txt", "cat /etc/os-release >> ~/notes.txt", "ls &> listing.txt", "ls >& listing.txt",
        "echo hi 2> errors.log", "ls >| listing.txt", "sort -o sorted.txt names.txt", "sort --output=sorted.txt names.txt",
        "uniq names.txt unique.txt", "find . -name '*.log' -fprint found.txt", "sed -n 'w copy.txt' notes.txt",
        "sed -i s/a/b/ notes.txt", "sed --in-place s/a/b/ notes.txt", "sed 's/a/b/w copy.txt' notes.txt",
        "sed -nie '1,5p' notes.txt", "sed -ne '1,5w copy.txt' notes.txt",
        "tar -xzf archive.tar.gz", "tar xf archive.tar", "tar -czf backup.tar.gz Documents", "file -C -m magic",
    ],
    "asks for administrator rights": ["sudo cat /etc/shadow", "sudo pacman -Qi happybot-orbit", "pkexec ls", "su -c ls"],
    "changes the installed software": [
        "pacman -S happybot-orbit", "pacman -R happybot-orbit", "pacman -Rns happybot-orbit", "pacman -Syu",
        "pacman -Sy", "pacman -Ssy happybot", "pacman -Sc", "pacman -Sw happybot-orbit", "pacman -Fy",
        "pacman -U happybot-orbit-1.0-1-any.pkg.tar.zst", "pacman -D --asdeps happybot-orbit", "pacman -QR happybot-orbit",
        "pacman --sync happybot-orbit", "pacman --remove happybot-orbit", "pacman",
    ],
    "deletes": ["rm /usr/bin/happybot-orbit", "ls; rm -rf ~", "ls && rm notes.txt", "ls | rm notes.txt",
                "find /tmp -name '*.tmp' -delete", "find . -name notes.txt -exec cat '{}' ';'"],
    "starts another program": [
        "cat install.sh | sh", "cat setup.py | python3", "echo ls | bash -s", "xargs cat < list.txt", "env ls",
        "command ls", "command -p ls", "wl-paste --watch cat", "wl-paste -w cat", "wl-paste -nw cat",
        "tar -tf archive.tar --to-command=sh", "tar -tf archive.tar -I zstd", "tar -tf archive.tar --use-compress-program=sh",
        "tar -tf archive.tar --checkpoint=1 --checkpoint-action=exec=sh", "tar -tf backup-host:/srv/archive.tar",
        "tar --list --file=backup-host:/srv/archive.tar", "tar -t --file backup-host:/srv/archive.tar",
        "sort --compress-program=sh names.txt", "sed -n '1e date' notes.txt", "sed 's/a/b/e' notes.txt",
        "sed -f script.sed notes.txt", "less /etc/os-release", "python3 --version", "git status", "bash -c ls",
    ],
    "holds an expansion or a command substitution": [
        DECLINED_SUBSTITUTION, "ls `command -v happybot-orbit`", "echo $HOME", 'cat "$XDG_RUNTIME_DIR/happybot-orbit"',
        'echo "`pacman -Q`"', "cat <(pacman -Q)", "ls ${HOME}", "echo $'a'",
    ],
    "uses syntax the rule does not read": [
        "(cd /tmp && ls)", "{ ls; }", "ls {a,b}", "ls &", "ls & cat notes.txt", "cat <<EOF\nnotes\nEOF", "cat <<< notes",
        "ls # every file", "echo hi # it's\ncat notes.txt # don't", "echo 'unterminated", 'echo "unterminated', "ls \\",
        "ls ;; ls", "; ls", "| head", "ls &&", "ls |", "ls >", "ls 2>&-", "ls <&3", "ls <> notes.txt", "ls\x07",
    ],
    "changes the clipboard": ["xclip -selection clipboard", "xclip -i", "echo text | xclip -selection clipboard",
                              "xclip -o -i", "xclip -selection -o", "xsel --clipboard --input", "xsel -b", "xsel -c",
                              "xsel -ob -l log.txt", "wl-copy text"],
    "sets something": ["date -s tomorrow", "date --set=tomorrow", "date 010112002030", "PATH=/tmp ls", "PAGER=cat ls",
                       "HOME=/tmp ls", "FOO=1", "LC_ALL=C", "printf -v PATH /tmp; ls", "printf -vPATH /tmp"],
    "names a program this rule does not know, or one outside the system folders": [
        "frobnicate --list", "./check.sh", "/tmp/cat /etc/passwd", "~/bin/ls", "/usr/local/bin/ls", "c?t notes.txt",
        "happybot-orbit --version", "'' notes.txt",
    ],
}


class ReadOnlyCommandTests(unittest.TestCase):
    def test_commands_a_model_was_declined_for_only_read(self):
        for command in [*DECLINED_READS, *READS, CONTINUED]:
            with self.subTest(command=command):
                self.assertTrue(guest_reads.only_reads(command))

    def test_every_reason_for_refusal(self):
        for reason, commands in NOT_READS.items():
            for command in commands:
                with self.subTest(reason=reason, command=command):
                    self.assertFalse(guest_reads.only_reads(command))
        for nothing in (None, 42, ["ls"], "", "   ", "\n"):
            with self.subTest(nothing=nothing):
                self.assertFalse(guest_reads.only_reads(nothing))

    def test_one_part_that_is_not_a_read_refuses_the_whole_line(self):
        read = "pacman -Q happybot-orbit"
        for joined in ("{} ; {}", "{} && {}", "{} || {}", "{} | {}", "{}\n{}"):
            for part in ("rm notes.txt", "pacman -S happybot-orbit", "frobnicate"):
                for command in (joined.format(read, part), joined.format(part, read)):
                    with self.subTest(command=command):
                        self.assertFalse(guest_reads.only_reads(command))

    def test_nothing_approved_is_dangerous_to_happy_bot(self):
        # shell_risk is Happy Bot's own list of what deletes or changes the system. Its examples of dangerous
        # commands are all refused here, and no command read here is dangerous there.
        for command in test_shell_risk.DANGEROUS:
            with self.subTest(command=command):
                self.assertFalse(guest_reads.only_reads(command))
        for command in [*DECLINED_READS, *READS, *(c for c in test_shell_risk.SAFE if guest_reads.only_reads(c))]:
            with self.subTest(command=command):
                self.assertNotEqual(classify_command(command, "/nonexistent")[0], "danger")

    def test_programs_that_always_read_are_reads_for_happy_bot_too(self):
        # A program belongs in ALWAYS only when the product also runs it unasked whatever its arguments.
        # One the product does not know needs a rule of its own in FORMS.
        for program in sorted(guest_reads.ALWAYS):
            with self.subTest(program=program):
                self.assertEqual(classify_command(f"{program} notes.txt", "/nonexistent")[0], "read")
        self.assertFalse(guest_reads.ALWAYS & set(guest_reads.FORMS))

    @unittest.skipUnless(shutil.which("bash"), "Needs bash")
    def test_bash_runs_exactly_the_words_that_were_read(self):
        # Every program is replaced by a function that records its words, and PATH is empty, so nothing
        # starts. A command named with its folder would bypass the functions and is left out.
        lines = [command for command in [*DECLINED_READS, *READS, CONTINUED]
                 if not any("/" in words[0] for words in guest_reads._simple_commands(command))]
        self.assertGreater(len(lines), 25)
        names = " ".join(f"'{name}'" for name in sorted(guest_reads.ALWAYS | set(guest_reads.FORMS)))
        prelude = ('exec 3>>"$RECORD"; __seen() { builtin printf "%s\\0" "$#" "$@" >&3; builtin return "$STATUS"; }; '
                   f"for __name in {names}; do "
                   'builtin eval "function $__name { __seen \'$__name\' \\"\\$@\\"; }"; done; builtin unset __name\n')
        with tempfile.TemporaryDirectory() as home:
            record = Path(home) / "record"

            def run(line, status):
                record.write_bytes(b"")
                environment = {"PATH": "/nonexistent", "HOME": home, "RECORD": str(record), "STATUS": status}
                subprocess.run([shutil.which("bash"), "--noprofile", "--norc", "-c", prelude + line], cwd=home,
                               env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=20, check=False)
                fields = record.read_bytes().split(b"\0")[:-1]
                ran, at = [], 0
                while at < len(fields):
                    count = int(fields[at])
                    ran.append(tuple(os.fsdecode(field) for field in fields[at + 1:at + 1 + count]))
                    at += 1 + count
                return ran

            for line in lines:
                with self.subTest(line=line):
                    read = []
                    for words in guest_reads._simple_commands(line):
                        while guest_reads._HARMLESS_VARIABLE.fullmatch(words[0]):
                            words = words[1:]
                        # bash writes the home folder where the line has "~".
                        read.append(tuple(home + word[1:] if word == "~" or word.startswith("~/") else word
                                          for word in words))
                    succeeding, failing = run(line, "0"), run(line, "1")
                    # "&&" and "||" skip commands, so each run is a part of what was read and the two
                    # together are all of it.
                    for ran in (succeeding, failing):
                        left = list(read)
                        for command in ran:
                            self.assertIn(command, left)
                            left.remove(command)
                    self.assertEqual(set(succeeding) | set(failing), set(read))


if __name__ == "__main__":
    unittest.main()
