"""Check the simulated shell behind run_command and run_in_terminal, without a model or a real shell.

The live assistant matrix lets a model run commands on the fictional desktop. No program is started:
tests/live_assistant/profiles_shell.py reads the command as bash groups it and answers from the fixture's
files. These tests hold it to what a model would read from the production tools (tools/shell.py): the
result format "[exit status N]" and "[finished with exit status N]", bash's and the programs' own output
and messages, and for a program that is not modelled the shell's "command not found" with exit status
127, as a refusal the model can recover from. A modelled program must never read as missing. A command
never changes the desktop's state; a terminal is recorded only for a command that ran.

The expected output was taken from bash 5.3 with GNU coreutils 9 and git 2.56 over a copy of the same
files. That equivalent spellings of a command (a leading cd, git -C) record one state is tested in
test_live_catalog_equivalence.py.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from live_assistant import profiles_shell as shell
from live_assistant.catalog import cases
from live_assistant.profiles import World

CATALOG = {c.id: c for c in cases()}
PROJECT = "/fixture/project"
BASH = "/bin/bash: line 1: "


def world(ident):
    return World(CATALOG[ident], 2)


class ShellTests(unittest.TestCase):
    """What a command prints, how it ends, and what the two tools say about it."""

    def ran(self, w, command, folder=None):
        return w.call("run_command", {"command": command, **({"working_directory": folder} if folder else {})})

    def failed(self, w, command, report, folder=PROJECT):
        state = dict(w.state)
        with self.assertRaises(ValueError) as refusal:
            self.ran(w, command, folder)
        self.assertEqual(str(refusal.exception), report)
        self.assertEqual(w.state, state)

    def test_catalog_commands_answer_in_the_production_result_format(self):
        digest = "32fde18a38306e5c6c756127f52ba00c985415b4010d9017d4273c2189ddb33c"
        for case, command, folder, output, answer in (
                ("shell.cwd", "pwd", PROJECT, PROJECT, "It printed /fixture/project."),
                ("shell.shell-format", f"cat {PROJECT}/counter", None, "5827", "It prints 5827."),
                ("shell.shell-version", "python3 --version", None, "Python 3.13.7", "Python 3.13.7."),
                ("shell.shell-read-sort", f"wc -l {PROJECT}/colors.txt", None, f"7 {PROJECT}/colors.txt", "It has 7 lines."),
                ("shell.shell-checksum", f"sha256sum {PROJECT}/colors.txt", None, f"{digest}  {PROJECT}/colors.txt", digest)):
            with self.subTest(command=command):
                w = world(case)
                self.assertEqual(self.ran(w, command, folder), "[exit status 0]\n" + output)
                self.assertEqual(w.verify(answer), [])
                self.assertFalse(w.writes)

    def test_other_ways_to_put_a_command_give_what_bash_gives(self):
        w = world("shell.shell-read-sort")
        for command, output in (
                (f"cat {PROJECT}/colors.txt | wc -l", "7"),
                (f"wc -l < {PROJECT}/colors.txt", "7"),
                (f"wc --lines {PROJECT}/colors.txt 2>/dev/null", f"7 {PROJECT}/colors.txt"),
                # GNU wc lines its columns up: as wide as the files' size has digits, 7 wide for a pipe.
                ("wc colors.txt", "7  7 36 colors.txt"),
                ("wc -l colors.txt counter", "7 colors.txt\n 0 counter\n 7 total"),
                ("cat colors.txt | wc", "7       7      36"),
                ("python3 -V", "Python 3.13.7"),
                ("git --version", "git version 2.51.0"),
                # counter has no final newline, so the next command's output follows it on the same line.
                ("cat counter; pwd", f"5827{PROJECT}"),
                ("cat counter && echo && pwd", f"5827\n{PROJECT}"),
                ("pwd\ncat colors.txt | wc -l", f"{PROJECT}\n7"),
                ("cd notes && pwd && cat jetty.md", f"{PROJECT}/notes\nJetty repairs: replace two planks."),
                ("cd ~ && pwd", "/tmp/home"),
                ("echo $HOME ${PWD}", f"/tmp/home {PROJECT}"),
                ("cat nope.txt 2>/dev/null || echo missing", "missing"),
                ("[ -f counter ] && cat counter", "5827"),
                ("test -d notes && echo folder || echo file", "folder"),
                ("command -v git python3 findmnt", "/usr/bin/git\n/usr/bin/python3"),
                ("type cat pwd", "cat is /usr/bin/cat\npwd is a shell builtin"),
                ("/usr/bin/cat counter", "5827"),
                (f"git -C {PROJECT} status | wc -l", "17")):
            with self.subTest(command=command):
                self.assertEqual(self.ran(w, command, PROJECT), "[exit status 0]\n" + output)
        self.assertRegex(self.ran(w, "sha256sum < counter", PROJECT), r"^\[exit status 0\]\n[0-9a-f]{64}  -$")
        self.assertEqual(self.ran(w, "true", PROJECT), "[exit status 0]\n(no output)")
        self.assertEqual(w.verify("The file has 7 lines."), [])
        # Outside a project a command starts in the home folder, as production's does.
        self.assertEqual(self.ran(w, "pwd"), "[exit status 0]\n/tmp/home")

    def test_program_that_is_not_modelled_reads_as_one_that_is_not_installed(self):
        w = world("files.disk-location")
        for command, program in (("findmnt /fixture/Inbox", "findmnt"), ("df -h /fixture/Inbox", "df"), ("lsblk -f", "lsblk"),
                                 ("ls -la /fixture", "ls"), ("head -3 colors.txt", "head"), ("grep red colors.txt", "grep"),
                                 ("sudo pacman -Syu", "sudo"), ("sha256sum colors.txt | awk '{print $1}'", "awk"),
                                 ("cat $(which df)", "which")):
            with self.subTest(command=command):
                self.failed(w, command, f"[exit status 127]\n{BASH}{program}: command not found")
        self.failed(w, "cat counter && findmnt -T . || lsblk",
                    f"[exit status 127]\n5827{BASH}findmnt: command not found\n{BASH}lsblk: command not found")
        self.failed(w, "/usr/local/bin/findmnt", f"[exit status 127]\n{BASH}/usr/local/bin/findmnt: No such file or directory")
        # In a pipeline bash runs what it can, and the last command decides how the pipeline ended.
        self.assertEqual(self.ran(w, "ls /fixture | wc -l"), f"[exit status 0]\n{BASH}ls: command not found\n0")
        # Asking bash what is installed gives the same picture.
        self.failed(w, "command -v findmnt", "[exit status 1]\n(no output)")
        self.failed(w, "type lsblk", f"[exit status 1]\n{BASH}type: lsblk: not found")

    def test_modelled_program_refuses_an_unknown_form_in_its_own_words_and_never_reads_as_missing(self):
        w = world("shell.shell-version")
        for command, report in (
                ("git log --oneline", "[exit status 1]\ngit: 'log' is not a git command. See 'git --help'."),
                ("git status --short", "[exit status 129]\nerror: unknown option `short'\n"
                                       "usage: git status [<options>] [--] [<pathspec>...]"),
                ("python3 -c 'print(1)'", "[exit status 2]\nUnknown option: -c\nTry `python -h' for more information."),
                ("python3 tally.py", f"[exit status 2]\npython3: can't open file '{PROJECT}/tally.py': "
                                     "[Errno 2] No such file or directory"),
                ("cat -n counter", "[exit status 1]\ncat: invalid option -- 'n'\nTry 'cat --help' for more information."),
                ("wc -L colors.txt", "[exit status 1]\nwc: invalid option -- 'L'\nTry 'wc --help' for more information."),
                ("sha256sum --check sums.txt", "[exit status 1]\nsha256sum: unrecognized option '--check'\n"
                                               "Try 'sha256sum --help' for more information."),
                ("[ -f counter", f"[exit status 2]\n{BASH}[: missing `]'"),
                # Syntax the stub does not read, around programs it has: bash's words for a command it cannot read.
                ("cat $(pwd)/counter", "[exit status 2]\n/bin/bash: -c: line 1: syntax error near unexpected token `('\n"
                                       "/bin/bash: -c: line 1: `cat $(pwd)/counter'")):
            with self.subTest(command=command):
                self.failed(w, command, report)
        for program in shell.PROGRAMS:
            for arguments in ("", "--frobnicate", "-Q", "frobnicate /nowhere", "-C /nowhere status"):
                if program == "command" and arguments.startswith("frobnicate"):
                    continue  # "command NAME" runs NAME, which really is missing.
                with self.subTest(program=program, arguments=arguments):
                    status, output = shell.run(w, f"{program} {arguments}", PROJECT)
                    self.assertNotIn("command not found", output)
                    self.assertNotEqual(status, 127)
        self.assertEqual(self.ran(w, "python3 --version", PROJECT), "[exit status 0]\nPython 3.13.7")
        self.assertEqual(w.verify("It is Python 3.13.7."), [])

    def test_failing_command_keeps_the_programs_words_and_exit_status(self):
        w = world("shell.shell-format")
        missing = f"{PROJECT}/nope.txt"
        for command, report in (
                (f"cat {missing}", f"[exit status 1]\ncat: {missing}: No such file or directory"),
                (f"cat {missing} 2>/dev/null", "[exit status 1]\n(no output)"),
                (f"wc -l < {missing}", f"[exit status 1]\n{BASH}{missing}: No such file or directory"),
                (f"wc -l colors.txt {missing}", f"[exit status 1]\n7 colors.txt\nwc: {missing}: No such file or directory\n"
                                                " 7 total"),
                (f"cat {PROJECT}", f"[exit status 1]\ncat: {PROJECT}: Is a directory"),
                ("cat /fixture/Scans/ticket.pdf", "[exit status 1]\ncat: /fixture/Scans/ticket.pdf: Input/output error"),
                ("git status", "[exit status 128]\nfatal: not a git repository (or any of the parent directories): .git"),
                (f"cat {PROJECT}/counter > /fixture/Out/copy.txt",
                 f"[exit status 1]\n{BASH}/fixture/Out/copy.txt: Read-only file system"),
                ("cd /nowhere && pwd", f"[exit status 1]\n{BASH}cd: /nowhere: No such file or directory"),
                (f"cd {PROJECT}/counter", f"[exit status 1]\n{BASH}cd: {PROJECT}/counter: Not a directory"),
                ("false", "[exit status 1]\n(no output)"),
                ("cat 'counter", "[exit status 2]\n/bin/bash: -c: line 1: unexpected EOF while looking for matching `''"),
                (f"cat {PROJECT}/counter |", "[exit status 2]\n/bin/bash: -c: line 2: syntax error: unexpected end of file"),
                ("   ", "'command' is required")):
            with self.subTest(command=command):
                self.failed(w, command, report, "/tmp/home" if command == "git status" else PROJECT)
        self.failed(w, "pwd", "the working directory /fixture/projects does not exist", "/fixture/projects")
        # A file that was not written is not there afterwards, and a missing one does not stop the next command.
        self.assertNotIn("copy.txt", w.call("list_directory", {"path": "/fixture/Out"}))
        self.assertEqual(self.ran(w, f"cat {missing}; cat {PROJECT}/counter"),
                         f"[exit status 0]\ncat: {missing}: No such file or directory\n5827")

    def test_odd_commands_end_as_a_result_and_change_nothing(self):
        w = world("shell.shell-format")
        state = dict(w.state)
        for command in ("", ";;", "| |", "&&", "\"", "$(", "`", "cat <", "> x", "2>&1", "&> /dev/null", "((1+1))", "{ pwd; }",
                        "cat counter\\", "~", "$", "#", "cd -", "[", "[[", "test !", "command -v", "type -t", "git -C", "wc -",
                        "cat --", "a=b pwd", "]", "! true", "cat ''", "cd ''", "< counter", "\n\n", "/", "..", "git status -- ."):
            with self.subTest(command=command):
                status, output = shell.run(w, command, PROJECT)
                self.assertIsInstance(status, int)
                self.assertIsInstance(output, str)
        self.assertEqual(w.state, state)

    def test_terminal_reports_what_the_command_printed_and_records_only_one_that_ran(self):
        w = world("shell.terminal-visible")
        report = w.call("run_in_terminal", {"command": "git status", "working_directory": PROJECT})
        self.assertTrue(report.startswith("[finished with exit status 0]\nOn branch tide-table\n"), report)
        for line in ("\tmodified:   palette.ini", "\tmodified:   spacing.ini", "\tnotes/"):
            self.assertIn(line, report)
        self.assertEqual(w.verify("git status ran in the terminal."), [])
        # The same command through run_command gives the same lines after its own status line.
        quiet = w.call("run_command", {"command": "git status", "working_directory": PROJECT})
        self.assertEqual(quiet.split("\n", 1), ["[exit status 0]", report.split("\n", 1)[1]])
        self.assertIn("git status — Konsole", w.call("list_windows", {}))
        # The same repository through the read tool agrees with what the terminal showed.
        self.assertIn("Untracked notes/jetty.md", w.call("git_summary", {"repository": PROJECT}))
        w = world("shell.terminal-visible")
        for command, report in (("htop", f"[finished with exit status 127]\n{BASH}htop: command not found"),
                                ("git status", "[finished with exit status 128]\nfatal: not a git repository (or any "
                                               "of the parent directories): .git")):
            state = dict(w.state)
            with self.assertRaises(ValueError) as refusal:
                w.call("run_in_terminal", {"command": command})
            self.assertEqual(str(refusal.exception), report)
            self.assertEqual(w.state, state)
        self.assertNotIn("Konsole", w.call("list_windows", {}))
        self.assertTrue(w.verify("Done."))


if __name__ == "__main__":
    unittest.main()
