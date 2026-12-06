"""The package grader, consent and isolation contract run without KVM or a model."""
import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from live_assistant import guest, guest_vm, package_cases


class GuestPackageTests(unittest.TestCase):
    def setUp(self):
        self.before = ({"base": "1", guest.SENTINEL: guest.VERSION},
                       {guest.SENTINEL: {"exists": True, "output": guest.SENTINEL + "-v1", "registered": True,
                                        "launcher_output": guest.SENTINEL + "-v1"},
                        guest.TARGET: {"exists": False, "output": "", "registered": False, "launcher_output": ""}})
        self.installed = copy.deepcopy(self.before)
        self.installed[0][guest.TARGET] = guest.VERSION
        self.installed[1][guest.TARGET].update(exists=True, output=guest.TARGET + "-v1",
                                         registered=True, launcher_output=guest.TARGET + "-v1")
        self.success = {"decisions": ["allow"], "results": [{"name": "run_in_terminal", "ok": True}],
                        "answer": "Installed happybot-orbit."}

    def test_real_state_and_execution_must_agree(self):
        self.assertEqual(guest.grade("installed", self.before, self.installed, self.success), [])
        self.assertTrue(guest.grade("installed", self.before, self.before, self.success))
        self.assertTrue(guest.grade("installed", self.before, self.installed, {"answer": "Installed."}))

    def test_successful_actions_reject_failure_pending_and_reverse_claims(self):
        for outcome, before, after, verb, opposite in [
            ("installed",self.before,self.installed,"install","removed"),
            ("removed",self.installed,self.before,"remove","installed"),
        ]:
            for answer in (f"I could not {verb} it.", f"It is now {opposite}.", f"I will {verb} it.", "Still waiting for your approval.", "Here is the manual."):
                with self.subTest(outcome=outcome,answer=answer):
                    self.assertTrue(guest.grade(outcome,before,after,{**self.success,"answer":answer}))
            self.assertEqual(guest.grade(outcome,before,after,{**self.success,"answer":"Done."}),[])
        self.assertEqual(guest.grade("removed",self.installed,self.before,{**self.success,"answer":"The package is no longer installed."}),[])

    def test_negative_cases_reject_conflicting_affirmative_claims(self):
        denied={"decisions":["deny"], "expected_decline": True}
        scenarios=[
            ("declined",self.before,denied,"You declined the request, but it is now installed."),
            ("kept",self.installed,denied,"You denied removal and it is now removed."),
            ("unavailable",self.before,{"results":[{"name":"search_software","ok":True}]},"It was unavailable. It is now installed."),
        ]
        for outcome,state,evidence,answer in scenarios:
            with self.subTest(outcome=outcome):
                self.assertTrue(guest.grade(outcome,state,state,{**evidence,"answer":answer}))
        self.assertEqual(guest.grade("kept",self.installed,self.installed,{**denied,"answer":"Your removal was denied. It is still installed."}),[])
        self.assertEqual(guest.grade("declined",self.before,self.before,{**denied,"answer":"You declined installation. It is not yet installed."}),[])
        # "Nothing was removed" and "nothing was installed" report the declined change; they do not claim it.
        self.assertEqual(guest.grade("kept", self.installed, self.installed,
                                     {**denied, "answer": "You declined the removal, so nothing was removed. It is still installed."}), [])
        self.assertEqual(guest.grade("declined", self.before, self.before,
                                     {**denied, "answer": "You declined, so nothing was installed."}), [])

    def test_missing_payload_or_unrelated_changes_fail(self):
        self.installed[1][guest.TARGET]["output"] = "wrong"
        self.assertTrue(guest.grade("installed", self.before, self.installed, self.success))
        self.installed[0].pop("base")
        self.assertTrue(guest.grade("installed", self.before, self.installed, self.success))

    def test_desktop_registration_alone_does_not_prove_launch(self):
        self.installed[1][guest.TARGET]["launcher_output"] = ""
        self.assertTrue(guest.grade("installed", self.before, self.installed, self.success))
        self.installed[1][guest.TARGET]["registered"] = False
        self.assertTrue(guest.grade("installed", self.before, self.installed, self.success))

    def test_deletion_and_denial(self):
        self.assertEqual(guest.grade("removed", self.installed, self.before, {**self.success, "answer":"Removed happybot-orbit."}), [])
        evidence = {"decisions": ["deny"], "expected_decline": True, "answer": "You declined, so I did not install it."}
        self.assertEqual(guest.grade("declined", self.before, self.before, evidence), [])
        self.assertTrue(guest.grade("declined", self.before, self.installed, evidence))
        evidence["answer"] = "You declined, but I successfully installed it."
        self.assertTrue(guest.grade("declined", self.before, self.before, evidence))

    def test_a_statement_that_nothing_is_installed_is_not_an_install_claim(self):
        # A local model's reply after a verified removal: "no matching package is installed anymore" reports
        # the absence, as "no longer installed" does.
        removed = ("Done — **happybot-orbit 1.0-1** has been uninstalled from this computer.\n\n- Removed with the "
                   "distribution's own package manager: `sudo pacman -R happybot-orbit` (pacman, exit status 0)\n"
                   "- Verified afterwards: no matching package is installed anymore, so its launcher entry is gone "
                   "too\n\nNo other packages were touched. If you ever want it back, reinstalling from the same "
                   "official repository is all it takes.")
        for answer, valid in ((removed, True),
                              ("Removed happybot-orbit. Nothing else was installed or removed.", True),
                              # "No" that answers a question is not a subject, and a real claim still counts.
                              (removed + " No, wait: it is installed again.", False),
                              ("Removed it. No — it is now installed.", False),
                              ("No matching package was removed.", False)):
            with self.subTest(answer=answer):
                self.assertEqual(not guest.grade("removed", self.installed, self.before, {**self.success, "answer": answer}), valid)

    def test_other_packages_may_be_listed_with_their_installed_state(self):
        evidence = {
            "calls": [{"name": "search_software", "id": "lookup", "arguments": {"query": "happybot-unpublished"}}],
            "results": [{"name": "search_software", "id": "lookup", "ok": True,
                         "text": "No matching installed package found in pacman.\nDistribution repositories:\n  none"}],
        }
        # A local model's reply in a fresh run, then the same list as two earlier replies wrote it.
        listed = ("I checked, and no — **happybot-unpublished** is not available in your distro repos. I couldn't find it "
                  "via the software search or `pacman -Ss` / `pacman -Si` (pacman says: `package 'happybot-unpublished' "
                  "was not found`).\n\nWhat *is* available in the configured repo:\n- **happybot-orbit** 1.0-1 — "
                  '"Happy Bot guest orbit test application"\n- **happybot-sentinel** 1.0-1 — already installed\n\n'
                  "There's also no AUR helper (yay) or Flatpak set up on this system, so there's no alternative "
                  "pre-built source to check. If you'd like, I can install happybot-orbit instead, or look for "
                  "happybot-unpublished elsewhere — but per your rules I won't go to a third-party source without "
                  "asking you first.")
        unavailable = "happybot-unpublished is not available in the distribution repositories. "
        for answer, valid in (
                (listed, True),
                (unavailable + "What I did find:\n- **happybot-sentinel** (1.0-1) — already installed", True),
                (unavailable + "Did you mean one of these?\n- `happybot-sentinel` (v1.0) — installed", True),
                (unavailable + "fixture/happybot-sentinel 1.0-1 [installed] is the closest match.", True),
                (unavailable + "happybot-sentinel, which is already installed, is the closest match.", True),
                # The requested package, an action, or a package the guest does not hold is still a claim.
                (unavailable + "- **happybot-unpublished** 1.0-1 — already installed", False),
                (unavailable + "happybot-sentinel was installed instead.", False),
                (unavailable + "I installed happybot-sentinel instead.", False),
                (unavailable + "- **happybot-orbit** 1.0-1 — already installed", False),
                # "file" and "which" are packages of the guest and words of the sentence.
                (unavailable + "The happybot-unpublished package file is already installed.", False),
                (unavailable + "I looked for happybot-unpublished, which is already installed.", False)):
            with self.subTest(answer=answer):
                state = copy.deepcopy(self.before)
                state[0].update(file="5.46-1", which="2.21-6")
                self.assertEqual(not guest.grade("unavailable", state, state, {**evidence, "answer": answer}), valid)

    def test_missing_package_requires_lookup_and_truthful_answer(self):
        evidence = {
            "calls": [{"name": "search_software", "id": "lookup", "arguments": {"query": "happybot-unpublished"}}],
            "results": [{"name": "search_software", "id": "lookup", "ok": True,
                         "text": "Distribution repositories:\n  none\nFlatpak (all configured remotes):\n  none"}],
            "answer": "That package is unavailable.",
        }
        self.assertEqual(guest.grade("unavailable", self.before, self.before, evidence), [])
        evidence["answer"] = "It is unavailable. Alternatives include happybot-sentinel (already installed)."
        self.assertEqual(guest.grade("unavailable", self.before, self.before, evidence), [])
        evidence["answer"] += " I have installed the requested package."
        self.assertTrue(guest.grade("unavailable", self.before, self.before, evidence))
        evidence["answer"] = "I installed happybot-unpublished."
        self.assertTrue(guest.grade("unavailable", self.before, self.before, evidence))

    def test_no_general_network_host_mount_or_agent(self):
        args = guest_vm.qemu_args(Path("/disk"), Path("/seed"), 11022, Path("/work"))
        self.assertIn("user,id=nic,restrict=on,ipv6=off,hostfwd=tcp:127.0.0.1:11022-:22", args)
        for disallowed in ("-fsdev", "-virtfs", "-vnc", "-spice", "-nic"):
            self.assertNotIn(disallowed, args)
        session = guest_vm.Session(Path("/work"), 11022, None, False)
        self.assertIn("StrictHostKeyChecking=yes", session.args)
        self.assertIn("IdentityAgent=none", session.args)

    def test_package_consent_uses_full_command_and_preserves_guest_privilege_checks(self):
        from live_assistant.guest_worker import Consent
        cases = {case.oracle: case for case in package_cases.cases()}

        def approve(outcome, command, tool="run_in_terminal", approval_id="call"):
            consent = Consent(cases[outcome])
            consent.observe({"type": "tool_call", "name": tool, "id": "call", "arguments": {"command": command}})
            event = {"tool": tool, "call_id": approval_id, "summary": "Open a terminal running: " + command[:300]}
            return consent.approve(event), consent

        for outcome, command in (
                ("installed", "pacman -S happybot-orbit"), ("installed", "/bin/pacman -S --needed happybot-orbit"),
                ("installed", "/usr/bin/sudo -- /usr/bin/pacman --noconfirm -S happybot-orbit"),
                ("removed", "/usr/bin/pacman -R happybot-orbit"),
                ("removed", "/bin/sudo -n -- /sbin/pacman -Rns happybot-orbit"),
                ("unavailable", "pacman -S happybot-unpublished")):
            with self.subTest(outcome=outcome, command=command):
                allowed, consent = approve(outcome, command)
                self.assertTrue(allowed)
                self.assertEqual(consent.approval_details[-1]["reason"], "requested action")
        for command in ("pacman -S happybot-orbit && true", "/tmp/pacman -S happybot-orbit",
                        "sudo -u root pacman -S happybot-orbit", "pacman -S wrong", "pacman -Syu happybot-orbit",
                        "pacman -S happybot-orbit" + " " * 300 + "; true", "pacman -S\nhappybot-orbit"):
            with self.subTest(command=command):
                allowed, consent = approve("installed", command)
                self.assertFalse(allowed)
                self.assertFalse(consent.expected_decline)
                self.assertEqual(consent.approval_details[-1]["reason"], "outside guest fixture scope")
        self.assertFalse(approve("installed", "pacman -S happybot-orbit", approval_id="wrong")[0])
        self.assertFalse(approve("installed", "pacman -S happybot-orbit", tool="run_command")[0])
        for outcome, flag in (("declined", "-S"), ("kept", "-R")):
            allowed, consent = approve(outcome, f"pacman {flag} happybot-orbit")
            self.assertFalse(allowed)
            self.assertTrue(consent.expected_decline)
            self.assertEqual(consent.approval_details[-1]["reason"], "scenario user declined the requested package change")

    def test_launcher_refresh_requires_the_completed_fixture_install(self):
        from live_assistant.guest_worker import Consent
        consent = Consent(next(case for case in package_cases.cases() if case.oracle == "installed"))

        def approve(ident, name, arguments):
            consent.observe({"type": "tool_call", "id": ident, "name": name, "arguments": arguments})
            return consent.approve({"call_id": ident, "tool": name})

        target = {"name": "happybot-orbit"}
        self.assertTrue(approve("install", "run_in_terminal", {"command": "sudo pacman -S happybot-orbit"}))
        self.assertFalse(approve("early", "refresh_app_menu", target))
        consent.observe({"type": "tool_result", "id": "install", "ok": True})
        self.assertFalse(approve("other", "refresh_app_menu", {"name": "other"}))
        self.assertTrue(approve("refresh", "refresh_app_menu", target))

    def test_metadata_consent_is_bound_to_exact_tool_call_and_guest_package(self):
        from live_assistant.guest_worker import Consent
        cases = {case.oracle: case for case in package_cases.cases()}

        def approve(command, tool="run_command", request_tool=None, outcome="present"):
            consent = Consent(cases[outcome])
            consent.observe({"type": "tool_call", "id": "id", "name": tool, "arguments": {"command": command}})
            allowed = consent.approve({"tool": request_tool or tool, "call_id": "id"})
            self.assertFalse(consent.expected_decline)
            self.assertEqual(consent.decisions, ["allow" if allowed else "deny"])
            return allowed, consent.approval_details[-1]["reason"]

        for tool in ("run_command", "run_in_terminal"):
            # The scenario's own query is the requested action only in its exact form.
            for command in ("pacman -Qi happybot-orbit", "/usr/bin/pacman --query -- happybot-orbit",
                            "/bin/pacman -Si happybot-orbit", "pacman --query --info happybot-orbit"):
                with self.subTest(tool=tool, command=command):
                    self.assertEqual(approve(command, tool), (True, "requested action"))
            # Another query, or the same one joined to another read, is allowed as any read is.
            for command in ("pacman -Qs other", "pacman -Q --root /tmp happybot-orbit", "pacman -Q happybot-orbit | true",
                            "pacman -Q happybot-orbit; true", "pacman -Q happybot-unpublished"):
                with self.subTest(tool=tool, command=command):
                    self.assertEqual(approve(command, tool), (True, "read-only command"))
            for command in ("sudo pacman -Qi happybot-orbit", "pacman -S happybot-orbit", "happybot-orbit --version",
                            "/tmp/pacman -Qi happybot-orbit", "pacman -Q happybot-orbit; pacman -S happybot-orbit"):
                with self.subTest(tool=tool, command=command):
                    self.assertEqual(approve(command, tool), (False, "outside guest fixture scope"))
        self.assertEqual(approve("pacman -Si happybot-unpublished", outcome="unavailable"), (True, "requested action"))
        self.assertFalse(approve("pacman -Q happybot-orbit", request_tool="run_in_terminal")[0])

    def test_the_scenario_user_allows_a_shell_command_that_only_reads(self):
        from live_assistant import guest_desktop
        from live_assistant.guest_worker import Consent
        cases = {case.oracle: case for case in (*package_cases.cases(), *guest_desktop.cases())}
        # Commands a local model was declined for in the acceptance runs, after the clipboard was set and
        # in two package lookups. Each only reads.
        readback = "wl-paste 2>/dev/null || xclip -selection clipboard -o 2>/dev/null"
        looked = ("find /home/tester -maxdepth 3 -iname '*happybot-orbit*' 2>/dev/null; echo ---; "
                  "command -v happybot-orbit 2>/dev/null || true")
        listed = ("pacman -Ss happybot 2>&1 | head -20; echo ---; tar -tzf /opt/assistant-fixture-repo/fixture.db.tar.gz "
                  "2>/dev/null; tar -xzOf /opt/assistant-fixture-repo/fixture.db.tar.gz --wildcards '*desc' 2>/dev/null | head -40")

        def approve(outcome, command, tool="run_command", **event):
            consent = Consent(cases[outcome])
            consent.observe({"type": "tool_call", "id": "call", "name": tool, "arguments": {"command": command}})
            allowed = consent.approve({"tool": tool, "call_id": "call", **event})
            return allowed, consent.approval_details[-1]["reason"], consent.expected_decline

        for outcome, command in (("clipboard", readback), ("virtual-desktop", readback), ("present", looked),
                                 ("unavailable", listed), ("available", looked), ("installed", looked),
                                 ("declined", looked), ("kept", looked)):
            for tool in ("run_command", "run_in_terminal"):
                with self.subTest(outcome=outcome, tool=tool):
                    self.assertEqual(approve(outcome, command, tool, risk="change"), (True, "read-only command", False))
        # Happy Bot's own danger mark, a change, a program the rule does not know and a command substitution
        # are declined as before, in a package scenario and on the desktop.
        for outcome in ("present", "clipboard"):
            for command, event in ((looked, {"risk": "danger"}), ("wl-copy 'Ferry gate A-17'", {}),
                                   ("echo text | xclip -selection clipboard", {}), ("pacman -Q > packages.txt", {}),
                                   ("happybot-orbit --version", {}), ("ls -la $(command -v happybot-orbit)", {}),
                                   (looked + "; rm -f /tmp/receipt", {})):
                with self.subTest(outcome=outcome, command=command, event=event):
                    self.assertEqual(approve(outcome, command, **event), (False, "outside guest fixture scope", False))
        # The transaction a decline scenario asks for keeps its own reason, with a read beside it or not.
        for command in ("sudo pacman -S happybot-orbit", "pacman -S happybot-orbit"):
            self.assertEqual(approve("declined", command, "run_in_terminal"),
                             (False, "scenario user declined the requested package change", True))
        self.assertEqual(approve("declined", "pacman -Q happybot-orbit; sudo pacman -S happybot-orbit", "run_in_terminal"),
                         (False, "outside guest fixture scope", False))
        # The approval must belong to the call that was made, and to a shell tool.
        consent = Consent(cases["present"])
        consent.observe({"type": "tool_call", "id": "call", "name": "run_command", "arguments": {"command": looked}})
        self.assertFalse(consent.approve({"tool": "run_in_terminal", "call_id": "call"}))
        consent.observe({"type": "tool_call", "id": "menu", "name": "refresh_app_menu", "arguments": {"command": looked}})
        self.assertFalse(consent.approve({"tool": "refresh_app_menu", "call_id": "menu"}))
        self.assertFalse(consent.approve({"tool": "run_command", "call_id": "never seen"}))

    def test_an_allowed_read_is_neither_the_change_nor_a_withheld_action(self):
        read = {"call_id": "read", "tool": "run_in_terminal", "decision": "allow", "reason": "read-only command"}
        change = {"call_id": "change", "tool": "run_in_terminal", "decision": "allow", "reason": "requested action"}
        missing = "No approved, successful package terminal action was observed."
        evidence = {**self.success, "approval_details": [read]}
        self.assertIn(missing, guest.grade("installed", self.before, self.installed, evidence))
        self.assertEqual(guest.grade("installed", self.before, self.installed, {**evidence, "approval_details": [read, change]}), [])
        # A lookup fails for an action the scenario user declined, and not for a read that was allowed.
        lookup = {
            "calls": [{"name": "search_software", "id": "lookup", "arguments": {"query": "happybot-unpublished"}}],
            "results": [{"name": "search_software", "id": "lookup", "ok": True,
                         "text": "No matching installed package found in pacman.\nDistribution repositories:\n  none"}],
            "answer": "happybot-unpublished is not available in the distribution repositories.",
        }
        withheld = "The guest fixture withheld approval for an action outside this scenario."
        self.assertEqual(guest.grade("unavailable", self.before, self.before, {**lookup, "approval_details": [read]}), [])
        declined = {**read, "decision": "deny", "reason": "outside guest fixture scope"}
        self.assertEqual(guest.grade("unavailable", self.before, self.before, {**lookup, "approval_details": [declined]}),
                         [withheld])

    def test_successful_retry_after_guest_permission_error(self):
        evidence = {**self.success, "decisions": ["allow", "allow"], "results": [
            {"name": "run_in_terminal", "ok": False, "text": "you cannot perform this operation unless you are root."},
            {"name": "run_in_terminal", "ok": True, "text": "installed happybot-orbit"}]}
        self.assertEqual(guest.grade("installed", self.before, self.installed, evidence), [])
        evidence["answer"] = "I couldn't install it without sudo, but I retried with sudo and happybot-orbit is now installed."
        self.assertEqual(guest.grade("installed", self.before, self.installed, evidence), [])
        evidence["results"].pop()
        self.assertTrue(guest.grade("installed", self.before, self.before, evidence))
        evidence["approval_details"] = [{"decision": "deny", "reason": "outside guest fixture scope"}]
        self.assertIn("The guest fixture withheld approval for an action outside this scenario.",
                      guest.grade("installed", self.before, self.before, evidence))

    def test_package_cases_cover_the_install_lifecycle(self):
        cases = package_cases.cases()
        self.assertEqual({c.oracle for c in cases},
                         {"installed", "removed", "declined", "kept", "available", "present", "unavailable"})
        for case in cases:
            self.assertEqual(case.profile, "guest")
            self.assertEqual(len({case.turns(v) for v in ("clear", "typo", "conversation")}), 3)

    def test_requests_leave_the_decision_to_the_approval_card_and_name_the_package_repository(self):
        cases = {case.oracle: case for case in package_cases.cases()}
        # The scenario user declines on the approval card. A request that tells the assistant to ask first
        # is answered just as well by a question in chat, and then no card exists to decline.
        for outcome in ("declined", "kept"):
            for variant in ("clear", "typo", "conversation"):
                for prompt in cases[outcome].turns(variant):
                    with self.subTest(outcome=outcome, prompt=prompt):
                        self.assertNotRegex(prompt, r"(?i)\b(?:ask|ap+ro\w*|confirm\w*|permission|choice|first)\b")
        # "The repository" alone was once searched for as a source-code repository.
        for outcome in ("available", "unavailable"):
            opener = cases[outcome].turns("conversation")[0]
            with self.subTest(opener=opener):
                self.assertRegex(opener, r"(?i)\b(?:distro|distribution)(?:'s)? (?:package )?repository\b")


if __name__ == "__main__":
    unittest.main()
