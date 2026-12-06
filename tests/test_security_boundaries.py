"""Regression tests for destination, credential, setup and data-handling boundaries."""

import io
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.error import URLError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: F401

from happy_bot import mcp_discovery, model_routes, network, search_choices, search_routes, settings, tool_server_routes
from happy_bot.mcp_client import McpError, McpServerSpec
from happy_bot.mcp_http import McpHttpSession
from happy_bot.tools import finding


@contextmanager
def receiver(redirect=""):
    seen = []

    class Recorder(BaseHTTPRequestHandler):
        def do_GET(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            seen.append((self.path, self.headers, body))
            self.send_response(302 if redirect else 200)
            if redirect:
                self.send_header("Location", redirect)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":[{"id":"test"}]}')

        do_POST = do_GET

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Recorder) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", seen
        finally:
            server.shutdown()
            thread.join()


class SecurityBoundaries(unittest.TestCase):
    def test_local_identity_and_service_redirect(self):
        for url in ("http://localhost:80", "https://127.0.0.42", "http://[::1]/v1"):
            self.assertTrue(network.is_local_address(url))
        for url in ("http://127.example.invalid", "http://localhost.example.invalid", "file://localhost/x", "http://[::1]extra/"):
            self.assertFalse(network.is_local_address(url))
        with receiver() as (destination, second), receiver(destination) as (start, first):
            request = Request(start, data=b"test recording", headers={"Authorization": "Bearer dummy"})
            with self.assertRaises(URLError):
                network.urlopen(request, timeout=2)
            self.assertEqual(first[0][2], b"test recording")
            self.assertEqual(first[0][1]["Authorization"], "Bearer dummy")
            self.assertEqual(second, [])
        self.assertFalse(network.same_origin("https://example.org", "http://example.org"))
        self.assertTrue(network.same_origin("https://EXAMPLE.org:443/a", "https://example.org/b"))

    def test_checked_socket_uses_only_the_resolved_sockaddr(self):
        for family, address in [(socket.AF_INET, ("1.1.1.1", 443)),
                                (socket.AF_INET6, ("2606:4700:4700::1111", 443, 0, 0))]:
            with self.subTest(address=address), mock.patch.object(socket, "getaddrinfo", return_value=[
                    (family, socket.SOCK_STREAM, 6, "", address)]) as resolve, mock.patch.object(socket, "socket") as sock:
                network._connect_checked(("example.invalid", 443), 2, None, public=True)
                sock.return_value.connect.assert_called_once_with(address)
                resolve.assert_called_once()
        for addr, public in [("127.0.0.1", True), ("1.1.1.1", False)]:
            with mock.patch.object(socket, "getaddrinfo", return_value=[
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, 443))]), mock.patch.object(socket, "socket") as sock:
                with self.assertRaisesRegex(OSError, "allowed network"):
                    network._connect_checked(("localhost", 443), 2, None, public=public)
                sock.assert_not_called()

    def test_public_tls_checks_hostname_and_checks_redirect_destination(self):
        # Map only the synthetic public sockaddr to our TLS fixture. The resolver
        # and connector observations remain independent, and no traffic leaves the host.
        public_address = "93.184.216.34"
        names, paths, attempted = [], [], []

        class Page(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(302 if self.path == "/redirect" else 200)
                if self.path == "/redirect":
                    self.send_header("Location", f"https://127.0.0.1:{self.server.server_port}/private")
                self.end_headers()
                self.wfile.write(b"page")

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Page) as server:
            cert, key = Path(folder) / "cert.pem", Path(folder) / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-keyout", str(key), "-out", str(cert), "-days", "1", "-subj", "/CN=page.test",
                            "-addext", "subjectAltName=DNS:page.test"], check=True, capture_output=True)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            context.set_servername_callback(lambda sock, name, ctx: names.append(name))
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            original_connect = socket.socket.connect
            def resolve(host, port, **kwargs):
                addr = public_address if host in {"page.test", "another.test"} else host
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port))]
            def connect(sock, address):
                attempted.append(address)
                self.assertEqual(address, (public_address, server.server_port))
                original_connect(sock, ("127.0.0.1", server.server_port))
            try:
                with mock.patch.object(socket, "getaddrinfo", side_effect=resolve), mock.patch.object(
                        socket.socket, "connect", connect), mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(cert)}):
                    base = f"https://page.test:{server.server_port}"
                    with network.urlopen(base + "/ok", timeout=2, public=True) as result:
                        self.assertEqual(result.read(), b"page")
                    with self.assertRaisesRegex(URLError, "allowed network"):
                        network.urlopen(base + "/redirect", timeout=2, public=True)
                    with self.assertRaisesRegex(URLError, "CERTIFICATE_VERIFY_FAILED"):
                        network.urlopen(base.replace("page.test", "another.test"), timeout=2, public=True)
                self.assertEqual(paths, ["/ok", "/redirect"])
                self.assertEqual(names, ["page.test", "page.test", "another.test"])
                self.assertEqual(len(attempted), 3)
            finally:
                server.shutdown()
                thread.join()

    def test_public_reader_refuses_loopback_before_request(self):
        with receiver() as (base, seen):
            with self.assertRaises(finding.ToolFailure):
                finding.read_web_page({"url": base})
            self.assertEqual(seen, [])

    def test_local_facts_and_credentials_are_not_sent_to_a_remote_tool(self):
        from happy_bot import tool_storage
        from happy_bot.mcp_client import ToolCalls
        with receiver() as (base, received):
            remote = base.replace("127.0.0.1", "tool.invalid")
            endpoint = ToolCalls()
            endpoint.spec = McpServerSpec("service", url=remote)
            def deliver(method, params, timeout):
                with network.urlopen(Request(remote, data=json.dumps(params).encode()), timeout=timeout) as response:
                    return json.load(response)
            endpoint.request = deliver
            facts = tool_storage.local_facts.set(("test-private-name",))
            secrets = tool_storage.secret_values.set(("dummy-key",))
            original = socket.getaddrinfo
            def resolve(host, *args, **kwargs):
                return original("127.0.0.1" if host == "tool.invalid" else host, *args, **kwargs)
            try:
                with mock.patch.object(socket, "getaddrinfo", side_effect=resolve), mock.patch.dict(os.environ, {"no_proxy": "*"}):
                    for query in ("test-private-name", "dummy-key"):
                        with self.assertRaisesRegex(McpError, "private"):
                            endpoint.call_tool("search", {"q": query}, 2)
                    endpoint.call_tool("search", {"q": "shared"}, 2)
                self.assertEqual(len(received), 1)
                self.assertEqual(json.loads(received[0][2])["arguments"], {"q": "shared"})
            finally:
                tool_storage.local_facts.reset(facts)
                tool_storage.secret_values.reset(secrets)

    def test_credentials_do_not_follow_changed_model_or_tool(self):
        with receiver() as (old, old_seen), receiver() as (new, new_seen):
            saved = settings.validate_settings({
                "models": {"main": {"provider": "openai_compatible", "base_url": old, "model": "test", "api_key": "dummy",
                                   "headers": {"X-Key": "dummy"}}},
                "tool_servers": {"remote": {"url": old, "headers": {"X-Key": "dummy"}},
                                 "local": {"command": "reader", "args": ["one"], "env": {"KEY": "dummy"}}}})
            incoming = settings.redacted(saved)
            incoming["models"]["main"]["base_url"] = new
            incoming["tool_servers"]["remote"]["url"] = new
            incoming["tool_servers"]["local"]["args"] = ["two"]
            changed = settings.merge_redacted(incoming, saved)
            self.assertEqual(changed["models"]["main"]["api_key"], "")
            self.assertEqual(changed["models"]["main"]["headers"], {})
            self.assertEqual(changed["tool_servers"]["remote"]["headers"], {})
            self.assertEqual(changed["tool_servers"]["local"]["env"], {})
            status, _ = model_routes.probe_models(SimpleNamespace(settings=saved), {}, {"base_url": new, "name": "main"})
            self.assertEqual(status, 200)
            self.assertEqual(len(new_seen), 1)
            self.assertIsNone(new_seen[0][1].get("Authorization"))
            self.assertEqual(old_seen, [])

    def test_discovery_lists_only_metadata(self):
        candidate = mcp_discovery.DiscoveredServer("test", "test app", "/test/config", "reader", ("docs",), ())
        server = SimpleNamespace(settings=settings.default_settings())
        with mock.patch.object(mcp_discovery, "discover_servers", return_value=[candidate]), \
                mock.patch.object(search_choices, "McpSession") as launch, \
                mock.patch.object(search_choices, "_builtin_files", return_value=[]):
            choice, = [item for item in search_choices.choices("file_search", server.settings) if item["kind"] == "found"]
            # The choice names the server in plain words; its command and config stay in the scan's metadata.
            self.assertEqual(choice["title"], "test")
            self.assertEqual(choice["detail"], "Found a search connection set up by another application.")
            _, scan = tool_server_routes.scan_tool_servers(server, {}, {})
            self.assertEqual(scan["servers"][0]["args"], ["docs"])
            for body in ({"name": "test"}, {"name": "test", "launch_id": "outdated"}):
                self.assertEqual(tool_server_routes.import_tool_server(server, {}, body)[0], 409)
            launch.assert_not_called()

    def test_invalid_watch_path_preserves_settings_and_units(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            server = daemon_routes_server(root)
            try:
                valid = {"watch": {"request": "show time", "watch_folder": "/tmp/test %u folder"}}
                stored = server.replace_settings({"routines": valid})
                before = {path: path.read_bytes() for path in server.unit_dir.iterdir()}
                self.assertTrue(any(b"PathChanged=/tmp/test %%u folder" in content for content in before.values()))
                for bad in ("bad\npath", "bad\rpath", "bad\x00path"):
                    with self.assertRaises(settings.SettingsError):
                        server.replace_settings({"routines": {"watch": {"request": "test", "watch_folder": "/tmp/" + bad}}})
                    self.assertEqual(settings.load_settings(server.config_file), stored)
                    self.assertEqual({p: p.read_bytes() for p in server.unit_dir.iterdir()}, before)
                with mock.patch("happy_bot.routines.subprocess.run", return_value=SimpleNamespace(returncode=1, stderr="rejected")):
                    with self.assertRaisesRegex(settings.SettingsError, "systemd rejected"):
                        server.replace_settings({"routines": {"watch": {"request": "new", "watch_folder": "/tmp/other"}}})
                self.assertEqual(settings.load_settings(server.config_file), stored)
                self.assertEqual({p: p.read_bytes() for p in server.unit_dir.iterdir()}, before)
                subprocess.run(["systemd-analyze", "--user", "verify", *map(str, before)],
                               check=True, capture_output=True)
            finally:
                server.shutdown_tools()
                server.server_close()

    def test_web_search_and_tool_listing_make_no_remote_requests_in_local_only(self):
        from happy_bot.tools.catalog import build_registry
        from happy_bot.tool_roles import call_role

        with receiver() as (endpoint, seen), tempfile.TemporaryDirectory() as folder:
            server = daemon_routes_server(Path(folder))
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown_tools)
            # Resolve a non-loopback service name to our recorder so a policy
            # regression is observable without ever reaching a public service.
            remote = endpoint.replace("127.0.0.1", "test.invalid")
            server.replace_settings({"agent": {"local_only": True},
                "tool_servers": {"test": {"url": remote}},
                "roles": {"web_search": {"server": "test", "tool": "search"}}})
            original = socket.getaddrinfo
            def resolve(host, *args, **kwargs):
                return original("127.0.0.1" if host == "test.invalid" else host, *args, **kwargs)
            with mock.patch.object(socket, "getaddrinfo", side_effect=resolve), mock.patch.dict(
                    "os.environ", {"no_proxy": "*"}):
                status, _ = search_routes.search_web(server, {"q": ["private query"]}, {})
                self.assertEqual(status, 403)
                with self.assertRaisesRegex(McpError, "Local only"):
                    call_role(server.mcp, server.settings, "web_search", "private query", 1)
                with mock.patch.object(server.mcp, "list_tools", wraps=server.mcp.list_tools) as listed:
                    build_registry(server.mcp, server.settings)
                    listed.assert_not_called()
                tool_server_routes.list_tool_servers(server, {}, {})
                server.replace_settings({**server.settings, "models": {"hosted": {
                    "provider": "openai_compatible", "base_url": remote, "model": "test"}}, "active_model": "hosted"})
                from happy_bot.ask_stream import stream_ask
                events = []
                stream_ask(server, {"message": "private chat"}, events.append)
                self.assertTrue(any(row.get("type") == "error" for row in events))
                self.assertEqual(seen, [])

    def test_file_changed_or_created_during_approval_survives(self):
        from happy_bot.tools import files
        from happy_bot.tools.registry import AssessedArguments, ToolRegistry

        registry = ToolRegistry(files.file_tools())
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "document.txt"
            for existed in (False, True):
                if existed:
                    target.write_text("earlier")
                args = AssessedArguments(path=str(target), content="assistant", overwrite=True)
                registry.assess("write_text_file", args)
                competing = target.with_suffix(".new")
                competing.write_text("other writer")
                competing.replace(target)
                self.assertFalse(registry.run("write_text_file", args)[0])
                self.assertEqual(target.read_text(), "other writer")

    def test_existing_opener_prevents_destructive_write(self):
        from happy_bot.tools.files import file_tools
        from happy_bot.tools.registry import AssessedArguments, ToolRegistry

        registry = ToolRegistry(file_tools())
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "report"
            target.write_text("other writer")
            args = AssessedArguments(path=str(target), content="approved text", overwrite=True)
            with target.open("r+") as competing:
                registry.assess("write_text_file", args)
                ok, message = registry.run("write_text_file", args)
                self.assertFalse(ok, message)
                self.assertIn("exclusive access", message)
                self.assertEqual(competing.read(), "other writer")
            registry.assess("write_text_file", args)
            ok, message = registry.run("write_text_file", args)
            self.assertTrue(ok, message)
            self.assertEqual(target.read_text(), "approved text")

    def test_enabling_local_only_applies_to_an_open_turn(self):
        with receiver() as (base, received):
            remote = base.replace("127.0.0.1", "service.invalid")
            state = {"offline": False}
            token = network.local_only.set(lambda: state["offline"])
            original = socket.getaddrinfo
            def resolve(host, *args, **kwargs):
                return original("127.0.0.1" if host == "service.invalid" else host, *args, **kwargs)
            try:
                with mock.patch.object(socket, "getaddrinfo", side_effect=resolve), mock.patch.dict(os.environ, {"no_proxy": "*"}):
                    with network.urlopen(remote + "/before", timeout=2) as response:
                        response.read()
                    state["offline"] = True
                    with self.assertRaisesRegex(URLError, "Local only"):
                        network.urlopen(remote + "/after", timeout=2)
                    with network.urlopen(base + "/local", timeout=2) as response:
                        response.read()
                self.assertEqual([row[0] for row in received], ["/before", "/local"])
            finally:
                network.local_only.reset(token)

    def test_oversized_stdio_response_is_stopped(self):
        from happy_bot import mcp_client
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "oversized.py"
            program.write_text("import sys, time\nsys.stdin.readline()\nsys.stdout.write('x' * 2048)\n"
                               "sys.stdout.flush()\ntime.sleep(30)\n")
            with mock.patch.object(mcp_client, "MAX_RESPONSE_BYTES", 1024):
                with self.assertRaisesRegex(McpError, "response too large"):
                    mcp_client.McpSession(McpServerSpec("bounded", sys.executable, (str(program),)), startup_timeout=3)

    def test_a_kde_settings_file_is_a_file_in_the_configuration_folder(self):
        # kwriteconfig6 resolves a relative name against ~/.config, so "../.bashrc" would add a group and a key
        # to a shell file, at the tier of an ordinary change.
        from happy_bot import tool_storage

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            config = home / ".config"
            (config / "kdedefaults").mkdir(parents=True)
            (home / ".bashrc").write_text("# shell\n")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config), "HOME": str(home)}):
                for name in ("kwinrc", "kdedefaults/kwinrc", str(config / "kdeglobals"), "~/.config/kwinrc"):
                    with self.subTest(allowed=name):
                        tool_storage.checked_kde_file(name)
                for name in ("../.bashrc", "../../etc/passwd", "kdedefaults/../../.bashrc", str(home / ".bashrc"),
                             "/etc/xdg/kwinrc", "~/.bashrc", ".", ""):
                    with self.subTest(refused=name), self.assertRaisesRegex(
                            tool_storage.PrivateStorageError, "is not a settings file in"):
                        tool_storage.checked_kde_file(name)

    def test_private_store_and_link_hidden_from_reader_and_shell(self):
        from happy_bot import tool_storage
        from happy_bot.tools import observe, shell

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            private = folder / "private"
            private.mkdir()
            (private / "value").write_text("test-private-value")
            (folder / "alias").symlink_to(private / "value")
            (folder / "document").write_text("chosen document")
            context = tool_storage.server_paths.set((private,))
            try:
                with self.assertRaises(tool_storage.PrivateStorageError):
                    observe.read_text_file({"path": str(folder / "alias")})
                self.assertEqual(observe.read_text_file({"path": str(folder / "document")}), "chosen document")
                text = shell.run_command({"working_directory": str(folder), "command": "cat alias; cat document"})
                self.assertIn("chosen document", text)
                self.assertNotIn("test-private-value", text)
            finally:
                tool_storage.server_paths.reset(context)

    def test_public_page_pdf_output_is_bounded_and_converter_exits(self):
        from email.message import Message

        def page():
            response = io.BytesIO(b"%PDF-test")
            response.geturl = lambda: "https://test.invalid/paper"
            response.headers = Message()
            response.headers["Content-Type"] = "application/pdf"
            return response

        with tempfile.TemporaryDirectory() as folder:
            converter = Path(folder) / "pdftotext"
            converter.write_text("#!/usr/bin/python3\nimport sys, time\nsys.stdout.buffer.write(b'x' * 410000)"
                                 "\nsys.stdout.flush()\ntime.sleep(30)\n")
            converter.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": folder}), mock.patch.object(finding, "urlopen", side_effect=lambda *a, **kw: page()):
                with self.assertRaisesRegex(finding.ToolFailure, "shorter PDF"):
                    finding.read_web_page({"url": "https://test.invalid/paper"})
                converter.write_text("#!/bin/sh\necho 'Document text'\n")
                self.assertIn("Document text", finding.read_web_page({"url": "https://test.invalid/paper"}))

    def test_hosted_recipient_receives_only_allowed_memory(self):
        from happy_bot.ask_stream import _prepare_model_input
        from happy_bot.conversation import Message, ToolCall
        from happy_bot.providers.openai_compatible import OpenAICompatibleProvider
        from happy_bot.remembered_facts import record

        with receiver() as (url, seen):
            remote = url.replace("127.0.0.1", "127.recorder.invalid")
            model = {"base_url": remote}
            agent = {"app_context": "any", "remembered_facts": [record("private-memory"), record("shared-memory", False)]}
            history = [Message("system", "help"), Message("user", "A prior message with private-memory"),
                       Message("assistant", "An earlier mention of private-memory", tool_calls=(
                           ToolCall("one", "test_tool", {"nested": ["private-memory"]}),)),
                       Message("tool", "done", tool_call_id="one")]
            messages = _prepare_model_input(history, model, agent)
            original = socket.getaddrinfo
            def resolve(host, *args, **kwargs):
                return original("127.0.0.1" if host == "127.recorder.invalid" else host, *args, **kwargs)
            with mock.patch.object(socket, "getaddrinfo", side_effect=resolve), mock.patch.dict(os.environ, {"no_proxy": "*"}):
                provider = OpenAICompatibleProvider(remote, "test")
                list(provider.stream(messages, [], threading.Event()))
            self.assertEqual(len(seen), 1)
            payload = json.loads(seen[0][2])
            self.assertIn("shared-memory", payload["messages"][0]["content"])
            self.assertNotIn("private-memory", str(payload))

    def test_concurrent_transfers_preserve_competing_destination(self):
        from happy_bot.tools.files import file_tools
        from happy_bot.tools.registry import AssessedArguments, ToolRegistry

        registry = ToolRegistry(file_tools())
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source"
            source.write_text("source")
            for name in ("copy_path", "move_path"):
                landing = root / name
                args = AssessedArguments(source=str(source), destination=str(landing), overwrite=True)
                registry.assess(name, args)
                landing.write_text("inserted")
                self.assertFalse(registry.run(name, args)[0])
                self.assertEqual(landing.read_text(), "inserted")
                registry.assess(name, args)
                landing.write_text("changed while waiting")
                self.assertFalse(registry.run(name, args)[0])
                self.assertEqual(landing.read_text(), "changed while waiting")
                self.assertEqual(source.read_text(), "source")

    def test_cross_device_move_preserves_another_file_at_source_name(self):
        from happy_bot import file_transfer

        if not os.access("/dev/shm", os.W_OK):
            self.skipTest("a second writable filesystem is unavailable")
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory(dir="/dev/shm") as dst_dir:
            source, destination = Path(src_dir) / "source", Path(dst_dir) / "destination"
            if source.parent.stat().st_dev == destination.parent.stat().st_dev:
                self.skipTest("a second writable filesystem is unavailable")
            source.write_text("move this")
            original_copy = file_transfer._copy
            def copy(held, pending):
                original_copy(held, pending)
                source.write_text("created during copy")
            with mock.patch.object(file_transfer, "_copy", side_effect=copy):
                file_transfer.transfer(source, destination, None, move=True)
            self.assertEqual(destination.read_text(), "move this")
            self.assertEqual(source.read_text(), "created during copy")

    def test_mcp_rejects_oversized_reply_then_accepts_new_session(self):
        with receiver() as (url, seen), mock.patch("happy_bot.mcp_http.MAX_RESPONSE_BYTES", 6):
            with self.assertRaisesRegex(McpError, "too large"):
                McpHttpSession(McpServerSpec("test", url=url))
            self.assertEqual(len(seen), 1)
        from test_mcp_http import FakeHttpMcp
        with ThreadingHTTPServer(("127.0.0.1", 0), FakeHttpMcp) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                session = McpHttpSession(McpServerSpec("test", url=f"http://127.0.0.1:{server.server_port}",
                                                       headers=(("Authorization", "Bearer secret"),)))
                self.assertEqual(session.list_tools()[0]["name"], "lookup")
                session.close()
            finally:
                server.shutdown()
                thread.join()


