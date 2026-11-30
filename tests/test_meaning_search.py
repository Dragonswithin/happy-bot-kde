"""The document meaning index: folder consent, passages, incremental indexing, search checks and the chat tool.

The pipeline tests run the real daemon side (``semantic_search``) against ``fake_meaning_worker``, which
drives the real ``semantic_worker.run`` with a word-overlap stand-in for the embedding model, so nothing
is downloaded and no model runs.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import isolation  # noqa: E402,F401  (must come before the package: private runtime dir)
from happy_bot import daemon_routes, semantic_search as meaning, settings  # noqa: E402
from happy_bot.mcp_client import ToolResult


class MeaningTests(unittest.TestCase):
    def test_scans_only_visible_text_in_selected_folder_without_following_aliases(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "docs"
            root.mkdir()
            original = root / "readme.md"
            original.write_text("hello")
            outside = Path(tmp) / "outside.txt"
            outside.write_text("outside")
            (root / "link.md").symlink_to(outside)
            os.link(outside, root / "duplicate.txt")
            (root / ".ignored.md").write_text("hidden")
            (root / "private.bin").write_bytes(b"test")
            paths = [path.name for path, *_ in meaning.sources(str(root))]
            self.assertEqual(paths, ["readme.md"])
            self.assertEqual(meaning._folder(str(root)), str(root))
            with self.assertRaisesRegex(ValueError, "not the whole computer"):
                meaning._folder("/")
            # The whole home folder is allowed: its private stores are skipped while indexing instead.
            self.assertEqual(meaning._folder(str(Path.home())), str(Path.home().resolve()))
            store = root / "store"
            store.mkdir()
            with patch.object(meaning.tool_storage, "private_paths", return_value={store.resolve()}):
                with self.assertRaisesRegex(ValueError, "Happy Bot's own private files"):
                    meaning._folder(str(store))

    def test_indexing_skips_what_is_not_the_users_to_search(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            for folder in ("Documents/Taxes", ".config/happy-bot", ".cache", "code/node_modules/pkg", "code/build",
                           "Excluded", "proj/CMakeFiles", "store"):
                (home / folder).mkdir(parents=True, exist_ok=True)
            for name in ("Documents/Taxes/return.pdf", "Documents/notes.md", ".config/happy-bot/settings.md",
                         ".cache/page.md", "code/node_modules/pkg/readme.md", "code/build/report.md",
                         "Excluded/secret.md", "proj/CMakeFiles/log.txt", "store/private.md", "readme.md"):
                (home / name).write_text("x")
            (home / "big.txt").write_bytes(b"x" * 64)
            (home / "photo.jpg").write_bytes(b"x")
            config = home / "baloofilerc"
            config.write_text(f"[General]\nexclude filters=*.tmp,CMakeFiles,node_modules\n"
                              f"exclude folders[$e]={home}/Excluded/\n")
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home)}), \
                    patch.object(meaning.tool_storage, "private_paths", return_value={home / "store"}):
                found = sorted(str(path.relative_to(home)) for path, *_ in meaning.sources(str(home)))
        # Large files are kept (size is never a reason to skip a document), and pictures are read with OCR.
        self.assertEqual(found, ["Documents/Taxes/return.pdf", "Documents/notes.md", "big.txt", "photo.jpg",
                                 "readme.md"])

    def test_reading_options_are_validated(self):
        cfg = {"model": "potion-base-2M", "folders": ["/documents"]}
        self.assertEqual(meaning.validated(cfg), {**cfg, "ocr": True, "max_file_mb": 0, "max_chars": 5_000_000})
        self.assertEqual(meaning.validated({**cfg, "ocr": False, "max_file_mb": 100, "max_chars": 200_000})["max_chars"],
                         200_000)
        self.assertEqual(meaning.validated({**cfg, "max_chars": 123_456})["max_chars"], 123_456)  # any slider value
        for bad in ({"ocr": "yes"}, {"max_file_mb": -1}, {"max_file_mb": 1.5}, {"max_chars": 123}, {"max_chars": True},
                    {"max_chars": 60_000_000}):
            with self.assertRaises(ValueError):
                meaning.validated({**cfg, **bad})
        self.assertNotEqual(meaning.read_mode(meaning.validated(cfg)),
                            meaning.read_mode(meaning.validated({**cfg, "ocr": False})))

    def test_size_limit_and_ocr_off_leave_files_out(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            (home / "small.txt").write_text("x")
            (home / "large.txt").write_bytes(b"x" * (2 * 1024 * 1024))
            (home / "photo.jpg").write_bytes(b"x")
            with patch.object(meaning.tool_storage, "private_paths", return_value=set()):
                names = lambda **options: sorted(path.name for path, *_ in meaning.sources(str(home), **options))
                self.assertEqual(names(), ["large.txt", "photo.jpg", "small.txt"])
                self.assertEqual(names(max_bytes=1024 * 1024), ["photo.jpg", "small.txt"])
                self.assertEqual(names(ocr=False), ["large.txt", "small.txt"])

    def test_kde_exclusions_read_folders_and_plain_names(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "baloofilerc"
            config.write_text("[General]\nexclude filters=*.o,.git,node_modules,moc_*.cpp\n"
                              "exclude folders[$e]=$HOME/Downloads/,~/Videos/,relative/\n")
            folders, names = meaning.kde_exclusions(config)
        self.assertEqual(names, {".git", "node_modules"})
        self.assertEqual(folders, {(Path.home() / "Downloads").resolve(), (Path.home() / "Videos").resolve()})
        self.assertEqual(meaning.kde_exclusions(Path("/nonexistent/baloofilerc")), (set(), set()))

    def test_model_and_folders_are_validated_without_changing_the_saved_choice(self):
        cfg = {"model": "potion-base-2M", "folders": ["/documents", "/documents"]}
        self.assertEqual(
            settings.validate_settings({"semantic_search": cfg})["semantic_search"]["folders"], ["/documents"]
        )
        for bad in ({**cfg, "model": "other"}, {**cfg, "folders": ["relative"]}, {**cfg, "folders": []}):
            with self.assertRaises(settings.SettingsError):
                settings.validate_settings({"semantic_search": bad})

    def test_localcontext_reports_whether_embeddings_contributed(self):
        config = settings.default_settings()
        config["tool_servers"]["lc"] = {
            "enabled": True,
            "read_only": True,
            "tools": ["machine_context_hybrid_search"],
        }
        server = SimpleNamespace(settings=config, mcp=None)
        for used in (True, False):
            result = ToolResult("", structured={"semantic": {"used": used}, "results": []})
            with patch.object(meaning, "call_role", return_value=result) as call:
                self.assertEqual(meaning.matches(server, "example", 3), ([], used))
                self.assertEqual(
                    call.call_args.args[1]["roles"]["file_search"]["tool"], "machine_context_hybrid_search"
                )
        config["tool_servers"]["lc"]["url"] = "https://example.org"
        self.assertFalse(meaning.local_context(config))

    def test_missing_index_falls_back_to_keyword_with_source_disclosure(self):
        server = SimpleNamespace(settings=settings.default_settings(), mcp=None)
        hit = {"title": "note.txt", "kind": "file", "location": "/docs/note.txt"}
        with patch.object(daemon_routes.instant_search, "search_files", return_value=[hit]):
            code, data = daemon_routes.meaning_search(server, {}, {"query": "meeting notes"})
            self.assertEqual((code, data["semantic_used"], data["hits"]), (200, False, [hit]))
            self.assertIn("keyword", data["message"])


class IndexPipelineTests(unittest.TestCase):
    """Indexing and searching through the real daemon side, with ``fake_meaning_worker`` as the worker."""

    def setUp(self):
        import io
        import sys
        import zipfile

        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.docs = Path(self.tmp.name) / "Documents"
        self.docs.mkdir()
        (self.docs / "fence.md").write_text("The cedar fence quote is four hundred pounds. Fitting takes two days.")
        (self.docs / "old.txt").write_text("Old shopping list: eggs and milk.")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                             'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Insurance renewal is due in '
                             'March.</w:t></w:r></w:p></w:body></w:document>')
        (self.docs / "letter.docx").write_bytes(buffer.getvalue())
        (self.docs / "picture.png").write_bytes(b"\x89PNG")
        self.settings = settings.default_settings()
        self.settings["semantic_search"] = {"folders": [str(self.docs)], "model": "potion-base-2M"}

        def mutate(change):
            change(self.settings)
            return self.settings

        self.server = SimpleNamespace(settings=self.settings, mutate_settings=mutate, mcp=None,
                                      runtime_dir=Path(self.tmp.name))
        ready = meaning.feature_runtime.managed_python(meaning.semantic_model.PACKAGE).parent.parent / ".ready"
        ready.parent.mkdir(parents=True, exist_ok=True)
        ready.touch()
        fake = str(Path(__file__).with_name("fake_meaning_worker.py"))
        patches = [patch.object(meaning, "worker_args", lambda mode, cfg: [sys.executable, fake, mode, "model",
                                                                            str(meaning.store(cfg))]),
                   patch.object(meaning.semantic_model, "prepare", lambda *args: None)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        for old in meaning.owned_indexes():
            old.unlink()

    def index(self):
        index = meaning.Index()
        index.start(self.server, self.settings["semantic_search"])
        index.worker.join(30)
        self.assertEqual(index.state["phase"], "ready", index.state)
        return index

    def embedded(self):
        log = meaning.store(self.settings["semantic_search"]).with_suffix(".log")
        lines = log.read_text().splitlines() if log.exists() else []
        log.unlink(missing_ok=True)
        return sorted(Path(line).name for line in lines)

    def test_an_index_from_before_the_reading_mode_opens_and_keeps_its_records(self):
        # An index made before the reading mode was recorded: its unreadable-files table has no `mode`.
        import sqlite3
        from contextlib import closing
        path = meaning.store(self.settings["semantic_search"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as old, old:
            old.execute("CREATE TABLE happy_bot_unreadable (path TEXT PRIMARY KEY, size INTEGER, stamp INTEGER)")
            old.execute("INSERT INTO happy_bot_unreadable VALUES (?, 4, 1)", (str(self.docs / "picture.png"),))
        self.index()  # used to stop with "Expecting value: line 1 column 1 (char 0)"
        with closing(sqlite3.connect(path)) as db:
            self.assertIn("mode", {row[1] for row in db.execute("PRAGMA table_info(happy_bot_unreadable)")})

    def test_find_a_file_gets_documents_by_their_contents_and_never_an_error(self):
        from happy_bot import daemon_routes
        route = daemon_routes.search_documents
        self.settings["semantic_search"] = {**self.settings["semantic_search"], "folders": []}
        self.assertEqual(route(self.server, {"q": ["fence quote"]}, {})[1]["available"], False)  # no index chosen
        self.settings["semantic_search"] = {**self.settings["semantic_search"], "folders": [str(self.docs)]}
        self.index()
        code, reply = route(self.server, {"q": ["cedar fence quote"]}, {})
        self.assertEqual((code, reply["hits"][0]["title"], reply["hits"][0]["source"]), (200, "fence.md", "semantic"))
        self.assertTrue(reply["hits"][0]["snippet"].startswith("The cedar fence"))
        with patch.object(meaning, "passages", side_effect=ValueError("The meaning index could not be opened.")):
            code, reply = route(self.server, {"q": ["cedar fence quote"]}, {})
        self.assertEqual((code, reply["hits"], reply["problem"]), (200, [], "The meaning index could not be opened."))
        self.assertEqual(route(self.server, {"q": ["ce"]}, {})[1]["hits"], [])  # too short to mean anything

    def test_a_document_that_stops_the_indexer_is_skipped_and_the_rest_indexed(self):
        # The worker dies whenever it is given passages of poison.md (a file that crashes the engine).
        (self.docs / "poison.md").write_text("This document crashes the embedding engine.")
        wrapper = Path(self.tmp.name) / "crashing_worker.py"
        tests = Path(__file__).resolve().parent
        wrapper.write_text(
            "import json, os, sqlite3, sys\n"
            f"sys.path[:0] = [{str(tests)!r}, {str(tests.parent / 'src')!r}]\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            "import fake_meaning_worker as fake\n"
            "from happy_bot import semantic_worker\n"
            "def lines():\n"
            "    for line in sys.stdin:\n"
            "        item = json.loads(line)\n"
            "        if item.get('path', '').endswith('poison.md') and item.get('passages'):\n"
            "            sys.stderr.write('Segmentation fault in the embedding engine\\n')\n"
            "            sys.stderr.flush()\n"
            "            os._exit(139)\n"
            "        yield line\n"
            "mode, _, store = sys.argv[1:]\n"
            "db = SimpleNamespace(conn=sqlite3.connect(store))\n"
            "semantic_worker.run(mode, fake.WordCollection(db, Path(store).with_suffix('.log')), db, lines(), sys.stdout)\n")
        fake = Path(__file__).with_name("fake_meaning_worker.py")
        with patch.object(meaning, "worker_args", lambda mode, cfg: [sys.executable, str(fake) if mode == "search"
                                                                     else str(wrapper), mode, "model",
                                                                     str(meaning.store(cfg))]):
            index = meaning.Index()
            index.start(self.server, self.settings["semantic_search"])
            index.worker.join(30)
        self.assertEqual(index.state["phase"], "ready", index.state)
        self.assertIn("left out", index.state["message"])
        self.assertEqual(meaning.passages(self.settings, "cedar fence quote", 1)[0]["title"], "fence.md")  # the rest
        self.assertEqual(index.state["problems"], [str(self.docs / "poison.md")], index.state)
        self.assertEqual(index.state["attempt"], 2)

    def test_progress_counts_the_documents_and_estimates_the_time_left(self):
        index = self.index()
        deadline = time.time() + 5
        while index.state["total"] is None and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(index.state["total"], 4)  # fence.md, old.txt, letter.docx, picture.png
        self.assertEqual(index.state["indexed"], 4)
        with index.lock:  # half way through a long run, two minutes in
            index.state.update(phase="indexing", indexed=500, total=1500, started=time.time() - 120)
        self.assertAlmostEqual(index.status(self.server)["eta_seconds"], 240, delta=2)

    def test_start_over_rebuilds_the_same_folders_and_a_failed_run_is_retried_soon(self):
        self.index()
        built = meaning.store(self.settings["semantic_search"])
        index = meaning.Index()
        index.restart(self.server)
        index.worker.join(30)
        self.assertEqual(index.state["phase"], "ready")
        self.assertTrue(built.is_file())
        self.assertEqual(self.settings["semantic_search"]["folders"], [str(self.docs)])
        crash = "import sys; sys.exit(1)"
        with patch.object(meaning, "worker_args", lambda mode, cfg: [sys.executable, "-c", crash]):
            index.start(self.server, self.settings["semantic_search"])
            index.worker.join(30)
        status = index.status(self.server)
        self.assertEqual((status["phase"], status["retry_in_minutes"]), ("failed", meaning.RETRY_SECONDS // 60))

    def test_a_worker_that_stops_says_why(self):
        crash = ("import sys; print('ready', flush=True); "
                 "sys.stderr.write('Traceback ...\\nsqlite3.OperationalError: disk I/O error\\n'); sys.exit(1)")
        with patch.object(meaning, "worker_args", lambda mode, cfg: [sys.executable, "-c", crash]):
            index = meaning.Index()
            index.start(self.server, self.settings["semantic_search"])
            index.worker.join(30)
        self.assertEqual(index.state["phase"], "failed")
        self.assertIn("stopped while opening its index", index.state["message"])
        self.assertIn("sqlite3.OperationalError: disk I/O error", index.state["message"])
        self.assertNotIn("Expecting value", index.state["message"])

    def test_documents_become_passages_and_only_changes_are_read_again(self):
        index = self.index()
        self.assertEqual(self.embedded(), ["fence.md#0", "letter.docx#0", "old.txt#0"])
        # picture.png has no readable text: processed, skipped, and remembered so it is not read again.
        self.assertEqual((index.state["indexed"], index.state["skipped"]), (4, 1))
        found = meaning.passages(self.settings, "cedar fence quote", 3)
        self.assertEqual(found[0]["title"], "fence.md")
        self.assertTrue(found[0]["text"].startswith("The cedar fence quote"))  # no title line in what is shown
        self.assertIn("March", meaning.passages(self.settings, "insurance renewal", 1)[0]["text"])
        # Second pass: one file edited, one deleted; the unchanged one is not read or embedded again.
        (self.docs / "old.txt").write_text("New shopping list: bread.")
        os.utime(self.docs / "old.txt", ns=(1, 2_000_000_000))
        (self.docs / "letter.docx").unlink()
        with patch.object(meaning, "document", wraps=meaning.document) as read:
            self.index()
        self.assertEqual([call.args[0].name for call in read.call_args_list], ["old.txt"])
        self.assertEqual(self.embedded(), ["old.txt#0"])
        self.assertEqual(meaning.passages(self.settings, "insurance renewal", 3), [])
        self.assertEqual(meaning.passages(self.settings, "bread", 1)[0]["title"], "old.txt")
        # A changed reading choice (here the text limit) reads every document again on the next pass.
        self.settings["semantic_search"] = {**self.settings["semantic_search"], "max_chars": 1_000_000}
        with patch.object(meaning, "document", wraps=meaning.document) as read:
            self.index()
        self.assertEqual(sorted(call.args[0].name for call in read.call_args_list), ["fence.md", "old.txt", "picture.png"])

    def test_the_choice_is_saved_when_indexing_starts_and_forgotten_only_by_clear(self):
        self.settings["semantic_search"] = dict(meaning.DEFAULTS)
        index = meaning.Index()
        chosen = {"folders": [str(self.docs)], "model": "potion-base-2M"}
        with patch.object(meaning.Index, "_run", lambda *args: None):
            index.start(self.server, chosen)
            index.worker.join(5)
        self.assertEqual(self.settings["semantic_search"], {**meaning.DEFAULTS, **chosen})  # before any index exists
        with self.assertRaisesRegex(ValueError, "not built yet"):
            meaning.passages(self.settings, "fence", 1)
        index.clear(self.server)
        self.assertEqual(self.settings["semantic_search"], meaning.DEFAULTS)

    def test_changed_or_moved_files_are_not_returned_until_indexed_again(self):
        self.index()
        os.utime(self.docs / "fence.md", ns=(1, 3_000_000_000))
        self.assertEqual(meaning.passages(self.settings, "cedar fence quote", 3), [])
        elsewhere = {**self.settings, "semantic_search": {**self.settings["semantic_search"],
                                                          "folders": [str(self.docs / "Other")]}}
        with self.assertRaises(ValueError):
            meaning.passages(elsewhere, "bread", 1)  # a different choice of folders has no index yet

    def test_finder_gets_one_hit_per_file_with_a_snippet(self):
        self.index()
        hits, used = meaning.matches(self.server, "cedar fence quote two days", 5)
        self.assertTrue(used)
        self.assertEqual([hit["title"] for hit in hits], ["fence.md"])
        self.assertEqual(hits[0]["source"], "semantic")
        self.assertTrue(hits[0]["snippet"].startswith("The cedar fence quote"))

    def test_the_chat_tool_returns_passages_and_is_offered_only_with_an_index(self):
        import json

        from happy_bot.tools import catalog, document_search

        self.index()
        tool, = document_search.document_search_tools(lambda: self.settings)
        result = json.loads(tool.handler({"query": "cedar fence quote", "limit": 2}))
        self.assertEqual(result[0]["path"], str(self.docs / "fence.md"))
        self.assertIn("four hundred pounds", result[0]["text"])
        self.assertIn("No passage", tool.handler({"query": "zebra"}))
        with self.assertRaises(document_search.ToolFailure):
            tool.handler({"query": "  "})
        names = [item.name for item in catalog.builtin_tools(self.settings["agent"], lambda: self.settings, lambda f: None)]
        self.assertIn("search_documents", names)
        empty = settings.default_settings()
        self.assertEqual(document_search.document_search_tools(lambda: empty), [])
        self.assertNotIn("search_documents",
                         [item.name for item in catalog.builtin_tools(empty["agent"], lambda: empty, lambda f: None)])

    def test_refresh_runs_with_folders_and_holds_while_the_user_paused(self):
        index = meaning.Index()
        started = []

        def start(server, cfg, refresh=False):
            started.append(refresh)
            index.closing.set()

        with patch.object(meaning, "REFRESH_DELAY_SECONDS", 0), patch.object(index, "start", start):
            index.refresh_loop(self.server)
            self.assertEqual(started, [True])
            index.closing.clear()
            index.paused = True
            with patch.object(meaning, "REFRESH_SECONDS", 0), patch.object(index.closing, "wait",
                                                                           side_effect=[False, True]):
                index.refresh_loop(self.server)
            self.assertEqual(started, [True])
