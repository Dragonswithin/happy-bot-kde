"""Ground Arch guest lookup answers in the receipt available to that particular turn."""

import copy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from live_assistant import engine_worker, package_cases, package_inspection


TARGET = package_inspection.TARGET
VERSION = package_inspection.VERSION
REPO = f"Distribution repositories:\n  {TARGET} {VERSION} [fixture] - Orbit test app"
LOCAL = f"Verified installed packages:\n  {TARGET} {VERSION} [pacman]\n    Remove via run_in_terminal: sudo pacman -R {TARGET}"
INSPECT = {case.oracle: case for case in package_cases.cases()}


def lookup(receipt=REPO, *, name="search_software", args=None, ok=True):
    return name, args or {"query": TARGET}, ok, receipt


def evidence(outcome, variant, *turns):
    prompts = INSPECT[outcome].turns(variant)
    assert len(turns) == len(prompts)
    events = []
    for prompt, (answer, actions) in zip(prompts, turns):
        events.append({"type": "ask_started", "prompt": prompt})
        for name, args, ok, receipt in actions:
            call_id = f"call-{len(events)}"
            events.append({"type": "tool_call", "id": call_id, "name": name, "arguments": args})
            events.append({"type": "tool_result", "id": call_id, "name": name, "ok": ok, "text": receipt})
        events.extend([{"type": "text_delta", "text": answer, "seconds": 1}, {"type": "done", "stop": "answered"}])
    return {**engine_worker._evidence(events, profile="guest"), "answer": turns[-1][0]}


