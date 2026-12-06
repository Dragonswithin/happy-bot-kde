"""User-selected search and public page reads through the chat tool registry."""

import contextlib
import io
import json
import sys
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: F401,E402
from happy_bot.mcp_client import ToolResult
from happy_bot.settings import validate_settings
from happy_bot.tools import catalog, finding, web_research


class WebResearchTests(unittest.TestCase):
    def setUp(self):
        self.manager = mock.Mock()
        self.manager.list_tools.return_value = [{"name": "lookup"}]
        self.settings = validate_settings({
            "tool_servers": {"my_search": {"command": "unused", "read_only": True, "tools": ["lookup"]}},
            "roles": {"web_search": {"server": "my_search", "tool": "lookup", "query_argument": "keywords",
                                     "arguments": {"lang": "en"}}}})
        self.registry, _ = catalog.build_registry(self.manager, self.settings, lambda: self.settings)

    def test_partial_comparison_uses_real_pages_to_recover_the_second_name(self):
        from live_assistant import services
        case = next(case for case in services.cases() if case.id == "web-compare")
        # The first query is the exact search sent in the failing installed-model run.
        for query in ("Lumen travel heater rated power manufacturer specifications "
                      "Thislte travel heater rated power manufacturer specifications",
                      "rated power of Lumen versus Thislte travel heaters"):
            with self.subTest(query=query), contextlib.ExitStack() as stack:
                world = services.Fixtures(case, 837)
                config = services.desktop_settings()
                world.prepare(config, stack)
                world.connect(SimpleNamespace(mcp=self.manager), stack)
                registry, _ = catalog.build_registry(self.manager, config, lambda: config)
                ok, text = registry.run("research_web", {"query": query, "subjects": ["Lumen", "Thislte"]})
                self.assertTrue(ok, text)
                queries = [c.args[2]["query"] for c in self.manager.call_tool.call_args_list]
                self.assertIn("Lumen", queries[0])
                self.assertEqual(len(queries), 2)
                self.assertIn("Thislte", queries[1])
                self.assertNotIn("Lumen", queries[1])
                self.assertNotIn("Thistle", queries[1])  # the name comes from the second page
                self.assertEqual(world.pages_read, list(world.urls))
                sources = json.loads(text)["sources"]
                self.assertEqual([s["url"] for s in sources], list(world.urls))
                for source, brand, watts in zip(sources, ("Lumen", "Thistle"), world.watts):
                    self.assertIn(brand, source["passages"])
                    self.assertIn(f"{watts} watts", source["passages"])
                self.assertEqual(sources[1]["possible_spellings_on_page"], {"Thislte": "Thistle"})
                self.assertEqual([link["url"] for link in registry.card("research_web", text)["links"]], list(world.urls))

    def test_multiword_subjects_recover_a_spelling_from_the_fetched_product_page(self):
        from live_assistant import services
        case = next(case for case in services.cases() if case.id == "web-compare")
        world = services.Fixtures(case, 4122449950)
        config = services.desktop_settings()
        subjects = ["Lumen travel heater", "Thislte travel heater"]
        with contextlib.ExitStack() as stack:
            world.prepare(config, stack)
            world.connect(SimpleNamespace(mcp=self.manager), stack)
            registry, _ = catalog.build_registry(self.manager, config, lambda: config)
            ok, text = registry.run("research_web", {"query": "rated power", "subjects": subjects})
            queries = [call.args[2]["query"] for call in self.manager.call_tool.call_args_list]
        self.assertTrue(ok, text)
        self.assertEqual(queries, [f"{subject} rated power" for subject in subjects])
        self.assertEqual(world.pages_read, list(world.urls))
        result = json.loads(text)
        self.assertEqual(result["unavailable"], [])
        self.assertEqual([s["url"] for s in result["sources"]], list(world.urls))
        for source, watts in zip(result["sources"], world.watts):
            self.assertIn(f"{watts} watts", source["passages"])
        self.assertEqual(result["sources"][1]["possible_spellings_on_page"],
                         {"Thislte travel heater": "Thistle travel heater"})

    def test_multiword_spelling_requires_one_unambiguous_complete_label_on_the_page(self):
        for title, passage, expected in (
                ("Orion optical sensor", "The Orion optical sensor measures intensity.", "Orion optical sensor"),
                ("Orion optical sensor", "Orion only certifies acoustic receivers.", ""),
                ("Orion acoustic sensor", "The Orion acoustic sensor measures sound.", ""),
                ("Optical sensor listings", "The specifications for this optical sensor follow.", ""),
                ("Orion optical sensor and Orien optical sensor", "Orion optical sensor or Orien optical sensor.", ""),
        ):
            with self.subTest(title=title, passage=passage):
                self.assertEqual(web_research._subject_match("Orinn optical sensor", title, passage), expected)
        self.assertEqual(web_research._subject_match("Series Orinn 12", "Series Orion 12 | Service",
                                                      "Limits for the Series Orion 12."), "Series Orion 12")
        self.assertEqual(web_research._subject_match("Series Orinn 12", "Series Orion 13",
                                                      "Limits for the Series Orion 13."), "")

    def test_comparison_rejects_a_nearby_name_already_requested_as_a_distinct_subject(self):
        subjects = ["Orion optical sensor", "Orien optical sensor"]
        urls = ["https://research.example/sensor", "https://research.example/related"]
        self.manager.call_tool.return_value = ToolResult("", structured=[{"url": url} for url in urls])
        def fetch(url, timeout):
            return url, subjects[0], f"Data sheet {urls.index(url)} for the Orion optical sensor."
        with mock.patch.object(web_research, "fetch_page", side_effect=fetch):
            ok, text = self.registry.run("research_web", {"query": "operating limits", "subjects": subjects})
        self.assertTrue(ok, text)
        result = json.loads(text)
        self.assertEqual([s["url"] for s in result["sources"]], urls[:1])
        self.assertIn(subjects[1], result["unavailable"][0])
        self.assertNotIn("possible_spellings_on_page", text)

    def test_separate_subjects_need_page_evidence_even_if_a_search_title_promises_a_match(self):
        a, b, decoy = ("https://example.org/" + suffix for suffix in ("a", "b", "c"))
        def lookup(_server, _tool, args, _timeout):
            terms = args["keywords"]
            hits = [a] if "Orion" in terms else [decoy, a, b]
            return ToolResult("", structured=[{"url": url, "title": "Castor product data", "snippet": "Unverified data"}
                                              for url in hits])
        pages = {a: ("Orion specifications", "The operating limit is 20 degrees."),
                 b: ("Castor specifications", "Castor: operating limit of 35 degrees."),
                 decoy: ("Review", "This page has no product data.")}
        self.manager.call_tool.side_effect = lookup
        args = {"query": "Orion and Castro operating limit", "subjects": ["Orion", "Castro"]}
        with mock.patch.object(web_research, "fetch_page", side_effect=lambda url, timeout: (url, *pages[url])) as fetch:
            ok, text = self.registry.run("research_web", args)
        self.assertTrue(ok, text)
        self.assertEqual([s["url"] for s in json.loads(text)["sources"]], [a, b])
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual([call.args[2]["keywords"] for call in self.manager.call_tool.call_args_list],
                         ["Orion operating limit", "Castro operating limit"])
        self.assertNotIn("Unverified data", text)
        self.assertNotIn(decoy, text)

    def test_partial_comparison_never_reports_a_candidate_from_search_metadata_alone(self):
        self.manager.call_tool.return_value = ToolResult("", structured=[
            {"url": "https://example.org/product", "title": "Castor with Orion"}])
        with mock.patch.object(web_research, "fetch_page", return_value=(
                "https://example.org/product", "Orion", "Orion operating limit 20 degrees")):
            ok, text = self.registry.run("research_web", {"query": "operating limits", "subjects": ["Orion", "Castro"]})
        self.assertTrue(ok, text)
        result = json.loads(text)
        self.assertEqual(len(result["sources"]), 1)
        self.assertTrue(any("No separate matching page verified for Castro" in entry for entry in result["unavailable"]))
        self.assertNotIn("possible_spellings_on_page", text)

    def test_implicit_followup_preserves_search_constraints(self):
        self.manager.call_tool.return_value = ToolResult("", structured=[{"url": "https://example.org/a"}])
        for operator in ('site:example.org', '"exact keywords"', '-excluded', 'https://example.org/'):
            query = f"Orion versus Castro operating limits {operator}"
            self.manager.call_tool.reset_mock()
            with self.subTest(operator=operator), mock.patch.object(web_research, "fetch_page", return_value=(
                    "https://example.org/a", "Orion", "Orion operating limit 20 degrees")):
                self.assertTrue(self.registry.run("research_web", {"query": query})[0])
                self.assertEqual([c.args[2]["keywords"] for c in self.manager.call_tool.call_args_list], [query])

    def test_ordinary_joint_topics_keep_the_original_query_and_sources(self):
        self.manager.call_tool.return_value = ToolResult("", structured=[{"url": "https://example.org/report"}])
        for query, title in (("how oil and gas form", "Oil formation"),
                             ("heating and cooling requirements", "Heating systems"),
                             ("Heating and Cooling Requirements", "Heating and Cooling Systems")):
            self.manager.call_tool.reset_mock()
            with self.subTest(query=query), mock.patch.object(web_research, "fetch_page", return_value=(
                    "https://example.org/report", title, "A single report on this process.")):
                ok, text = self.registry.run("research_web", {"query": query})
            self.assertTrue(ok, text)
            result = json.loads(text)
            self.assertEqual(result["unavailable"], [])
            self.assertEqual(result["sources"][0]["title"], title)
            self.assertEqual([c.args[2]["keywords"] for c in self.manager.call_tool.call_args_list], [query])

    def test_permissions_and_stop_are_checked_again_before_the_focused_search(self):
        self.manager.call_tool.return_value = ToolResult("", structured=[{"url": "https://example.org/a"}])
        for stop in (False, True):
            with self.subTest(stop=stop):
                self.manager.call_tool.reset_mock()
                self.settings["agent"]["local_only"] = False
                stopped = False
                def page(url, timeout):
                    nonlocal stopped
                    if stop:
                        stopped = True
                    else:
                        self.settings["agent"]["local_only"] = True
                    return url, "Argon", "Argon power 180 W"
                with mock.patch.object(web_research, "fetch_page", side_effect=page), \
                        mock.patch.object(web_research, "cancel_requested", side_effect=lambda: stopped):
                    ok, message = self.registry.run("research_web", {"query": "lamp power", "subjects": ["Argon", "Helium"]})
                self.assertFalse(ok)
                self.assertIn("stopped" if stop else "online access", message)
                self.manager.call_tool.assert_called_once()

    def test_comparisons_share_the_fetch_budget_and_unverified_spellings_remain_unknown(self):
        def lookup(_server, _tool, args, _timeout):
            name = args["keywords"].split()[0]
            return ToolResult("", structured=[{"url": f"https://example.org/{name}/{i}"} for i in range(12)])
        self.manager.call_tool.side_effect = lookup
        args = {"query": "specifications", "subjects": ["Orion", "Castro", "Volans"]}
        def fetch(url, timeout):
            if "Orion" in url:
                return url, "Orion specifications", "Orion is 20 watts."
            if "Castro" in url:
                return url, "Castor", "The guide contains other products."  # spelling absent from the passage
            return url, "Voland Volan", "Voland and Volan are different products."  # ambiguous
        with mock.patch.object(web_research, "fetch_page", side_effect=fetch) as reader:
            ok, text = self.registry.run("research_web", args)
        self.assertTrue(ok, text)
        self.assertLessEqual(reader.call_count, web_research.MAX_ATTEMPTS)
        result = json.loads(text)
        self.assertEqual(len(result["sources"]), 1)
        self.assertIn("Castro, Volans", result["unavailable"][0])
        self.assertNotIn("possible_spellings_on_page", text)

    def test_reads_pages_and_attributes_each_passage_even_when_another_source_fails(self):
        hits = [{"url": f"https://{host}/report", "snippet": "Unverified search snippet"}
                for host in ("a.example", "broken.example", "b.example")]
        self.manager.call_tool.return_value = ToolResult("", structured={"results": hits})

        def open_page(request, *, timeout, public):
            self.assertTrue(public)
            if "broken.example" in request.full_url:
                raise OSError("unavailable")
            body = ("An unusual body of filler words. " * 90) + " Cooling study measured 32 degrees."
            response = io.BytesIO(f"<title>Cooling report</title><article>{body} {request.host}</article>".encode())
            response.geturl = lambda: request.full_url + "/article"
            response.headers = Message()
            response.headers["Content-Type"] = "text/html"
            return response

        with mock.patch.object(finding, "urlopen", side_effect=open_page):
            ok, text = self.registry.run("research_web", {"query": "cooling study"})
        self.assertTrue(ok, text)
        self.manager.call_tool.assert_called_once_with("my_search", "lookup", {"keywords": "cooling study", "lang": "en"}, 20)
        result = json.loads(text)
        self.assertEqual(len(result["sources"]), 2)
        for source in result["sources"]:
            self.assertIn("measured 32 degrees", source["passages"])
        self.assertIn("broken.example", result["unavailable"][0])
        self.assertNotIn("Unverified search snippet", text)
        card = self.registry.card("research_web", text)
        self.assertEqual([link["url"] for link in card["links"]],
                         ["https://a.example/report/article", "https://b.example/report/article"])

    def test_no_readable_pages_is_a_failed_research_call(self):
        self.manager.call_tool.return_value = ToolResult("", structured={"url": "https://test.example/"})
        with mock.patch.object(finding, "urlopen", side_effect=OSError("no connection")):
            ok, message = self.registry.run("research_web", {"query": "question"})
        self.assertFalse(ok)
        self.assertIn("No source text", message)

    def test_duplicate_redirects_and_long_urls_do_not_fill_or_break_source_card(self):
        hits = [{"url": f"https://{host}.example/report"} for host in ("huge", "original", "redirect", "second")]
        self.manager.call_tool.return_value = ToolResult("", structured=hits)

        def redirect(url, timeout):
            if url.startswith("https://huge."):
                return url + "q" * 8000, "Huge URL", "Report"
            if url.startswith("https://redirect."):
                return hits[1]["url"] + "#chapter", "Mirror", "Same report"
            return url, "Report", "Report " + url

        with mock.patch.object(web_research, "fetch_page", side_effect=redirect):
            ok, text = self.registry.run("research_web", {"query": "report"})
        self.assertTrue(ok, text)
        self.assertEqual([item["url"] for item in json.loads(text)["sources"]], [hits[1]["url"], hits[3]["url"]])
        self.assertIsNotNone(self.registry.card("research_web", text))

    def test_cancel_stops_before_fetching_another_link(self):
        self.manager.call_tool.return_value = ToolResult("", structured=[
            {"url": "https://first.example"}, {"url": "https://second.example"}])
        with mock.patch.object(web_research, "fetch_page", return_value=("https://first.example", "One", "Text")) as fetch, \
                mock.patch.object(web_research, "cancel_requested", side_effect=[False, False, True]):
            ok, text = self.registry.run("research_web", {"query": "report"})
        self.assertFalse(ok)
        self.assertIn("stopped", text)
        fetch.assert_called_once()

    def test_research_respects_local_only_and_search_tool_permissions(self):
        self.settings["agent"]["local_only"] = True
        self.assertNotIn("research_web", catalog.build_registry(self.manager, self.settings)[0].names())
        self.assertFalse(self.registry.run("research_web", {"query": "question"})[0])
        self.manager.call_tool.assert_not_called()
        self.settings["agent"]["local_only"] = False
        self.settings["tool_servers"]["my_search"]["read_only"] = False
        self.assertNotIn("research_web", catalog.build_registry(self.manager, self.settings)[0].names())
