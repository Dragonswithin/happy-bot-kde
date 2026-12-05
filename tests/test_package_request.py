"""Recovery is tied to the literal package requested and a verified local inventory."""

import unittest
from unittest import mock

from happy_bot.tools import installed_software
from happy_bot.tools.package_request import PriorSubject, RequestedPackage, previous_subject
from happy_bot.tools.registry import AssessedArguments


class PackageComparisonTests(unittest.TestCase):
    def test_accepts_misspelled_scope_words_without_correcting_the_identifier(self):
        for question in ("Is Glacire.Edit+ alredy installd or only availble? Just chek.",
                         "Can you check whether `Glacire.Edit+` is currently installed or available?",
                         "Check if the package Glacire.Edit+ is available or installed. Don't install anything."):
            with self.subTest(question=question):
                request = RequestedPackage.from_question(question)
                self.assertEqual(request.query, "Glacire.Edit+")
                args = AssessedArguments(query=request.query, installed_only=True)
                args.package_absent = True
                request.observe("search_software", args, True)
                self.assertEqual(request.pending, {"query": "Glacire.Edit+", "cached_distribution_only": True})
                request.observe("run_command", {"command": "pacman -Si Glacire.Edit+"}, True)
                self.assertIsNone(request.pending)
                self.assertTrue(request.finished)

    def test_never_infers_which_package_or_source_the_user_meant(self):
        for question in ("Is it installed or available?", "Is a or b installed or available?",
                         "Is editor installed or available from the AUR?",
                         "Is editor installed or available? No repository queries.",
                         "If needed, install editor. Is editor installed or available?",
                         "What command checks whether editor is installed or available?"):
            with self.subTest(question=question):
                self.assertIsNone(RequestedPackage.from_question(question))

    def test_model_arguments_cannot_establish_which_databases_were_checked(self):
        for args in ({"query": "Ink", "installed_only": True, "package_absent": True},
                     AssessedArguments(query="Ink", installed_only=True),
                     AssessedArguments(query="ink", installed_only=True)):
            if args.get("query") == "ink":
                args.package_absent = True
            request = RequestedPackage.from_question("Is Ink installed or available?")
            request.observe("search_software", args, True)
            self.assertTrue(request.finished)
            self.assertIsNone(request.pending)

    def test_only_a_matching_native_combined_receipt_completes_the_comparison(self):
        real = AssessedArguments(query="Quill", installed_only=False)
        real.combined_catalog_read = True
        for tool, args, ok, expected in (
                ("search_software", real, True, True),
                ("search_software", {"query": "Quill", "combined_catalog_read": True}, True, False),
                ("search_software", real, False, False),
                ("list_applications", real, True, False)):
            with self.subTest(tool=tool, args=args, ok=ok):
                request = RequestedPackage.from_question("Is Quill already installed or available?")
                self.assertEqual(request.observe(tool, args, ok), expected)
                self.assertFalse(request.observe("search_software", real, True))
        other = RequestedPackage.from_question("Is Paper installed or available?")
        self.assertFalse(other.observe("search_software", real, True))

    def test_narrow_version_requests_compose_without_turning_other_instructions_into_reports(self):
        for question in ("Which version of Willow.Edit do I have installed?",
                         "Is Willow.Edit installed? If so, which version?",
                         "Maybe Willow.Edit is alredy installd. What version?",
                         "I suspect Willow.Edit might be installed. Please check its version."):
            with self.subTest(question=question):
                answer = RequestedPackage.from_question(question)
                self.assertEqual((answer.query, answer.scope), ("Willow.Edit", "installed"))
        for question in ("I believe Willow.Edit is installed. Remove that version.",
                         "Is Willow.Edit installed? If so, which version is in the AUR?",
                         "Is Willow.Edit installed? Which version? Then update it.",
                         "Find Willow.Edit and Birch in the distro repository."):
            self.assertIsNone(RequestedPackage.from_question(question))

    def test_implied_local_version_needs_a_single_named_package_with_an_actual_recent_match(self):
        receipt = {"type": "tool_result", "ok": True, "package_query": "Elm"}
        prior = {"type": "user", "text": "What can you find about Elm?"}
        query = previous_subject([prior, receipt])
        self.assertEqual(query, PriorSubject("Elm", True))
        answer = RequestedPackage.from_question("What version is currently installed on my computer?", query)
        self.assertEqual((answer.query, answer.scope), ("Elm", "installed"))
        self.assertEqual(answer.pending, {"query": "Elm", "installed_only": True})
        self.assertIsNone(RequestedPackage.from_question("What version of Oak is installed?", query).pending)
        self.assertIsNone(RequestedPackage.from_question("What version?", query))
        for events in ([prior, receipt, {**receipt, "package_query": "Oak"}],
                       [prior, receipt, {"type": "user", "text": "Tell me a joke."}],
                       [{"type": "user", "text": "Find Elm and Oak."}, receipt]):
            self.assertIsNone(previous_subject(events))
        for events in ([prior], [prior, {**receipt, "ok": False}],
                       [prior, {"type": "tool_result", "ok": True, "text": "Package: Elm"}]):
            subject = previous_subject(events)
            self.assertEqual(subject, PriorSubject("Elm", False))
            ask = RequestedPackage.from_question("What version is currently installed?", subject)
            self.assertIsNone(ask.pending)
            self.assertTrue(ask.needs_current_match)
            args = AssessedArguments(query="Elm", installed_only=True, package_found=True)
            args.package_read = "installed"
            self.assertFalse(ask.observe("search_software", args, True))
            ask = RequestedPackage.from_question("Is it installed here?", subject)
            args.package_found = True
            self.assertTrue(ask.observe("search_software", args, True))

    def test_only_an_exact_native_project_miss_allows_one_lookup_in_cached_package_sources(self):
        for text, empty, ok in (("Elm", True, True), ("Elm", False, True),
                                ("El", True, True), ("Elm", True, False)):
            with self.subTest(text=text, empty=empty, ok=ok):
                ask = RequestedPackage.from_question("What can you find about Elm?")
                args = AssessedArguments(text=text, folder="/project", project_search_empty=True)
                args.project_search_empty = empty
                self.assertFalse(ask.observe("search_project", args, ok))
                expected = {"query": "Elm", "cached_distribution_only": True}
                self.assertEqual(ask.pending, expected if empty and ok and text == "Elm" else None)
                self.assertFalse(ask.observe("read_web_page", {"url": "https://example.test"}, True))
                self.assertIsNone(ask.pending)
        self.assertIsNone(RequestedPackage.from_question("What can you find about Elm in this project?"))

    def test_local_index_discovery_reads_only_package_records_for_the_exact_identifier(self):
        args = AssessedArguments(query="elm")
        args.package_indexes_only = args.package_overview = True
        with mock.patch.object(installed_software.shutil, "which", side_effect=lambda name: name if name == "pacman" else None), \
                mock.patch.object(installed_software, "run_command", return_value={"ok": True, "stdout": "elm 4\nelm-dev 5\n"}) as run, \
                mock.patch.object(installed_software, "installed_applications") as launchers:
            result = installed_software.report("elm", evidence=args)
        launchers.assert_not_called()
        run.assert_called_once_with(["pacman", "-Q"], timeout=20)
        self.assertIn("elm 4", result.user_text)
        self.assertNotIn("elm-dev", result)

    def test_neutral_lookup_leaves_tool_selection_to_model_and_only_accepts_a_verified_exact_subject(self):
        for name, args, exact in (
                ("search_software", AssessedArguments(query="Pulse"), True),
                ("search_software", AssessedArguments(query="Pulse"), False),
                ("search_software", AssessedArguments(query="Pulse-docs"), True),
                ("read_web_page", AssessedArguments(query="Pulse"), True)):
            with self.subTest(name=name, query=args["query"], exact=exact):
                ask = RequestedPackage.from_question("Tell me about Pulse.")
                self.assertIsNone(ask.pending)
                args.package_found = exact
                alternate = name != "search_software" or args["query"] != "Pulse"
                self.assertEqual(ask.observe(name, args, True), exact and not alternate)
                self.assertIsNone(ask.pending)
        self.assertIsNone(RequestedPackage.from_question("Research Pulse in the manual and online."))
        self.assertIsNone(RequestedPackage.from_question("Look up Pulse and then install it."))
