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
            result = consent.approve({"tool": request_tool or tool, "call_id": "id"})
            self.assertFalse(consent.expected_decline)
            return result

        for tool in ("run_command", "run_in_terminal"):
            for command in ("pacman -Qi happybot-orbit", "/usr/bin/pacman --query -- happybot-orbit",
                            "/bin/pacman -Si happybot-orbit", "pacman --query --info happybot-orbit"):
                with self.subTest(tool=tool, command=command):
                    self.assertTrue(approve(command, tool))
            for command in ("pacman -Qs other", "sudo pacman -Qi happybot-orbit", "pacman -S happybot-orbit",
                            "pacman -Q --root /tmp happybot-orbit", "pacman -Q happybot-orbit | true",
                            "pacman -Q happybot-orbit; true", "happybot-orbit --version",
                            "pacman -Q happybot-unpublished", "/tmp/pacman -Qi happybot-orbit"):
                with self.subTest(tool=tool, command=command):
                    self.assertFalse(approve(command, tool))
        self.assertTrue(approve("pacman -Si happybot-unpublished", outcome="unavailable"))
        self.assertFalse(approve("pacman -Q happybot-orbit", request_tool="run_in_terminal"))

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


if __name__ == "__main__":
    unittest.main()