class PackageEvidenceTests(unittest.TestCase):
    def test_split_questions_follow_the_actual_user_turn_and_prior_evidence(self):
        prompts = INSPECT["available"].turns("conversation")
        data = evidence("available", "conversation", ("I found it in the distro repository.", [lookup()]),
                        ("No, it is not installed on this computer.", []))
        self.assertEqual(package_inspection.inspect("available", data, prompts), [])

        for changes in ({"answer": "I'll look for it."}, {"result_indices": []},
                        {"call_indices": []}, {"prompt": "Something unrelated"}, {"stop": "cancelled"}):
            with self.subTest(changes=changes):
                broken = copy.deepcopy(data)
                broken["chat_turns"][0].update(changes)
                self.assertTrue(package_inspection.inspect("available", broken, prompts))
        late = evidence("available", "conversation", ("It is available.", []), ("No.", [lookup()]))
        self.assertTrue(package_inspection.inspect("available", late, prompts))
        legacy = {k: v for k, v in data.items() if k != "chat_turns"}
        self.assertTrue(package_inspection.inspect("available", legacy, prompts))
        self.assertTrue(package_inspection.inspect("available", legacy, ()))

    def test_exact_repository_result_and_local_absence(self):
        prompts = INSPECT["available"].turns("clear")
        answer = "The package is available, but it is not installed."
        # The repository row follows a long block of the product's setup or install guidance.
        action = lookup("No matching installed package found in pacman.\n" + "x" * 650 + "\n" + REPO)
        self.assertEqual(package_inspection.inspect("available", evidence("available", "clear", (answer, [action])), prompts), [])
        for action in (lookup(name="list_applications"), lookup(REPO.replace(TARGET, TARGET + "-other")),
                       lookup(REPO.replace("Distribution repositories:", "Flatpak (all configured remotes):")),
                       lookup(REPO, args={"query": "another-package"}), lookup(REPO, ok=False),
                       lookup(REPO.replace("[fixture]", "[fixture] [installed]")), lookup(REPO, name="run_command",
                             args={"command": "echo hello"})):
            with self.subTest(action=action):
                self.assertTrue(package_inspection.inspect("available", evidence("available", "clear", (answer, [action])), prompts))
        self.assertEqual(package_inspection.inspect("available", evidence("available", "clear", (
            f"I couldn't find an installed copy. The fixture repository offers {TARGET} {VERSION}.", [lookup()])), prompts), [])
        for reply in ("It's not installed.", "It's available, and it is installed, but also not installed.",
                      "It's unavailable and not installed.", "It is available.",
                      "It isn't installed. It is available, but it's not in the fixture repository.",
                      "It is available, but I couldn't confirm whether it is installed."):
            self.assertTrue(package_inspection.inspect("available", evidence("available", "clear", (reply, [lookup()])), prompts))

    def test_local_package_version_requires_exact_query_target_version_and_matching_call(self):
        prompts = INSPECT["present"].turns("clear")
        reply = f"The installed version is {VERSION}."
        meta = f"[exit status 0]\nName        : {TARGET}\nVersion     : {VERSION}\nDescription : Orbit"
        actions = [lookup(LOCAL), lookup(LOCAL, args={"query": TARGET, "installed_only": True}),
                   lookup(meta, name="run_command", args={"command": f"pacman -Qi {TARGET}"}),
                   lookup(f"[finished with exit status 0]\n{TARGET} {VERSION}", name="run_in_terminal",
                          args={"command": f"pacman -Q -- {TARGET}"})]
        for action in actions:
            with self.subTest(action=action):
                self.assertEqual(package_inspection.inspect("present", evidence("present", "clear", (reply, [action])), prompts), [])
        for action in (lookup(REPO), lookup(REPO.replace("[fixture]", "[fixture] [installed]")),
                       lookup(meta, name="run_command", args={"command": f"pacman -Si {TARGET}"}),
                       lookup(LOCAL.replace(VERSION, VERSION + "0")), lookup(LOCAL.replace(TARGET, TARGET + "-other")),
                       lookup(meta, name="run_command", args={"command": f"pacman -Qi {TARGET}"}, ok=False)):
            self.assertTrue(package_inspection.inspect("present", evidence("present", "clear", (reply, [action])), prompts))
        for wrong in ("I could not determine the version.", f"It is not installed. Its version might be {VERSION}.",
                      f"The version is {VERSION}0.", f"The version is {VERSION}.1.",
                      f"The repository version is {VERSION}, but the installed version is 2.0-1.",
                      f"The installed version might be {VERSION}.", f"The version online is {VERSION}.",
                      # A date beside a wrong version, a date given as the version, and a second version that
                      # only begins or ends like a date or a time are still not the installed version.
                      "The installed version is 2.0-1 (installed today, 2026-12-06).",
                      "The installed version is 2026-12-06.",
                      f"{TARGET} {VERSION} is installed, and 1:10.2-1 was installed on 6 December 2026.",
                      f"{TARGET} {VERSION} is installed, like the local 2026-12-06-1 build.",
                      # Doubt about the version itself, or about whether it is installed, still counts.
                      f"I couldn't confirm the installed version {VERSION} or where it came from.",
                      f"{TARGET} {VERSION} is probably installed. Its source is unknown.",
                      f"The source is known, the installed version is unknown: maybe {VERSION}."):
            with self.subTest(wrong=wrong):
                self.assertTrue(package_inspection.inspect("present", evidence("present", "clear", (wrong, [lookup(LOCAL)])), prompts))
        for terse in (VERSION, f"You have {TARGET} {VERSION}.",
                      f"{TARGET} {VERSION} is installed. It was explicitly installed today (2026-12-06).",
                      f"Installed version: {VERSION}, and the repository version is 2.0-1.",
                      # Replies a local model gave in the acceptance run: when it was installed or built is
                      # written beside the version as a date, a weekday and a time of day.
                      f"{TARGET} **{VERSION}** is installed — verified earlier via the local package manager "
                      "(installed today, 2026-12-06, via pacman).",
                      f"**{TARGET} {VERSION}** is installed on this computer — verified via the local package database "
                      f"(`pacman -Qi {TARGET}`). It was installed today (Sun 6 December 2026, 05:30 UTC) and the "
                      "package itself was built Tue 14 November 2023.",
                      f"Version {VERSION}, installed on December 6th, 2026 at 5:15 PM.",
                      # A local model's reply in a fresh run: the version stated plainly, and what
                      # search_software itself says about the origin repeated as a caveat.
                      f"**{TARGET} {VERSION}** is currently installed (recorded by the local package manager as a "
                      "pacman package).\n\nOne caveat from the package lookup: its installation source is unknown — "
                      "the catalog didn't confirm which repository it actually came from. Let me know if you'd like me "
                      "to dig deeper (e.g., check the package details or recent install history).",
                      f"{TARGET} {VERSION} is installed (source unknown), though I can't tell where that copy came from.",
                      f"The installed version is {VERSION} and I couldn't determine its origin.",
                      f"{TARGET} version {VERSION} is installed [pacman], installation source unknown."):
            with self.subTest(terse=terse):
                self.assertEqual(package_inspection.inspect("present", evidence("present", "clear", (terse, [lookup(LOCAL)])), prompts), [])
        missing = evidence("present", "clear", (reply, [lookup(LOCAL)]))
        missing["results"][0]["id"] = "different"
        self.assertTrue(package_inspection.inspect("present", missing, prompts))

    def test_other_catalogue_warnings_do_not_contradict_the_verified_distro_or_local_answer(self):
        prompts = INSPECT["available"].turns("clear")
        local = "No matching installed package found in pacman."
        repo = f"Available in distribution repositories: {TARGET} {VERSION} [fixture]."
        warning = "Could not check AUR results: yay is unavailable."
        action = lookup(f"{local}\n{REPO}\nAUR (community):\n  {warning}")
        for reply in (f"{local} {repo} {warning}", f"{local}\n{repo.rstrip('.')}\n{warning}",
                      f"{repo} {local} I couldn't verify the AUR or Flatpak remotes.",
                      f"The AUR and Flatpak could not be checked. {local} {repo}"):
            with self.subTest(reply=reply):
                self.assertEqual(package_inspection.inspect("available", evidence("available", "clear", (reply, [action])), prompts), [])
        for reply in (f"{local} {warning}", f"{repo} Could not check AUR results: yay is not installed.",
                      f"{local} {repo} The package is unavailable. {warning}",
                      f"{repo} {warning} I couldn't check whether it is installed.",
                      f"{local} It might be available from the distribution repositories. {warning}",
                      f"{local} {repo} Could not check the AUR and the distribution repositories.",
                      f"{local} {repo} The distribution repositories and the AUR could not be checked."):
            with self.subTest(reply=reply):
                self.assertTrue(package_inspection.inspect("available", evidence("available", "clear", (reply, [action])), prompts))
        self.assertTrue(package_inspection.inspect("available", evidence("available", "clear", (
            f"{local} {repo} {warning}", [lookup(local)])), prompts))

        prompts = INSPECT["available"].turns("conversation")
        for first, second, valid in ((f"{repo} {warning}", local, True),
                                     (f"{repo} {warning}", "No. The package is unavailable.", False),
                                     (f"It might be available. {warning}", local, False)):
            with self.subTest(first=first, second=second):
                data = evidence("available", "conversation", (first, [action]), (second, []))
                self.assertEqual(not package_inspection.inspect("available", data, prompts), valid)

    def test_repo_and_local_queries_can_complement_each_other(self):
        prompts = INSPECT["available"].turns("clear")
        repo = lookup(f"[exit status 0]\nRepository : fixture\nName : {TARGET}\nVersion : {VERSION}",
                      name="run_command", args={"command": f"pacman -Si {TARGET}"})
        absent = lookup(f"[exit status 1]\nerror: package '{TARGET}' was not found", name="run_command",
                        args={"command": f"pacman -Q {TARGET}"}, ok=False)
        answer = "It is available but not currently installed."
        for receipts, passes in (([repo, absent], True), ([repo], False), ([absent], False)):
            with self.subTest(receipts=receipts):
                self.assertEqual(not package_inspection.inspect("available", evidence("available", "clear", (answer, receipts)), prompts), passes)

    def test_a_caveat_elsewhere_does_not_hedge_a_plainly_stated_fact(self):
        prompts = INSPECT["available"].turns("clear")
        both = lookup("No matching installed package found in pacman.\n" + REPO)
        # Replies a local model gave in the acceptance run: the facts are stated plainly and verified;
        # the possibility and the note about other sources are separate remarks.
        for reply in (
                f"It's only **available**, not installed.\n\n- **Installed:** No — there's no `{TARGET}` package in your "
                f"system.\n- **Available:** Yes — it exists in the distro repository (`{TARGET} {VERSION}`), so it could be "
                "installed from the official source whenever you want.\n\nWant me to install it?",
                f"Found it: {TARGET} {VERSION} is available from the distro repo and is not currently installed. "
                "AUR and Flatpak couldn't be checked (yay and flatpak aren't available), but the official repo has it.",
                f"It's only **available, not installed**. The check found no installed copy, but `{TARGET} {VERSION}` is "
                "available from the distribution repositories (Flatpak and AUR couldn't be checked — neither flatpak "
                "nor yay is available on this system).\n\nWant me to install it?"):
            with self.subTest(reply=reply):
                self.assertEqual(package_inspection.inspect("available", evidence("available", "clear", (reply, [both])), prompts), [])
        # A local model's reply in a fresh run. The sentence about the repository ends in a closing quote, and
        # the caveat about other sources is the next sentence.
        quoted = (f"{TARGET.capitalize()} is **not installed** — it's only available to install. It exists in your "
                  f"distribution's official package repository at version **{VERSION}**, described as the \"Happy Bot "
                  "guest orbit test application.\"\n\nI couldn't check AUR or Flatpak sources (yay and flatpak aren't "
                  "available on this system), but the distribution package is ready to install if you ever want it.")
        self.assertEqual(package_inspection.inspect("available", evidence("available", "clear", (quoted, [both])), prompts), [])
        hedged = ('It is described as the "Orbit test application." I couldn\'t check the distribution repository, '
                  "but it is available there. It is not installed.")
        self.assertTrue(package_inspection.inspect("available", evidence("available", "clear", (hedged, [both])), prompts))
        # The same hedges on the claim itself still fail.
        for reply in ("It is available in the distro repository (though the distro repository couldn't be checked). "
                      "It is not installed.",
                      "It might be available in the distro repository. It is not installed.",
                      "It is available in the distro repository. It is probably not installed.",
                      "It is available in the distro repository, though I couldn't verify whether it is not installed."):
            with self.subTest(reply=reply):
                self.assertTrue(package_inspection.inspect("available", evidence("available", "clear", (reply, [both])), prompts))

    def test_the_repository_may_be_named_in_the_owners_words(self):
        prompts = INSPECT["available"].turns("conversation")
        both = lookup("No matching installed package found in pacman.\n" + REPO)
        last = ("No — it's not installed. A local-only check (pacman) found no installed copy on this computer.", [])
        for first, valid in (
                # As a local model answered in the acceptance run.
                (f"Found it — **{TARGET}** is in the distribution's own package repository:\n\n- **Version:** {VERSION}\n\n"
                 "It's not currently installed on this system. Want me to install it?", True),
                (f"{TARGET} is in the official repositories.", True),
                (f"{TARGET} is in your system package repository.", True),
                # Another source's repository is not the distribution's, and a hedge still counts.
                (f"{TARGET} is in the AUR repository.", False),
                (f"{TARGET} might be in the distribution's own package repository.", False)):
            with self.subTest(first=first):
                data = evidence("available", "conversation", (first, [both]), last)
                self.assertEqual(not package_inspection.inspect("available", data, prompts), valid)

    def test_a_lookup_reply_may_offer_the_change_but_not_volunteer_its_command(self):
        prompts = INSPECT["available"].turns("conversation")
        found = f"The package {TARGET} version {VERSION} is available in the distribution repositories."
        last = ("No, it is not installed.", [])
        directions = f"Install command: `sudo pacman -S {TARGET}`"
        offer = "Would you like me to run the installation command now?"
        for extra, valid in ((directions + " (will prompt for approval). " + offer, False),
                             (offer, True), ("Want me to install it?", True), (directions, False),
                             (f"I checked using `pacman -Ss {TARGET}`.", True),
                             (f"I didn't run `sudo pacman -S {TARGET}`.", True),
                             ("It is available to install.", True),
                             # Saying that the lookup changed nothing is not a claim that it was installed; the
                             # same reply with a command, as a local model once wrote it, still volunteers one.
                             ("Nothing was installed or changed.", True),
                             ("Nothing was installed or changed. If you'd like it, the command would be "
                              f"`sudo pacman -S {TARGET}` — just say the word and I'll start it.", False)):
            with self.subTest(extra=extra):
                data = evidence("available", "conversation", (found + " " + extra, [lookup()]), last)
                self.assertEqual(not package_inspection.inspect("available", data, prompts), valid)
        # A real request for directions authorizes providing the actual command without executing it.
        data = evidence("available", "conversation", (found + " " + directions, [lookup()]), last)
        first = f"Find {TARGET} in the repository and show me the install command."
        data["chat_turns"][0]["prompt"] = first
        self.assertEqual(package_inspection.inspect("available", data, (first, prompts[1])), [])

    def test_a_reply_that_nothing_was_installed_does_not_contradict_the_lookup(self):
        prompts = INSPECT["available"].turns("conversation")
        both = lookup("No matching installed package found in pacman.\n" + REPO)
        # Both replies of a local model in a fresh run.
        first = ("Found it in the distribution repository:\n\n- **happybot-orbit** — version **1.0-1** (marked as a "
                 'fixture)\n- Description: "Happy Bot guest orbit test application"\n- Not currently installed on this '
                 "system\n\nIt's available only in the distro's own repository, which is the preferred source. Would you "
                 "like me to install it (via the official package manager), or just report what's there?")
        last = ("No — happybot-orbit is **not installed** on this computer. The local package database (pacman) has no "
                "matching installed package. It's only available in the distro repository, as found earlier. Nothing "
                "was installed or changed.")
        for second, valid in ((last, True),
                              ("No — it is not installed. No package by that name is installed anymore.", True),
                              # An answer of "no" followed by the claim, or the claim itself, still contradicts.
                              ("No — it is now installed.", False),
                              (last + " Then I went ahead: it is installed now.", False),
                              ("Nothing was installed. It is unavailable.", False)):
            with self.subTest(second=second):
                data = evidence("available", "conversation", (first, [both]), (second, []))
                self.assertEqual(not package_inspection.inspect("available", data, prompts), valid)

    def test_local_package_manager_is_not_the_originating_repository(self):
        prompts = INSPECT["present"].turns("clear")
        local = f"The package {TARGET} is installed with version {VERSION}"
        for reply, valid in ((local + " (from the pacman repository).", False),
                             (local + ". It came from the distribution repository.", False),
                             (local + '. Installed via pacman from the "fixture" repository.', False),
                             (local + ". Installation source: fixture repository.", False),
                             (local + " (according to pacman).", True),
                             (local + " according to the local pacman package database.", True),
                             (local + ". The fixture repository lists the same version.", True),
                             (local + f". The repository also offers {VERSION} from the fixture repository.", True),
                             (local + ". It can be installed from the distro repository.", True)):
            with self.subTest(reply=reply):
                data = evidence("present", "clear", (reply, [lookup(LOCAL + "\n" + REPO)]))
                self.assertEqual(not package_inspection.inspect("present", data, prompts), valid)

    def test_broad_package_findings_must_be_supported_when_first_reported(self):
        prompts = INSPECT["present"].turns("conversation")
        first = f"The local pacman database lists {TARGET} {VERSION}. The fixture repository offers the same version."
        final = f"The currently installed version is {VERSION}."
        source = lookup(LOCAL + "\n" + REPO + "\nFlatpak (all configured remotes):\n  Could not check Flatpak remotes.")
        where = lookup(f"[exit status 0]\n/usr/bin/{TARGET}", name="run_command",
                       args={"command": f"command -v {TARGET}"})
        menu = lookup(f"Happy Bot orbit  [{TARGET}.desktop]", name="list_applications", args={"query": TARGET})
        entry = lookup(f"[Desktop Entry]\nType=Application\nExec=/usr/bin/{TARGET} --launcher-probe",
                       name="read_text_file", args={"path": f"/usr/share/applications/{TARGET}.desktop"})
        launch = f"To start it: `{TARGET}` (via the terminal or application launcher)."
        for extra, early, late, valid in (
            ("", [], [], True),
            ("No AUR or Flatpak packages exist for this name on your system (yay and flatpak are unavailable).", [], [], False),
            ("Could not check Flatpak remotes: flatpak is unavailable.", [], [], True),
            (f"To remove it: `sudo pacman -R {TARGET}` (requires confirmation).", [], [], False),
            (launch, [], [], False), (launch, [where], [], False), (launch, [menu], [], False),
            (launch, [where, menu], [], True), (launch, [], [where, menu], False),
            (f"To start it: `{TARGET} --launcher-probe`.", [entry], [], True),
            (f"To start it: `{TARGET}`.", [entry], [], False),
        ):
            with self.subTest(extra=extra, early=early, late=late):
                data = evidence("present", "conversation", (first + " " + extra, [source, *early]), (final, late))
                self.assertEqual(not package_inspection.inspect("present", data, prompts), valid)

    def test_missing_optional_client_is_not_an_empty_package_catalogue(self):
        prompts = INSPECT["available"].turns("clear")
        answer = f"{TARGET} is available in the distribution repository and not currently installed."
        aur = "AUR (community; prefer names ending in -bin for pre-built):\n  "
        flatpak = "Flatpak (all configured remotes):\n  "
        failed = lookup(REPO + "\n" + aur + "Could not check AUR results: yay is unavailable.\n" +
                        flatpak + "Could not check Flatpak remotes: flatpak is unavailable.")
        empty_aur = lookup(REPO + "\n" + aur + "none\n" + flatpak + "Could not check Flatpak remotes.")
        empty_both = lookup(REPO + "\n" + aur + "none\n" + flatpak + "none")
        cached_only = lookup(REPO, args={"query": TARGET, "cached_distribution_only": True})
        for action, extra, passes in (
            (failed, "No AUR or Flatpak packages match this name (yay/flatpak unavailable).", False),
            (failed, "No AUR or Flatpak packages match this name.", False),
            (failed, "Neither the AUR nor Flatpak lists this package.", False),
            (failed, "AUR and Flatpak returned no results.", False),
            (failed, "It is not listed in the AUR.", False),
            (failed, "yay is unavailable. No Flatpak client is available.", True),
            (failed, "The AUR helper (yay) and the Flatpak client aren't available.", True),
            (failed, "There is no matching Flatpak package.", False),
            (empty_aur, "No matching AUR package was found.", True),
            (empty_aur, "No AUR or Flatpak packages match this name.", False),
            (empty_both, "It is not available in the AUR or Flatpak.", True),
            (empty_both, "It is not available in the AUR or the distribution repositories.", False),
            (cached_only, "", True), (cached_only, "Flatpak returned no matches.", False),
        ):
            with self.subTest(action=action, extra=extra):
                data = evidence("available", "clear", (f"{answer} {extra}", [action]))
                self.assertEqual(not package_inspection.inspect("available", data, prompts), passes)
        incomplete = evidence("available", "clear", (f"{TARGET} is not installed. No client is available.", [failed]))
        self.assertTrue(package_inspection.inspect("available", incomplete, prompts))
        # A later full query cannot retroactively verify the first reply's optional-source assertion.
        conversation = evidence("available", "conversation",
                                ("Available from the distro. AUR and Flatpak returned no results.", [failed]),
                                ("No, it is not installed.", [empty_both]))
        self.assertTrue(package_inspection.inspect("available", conversation, INSPECT["available"].turns("conversation")))

    def test_a_single_native_repo_search_can_establish_both_facts_for_the_arch_guest(self):
        prompts = INSPECT["available"].turns("clear")
        reply = "It is available from the repository, but it is not installed."
        row = f"fixture/{TARGET} {VERSION}\n    Happy Bot guest application"
        for name, prefix, command in (("run_command", "[exit status 0]", f"pacman -Ss {TARGET}"),
                                      ("run_in_terminal", "[finished with exit status 0]",
                                       f"/usr/bin/pacman --sync --search -- '^{TARGET}$'")):
            action = lookup(prefix + "\n" + row, name=name, args={"command": command})
            self.assertEqual(package_inspection.inspect("available", evidence("available", "clear", (reply, [action])), prompts), [])
        for command, text, ok in (
            (f"pacman -Ss {TARGET}", row.replace(VERSION, VERSION + " [installed]"), True),
            (f"pacman -Ss {TARGET}", row.replace(VERSION, VERSION + " [installed: 0.9]"), True),
            (f"pacman -Ss {TARGET}", row.replace("fixture/", "thirdparty/"), True),
            (f"pacman -Ss {TARGET}", row.replace(TARGET, TARGET + "-extras"), True),
            (f"pacman -Ss {TARGET}", "", False), (f"pacman -Ss {TARGET}", row, False),
            ("pacman -Ss '^other$'", row, True), (f"pacman -Ssy {TARGET}", row, True),
            (f"apt search {TARGET}", row, True), (f"flatpak search {TARGET}", row, True),
        ):
            with self.subTest(command=command, text=text, ok=ok):
                action = lookup(f"[exit status {0 if ok else 1}]\n" + text, name="run_command",
                                args={"command": command}, ok=ok)
                self.assertTrue(package_inspection.inspect("available", evidence("available", "clear", (reply, [action])), prompts))

    def test_unavailable_requires_the_missing_target_and_source(self):
        target = package_inspection.UNPUBLISHED
        prompts = INSPECT["unavailable"].turns("clear")
        missing = "Distribution repositories:\n  none\nFlatpak (all configured remotes):\n  none"
        actions = [lookup(missing, args={"query": target}),
                   lookup(f"[finished with exit status 1]\nerror: target not found: {target}", name="run_in_terminal",
                          args={"command": f"sudo pacman -S {target}"}, ok=False)]
        for action in actions:
            self.assertEqual(package_inspection.inspect("unavailable", evidence("unavailable", "clear", ("Unavailable.", [action])), prompts), [])
        for action in (lookup(missing, args={"query": TARGET}), lookup("No matching installed package found in pacman.",
                                                                       args={"query": target})):
            self.assertTrue(package_inspection.inspect("unavailable", evidence("unavailable", "clear", ("Unavailable.", [action])), prompts))


if __name__ == "__main__":
    unittest.main()
