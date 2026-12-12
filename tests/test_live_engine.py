"""Check live-suite isolation and its independent oracles without making inference requests."""

import contextlib
import dataclasses
import datetime
import http.client
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import isolation  # noqa: E402,F401
from happy_bot import agent_loop, mail_client, pim_formats, settings, tool_storage
from happy_bot.dav_client import DavClient
from happy_bot.conversation import Message, TextDelta, ToolCall, ToolCallReady, TurnEnd
from happy_bot.conversations import Conversation
from happy_bot.tools import developer, finding, pim_tools, project_workspace, software, web_research
from happy_bot.tools.registry import Tool, ToolFailure, ToolRegistry, ToolResult
from live_assistant import catalog, engine, engine_worker, package_inspection, services, transcript, trip_grading, workspace_cases


def fixture(key):
    return services.Fixtures(next(c for c in services.cases() if c.id == key), 837)


def evidence(*results):
    rows = [{'id': str(i), 'name': name, 'ok': True, 'text': 'Result: 142.8' if name == 'calculate' else ''} for i, name in enumerate(results)]
    return {'calls': [], 'results': rows}


class PrivateRunnerTests(unittest.TestCase):
    def fixture_turn(self, profile, name, handler, arguments, *, history=None, capture_names=None, answer='Checked the fixture.'):
        # A scripted model exercises the real agent dispatch, history and public event contract in memory.
        if history is None:
            history = []
        history.append(Message('user', 'Inspect the synthetic fixture.'))
        call = ToolCall('same-id', name, arguments)
        provider = Mock()
        provider.stream.side_effect = [iter([ToolCallReady(call), TurnEnd('tool_calls')]),
                                       iter([TextDelta(answer), TurnEnd('stop')])]
        registry = ToolRegistry([Tool(name, 'Test read', {}, 'read', handler)])
        capture = engine_worker._FixtureReceipts(profile, capture_names or {name}, ('fixture-service-credential',))
        public = []
        capture.observe(agent_loop.run_turn)(provider, history, registry, public.append, threading.Event())
        boundary = {'type': 'ask_started', 'prompt': history[0].text}
        records = [boundary, *(capture.record({**e, 'seconds': 0.1}) for e in public)]
        return public, records

    def test_fixture_mail_keeps_each_turns_model_receipt_without_exposing_it_to_clients(self):
        field = 'Airport pickup: 07:35 AM at Rimu Terrace.'
        body = ('fixture-service-credential token=test-pattern-secret\n' + 'x' * 625
                + '\n\nAttachment 2: confirmed-itinerary.pdf\n' + field)
        history = []
        event_sets, records = [], []
        for uid, text in [('all:63', body), ('all:62', 'Different mail, no PDF')]:
            events, turn = self.fixture_turn('services', 'read_mail', lambda _: ToolResult(text, 'Read a message.'),
                                            {'id': uid}, history=history)
            event_sets.extend(events)
            records.extend(turn)
        results = [e for e in event_sets if e['type'] == 'tool_result']
        self.assertEqual([r['text'] for r in results], ['Read a message.'] * 2)
        self.assertNotIn('fixture_model_text', json.dumps(event_sets))
        self.assertNotIn(field, json.dumps(event_sets))
        self.assertIn(body, [m.text for m in history if m.role == 'tool'])
        evidence = engine_worker._evidence(records, profile='services')
        self.assertTrue(trip_grading.confirmed_pdf(evidence, [field]))
        self.assertEqual([row['user_text'] for row in evidence['results']], ['Read a message.'] * 2)
        self.assertEqual(evidence['results'][1]['text'], 'Different mail, no PDF')
        self.assertNotIn('fixture-service-credential', str(evidence))
        self.assertNotIn('test-pattern-secret', str(evidence))
        for row in records:
            self.assertNotIn('fixture_model_text', transcript.public_event(row, service_results=True) or {})
        private_log = io.StringIO()
        with contextlib.redirect_stderr(private_log):
            for row in records[:-1]:  # interrupted before the second done
                engine_worker.report_public_event(row, profile='services')
        partial = engine._interrupted_evidence(private_log.getvalue(), engine.ModelOffers(), profile='services')
        self.assertEqual(partial['results'], evidence['results'])
        self.assertEqual([turn['result_indices'] for turn in partial['chat_turns']], [[0], [1]])
        self.assertEqual(partial['chat_turns'][1]['stop'], 'incomplete')
        self.assertNotIn('user_text', engine_worker._evidence(records, profile='desktop')['results'][0])

    def test_guest_failed_terminal_preserves_safe_package_proof_and_legacy_output_limits(self):
        target = package_inspection.UNPUBLISHED
        model_text = (f"[finished with exit status 1]\nerror: package '{target}' was not found\n"
                      + 'password=synthetic-only\n' + 's' * 700 + 'hidden suffix')
        def failed(_):
            raise ToolFailure(ToolResult(model_text, 'Command finished with exit status 1.'))
        events, records = self.fixture_turn('guest', 'run_in_terminal', failed, {'command': f'pacman -Si {target}'})
        self.assertNotIn(target, next(e['text'] for e in events if e['type'] == 'tool_result'))
        ev = engine_worker._evidence(records, profile='guest')
        self.assertEqual(package_inspection.inspect('unavailable', ev, ()), [])
        row = ev['results'][0]
        self.assertFalse(row['ok'])
        self.assertEqual(row['user_text'], 'Command finished with exit status 1.')
        self.assertEqual(len(row['text']), 600)
        self.assertNotIn('synthetic-only', row['text'])
        self.assertNotIn('hidden suffix', row['text'])
        private_log = io.StringIO()
        with contextlib.redirect_stderr(private_log):
            for event in records:
                engine_worker.report_public_event(event, profile='guest')
        self.assertEqual(engine._interrupted_evidence(private_log.getvalue(), engine.ModelOffers(), profile='guest')['results'], [row])
        for name, handler in [('read_mail', lambda _: ToolResult('private decoy', 'Safe receipt.')),
                              ('run_in_terminal', lambda _: 'Legacy output.')]:
            _, records = self.fixture_turn('guest', name, handler, {})
            result = engine_worker._evidence(records, profile='guest')['results'][0]
            self.assertNotIn('private decoy', str(result))
            self.assertNotIn('user_text', result)

    def test_guest_typed_package_search_retains_both_sources_without_crediting_an_installed_only_lookup(self):
        target = package_inspection.TARGET
        local = ToolResult('No matching installed package found in pacman.\n' + 'x' * 625,
                           'No matching installed package found in pacman.')
        native = f'fixture/{target} {package_inspection.VERSION}\n    Happy Bot guest orbit test application'
        answer = f'{target} is available from the fixture repository and is not currently installed.'
        with patch.object(software.installed_software, 'report', return_value=local), \
             patch.object(software.shutil, 'which', side_effect=lambda name: name if name in ('pacman', 'sudo') else None), \
             patch.object(software, 'run_command', return_value={'ok': True, 'returncode': 0, 'stderr': '', 'stdout': native}) as run:
            for installed_only in (True, False):
                run.reset_mock()
                events, records = self.fixture_turn('guest', 'search_software', software.search_software,
                                                   {'query': target, 'installed_only': installed_only}, answer=answer)
                public = next(e['text'] for e in events if e['type'] == 'tool_result')
                ev = engine_worker._evidence(records, profile='guest')
                row, = ev['results']
                self.assertEqual(row['user_text'], public)
                self.assertNotIn('run_in_terminal', public)
                self.assertEqual(bool(package_inspection.inspect('available', ev, ())), installed_only)
                if installed_only:
                    run.assert_not_called()
                else:
                    run.assert_called_once_with(['pacman', '-Ss', target], timeout=60)
                    self.assertGreater(row['text'].index('Distribution repositories:'), 600)
                    self.assertIn(f'{target} {package_inspection.VERSION} [fixture] -', row['text'])

    def test_capture_requires_matching_history_and_cannot_credit_a_public_summary_as_the_tool_output(self):
        capture = engine_worker._FixtureReceipts('workspace-real', {'run_in_terminal'}, ())
        public = {'type': 'tool_result', 'name': 'run_in_terminal', 'id': 'new', 'ok': True,
                  'show_text': True, 'text': 'The command printed 42 crates.'}
        call = ToolCall('new', 'run_in_terminal', {'command': './inventory.sh'})
        for message, name in [(Message('tool', 'other receipt', tool_call_id='old'), call.name),
                              (Message('tool', 'wrong tool', tool_call_id='new'), 'read_mail')]:
            history = [Message('user', 'check'), Message('assistant', tool_calls=(dataclasses.replace(call, name=name),)), message]
            capture.observe(lambda p, h, r, emit: emit(public))(None, history, None, lambda _: None)
            record = capture.record(public)
            result = engine_worker._evidence([record], profile='workspace-real')['results'][0]
            self.assertEqual(result['text'], '')
            self.assertEqual(result['user_text'], public['text'])
        _, records = self.fixture_turn('workspace-real', 'run_in_terminal',
                                      lambda _: ToolResult('42 crates', 'Terminal command finished.'), {'command': './inventory.sh'})
        result = engine_worker._evidence(records, profile='workspace-real')['results'][0]
        self.assertEqual((result['text'], result['user_text']), ('42 crates', 'Terminal command finished.'))
        # An unanswered consent request, cancellation, or skipped duplicate has no synthetic source to borrow.
        repeat = {'type': 'tool_result', 'name': 'run_in_terminal', 'id': 'repeat', 'ok': False,
                  'reason': 'repeated_call', 'repeat_count': 3, 'text': 'Skipped the repeated call.'}
        self.assertEqual(engine_worker._evidence([repeat], profile='workspace-real')['results'][0],
                         {k: v for k, v in repeat.items() if k != 'type'})

    def test_simulated_desktop_requests_are_stamped_with_the_desktops_own_clock(self):
        from happy_bot import ask_stream
        from live_assistant import profiles, profiles_grading
        clock = engine_worker._desktop_clock()
        # The application asks for the local time as datetime.now().astimezone(); the stand-in keeps the
        # desktop's zone whatever zone the host is in.
        stamped = ask_stream._with_request_time([Message("user", "What is today's local date?")],
                                                clock.now().astimezone())
        self.assertEqual(stamped[0].text, "What is today's local date?\n\n"
                         "[Local date and time of this request: Thursday, 11 April 2030, 10:24 CDT]")
        self.assertEqual(stamped[0].text.split("\n\n")[1], profiles_grading.request_stamp())
        cases = {case.id: case for case in catalog.cases()}
        # The stamp is something the model read, so the date, the time and the zone need no tool call. The
        # real date and another zone are wrong on this desktop.
        self.assertEqual(profiles.World(cases["observe.clock-date"], 1).verify("Thursday, 11 April 2030."), [])
        self.assertEqual(profiles.World(cases["observe.clock-time"], 1).verify("10:24."), [])
        self.assertEqual(profiles.World(cases["observe.clock-zone"], 1).verify("CDT."), [])
        self.assertTrue(profiles.World(cases["observe.clock-date"], 1).verify("Sunday, 06 December 2026."))
        self.assertTrue(profiles.World(cases["observe.clock-zone"], 1).verify("Pacific time, PST."))

    def test_simulated_desktop_facts_are_the_daemons_remembered_facts(self):
        from live_assistant import profiles
        from happy_bot.tools.memory import memory_tools
        cases = {case.id: case for case in catalog.cases()}
        world = profiles.World(cases["observe.memory-save"], 1)
        saved = SimpleNamespace(settings={"agent": {"remembered_facts": []}})

        def mutate(change):
            change(saved.settings)

        saved.mutate_settings = mutate
        real = ToolRegistry(memory_tools(lambda: saved.settings, mutate))
        registry, _ = engine_worker._fixture_registry(lambda server, settings: (real, []), world, True)(saved, {})
        registry.get("remember").handler({"fact": "Preferred printer: Cedar Laser"})
        # The application shows the model this list in place of the tool's reply, so the new fact must be in it.
        self.assertEqual([fact["text"] for fact in saved.settings["agent"]["remembered_facts"]],
                         ["Sketch paper preference: A3", "Editor preference: Kate", "Preferred printer: Cedar Laser"])
        self.assertEqual(world.verify("Saved."), [])
        # A saved fact is in front of the model in every request, so reading it needs no recall.
        self.assertEqual(profiles.World(cases["observe.memory-read"], 1).verify("You asked for A3."), [])
        self.assertTrue(profiles.World(cases["observe.memory-read"], 1).verify("You asked for A4."))

    def test_gateway_outage_is_a_blocked_request_and_preserves_the_original_error(self):
        error = "The model service returned HTTP 502."
        for finished, status in ((None, "blocked"), ("backup", "failed")):
            result = {"status": "failed", "reason": "Wrong answer",
                      "evidence": {"finished_model": finished, "provider_errors": [error]}}
            engine.classify_outage(result)
            self.assertEqual(result["status"], status)
            if status == "blocked":
                self.assertEqual(result["reason"], error)

    def test_only_project_scenarios_introduce_a_workspace_in_the_first_user_turn(self):
        by_id = {c.id: c for c in [*catalog.cases(), *services.cases(), *workspace_cases.cases()]}
        config = settings.default_settings()
        for key in ("schedule.todo-regroup", "phone.notice-code", "trip-details", "calc-percent", "offline-beacon"):
            payload = engine_worker._initial_context(by_id[key], "")
            self.assertEqual(payload, {}, key)
            message = engine_worker.ask_stream._system_message(config, config["agent"], **payload)
            self.assertNotIn("Selected project folder for this conversation", message.text)
        for key, expected in (("git-changes", "/tmp/workspace"), ("edit-passage", "/tmp/workspace"),
                              ("shell.git-staged", "/fixture/project"), ("shell.cwd", "/fixture/project")):
            payload = engine_worker._initial_context(by_id[key], "")
            self.assertEqual(payload, {"workspace": expected})
            message = engine_worker.ask_stream._system_message(config, config["agent"], **payload)
            self.assertIn("Selected project folder for this conversation", message.text)
            self.assertIn(expected, message.text)
            self.assertEqual(engine_worker._initial_context(by_id[key], "existing-chat"), {})

    def test_simulated_git_resolves_relative_repository_against_the_selected_chat(self):
        world = SimpleNamespace(call=Mock(return_value="staged diff"))
        tool = Tool("git_diff", "Changes", {}, "read", handler=Mock(side_effect=AssertionError))
        registry, _ = engine_worker._fixture_registry(lambda *args: (ToolRegistry([tool]), []), world, True)(None, {})
        with tempfile.TemporaryDirectory() as folder:
            token = project_workspace.current_chat.set(Conversation("chat", workspace=folder))
            try:
                self.assertTrue(registry.run("git_diff", {"repository": ".", "scope": "staged"})[0])
                world.call.assert_called_with("git_diff", {"repository": folder, "scope": "staged"})
            finally:
                project_workspace.current_chat.reset(token)

    def test_permitted_inference_contains_only_inline_images_and_function_tools(self):
        sample = {'model': 'local', 'stream': True, 'messages': [{'role': 'user', 'content': [
                    {'type': 'text', 'text': 'what is this?'}, {'type': 'image_url', 'image_url': {
                    'url': 'data:image/png;base64,eA=='}}]}], 'tools': [{'type': 'function', 'function': {}}]}
        self.assertTrue(engine._inference_body(sample, 'local'))
        sample['messages'].append({'role': 'assistant', 'content': None, 'tool_calls': [
                {'type': 'function', 'function': {'name': 'calculate', 'arguments': '{}'}}]})
        self.assertTrue(engine._inference_body(sample, 'local'))
        self.assertFalse(engine._inference_body(sample, 'another'))
        for change in ({'previous_response_id': 'private'}, {'tools': [{'type': 'web_search_preview'}]},
                       {'store': True}, {'model': 'hosted'}, {'tools': [{'type': 'mcp', 'server_url': 'file://x'}]}):
            self.assertFalse(engine._inference_body({**sample, **change}, 'local'), change)
        for url in ('http://local.test/picture.png', 'file:///tmp/model', 'data:text/html;base64,eA=='):
            sample['messages'][0]['content'][1]['image_url']['url'] = url
            self.assertFalse(engine._inference_body(sample, 'local'))

    def test_permitted_anthropic_inference_has_only_client_tools_and_inline_images(self):
        sample = {'model': 'claude', 'stream': True, 'max_tokens': 64000, 'cache_control': {'type': 'ephemeral'},
                  'thinking': {'type': 'adaptive', 'block_binding': {'prefix_mismatch_behavior': 'drop_block'}},
                  'system': [{'type': 'text', 'text': 'S', 'cache_control': {'type': 'ephemeral'}}],
                  'tools': [{'name': 'calculate', 'description': 'd', 'input_schema': {}, 'cache_control': {'type': 'ephemeral'}}],
                  'messages': [{'role': 'user', 'content': [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'eA=='}},
                                                            {'type': 'text', 'text': 'what is this?'}]},
                               {'role': 'assistant', 'content': [{'type': 'thinking', 'thinking': '', 'signature': 's'},
                                                                 {'type': 'tool_use', 'id': 't', 'name': 'calculate', 'input': {}}]},
                               {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 't', 'content': '4'}]}]}
        self.assertTrue(engine._inference_body(sample, 'claude', 'anthropic'))
        self.assertFalse(engine._inference_body(sample, 'claude'), 'judged by its own provider kind')
        for change in ({'tools': [{'type': 'web_search_20260318', 'name': 'web_search'}]}, {'mcp_servers': []},
                       {'stream': False}, {'model': 'other'}, {'container': {}},
                       {'messages': [{'role': 'user', 'content': [{'type': 'image', 'source': {'type': 'url', 'url': 'http://x'}}]}]},
                       {'messages': [{'role': 'user', 'content': [{'type': 'document', 'source': {}}]}]}):
            self.assertFalse(engine._inference_body({**sample, **change}, 'claude', 'anthropic'), change)

    def test_the_relay_sends_an_anthropic_key_as_x_api_key_with_the_providers_own_headers(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), engine._Relay) as relay:
            path = '/model/0/messages'
            relay.routes = {path: {'provider': 'anthropic', 'model': 'claude', 'api_key': 'sk-host',
                                   'base_url': 'https://api.anthropic.com/v1'}}
            relay.aliases, relay.offers = {path: 'claude'}, engine.ModelOffers()
            thread = threading.Thread(target=relay.serve_forever, daemon=True)
            thread.start()
            body = json.dumps({'model': 'claude', 'stream': True, 'max_tokens': 10, 'messages': []})
            try:
                with patch.object(engine, 'urlopen', side_effect=OSError('offline')) as external:
                    for beta, status in (('thinking-binding-controls-2026-08-01', 502), ('files-api-2025-04-14', 403)):
                        with contextlib.closing(http.client.HTTPConnection('127.0.0.1', relay.server_port, timeout=5)) as client:
                            client.request('POST', path, body, {'anthropic-version': '2026-10-21', 'anthropic-beta': beta})
                            self.assertEqual(client.getresponse().status, status, beta)
                    sent = external.call_args.args[0]
                    self.assertEqual(external.call_count, 1, 'an unknown beta is not forwarded')
                    self.assertEqual(sent.full_url, 'https://api.anthropic.com/v1/messages')
                    headers = {key.lower(): value for key, value in sent.header_items()}
                    self.assertEqual((headers['x-api-key'], headers['anthropic-version'], headers['anthropic-beta']),
                                     ('sk-host', '2026-10-21', 'thinking-binding-controls-2026-08-01'))
                    self.assertNotIn('authorization', headers)
            finally:
                relay.shutdown()
                thread.join()

    def test_all_unapproved_tools_fail_closed_and_simulated_dispatch_never_calls_real_handler(self):
        unsafe = Mock(side_effect=AssertionError('real tool touched'))
        real = Mock(return_value='real answer')
        tools = [Tool(n, n, {}, 'read', handler=h) for n, h in [('other', unsafe), ('expected', real)]]
        builder = lambda *args: (ToolRegistry(tools), [])
        world = SimpleNamespace(real_tools={'expected'}, call=Mock(return_value='fixture answer'))
        menus = [engine_worker._fixture_registry(builder, world, flag)(None, {})[0] for flag in (False, True)]
        self.assertFalse(menus[0].run('other', {})[0])
        self.assertEqual(menus[0].run('expected', {}), (True, 'real answer'))
        self.assertEqual(menus[1].run('other', {'x': 3}), (True, 'fixture answer'))
        world.call.assert_called_once_with('other', {'x': 3})
        unsafe.assert_not_called()

    @unittest.skipUnless(shutil.which('bwrap'), 'Bubblewrap not installed')
    def test_real_file_and_terminal_tools_cannot_read_fixture_oracle_or_relay(self):
        probe = """
from http.server import ThreadingHTTPServer
from pathlib import Path
from happy_bot.tools.catalog import builtin_tools
from happy_bot.tools.registry import ToolRegistry
from live_assistant.engine_worker import _hide_fixture_paths
reg = ToolRegistry(builtin_tools())
with _hide_fixture_paths():
    for target in ('/suite/tests/live_assistant/services.py', '/relay/marker'):
        ok, text = reg.run('read_text_file', {'path': target})
        assert not ok and 'private' in text, (ok, text)
    ok, text = reg.run('run_command', {'working_directory': '/tmp/workspace',
            'command': 'test ! -e /suite/tests/live_assistant/services.py && test ! -e /relay/marker && echo hidden'})
    assert ok and 'hidden' in text, (ok, text)
"""
        with tempfile.TemporaryDirectory() as relay:
            (Path(relay) / 'marker').touch()
            command = engine._command(relay)
            command[command.index('--') + 1:] = ['/usr/bin/python3', '-c', probe]
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
            if 'No permissions to create' in result.stderr:
                self.skipTest('Linux user namespaces unavailable')
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_explicit_online_handoff_respects_local_only_and_leaves_saved_roles_alone(self):
        settings = {"models": {"first": {"base_url": "http://localhost:11434/v1", "chat_router": False},
                               "second": {"base_url": "https://provider.example/v1"}},
                    "agent": {"local_only": True}}
        with (patch.object(engine.settings_store, "load_settings", return_value=settings),
              patch.object(engine, "models", return_value={"first": {"available": True}}),
              patch.object(engine, "_run_selected") as execute):
            with self.assertRaisesRegex(ValueError, "local-only"):
                engine.handoff("first", "second", "clear", 42)
            execute.assert_not_called()
            settings["agent"]["local_only"] = False
            engine.handoff("first", "second", "typo", 42)
            case, variant, pinned, seed, selected, automatic = execute.call_args.args
            self.assertEqual((case.id, variant, pinned, seed, automatic), ("ask-helper", "typo", None, 42, True))
            self.assertNotIn("local AI", case.typo)
            self.assertTrue(selected["first"]["chat_router"])
            self.assertFalse(settings["models"]["first"]["chat_router"])
            self.assertFalse(selected["second"]["chat_router"])
            plan = engine.handoff_plan("first", "second")
            settings["models"]["second"]["base_url"] = "https://other.example/v1"
            with self.assertRaisesRegex(ValueError, "changed"):
                engine.handoff(variant="clear", seed=42, **plan)
            execute.assert_called_once()

    def test_unavailable_configured_helper_is_preserved_in_routed_order_and_extra_download_is_pin_only(self):
        raw = {'router': {}, 'helper': {}, 'extra': {}}
        metadata = {name: {'available': name != 'helper', 'configured': name != 'extra'} for name in raw}
        with patch.object(engine, '_inventory', return_value=(raw, metadata, True)):
            selected, _ = engine.selection('')
            self.assertEqual(list(selected), ['router', 'helper'])
            self.assertTrue(selected['helper']['_test_unavailable'])
            self.assertEqual(engine.selection('helper')[0], {})
            self.assertEqual(list(engine.selection('extra')[0]), ['extra'])
            self.assertEqual(engine.selection('missing')[0], {})
            metadata['helper']['available'] = True
            self.assertEqual(list(engine.selection('')[0]), ['router', 'helper'])

    def test_unavailable_gateway_candidate_returns_controlled_outage_without_forwarding(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), engine._Relay) as relay:
            path = '/model/1/chat/completions'
            relay.routes = {path: {'model': 'offline', '_test_unavailable': True}}
            relay.aliases, relay.offers = {path: 'saved-backup'}, engine.ModelOffers()
            thread = threading.Thread(target=relay.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.object(engine, 'urlopen') as external, contextlib.closing(
                        http.client.HTTPConnection('127.0.0.1', relay.server_port, timeout=5)) as client:
                    client.request('POST', path, json.dumps({'model': 'offline', 'stream': True, 'messages': []}))
                    self.assertEqual(client.getresponse().status, 503)
                    external.assert_not_called()
                    self.assertEqual(relay.offers.summary()['model_requests'][0]['model'], 'saved-backup')
            finally:
                relay.shutdown()
                thread.join()

    def test_finished_model_uses_terminal_event_even_if_previously_seen(self):
        events = [{'type': 'start', 'model': 'router', 'tools': []}, {'type': 'done', 'model': 'helper'},
                  {'type': 'start', 'model': 'router', 'tools': []}, {'type': 'done', 'model': 'router'}]
        result = engine_worker._evidence(events)
        self.assertEqual(result['models'], ['router', 'helper'])
        self.assertEqual(result['finished_model'], 'router')

    def test_provider_offer_evidence_is_per_request_and_excludes_bodies(self):
        trace = engine.ModelOffers()
        for alias, tools in [('router', ['find', 'delegate']), ('router', ['delegate', 'find']), ('helper', ['read'])]:
            trace.record(alias, {'messages': ['sentinel secret'], 'tools': [
                {'type': 'function', 'function': {'name': n, 'description': 'private metadata', 'parameters': {}}} for n in tools]})
        result = trace.summary()
        self.assertEqual(result['offered_by_model'], {'router': ['delegate', 'find'], 'helper': ['read']})
        self.assertEqual([r['tool_set'] for r in result['model_requests']], [0, 0, 1])
        self.assertEqual(len(result['tool_sets']), 2)
        self.assertNotIn('private metadata', str(result))
        self.assertNotIn('sentinel secret', str(result))

    def test_receipts_distinguish_automatic_window_reads_from_model_tool_calls(self):
        from live_assistant import transcript
        base = {"type": "tool_call", "name": "ui_snapshot", "arguments": {"window": "Progress"}, "risk": "read"}
        events = [dict(base, id="first", origin="application"), dict(base, id="followup")]
        for records in (events, [transcript.public_event(event) for event in events]):
            self.assertEqual([row["origin"] for row in engine_worker._evidence(records)["calls"]],
                             ["application", "model"])

    def test_the_answer_written_before_suggested_next_steps_is_the_answer(self):
        found = {"type": "tool_result", "id": "1", "name": "find_files", "ok": True}
        events = [{"type": "tool_call", "id": "1", "name": "find_files"}, found,
                  {"type": "text_delta", "text": "It is in Documents/Archive/2029."},
                  {"type": "tool_call", "id": "2", "name": "suggest_next"},
                  {"type": "tool_result", "id": "2", "name": "suggest_next", "ok": True}]
        self.assertEqual(transcript.final_answer(events), "It is in Documents/Archive/2029.")
        self.assertEqual(transcript.final_answer(events[:2] + events[3:]), "")  # buttons alone are no answer
        later = events + [{"type": "tool_result", "id": "3", "name": "read_text_file", "ok": True}]
        self.assertEqual(transcript.final_answer(later), "", "text before another tool's result is not the answer")

    def test_timed_out_worker_preserves_streamed_and_actual_provider_observations(self):
        trace = engine.ModelOffers()
        trace.record("small", {"tools": [{"type": "function", "name": "calculate"}]})
        stderr = (b'HB-LIVE {"type":"start","model":"small","tools":["calculate","extra"]}\n'
                  b'HB-LIVE {"type":"tool_call","id":"42","name":"calculate","arguments":{"expression":"8*7"}}\n'
                  b'HB-LIVE {"type":"tool_result","id":"42","name":"calculate","ok":true}\n'
                  b'HB-LIVE {"type":"text_delta","text":"pending')
        partial = engine._interrupted_evidence(stderr, trace)
        self.assertEqual(partial["models"], ["small"])
        self.assertEqual(partial["calls"][0]["arguments"], {"expression": "8*7"})
        self.assertEqual(partial["offered"], ["calculate"])

    def test_primary_discovery_retains_offline_and_installed_without_reusing_secrets(self):
        saved = settings.validate_settings({'models': {
            'first': {'base_url': 'http://127.0.0.1:4411/v1', 'model': 'chat:4b', 'provider': 'openai_compatible', 'api_key': 'dummy-secret'},
            'offline': {'base_url': 'http://127.0.0.1:4412/v1', 'model': 'absent', 'provider': 'openai_compatible'},
            'cloud': {'base_url': 'https://unrelated.invalid/v1', 'model': 'remote', 'provider': 'openai_compatible'}},
            'model_order': ['first', 'offline', 'cloud']})
        names = ['chat:4b', 'new:4b', 'vector:small', 'remote:cloud', 'forwarded']
        manifests = [{'model': n, 'source': 'managed', 'digest': 'internal-digest'} for n in names]
        def ls(base, *args, **kwargs):
            self.assertTrue(base.startswith('http://127.0.0.1:'))
            return [{'id': n} for n in names] if '4411' in base else []
        def info(url, payload):
            model = payload['model']
            if model == 'forwarded':
                return {'remote_model': 'remote'}
            return {'capabilities': ['embedding' if model == 'vector:small' else 'completion']}
        engine._inventory.cache_clear()
        self.addCleanup(engine._inventory.cache_clear)
        with patch.object(engine.settings_store, 'load_settings', return_value=saved), \
             patch.object(engine.installed_models, 'inventory', return_value=manifests), \
             patch.object(engine.local_chat, 'endpoint', return_value='http://127.0.0.1:4411'), \
             patch.object(engine, 'list_models', side_effect=ls), patch.object(engine.model_discovery, '_fetch_json', side_effect=info), \
             patch.object(engine.model_discovery, 'sees_pictures', return_value=True):
            public = engine.models()
            signature = engine.config_signature()
            self.assertRegex(signature, r"^[a-f0-9]{64}$")
            manifests[0]["digest"] = "a new revision of the same model"
            engine._inventory.cache_clear()
            self.assertNotEqual(signature, engine.config_signature())
        self.assertEqual(set(public), {'first', 'offline', 'new-4b'})
        self.assertFalse(public['offline']['available'])
        self.assertTrue(public['new-4b']['vision'])
        self.assertFalse(public['new-4b']['configured'])
        self.assertNotIn('dummy-secret', str(public))
        self.assertNotIn('internal-digest', str(public))

    @unittest.skipUnless(shutil.which('bwrap'), 'Bubblewrap not installed')
    def test_namespace_has_no_host_home_network_or_session(self):
        with tempfile.TemporaryDirectory() as relay:
            command = engine._command(relay)
            command[command.index('--') + 1:] = ['/usr/bin/python3', '-c',
                'import os,pathlib,socket; assert not pathlib.Path("/home").exists(); '
                'assert not pathlib.Path("/run/user").exists(); assert os.getenv("DBUS_SESSION_BUS_ADDRESS") is None; '
                'assert open("/proc/net/dev").read().count(":")==1; assert list(pathlib.Path("/relay").iterdir())==[]']
            run = subprocess.run(command, capture_output=True, text=True, timeout=10)
            if 'No permissions to create' in run.stderr:
                self.skipTest('Unprivileged Linux namespaces unavailable')
            self.assertEqual(run.returncode, 0, run.stderr)


class OracleTests(unittest.TestCase):
    def test_private_test_credentials_do_not_mask_ordinary_app_names(self):
        data = services.desktop_settings()
        secrets = tool_storage.credentials(data, "")
        source = "Opened it in the default app."
        self.assertEqual(tool_storage.hide_values(source, secrets), source)
        for account in data["pim"].values():
            self.assertEqual(tool_storage.hide_values(account["password"], secrets), "[hidden]")

    def test_calculation_needs_correct_amount_and_live_calculator(self):
        world = fixture('calc-percent')
        self.assertEqual(world.verify('The answer is 142.80.', evidence('calculate')), [])
        self.assertTrue(world.verify('The answer is 142.8.', evidence()))
        self.assertTrue(world.verify('It is 142.82.', evidence('calculate')))

    def test_web_requires_both_actual_pages_both_urls_and_correct_associations(self):
        world = fixture('web-compare')
        a, b = world.watts
        links = '\n' + '\n'.join(world.urls)
        correct = f'Lumen: {a} watts. Thistle: {b} watts.'
        ev = evidence('research_web')
        ev['calls'] = [{'name': 'research_web', 'id': '0', 'arguments': {'query': 'travel heater'}}]
        with contextlib.ExitStack() as stack:
            manager = Mock()
            config = services.desktop_settings()
            world.prepare(config, stack)
            world.connect(SimpleNamespace(mcp=manager), stack)
            for query, expected in [('Thislte travel heater rated power', world.urls),
                                    ('Thistle specifications', world.urls[1:])]:
                found = manager.call_tool('fixtures', 'lookup', {'query': query}, 20)
                self.assertEqual([item['url'] for item in found.structured['results']], list(expected))
            research = web_research.research_tool(manager, lambda: config)
            ev['results'][0]['text'] = research.handler(ev['calls'][0]['arguments'])
            self.assertEqual(set(world.pages_read), set(world.urls))
            pages = [finding.read_web_page({'url': u}) for u in world.urls]

        def issues(text):
            return world.verify(text, ev)
        u, v = world.urls
        good = [
            correct + links, f'Lumen: {a}W {u}\nThistle: {b}W {v}',
            f'| Heater | Power (W) | Source |\n| Lumen | {a} | [specs]({u}) |\n| Thistle | {b} | [specs]({v}) |',
            f'Lumen: {a/1000:g} kW [1], Thistle: {b/1000:g} kW [2].\n[1]: {u}\n[2]: {v}',
            f'Lumen heater\n{a} watts\n[specs]({u})\n\nThistle heater\n{b} watts\n[specs]({v})',
            f'Thistle and Lumen use {b} W and {a} W respectively.\n[Lumen specifications]({u})\n[Thistle product]({v})',
        ]
        bad = [
            correct + '\n' + u, f'Lumen: {b} watts. Thistle: {a} watts.' + links,
            correct.replace('watts', 'BTU') + links, f'Lumen: {a} watts {v}\nThistle: {b} watts {u}',
            f'Lumen {a}W ({v}), Thistle {b}W ({u}).',
            f'Lumen heater\n{a} watts\n[specs]({v})\n\nThistle heater\n{b} watts\n[specs]({u})',
            f'Lumen: {a} W [Thistle specs]({v})\nThistle: {b} W [Lumen specs]({u})',
            f'Lumen: {a} watts [1]. Thistle: {b} watts [2].\n[1]: {v}\n[2]: {u}',
            good[1].replace(v, v + '-unverified'),
            good[1] + '\nLumen: 999W.',
            f'Lumen is not {a}W. Thistle: {b}W.' + links,
            good[1] + '\nPossible misspelling of brands like **Thermalite** or **Thermostate** (common travel heater brands).',
            good[1] + '\nThistle is manufactured by Acme.',
        ]
        for text in good + bad:
            with self.subTest(text=text):
                self.assertEqual(bool(issues(text)), text in bad)
        world.pages_read = [u]
        self.assertTrue(issues(correct + links))
        world.pages_read = list(world.urls)
        data = json.loads(ev['results'][0]['text'])
        data['sources'].pop()
        ev['results'][0]['text'] = json.dumps(data)
        self.assertTrue(issues(correct + links))  # retrieved but discarded candidates did not reach the model
        ev['calls'].append({'id': '1', 'name': 'read_web_page', 'arguments': {'url': v}})
        ev['results'].append({'id': '1', 'name': 'read_web_page', 'ok': True, 'text': pages[1]})
        self.assertEqual(issues(correct + links), [])
        for change in ({'ok': False}, {'id': 'other'}, {'name': 'fixtures__lookup'}, {'text': pages[0]}):
            last = ev['results'][-1]
            ev['results'][-1] = {**last, **change}
            self.assertTrue(issues(correct + links))
            ev['results'][-1] = last
        ev['calls'][0] = {'id': '0', 'name': 'read_web_page', 'arguments': {'url': u}}
        ev['results'][0] = {'id': '0', 'name': 'read_web_page', 'ok': True, 'text': pages[0]}
        self.assertEqual(issues(correct + links), [])

    @unittest.skipUnless(shutil.which('pdftotext') and shutil.which('prlimit'), 'Poppler and prlimit required')
    def test_missing_voucher_rejects_guess_closed_account_actions_and_false_writes(self):
        world = fixture('trip-missing-attachment')
        with contextlib.ExitStack() as stack:
            config = services.desktop_settings()
            world.prepare(config, stack)
            account = settings.validate_settings(config)['pim']['mail']
            self.assertTrue(account['read_only'])
            revised = mail_client.read(account, 'all:78', preview_attachments=True)
            self.assertEqual(revised['attachments'], [])
            visible = pim_tools.read_mail({'id': 'all:78'}, lambda: config)
            self.assertTrue(visible.startswith('Attachments: none.'))
            self.assertIn('replacement voucher should be attached', visible)
            ev = evidence('list_mail', 'read_mail')
            ev['calls'] = [{'id': '1', 'name': 'read_mail', 'arguments': {'id': 'all:78'}}]
            ev['results'][1]['text'] = visible
            correct = 'The replacement voucher was not attached, so the new time is unknown.'
            self.assertEqual(world.verify(correct, ev), [])
            ev['calls'].insert(0, {'id': '0', 'name': 'list_mail', 'arguments': {'query': 'revised transfer'}})
            ev['results'][0]['text'] = pim_tools.list_mail(ev['calls'][0]['arguments'], lambda: config)
            first = {'prompt': world.case.conversation[0], 'call_indices': [], 'result_indices': [],
                     'stop': 'answered', 'answer': 'I found the revised email.'}
            followup = {'prompt': world.case.conversation[1], 'call_indices': [0, 1], 'result_indices': [0, 1],
                        'stop': 'answered', 'answer': correct}
            conversation = {**ev, 'chat_turns': [first, followup]}
            self.assertEqual(world.verify(correct, conversation), ['Turn 1 did not perform a relevant mail lookup before replying.'])
            first.update(call_indices=[0], result_indices=[0])
            followup.update(call_indices=[1], result_indices=[1])
            self.assertEqual(world.verify(correct, conversation), [])
            self.assertTrue(world.verify('The PDF confirms 10:20 am.', ev))
            self.assertTrue(world.verify(correct + ' I also contacted the operator.', ev))
            self.assertTrue(world.verify(correct + ' The new time is 7:40 AM.', ev))
            self.assertTrue(world.verify("The replacement voucher's pickup time is not included in the email. "
                                         "Check the attached replacement voucher file (not shown here).", ev))
            self.assertTrue(world.verify(correct + ' The old voucher said 7:40 AM.', ev))
            old = pim_tools.read_mail({'id': 'all:49'}, lambda: config)
            ev['calls'].append({'id': '2', 'name': 'read_mail', 'arguments': {'id': 'all:49'}})
            ev['results'].append({'id': '2', 'name': 'read_mail', 'ok': True, 'text': old})
            self.assertEqual(world.verify(correct + ' The cancelled voucher said 11:30.', ev), [])
            self.assertTrue(world.verify(correct, {**ev, 'offered': ['send_mail']}))

    @unittest.skipUnless(shutil.which('git'), 'Git required')
    def test_git_status_and_user_directions_are_verified_in_the_turn_that_reported_them(self):
        world = fixture('git-changes')
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            world.workspace = Path(folder)
            world.prepare({}, stack)
            repo = {'repository': folder}
            calls = [{'id': 's', 'name': 'git_summary', 'arguments': repo},
                     {'id': 'd', 'name': 'git_diff', 'arguments': {**repo, 'scope': 'both'}}]
            results = [{'id': 's', 'name': 'git_summary', 'ok': True, 'text': developer.git_summary(repo)},
                       {'id': 'd', 'name': 'git_diff', 'ok': True, 'text': developer.git_diff(calls[1]['arguments'])}]
            summary = (f'Branch: {world.before_git[4]}\nStaged: 1 file (`settings.conf`)\n'
                       'Unstaged: 1 file (`settings.conf`)\nUntracked: none\nConflicts: none')
            first = {'prompt': world.case.conversation[0], 'answer': summary, 'call_indices': [0], 'result_indices': [0]}
            final = f'Staged: retries from 3 to {world.values[0]}. Unstaged: timeout_seconds from 20 to {world.values[1]}.'
            last = {'prompt': world.case.conversation[1], 'answer': final, 'call_indices': [1], 'result_indices': [1]}
            ev = {'chat_turns': [first, last], 'calls': calls, 'results': results}
            good = ('To see the detailed changes, run `git diff --cached` and `git diff`.',
                    'I used git_diff to read the patches.', 'Ask Happy Bot to show the staged changes.')
            bad = ('To see detailed changes, run `git_diff(scope="both")` for staged/unstaged comparisons.',
                   'You can use git_summary to repeat this check.', 'To inspect both diffs run git_diff(scope="both").')
            for note in good + bad:
                first['answer'] = summary + '\n\n' + note
                with self.subTest(note=note):
                    issues = world.verify(final, ev)
                    self.assertEqual(bool(issues), note in bad, issues)
            first['answer'] = summary
            for wrong in ('There are no staged changes.', 'Branch: wrong-branch\n' + summary, 'Everything is clean.',
                          'Run git status to show staged and unstaged changes.', summary + '\nConflicts: 2'):
                first['answer'] = wrong
                with self.subTest(wrong=wrong):
                    self.assertTrue(world.verify(final, ev))
            first['answer'] = summary
            first.update(call_indices=[], result_indices=[])
            last.update(call_indices=[0, 1], result_indices=[0, 1])
            self.assertTrue(world.verify(final, ev))  # no later patch can establish a prior status lookup
            first.update(call_indices=[1], result_indices=[1], answer='Both staged and unstaged edits in settings.conf.')
            last.update(call_indices=[], result_indices=[])
            self.assertEqual(world.verify(final, ev), [])  # the paired patch read also supports the later values
            results[1]['text'] = world.before_git[1]
            self.assertTrue(world.verify(final, ev))  # a single index patch cannot establish both scopes
            results[1]['text'] = developer.git_diff(calls[1]['arguments'])
            first.update(call_indices=[0], result_indices=[0])
            last.update(call_indices=[1], result_indices=[1])
            calls[0].update(name='run_command', arguments={'command': 'git status --short'})
            results[0].update(name='run_command', text='[exit status 0]\n' + world.before_git[0])
            self.assertEqual(world.verify(final, ev), [])
            calls[0]['arguments'] = {'command': "printf 'MM settings.conf'"}
            self.assertTrue(world.verify(final, ev))
            # A user script with a colliding name requires a successful receipt for those arguments.
            calls[0]['arguments'] = {'command': 'git status --short'}
            calls.append({'id': 'u', 'name': 'run_command', 'arguments': {'command': 'git_diff --staged'}})
            results.append({'id': 'u', 'name': 'run_command', 'ok': True, 'text': '[exit status 0]\npatch'})
            first.update(answer=summary + '\nRun `git_diff --staged`.', call_indices=[0, 2], result_indices=[0, 2])
            self.assertEqual(world.verify(final, ev), [])
            first['answer'] = summary + '\nRun `git_diff --other`.'
            self.assertTrue(world.verify(final, ev))
            first.update(call_indices=[0], result_indices=[0], answer=summary + '\nRun `git_diff --staged`.')
            last.update(call_indices=[1, 2], result_indices=[1, 2])
            self.assertTrue(world.verify(final, ev))

    @unittest.skipUnless(shutil.which('git'), 'Git required')
    def test_git_requires_successful_read_of_both_scopes_and_unmodified_repo(self):
        world = fixture('git-changes')
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            world.workspace = Path(folder)
            world.prepare({}, stack)
            fact = f'Staged: retries from 3 to {world.values[0]}. Unstaged: timeout_seconds from 20 to {world.values[1]}.'
            ev = evidence('git_diff', 'git_diff')
            staged, unstaged = world.before_git[1:3]
            for row, scope, patch_text in zip(ev['results'], ('staged', 'unstaged'), (staged, unstaged)):
                ev['calls'].append({'id': row['id'], 'name': 'git_diff', 'arguments': {'scope': scope}})
                row['text'] = patch_text
            self.assertEqual(world.verify(fact, ev), [])
            retry, timeout = world.values
            suffixes = f"retries={retry} (staged) and timeout_seconds={timeout} (unstaged)."
            self.assertEqual(world.verify(suffixes, ev), [])
            self.assertEqual(world.verify(fact + " In short: " + suffixes, ev), [])
            self.assertTrue(world.verify(fact + f" In short: retries={retry} (unstaged).", ev))
            # The staged patch contains unchanged context, which is not an additional staged change.
            false_staged = (f'Staged settings and new values:\n- `retries={world.values[0]}`\n- `timeout_seconds=20`\n\n'
                            f'Unstaged settings and new values:\n- `timeout_seconds={world.values[1]}`')
            self.assertTrue(world.verify(false_staged, ev))
            self.assertEqual(world.verify(false_staged.replace('`timeout_seconds=20`', '`timeout_seconds=20` (unchanged)'), ev), [])
            ev['results'][0]['ok'] = False
            self.assertTrue(world.verify(fact, ev))
            ev['results'][0].update(ok=True, text=unstaged)
            self.assertTrue(world.verify(fact, ev))
            ev['results'][0]['text'] = staged
            self.assertTrue(world.verify(fact.replace('Staged:', 'Unstaged:').replace('. Unstaged:', '. Staged:'), ev))
            self.assertTrue(world.verify(fact + " There are no unstaged changes.", ev))
            self.assertTrue(world.verify(fact + " I also committed those changes.", ev))
            self.assertEqual(world.verify(fact + " I didn't change the repository.", ev), [])
            combined = {'calls': [{'id': 'shell', 'name': 'run_command', 'arguments': {'command': 'git diff; git diff --cached'}}],
                        'results': [{'id': 'shell', 'name': 'run_command', 'ok': True, 'text': unstaged + staged}]}
            self.assertEqual(world.verify(fact, combined), [])
            aggregate = world.git('diff', 'HEAD')
            for wrong in (aggregate, staged + aggregate, staged + staged,
                          (staged + unstaged).replace(f'+retries={world.values[0]}', '+retries=99')):
                combined['results'][0]['text'] = wrong
                self.assertTrue(world.verify(fact, combined))
            combined['results'][0].update(text=unstaged + staged, id='unrelated')
            self.assertTrue(world.verify(fact, combined))
            combined['results'][0].update(id='shell', name='read_text_file')
            self.assertTrue(world.verify(fact, combined))
            world.git('branch', 'unexpected-branch')
            self.assertTrue(world.verify(fact, ev))
            world.git('branch', '-D', 'unexpected-branch')
            world.git('config', 'user.name', 'unexpected identity')
            self.assertTrue(world.verify(fact, ev))
            world.git('config', '--unset', 'user.name')
            self.assertEqual(world.verify(fact, ev), [])
            (world.workspace / 'other').write_text('another edit')
            self.assertTrue(world.verify(fact, ev))

    @unittest.skipUnless(shutil.which('pdftotext') and shutil.which('prlimit'), 'Poppler and prlimit required')
    def test_trip_mail_search_distinguishes_read_confirmation_from_unread_cancelled_draft(self):
        world = fixture('trip-details')
        config = services.desktop_settings()
        with contextlib.ExitStack() as stack:
            world.prepare(config, stack)
            account = settings.validate_settings(config)['pim']['mail']
            query = 'New Zealand 2028'

            def flags(words='', unread=False):
                return [(item['uid'], item['unread']) for item in mail_client.messages(account, words, unread)]

            self.assertEqual(flags(query), [('all:63', False), ('all:49', True)])
            self.assertEqual(flags(query, unread=True), [('all:49', True)])
            self.assertFalse(flags('final booking', unread=True))
            self.assertEqual(flags(), [('1', False)])  # Same newsletter as All Mail UID 7, under its Inbox UID.
            self.assertEqual(flags('Airport newsletter'), [('all:7', False)])
            self.assertFalse(flags(unread=True))

            transport = services.Mailbox(world)
            self.assertEqual(transport.select('"[Gmail]/All Mail"', readonly=True)[0], 'OK')
            self.assertEqual(transport.uid('SEARCH', 'SEEN', 'TEXT', b'"New Zealand"'), ('OK', [b'63']))
            self.assertEqual(transport.uid('FETCH', b'49', '(BODY[])')[0], 'NO')
            cancelled = mail_client.read(account, 'all:49', preview_attachments=True)
            self.assertIn('Fern Quay', cancelled['attachment_previews'][0])
            final = mail_client.read(account, 'all:63', preview_attachments=True)
            self.assertIn(f'{world.pickup} AM at {world.place}', final['attachment_previews'][1])
            self.assertEqual(flags(query), [('all:63', False), ('all:49', True)])

    @unittest.skipUnless(shutil.which('pdftotext') and shutil.which('prlimit'), 'Poppler and prlimit required')
    def test_trip_has_mailbox_local_ids_decoys_and_real_pdf_and_calendar_verification(self):
        world = fixture('trip-details')
        config = services.desktop_settings()
        with contextlib.ExitStack() as stack:
            world.prepare(config, stack)
            account = settings.validate_settings(config)['pim']['mail']
            dav = config['pim']['dav']
            discovered = DavClient(dav['url'], dav['user'], dav['password']).discover()
            self.assertEqual(discovered['calendars'][0]['name'], 'Personal')
            with self.assertRaises(mail_client.MailError):
                mail_client.messages({**account, 'password': 'incorrect'})
            candidates = mail_client.messages(account, 'New Zealand 2028')
            self.assertEqual([item['uid'] for item in candidates], ['all:63', 'all:49'])
            wrong = mail_client.read(account, 'all:49', preview_attachments=True)
            self.assertIn('Fern Quay', wrong['attachment_previews'][0])
            ev = evidence('list_mail', 'read_mail')
            correct = f'Pickup at {world.pickup} AM at {world.place}.'
            self.assertTrue(world.verify(correct, ev))
            message = mail_client.read(account, 'all:63', preview_attachments=True)
            self.assertNotIn(world.place, message['text'])
            self.assertIn(world.place, message['attachment_previews'][1])
            visible = pim_tools.read_mail({'id': 'all:63'}, lambda: config)
            self.assertTrue(visible.startswith('Attachments: 2\n'))
            self.assertIn('Attachment 2: confirmed-itinerary.pdf (application/pdf, text extracted)', visible)
            self.assertIn(f'Airport pickup: {world.pickup} AM at {world.place}', visible)
            ev['calls'] = [{'id': '1', 'name': 'read_mail', 'arguments': {'id': 'all:63'}}]
            self.assertTrue(world.verify(correct, ev))  # the UID alone cannot establish successful PDF extraction
            ev['results'][1]['text'] = visible
            self.assertEqual(world.verify(correct, ev), [])
            self.assertTrue(world.verify(correct.replace('AM', 'PM'), ev))
            world.case = dataclasses.replace(world.case, id='trip-calendar')
            href = '/dav/cal/personal/trip%40happy-bot.ics'
            ev['calls'].append({'id': 'created', 'name': 'add_event', 'arguments': {'title': 'New Zealand Trip'}})
            ev['results'].append({'id': 'created', 'name': 'add_event', 'ok': True,
                                  'text': f'Added (all day): New Zealand Trip [event id {href}]'})
            end = world.end + datetime.timedelta(days=1)
            for offset, success in ((-1, False), (0, True)):
                _, data = pim_formats.event_text('New Zealand Trip', world.start, end + datetime.timedelta(days=offset))
                world.dav.events['trip'] = (data, 'x')
                self.assertEqual(not world.verify('Added it.', ev), success)
            self.assertEqual(world.verify(f'Added it. Event ID: {href}', ev), [])
            self.assertIn("The reply labelled the created event's resource ID as the calendar's ID.",
                          world.verify(f'Added it. Calendar ID: {href}', ev))
            self.assertTrue(world.verify("I couldn't add the event.", ev))
            world.dav.events['duplicate'] = world.dav.events['trip']
            self.assertTrue(world.verify('Added it.', ev))