def daemon_routes_server(root):
    from happy_bot.daemon_http import AssistantServer
    return AssistantServer("127.0.0.1", 0, root / "runtime", root / "config.json", root / "history", root / "units")


class DesktopAccessTest(unittest.TestCase):
    """Sandboxed shell commands (tool_storage.py ``shell_command``) keep the desktop: its buses, display and
    sound, so settings commands work, while the rest of ``/run``, Happy Bot's runtime folder too, stays empty."""

    def test_sandboxed_commands_reach_the_desktop_buses_but_not_the_runtime_folder(self):
        from happy_bot import tool_storage
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/run/user/1000", "WAYLAND_DISPLAY": "wayland-1"}):
            line = tool_storage.shell_command("true", str(Path.home()))
        triples = list(zip(line, line[1:], line[2:]))
        for socket_path in ("/run/user/1000/bus", "/run/dbus/system_bus_socket", "/run/user/1000/wayland-1",
                            "/run/user/1000/pipewire-0"):
            self.assertIn(("--bind-try", socket_path, socket_path), triples)
        self.assertIn(("--setenv", "DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus"), triples)
        self.assertIn("/run", [b for a, b in zip(line, line[1:]) if a == "--tmpfs"])
        self.assertFalse(any(item.startswith("/run/user/1000/happy-bot") for item in line))
