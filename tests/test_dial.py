import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

try:
    import tomllib
except ImportError:
    tomllib = None

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

import dial  # noqa: E402


class TestHelpersAndValidation(unittest.TestCase):
    def test_sanitize_machine_name(self):
        self.assertEqual(dial.sanitize_machine_name('MY_WORK_PC'), 'my-work-pc')
        self.assertEqual(dial.sanitize_machine_name('  --Desktop__01!-- '), 'desktop-01')
        self.assertEqual(dial.sanitize_machine_name(''), 'this-pc')
        long_name = dial.sanitize_machine_name('a' * 60)
        self.assertEqual(len(long_name), 30)
        self.assertRegex(f'{long_name}-0123456789', dial.MESSAGE_ID)

    def test_peers_json_alias_validation(self):
        valid = {
            'desktop': {'host': 'desktop-pc', 'ip': '127.0.0.1'},
            'work-laptop-2': {'host': 'laptop-pc', 'ip': '127.0.0.2'},
        }
        self.assertEqual(dial.validate_machines(valid), valid)

        for bad_key in ('Desktop_PC', '-desktop', 'desktop-', 'a--b', 'all', 'local', 'here', 'this', 'a' * 31, ''):
            with self.assertRaises(dial.BridgeError, msg=f'expected reject for {bad_key!r}'):
                dial.validate_machines({bad_key: {'host': 'h', 'ip': '127.0.0.1'}})

        with self.assertRaises(dial.BridgeError):
            dial.validate_machines({'desktop': {'host': '', 'ip': '127.0.0.1'}})

    def test_message_id_validation_and_traversal(self):
        self.assertTrue(dial.message_path('desktop-0123456789').endswith('desktop-0123456789.json'))
        self.assertTrue(dial.message_path('work-laptop-abcdef0123').endswith('work-laptop-abcdef0123.json'))
        for bad in ('', '../secret-0123456789', 'desktop/0123456789', 'desktop-xyz', 'desktop-01234567890', 'a b-0123456789'):
            with self.assertRaises(dial.BridgeError):
                dial.message_path(bad)

    def test_wait_limit_and_antigravity_cap(self):
        old_app = dial.APP
        try:
            dial.APP = 'claude'
            self.assertEqual(dial.wait_limit({}, 120), 120)
            self.assertEqual(dial.wait_limit({'wait_seconds': 5000}, 120), 1800)
            self.assertEqual(dial.wait_limit({'wait_seconds': -10}, 120), 0)

            dial.APP = 'antigravity'
            self.assertEqual(dial.wait_limit({'wait_seconds': 600}, 120), 140)
            specs = {s['name']: s for s in dial.tool_specs()}
            self.assertIn('140 s', specs['send_message']['inputSchema']['properties']['wait_seconds']['description'])
        finally:
            dial.APP = old_app

    def test_command_line_limit(self):
        dial.check_command_line(['codex', 'queue', '--message', 'short'], 'Codex')
        with self.assertRaises(dial.BridgeError):
            dial.check_command_line(['codex', 'queue', '--message', 'x' * 33_000], 'Codex')

    def test_script_version_handles_broken_syntax(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok_file = os.path.join(tmp, 'ok.py')
            with open(ok_file, 'w', encoding='utf-8') as f:
                f.write("VERSION = '2.3.4'\n")
            self.assertEqual(dial.script_version(ok_file), '2.3.4')

            bad_file = os.path.join(tmp, 'bad.py')
            with open(bad_file, 'w', encoding='utf-8') as f:
                f.write("VERSION = '2.3.4'\ndef broken(:\n")
            self.assertIsNone(dial.script_version(bad_file))

    def test_tailscale_serve_backend_mapping_check(self):
        good = (
            'http://host.tail.ts.net:47810 (tailnet only)\n'
            '|-- / proxy http://127.0.0.1:47811\n'
        )
        wrong_backend = (
            'http://host.tail.ts.net:47810 (tailnet only)\n'
            '|-- / proxy http://127.0.0.1:9999\n'
        )
        other_port = (
            'http://host.tail.ts.net:47800 (tailnet only)\n'
            '|-- / proxy http://127.0.0.1:47801\n'
        )
        non_root_mount = (
            'http://host.tail.ts.net:47810 (tailnet only)\n'
            '|-- / proxy http://127.0.0.1:9999\n'
            '|-- /other proxy http://127.0.0.1:47811\n'
        )
        self.assertTrue(dial._tailscale_maps_backend(good, 47810, 47811))
        self.assertFalse(dial._tailscale_maps_backend(wrong_backend, 47810, 47811))
        self.assertFalse(dial._tailscale_maps_backend(other_port, 47810, 47811))
        self.assertFalse(dial._tailscale_maps_backend(non_root_mount, 47810, 47811))

    def test_resolve_rejects_ambiguous_exact_title(self):
        fake_adapter = mock.MagicMock()
        fake_adapter.app = 'codex'
        fake_adapter.list_all.return_value = [
            {'id': 'id-111111', 'name': 'Daily Sync'},
            {'id': 'id-222222', 'name': 'Daily Sync'},
        ]
        with self.assertRaises(dial.BridgeError) as ctx:
            dial.resolve(fake_adapter, 'Daily Sync')
        self.assertIn('id-111111', str(ctx.exception))
        self.assertIn('id-222222', str(ctx.exception))
        # Exact ID still resolves cleanly
        self.assertEqual(dial.resolve(fake_adapter, 'id-222222')['id'], 'id-222222')


class TestAntigravityReadAnswer(unittest.TestCase):
    MARKER = '[session-dial message desktop-0123456789]'

    def _msg(self, marker=None):
        m = marker or self.MARKER
        return {'type': 'SYSTEM_MESSAGE', 'content': f'<SYSTEM_MESSAGE>content={m} hello</SYSTEM_MESSAGE>'}

    def test_simple_answer(self):
        rows = [self._msg(), {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Hi there'}]
        res = dial.Antigravity.read_answer(rows, self.MARKER)
        self.assertEqual(res, {'seen': True, 'answer': 'Hi there', 'error': None, 'bounded': False, 'interrupted': False})

    def test_trailing_notice_does_not_clear_answer(self):
        rows = [
            self._msg(),
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Final reply'},
            {'type': 'SYSTEM_MESSAGE', 'content': 'Background task notice'},
            {'type': 'CHECKPOINT', 'content': ''},
        ]
        res = dial.Antigravity.read_answer(rows, self.MARKER)
        self.assertEqual(res['answer'], 'Final reply')
        self.assertFalse(res['bounded'])

    def test_tool_call_and_generic_clear_earlier_candidate(self):
        rows = [
            self._msg(),
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Thinking...'},
            {'type': 'GENERIC', 'content': 'tool output'},
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Calling tool', 'tool_calls': [{'name': 'x'}]},
        ]
        res = dial.Antigravity.read_answer(rows, self.MARKER)
        self.assertIsNone(res['answer'])

    def test_bounded_by_user_input(self):
        rows = [
            self._msg(),
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Answer 1'},
            {'type': 'USER_INPUT', 'content': '<USER_REQUEST>Next question</USER_REQUEST>'},
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Answer 2'},
        ]
        res = dial.Antigravity.read_answer(rows, self.MARKER)
        self.assertEqual(res, {'seen': True, 'answer': 'Answer 1', 'error': None, 'bounded': True, 'interrupted': False})

    def test_interrupted_turn_does_not_leak_next_users_answer(self):
        rows = [
            self._msg(),
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Mid-step', 'tool_calls': [{'name': 'x'}]},
            {'type': 'USER_INPUT', 'content': '<USER_REQUEST>User asks something private</USER_REQUEST>'},
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Private answer to user'},
        ]
        res = dial.Antigravity.read_answer(rows, self.MARKER)
        self.assertIsNone(res['answer'])
        self.assertTrue(res['bounded'])
        self.assertTrue(res['interrupted'])

    def test_bounded_by_next_dial_message(self):
        rows = [
            self._msg(),
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Answer 1'},
            self._msg('[session-dial message desktop-abcdef0123]'),
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Answer 2'},
        ]
        res = dial.Antigravity.read_answer(rows, self.MARKER)
        self.assertEqual(res, {'seen': True, 'answer': 'Answer 1', 'error': None, 'bounded': True, 'interrupted': False})

    def test_error_followed_by_next_request_reports_error(self):
        rows = [
            self._msg(),
            {'type': 'ERROR_MESSAGE', 'content': 'Model timeout'},
            {'type': 'USER_INPUT', 'content': '<USER_REQUEST>Try again</USER_REQUEST>'},
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Later answer'},
        ]
        res = dial.Antigravity.read_answer(rows, self.MARKER)
        self.assertEqual(res, {'seen': True, 'answer': None, 'error': 'Model timeout', 'bounded': True, 'interrupted': False})

    def test_error_recovered_by_answer(self):
        rows = [
            self._msg(),
            {'type': 'ERROR_MESSAGE', 'content': 'Transient error'},
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Recovered'},
        ]
        res = dial.Antigravity.read_answer(rows, self.MARKER)
        self.assertEqual(res, {'seen': True, 'answer': 'Recovered', 'error': None, 'bounded': False, 'interrupted': False})

    def test_unseen_marker(self):
        res = dial.Antigravity.read_answer([{'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Other'}], self.MARKER)
        self.assertFalse(res['seen'])


class TestSinglePCAndConfig(unittest.TestCase):
    def test_missing_peers_json_runs_single_pc_mode_with_default_ports(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, 'does-not-exist.json')
            cfg = dial.load_config(missing)
            self.assertEqual(cfg['machines'], {})
            self.assertEqual(cfg['port'], 47810)
            self.assertEqual(cfg['local_port'], 47811)

            # PowerShell 5.1 Set-Content -Encoding UTF8 writes a UTF-8 BOM; load_config must accept it.
            bom_peers = os.path.join(tmp, 'peers-bom.json')
            with open(bom_peers, 'wb') as f:
                f.write(b'\xef\xbb\xbf{"port": 47810, "local_port": 47811, "machines": {"desktop": {"host": "h1", "ip": "127.0.0.1"}}}')
            cfg_bom = dial.load_config(bom_peers)
            self.assertIn('desktop', cfg_bom['machines'])

    def test_single_pc_norm_machine_and_doctor_skips_uninstalled(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = os.path.join(tmp, 'home')
            fake_data = os.path.join(tmp, 'data')
            os.makedirs(fake_home, exist_ok=True)
            with mock.patch.object(dial, 'HOME', fake_home), \
                 mock.patch.object(dial, 'DATA', fake_data), \
                 mock.patch.object(dial, 'CONFIG', {'port': 47810, 'local_port': 47811, 'machines': {}, 'hermes': {}}), \
                 mock.patch.object(dial, 'SELF', 'test-pc'), \
                 mock.patch.object(dial.ADAPTERS['claude'], 'is_installed', return_value=False), \
                 mock.patch.object(dial.ADAPTERS['codex'], 'is_installed', return_value=False), \
                 mock.patch.object(dial.ADAPTERS['antigravity'], 'is_installed', return_value=False), \
                 mock.patch.object(dial.ADAPTERS['hermes'], 'is_installed', return_value=False):
                self.assertEqual(dial.norm_machine(None), 'test-pc')
                self.assertEqual(dial.norm_machine('local'), 'test-pc')
                with self.assertRaises(dial.BridgeError) as ctx:
                    dial.norm_machine('laptop')
                self.assertIn('single-PC mode', str(ctx.exception))

                listed = dial.tool_list_sessions({'machine': 'all'})
                self.assertEqual(listed['sessions'], [])
                self.assertTrue(any('No supported AI desktop apps' in n for n in listed['notes']))

                report = dial.doctor_checks()
                levels = {(c[0], c[1]) for c in report['checks']}
                self.assertIn(('SKIP', 'Claude'), levels)
                self.assertIn(('SKIP', 'Codex'), levels)
                self.assertIn(('SKIP', 'Antigravity'), levels)
                self.assertIn(('SKIP', 'Hermes'), levels)
                self.assertIn(('INFO', 'Service'), levels)
                self.assertIn(('FAIL', 'Apps'), levels)

    def test_rate_cap_concurrency_and_claude_inbox_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(dial, 'DATA', tmp), mock.patch.object(dial, 'SELF', 'desktop'):
                for i in range(dial.MAX_PER_TARGET_PER_HOUR - 1):
                    dial.reserve_rate_slot('claude', 'sess-1', f'desktop-{i:010x}')

                # Two concurrent callers racing for the single remaining slot
                outcomes: list[str] = []
                barrier = threading.Barrier(2)

                def worker(idx: int):
                    barrier.wait()
                    try:
                        dial.reserve_rate_slot('claude', 'sess-1', f'desktop-ff0000000{idx}')
                        outcomes.append('ok')
                    except dial.BridgeError:
                        outcomes.append('blocked')

                t1 = threading.Thread(target=worker, args=(1,))
                t2 = threading.Thread(target=worker, args=(2,))
                t1.start(); t2.start(); t1.join(); t2.join()
                self.assertEqual(sorted(outcomes), ['blocked', 'ok'])

                adapter = dial.Claude()
                folder = adapter.session_dir('sess-2')
                os.makedirs(os.path.join(folder, 'inbox'), exist_ok=True)
                os.makedirs(os.path.join(folder, 'outbox'), exist_ok=True)
                msg = {'id': 'desktop-0000000001', 'session_id': 'sess-2'}
                inbox_file = os.path.join(folder, 'inbox', msg['id'] + '.msg')
                with open(inbox_file, 'w', encoding='utf-8') as f:
                    f.write('{}')
                self.assertEqual(adapter.poll(msg)['status'], 'queued')

                with open(os.path.join(folder, 'outbox', msg['id'] + '.json'), 'w', encoding='utf-8') as f:
                    json.dump({'reason': 'answer', 'answer': 'Done'}, f)
                res = adapter.poll(msg)
                self.assertEqual(res, {'status': 'replied', 'reply': 'Done'})
                self.assertFalse(os.path.exists(inbox_file))

                msg2 = {'id': 'desktop-0000000002', 'session_id': 'sess-2'}
                os.makedirs(os.path.join(folder, 'inbox', 'failed'), exist_ok=True)
                with open(os.path.join(folder, 'inbox', 'failed', msg2['id'] + '.msg'), 'w', encoding='utf-8') as f:
                    json.dump({'error': 'hook dropped'}, f)
                res2 = adapter.poll(msg2)
                self.assertEqual(res2['status'], 'failed')
                self.assertIn('hook dropped', res2['error'])

    def test_self_message_and_message_length_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_adapter = mock.MagicMock()
            fake_adapter.app = 'codex'
            fake_adapter.list_all.return_value = [{'id': 'thread-1', 'name': 'Self Thread', 'app': 'codex'}]
            old_app = dial.APP
            try:
                dial.APP = 'codex'
                dial._context.caller_id = 'thread-1'
                with mock.patch.object(dial, 'DATA', tmp), \
                     mock.patch.object(dial, 'SELF', 'desktop'), \
                     mock.patch.object(dial, 'ADAPTERS', {'codex': fake_adapter}):
                    with self.assertRaises(dial.BridgeError) as ctx:
                        dial.tool_send_message({'app': 'codex', 'session': 'thread-1', 'message': 'hi'})
                    self.assertIn('running in', str(ctx.exception))

                    with self.assertRaises(dial.BridgeError) as ctx2:
                        dial.tool_send_message({'app': 'codex', 'session': 'thread-1', 'message': 'a' * 30_001})
                    self.assertIn('30,000', str(ctx2.exception))
            finally:
                dial.APP = old_app
                dial._context.caller_id = None

    def test_wait_for_does_not_overwrite_completed_receipt_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(dial, 'DATA', tmp), mock.patch.object(dial, 'SELF', 'desktop'):
                msg = {
                    'id': 'desktop-1122334455', 'app': 'codex', 'machine': 'desktop',
                    'session_id': 't-1', 'session_name': 'Demo', 'woken': False,
                }
                # Another concurrent poller already saved a completed reply on disk
                dial.save_message({**msg, 'reply': {'status': 'replied', 'reply': 'Final answer'}})

                class FlipWakeAdapter:
                    def poll(self, m):
                        m['woken'] = True
                        return {'status': 'queued'}

                with mock.patch.dict(os.environ, {'SESSION_DIAL_NO_WATCHER': '1'}):
                    dial.wait_for(FlipWakeAdapter(), msg, 0)
                with open(dial.message_path(msg['id']), encoding='utf-8') as f:
                    on_disk = json.load(f)
                self.assertEqual(on_disk.get('reply'), {'status': 'replied', 'reply': 'Final answer'})

    def test_hyphenated_machine_name_get_reply_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                'port': 47810,
                'local_port': 47811,
                'machines': {
                    'work-desktop': {'host': 'work-desktop', 'ip': '127.0.0.1'},
                    'travel-laptop': {'host': 'travel-laptop', 'ip': '127.0.0.1'},
                },
            }
            with mock.patch.object(dial, 'DATA', tmp), \
                 mock.patch.object(dial, 'CONFIG', cfg), \
                 mock.patch.object(dial, 'SELF', 'work-desktop'), \
                 mock.patch.object(dial, 'forward', return_value={'status': 'replied', 'reply': 'ok'}) as fwd:
                res = dial.tool_get_reply({'message_id': 'travel-laptop-0123456789', 'wait_seconds': 5})
                self.assertEqual(res['status'], 'replied')
                fwd.assert_called_once()
                self.assertEqual(fwd.call_args[0][0], 'travel-laptop')


class TestPeerHTTPSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = dial.DATA
        self.orig_owner = dial.PeerHandler.owner
        dial.DATA = self.tmp.name
        dial.PeerHandler.owner = 'user@example.com'
        self.server = dial.ThreadingServer(('127.0.0.1', 0), dial.PeerHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        dial.DATA = self.orig_data
        dial.PeerHandler.owner = self.orig_owner
        self.tmp.cleanup()

    def test_forged_login_directly_to_loopback_returns_403(self):
        if os.name != 'nt':
            self.skipTest('Windows process-tree guard test')
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', '/health', headers={'Tailscale-User-Login': 'user@example.com'})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 403)

    def test_non_windows_fails_closed(self):
        handler = dial.PeerHandler.__new__(dial.PeerHandler)
        handler.owner = 'user@example.com'
        handler.headers = {'Tailscale-User-Login': 'user@example.com'}
        with mock.patch.object(dial.os, 'name', 'posix'):
            self.assertFalse(handler._allowed())

    def test_wrong_login_returns_403(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request('GET', '/health', headers={'Tailscale-User-Login': 'attacker@example.com'})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 403)

    def test_oversized_body_returns_413_and_authorized_health_returns_200(self):
        with mock.patch.object(dial.PeerHandler, '_allowed', return_value=True):
            conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
            conn.request('GET', '/health')
            resp = conn.getresponse()
            body = json.loads(resp.read().decode('utf-8'))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertTrue(body['ok'])
            self.assertEqual(body['version'], dial.VERSION)

            conn2 = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
            conn2.putrequest('POST', '/call')
            conn2.putheader('Content-Type', 'application/json')
            conn2.putheader('Content-Length', str(dial.MAX_BODY + 10))
            conn2.endheaders()
            resp2 = conn2.getresponse()
            resp2.read()
            conn2.close()
            self.assertEqual(resp2.status, 413)


class TestMCPStdioAndSQLite(unittest.TestCase):
    def test_mcp_initialize_and_tools_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, SESSION_DIAL_DATA=tmp, SESSION_DIAL_CONFIG=os.path.join(tmp, 'none.json'))
            proc = subprocess.Popen(
                [sys.executable, os.path.join(REPO_ROOT, 'dial.py'), 'mcp', '--app', 'antigravity'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding='utf-8', env=env,
            )
            try:
                msgs = [
                    json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}),
                    json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}),
                    json.dumps({'jsonrpc': '2.0', 'id': 3, 'method': 'ping', 'params': {}}),
                ]
                out, err = proc.communicate('\n'.join(msgs) + '\n', timeout=15)
            finally:
                if proc.poll() is None:
                    proc.kill()
            lines = [json.loads(line) for line in out.strip().splitlines() if line.strip()]
            self.assertEqual(len(lines), 3, f'Unexpected stderr: {err}')
            self.assertEqual(lines[0]['result']['serverInfo']['name'], 'session-dial')
            tool_names = [t['name'] for t in lines[1]['result']['tools']]
            self.assertEqual(tool_names, ['list_sessions', 'read_session', 'send_message', 'start_session', 'get_reply'])
            self.assertEqual(lines[2]['result'], {})

    def test_cli_call_accepts_utf8_bom_on_stdin(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, SESSION_DIAL_DATA=tmp, SESSION_DIAL_CONFIG=os.path.join(tmp, 'none.json'))
            bom_payload = b'\xef\xbb\xbf{"app":"codex","machine":"unknown-box"}'
            out = subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, 'dial.py'), 'call', 'list_sessions', '-', '--envelope'],
                input=bom_payload, capture_output=True, timeout=15, env=env,
            )
            env_obj = json.loads(out.stdout.decode('utf-8'))
            # Should fail cleanly on unknown machine, NOT on invalid JSON / UTF-8 BOM
            self.assertFalse(env_obj['ok'])
            self.assertIn('single-PC mode', env_obj['error'])

    def test_codex_sqlite_with_hash_in_path_and_poll_interruption(self):
        with tempfile.TemporaryDirectory() as base:
            # Directory name containing `#` specifically tests URI percent-encoding in ro_sqlite.
            tmp = os.path.join(base, 'temp#dir')
            codex_dir = os.path.join(tmp, '.codex')
            os.makedirs(codex_dir, exist_ok=True)
            rollout = os.path.join(codex_dir, 'rollout-1.jsonl')
            with open(rollout, 'w', encoding='utf-8') as f:
                f.write(json.dumps({
                    'type': 'response_item', 'timestamp': '2026-12-05T10:00:00Z',
                    'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Hello'}]}
                }) + '\n')
                f.write(json.dumps({
                    'type': 'response_item', 'timestamp': '2026-12-05T10:00:02Z',
                    'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'World'}]}
                }) + '\n')
                f.write(json.dumps({'type': 'event_msg', 'payload': {'type': 'task_complete'}}) + '\n')
            db = os.path.join(codex_dir, 'state_1.sqlite')
            con = sqlite3.connect(db)
            con.execute(
                'create table threads (id text, name text, title text, cwd text, source text, '
                'updated_at real, rollout_path text, first_user_message text, archived int)'
            )
            con.execute(
                'insert into threads values (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                ('t-1', 'Demo Thread', 'Demo', tmp, 'desktop', time.time(), rollout, 'Hello', 0),
            )
            con.commit()
            con.close()
            with mock.patch.object(dial, 'HOME', tmp), mock.patch.object(dial, 'SELF', 'desktop'):
                adapter = dial.Codex()
                rows = adapter.list_all()
                self.assertEqual(len(rows), 1)
                adapter.add_status(rows[0])
                self.assertEqual(rows[0]['status'], 'idle')
                msgs = adapter.messages(rows[0], tail_bytes=65536)
                self.assertEqual([m['text'] for m in msgs], ['Hello', 'World'])

            # Interrupted bridge turn followed by a later user turn must NOT leak the later reply
            rollout2 = os.path.join(codex_dir, 'rollout-2.jsonl')
            marker = '[session-dial message desktop-1234567890]'
            with open(rollout2, 'w', encoding='utf-8') as f:
                f.write(json.dumps({
                    'type': 'response_item',
                    'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': f'{marker} Question'}]}
                }) + '\n')
                f.write(json.dumps({
                    'type': 'response_item',
                    'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'Unrelated user question'}]}
                }) + '\n')
                f.write(json.dumps({
                    'type': 'response_item',
                    'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'Private user answer'}]}
                }) + '\n')
                f.write(json.dumps({'type': 'event_msg', 'payload': {'type': 'task_complete', 'last_agent_message': 'Private user answer'}}) + '\n')
            poll_res = dial.Codex().poll({'rollout': rollout2, 'offset': 0, 'marker': marker, 'session_id': 't-1'})
            self.assertEqual(poll_res['status'], 'interrupted')
            self.assertEqual(poll_res['reply'], '')

            # Explicit turn_aborted event also reports interrupted
            rollout3 = os.path.join(codex_dir, 'rollout-3.jsonl')
            with open(rollout3, 'w', encoding='utf-8') as f:
                f.write(json.dumps({
                    'type': 'response_item',
                    'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': f'{marker} Question'}]}
                }) + '\n')
                f.write(json.dumps({'type': 'event_msg', 'payload': {'type': 'turn_aborted'}}) + '\n')
                f.write(json.dumps({'type': 'event_msg', 'payload': {'type': 'task_complete', 'last_agent_message': 'Later'}}) + '\n')
            poll_res3 = dial.Codex().poll({'rollout': rollout3, 'offset': 0, 'marker': marker, 'session_id': 't-1'})
            self.assertEqual(poll_res3['status'], 'interrupted')

            # Genuine user follow-up starting with `<invoice>` must bound an interrupted turn
            rollout4 = os.path.join(codex_dir, 'rollout-4.jsonl')
            with open(rollout4, 'w', encoding='utf-8') as f:
                f.write(json.dumps({
                    'type': 'response_item',
                    'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': f'{marker} Question'}]}
                }) + '\n')
                f.write(json.dumps({
                    'type': 'response_item',
                    'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': '<invoice>Check line 4</invoice>'}]}
                }) + '\n')
                f.write(json.dumps({'type': 'event_msg', 'payload': {'type': 'task_complete', 'last_agent_message': 'Invoice looks fine'}}) + '\n')
            poll_res4 = dial.Codex().poll({'rollout': rollout4, 'offset': 0, 'marker': marker, 'session_id': 't-1'})
            self.assertEqual(poll_res4['status'], 'interrupted')

            # Real Codex system wrapper with digits is still ignored cleanly
            self.assertTrue(dial.Codex._is_system_wrapper('<external_codex_apps_selected_page_part_1_of_1>x'))
            self.assertFalse(dial.Codex._is_system_wrapper('<invoice>hello</invoice>'))


class TestInstallerIdempotency(unittest.TestCase):
    def _run_install(self, home_dir: str):
        cmd = [
            'powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
            '-File', os.path.join(REPO_ROOT, 'install.ps1'),
            '-HomeDir', home_dir, '-SkipService', '-SkipClaudeCli',
        ]
        return subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=60)

    def test_install_ps1_handles_multiline_args_and_indented_keys(self):
        if os.name != 'nt':
            self.skipTest('Windows PowerShell installer test')

        fixtures = [
            (
                'multiline_args',
                '[other_section]\n'
                'keep_me = true\n\n'
                '[mcp_servers.session_dial]\n'
                "command = 'C:\\Old\\python.exe'\n"
                'args = [\n'
                "  'C:\\Old\\dial.py',\n"
                "  'mcp',\n"
                "  '--app',\n"
                "  'codex',\n"
                ']\n'
                'default_tools_approval_mode = "approve"\n\n'
                '[trailing_section]\n'
                'still_here = 1\n',
            ),
            (
                'indented_keys',
                '[other_section]\n'
                'keep_me = true\n\n'
                '  [mcp_servers.session_dial]\n'
                "    command = 'C:\\Old\\python.exe'\n"
                "    args = ['C:\\Old\\dial.py', 'mcp', '--app', 'codex']\n"
                '    default_tools_approval_mode = "approve"\n\n'
                '[trailing_section]\n'
                'still_here = 1\n',
            ),
            (
                'multiline_dotted_env_notes',
                '[other_section]\n'
                'keep_me = true\n\n'
                '[mcp_servers.session_dial]\n'
                "command = 'C:\\Old\\python.exe'\n"
                "args = ['C:\\Old\\dial.py', 'mcp', '--app', 'codex']\n"
                'default_tools_approval_mode = "approve"\n'
                'env.NOTES = """\n'
                'command = "keep-inside-string"\n'
                '[not_a_section]\n'
                'line two\n'
                '"""\n\n'
                '[trailing_section]\n'
                'still_here = 1\n',
            ),
        ]

        for label, seed_toml in fixtures:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                os.makedirs(os.path.join(tmp, '.codex'), exist_ok=True)
                os.makedirs(os.path.join(tmp, '.gemini', 'antigravity'), exist_ok=True)
                toml_path = os.path.join(tmp, '.codex', 'config.toml')
                with open(toml_path, 'w', encoding='utf-8') as f:
                    f.write(seed_toml)

                out = self._run_install(tmp)
                self.assertEqual(out.returncode, 0, f'label={label}\nstdout={out.stdout}\nstderr={out.stderr}')
                self.assertIn('SKIP  Claude Code', out.stdout)
                self.assertIn('VERDICT: all set (single-PC mode).', out.stdout)

                with open(toml_path, encoding='utf-8') as f:
                    updated_toml = f.read()
                self.assertNotIn(r'C:\Old\dial.py', updated_toml)
                if tomllib is not None:
                    parsed = tomllib.loads(updated_toml)
                    entry = parsed['mcp_servers']['session_dial']
                    self.assertEqual(entry['args'], [os.path.join(REPO_ROOT, 'dial.py'), 'mcp', '--app', 'codex'])
                    self.assertEqual(entry['default_tools_approval_mode'], 'approve')
                    if label == 'multiline_dotted_env_notes':
                        self.assertIn('keep-inside-string', entry['env']['NOTES'])
                        self.assertIn('[not_a_section]', entry['env']['NOTES'])
                    self.assertTrue(parsed['other_section']['keep_me'])
                    self.assertEqual(parsed['trailing_section']['still_here'], 1)

                ag_cfg = os.path.join(tmp, '.gemini', 'config', 'mcp_config.json')
                with open(ag_cfg, encoding='utf-8') as f:
                    ag = json.load(f)
                self.assertEqual(ag['mcpServers']['session-dial']['args'][0], os.path.join(REPO_ROOT, 'dial.py'))

                backups = [n for n in os.listdir(os.path.join(tmp, '.codex')) if '.bak-session-dial-' in n]
                self.assertTrue(backups)

    def test_install_ps1_refuses_corrupt_existing_toml(self):
        if os.name != 'nt' or tomllib is None:
            self.skipTest('Windows + Python 3.11+ tomllib test')
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, '.codex'), exist_ok=True)
            toml_path = os.path.join(tmp, '.codex', 'config.toml')
            broken = '[mcp_servers.session_dial]\nargs = ["unclosed\n'
            with open(toml_path, 'w', encoding='utf-8') as f:
                f.write(broken)

            out = self._run_install(tmp)
            self.assertNotEqual(out.returncode, 0)
            self.assertIn('FAIL  Codex', out.stdout)
            with open(toml_path, encoding='utf-8') as f:
                self.assertEqual(f.read(), broken)


class TestV11Features(unittest.TestCase):
    def test_expect_reply_false_uses_one_way_wrapper_and_skips_watcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            sent_texts: list[str] = []

            class FakeAdapter:
                app = 'claude'

                def list_all(self):
                    return [{'id': 'sess-a', 'name': 'Target', 'app': 'claude'}]

                def send(self, record, text, msg):
                    sent_texts.append(text)

                def poll(self, msg):
                    return {'status': 'queued'}

            with mock.patch.object(dial, 'DATA', tmp), \
                 mock.patch.object(dial, 'SELF', 'desktop'), \
                 mock.patch.object(dial, 'ADAPTERS', {'claude': FakeAdapter()}), \
                 mock.patch.object(dial, 'ensure_pending_watcher') as watcher:
                res = dial.tool_send_message({
                    'app': 'claude', 'session': 'sess-a', 'message': 'Heads-up only',
                    'expect_reply': False, 'wait_seconds': 120,
                })
                self.assertFalse(res['expect_reply'])
                self.assertEqual(res['status'], 'queued')
                watcher.assert_not_called()
                self.assertEqual(len(sent_texts), 1)
                self.assertIn('One-way FYI', sent_texts[0])
                # Sweep must ignore expect_reply=False messages
                self.assertEqual(dial.sweep_pending_once(), 0)

    def test_late_reply_auto_delivers_once_when_caller_not_waiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            delivered_notices: list[dict] = []

            class TargetAdapter:
                app = 'claude'
                ready = False

                def poll(self, msg):
                    return {'status': 'replied', 'reply': 'Late thorough review'} if self.ready else {'status': 'delivered'}

            class OriginAdapter:
                app = 'antigravity'

                def list_all(self):
                    return [{'id': 'orig-1', 'name': 'Origin AG', 'app': 'antigravity'}]

                def send(self, record, text, msg):
                    delivered_notices.append({'record': record, 'text': text, 'msg': msg})

                def poll(self, msg):
                    return {'status': 'queued'}

            target = TargetAdapter()
            origin = OriginAdapter()
            mid = 'desktop-aabbccddee'
            receipt = {
                'id': mid, 'marker': dial.MARKER_FORMAT.format(mid), 'app': 'claude', 'machine': 'desktop',
                'session_id': 'claude-1', 'session_name': 'Reviewer', 'sent_at': dial.iso(time.time()),
                'sent_ts': time.time(), 'expect_reply': True, 'is_late_reply': False,
                'from_app': 'antigravity', 'from_machine': 'desktop', 'from_session': 'orig-1',
                'caller_waiting': False, 'late_delivered': False,
            }
            with mock.patch.object(dial, 'DATA', tmp), \
                 mock.patch.object(dial, 'SELF', 'desktop'), \
                 mock.patch.object(dial, 'CONFIG', {'port': 47810, 'local_port': 47811, 'machines': {}, 'hermes': {}}), \
                 mock.patch.object(dial, 'ADAPTERS', {'claude': target, 'antigravity': origin}):
                dial.save_message(receipt)
                # Not ready yet -> still pending, nothing delivered
                self.assertEqual(dial.sweep_pending_once(), 1)
                self.assertEqual(delivered_notices, [])

                # Reply lands while caller_waiting=False -> auto-delivered once as one-way notice
                target.ready = True
                self.assertEqual(dial.sweep_pending_once(), 0)
                self.assertEqual(len(delivered_notices), 1)
                self.assertIn('[Late reply for desktop-aabbccddee]', delivered_notices[0]['text'])
                self.assertIn('Late thorough review', delivered_notices[0]['text'])
                self.assertTrue(delivered_notices[0]['msg']['is_late_reply'])
                self.assertFalse(delivered_notices[0]['msg']['expect_reply'])

                # Second sweep must NOT double-deliver
                self.assertEqual(dial.sweep_pending_once(), 0)
                self.assertEqual(len(delivered_notices), 1)

                # Subsequent get_reply sees saved reply + already_delivered_async flag
                fetched = dial.tool_get_reply({'message_id': mid, 'wait_seconds': 0})
                self.assertEqual(fetched['reply'], 'Late thorough review')
                self.assertTrue(fetched['already_delivered_async'])

    def test_late_reply_not_injected_while_caller_still_waiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            delivered: list[dict] = []

            class ReadyAdapter:
                app = 'claude'

                def poll(self, msg):
                    return {'status': 'replied', 'reply': 'On time'}

            mid = 'desktop-1111222233'
            receipt = {
                'id': mid, 'marker': dial.MARKER_FORMAT.format(mid), 'app': 'claude', 'machine': 'desktop',
                'session_id': 'c-1', 'session_name': 'Reviewer', 'sent_at': dial.iso(time.time()),
                'sent_ts': time.time(), 'expect_reply': True, 'is_late_reply': False,
                'from_app': 'claude', 'from_machine': 'desktop', 'from_session': 'orig-2',
                'caller_waiting': True, 'late_delivered': False,
            }
            with mock.patch.object(dial, 'DATA', tmp), \
                 mock.patch.object(dial, 'SELF', 'desktop'), \
                 mock.patch.object(dial, 'ADAPTERS', {'claude': ReadyAdapter()}), \
                 mock.patch.object(dial, 'tool_send_message', side_effect=lambda a: delivered.append(a)):
                dial.save_message(receipt)
                self.assertEqual(dial.sweep_pending_once(), 0)
                self.assertEqual(delivered, [])

    def test_start_session_rate_cap_and_antigravity_user_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(dial, 'DATA', tmp), mock.patch.object(dial, 'SELF', 'desktop'):
                for i in range(dial.MAX_STARTS_PER_HOUR):
                    dial.reserve_start_slot('claude', f'desktop-{i:010x}')
                with self.assertRaises(dial.BridgeError) as ctx:
                    dial.reserve_start_slot('claude', 'desktop-fffffffffe')
                self.assertIn('Start cap reached', str(ctx.exception))

        # Antigravity new-conversation puts marker in USER_INPUT; allow_user_marker=True must match it
        marker = '[session-dial message desktop-9999999999]'
        rows = [
            {'type': 'USER_INPUT', 'content': f'<USER_REQUEST>{marker} Hydrate now</USER_REQUEST>'},
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'content': 'Hydrated and ready.'},
        ]
        self.assertFalse(dial.Antigravity.read_answer(rows, marker, allow_user_marker=False)['seen'])
        res = dial.Antigravity.read_answer(rows, marker, allow_user_marker=True)
        self.assertTrue(res['seen'])
        self.assertEqual(res['answer'], 'Hydrated and ready.')

    def test_hermes_sqlite_adapter_and_yaml_updater(self):
        with tempfile.TemporaryDirectory() as tmp:
            h_home = os.path.join(tmp, 'hermes')
            os.makedirs(h_home, exist_ok=True)
            db = os.path.join(h_home, 'state.db')
            con = sqlite3.connect(db)
            con.execute(
                'create table sessions (id text, title text, source text, created_source text, cwd text, '
                'started_at real, last_activity_at real, parent_session_id text, message_count int, '
                'archived int, hidden int)'
            )
            con.execute(
                'create table messages (id integer primary key autoincrement, session_id text, role text, '
                'timestamp real, content text, active int)'
            )
            con.execute('create table session_turn_leases (session_id text)')
            now = time.time()
            con.execute(
                'insert into sessions values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                ('local-abc123', 'Lab Chat', 'local', 'desktop', tmp, now - 60, now, None, 2, 0, 0),
            )
            con.execute('insert into messages (session_id, role, timestamp, content, active) values (?, ?, ?, ?, ?)',
                        ('local-abc123', 'user', now - 30, 'Check local model', 1))
            con.execute('insert into messages (session_id, role, timestamp, content, active) values (?, ?, ?, ?, ?)',
                        ('local-abc123', 'assistant', now - 10, 'Local model is ready', 1))
            con.execute('insert into session_turn_leases values (?)', ('local-abc123',))
            con.commit()
            con.close()

            with mock.patch.dict(os.environ, {'HERMES_HOME': h_home}), mock.patch.object(dial, 'SELF', 'desktop'):
                adapter = dial.Hermes()
                listed = adapter.list_all()
                self.assertEqual(len(listed), 1)
                self.assertEqual(listed[0]['name'], 'Lab Chat')
                self.assertEqual(listed[0]['status'], 'busy')
                self.assertEqual(listed[0]['source'], 'desktop')
                msgs = adapter.messages(listed[0], tail_bytes=None)
                self.assertEqual([m['text'] for m in msgs], ['Check local model', 'Local model is ready'])

        # YAML updater preserves comments + sibling MCP server and updates cleanly on rerun
        sample_yaml = (
            '# Top comment\n'
            'mcp_servers:\n'
            '  local-search:\n'
            '    command: "C:\\\\Python\\\\python.exe"\n'
            '    args: ["C:\\\\server.py"]\n'
            '\n'
            'display:\n'
            '  compact: false\n'
        )
        updated1, existed1 = dial.update_hermes_yaml(sample_yaml, r'C:\Py\python.exe', r'C:\dial\dial.py')
        self.assertFalse(existed1)
        self.assertIn('local-search:', updated1)
        self.assertIn('session-dial:', updated1)
        self.assertIn('display:', updated1)
        self.assertIn('# Top comment', updated1)

        updated2, existed2 = dial.update_hermes_yaml(updated1, r'C:\Py312\python.exe', r'C:\new\dial.py')
        self.assertTrue(existed2)
        self.assertEqual(updated2.count('session-dial:'), 1)
        self.assertIn('C:\\\\new\\\\dial.py', updated2)
        self.assertIn('local-search:', updated2)

    def test_headless_claude_and_codex_exec_resume_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(dial, 'DATA', tmp), \
                 mock.patch.object(dial, 'HOME', tmp), \
                 mock.patch.object(dial, 'SELF', 'desktop'), \
                 mock.patch.object(dial, 'spawn_detached') as spawned:
                c = dial.Claude()
                c._record_headless('11111111-1111-1111-1111-111111111111', 'Headless Worker', tmp)
                with mock.patch.object(c, 'exe', return_value='claude.exe'):
                    msg = {'id': 'desktop-1234567890'}
                    c.send({'id': '11111111-1111-1111-1111-111111111111', 'headless': True, 'folder': tmp}, 'Turn 2', msg)
                    spawned.assert_called_once()
                    args = spawned.call_args[0][0]
                    self.assertIn('claude-start', args)
                    self.assertIn('--resume', args)
                    self.assertTrue(msg.get('start_result_path'))

                spawned.reset_mock()
                cx = dial.Codex()
                with mock.patch.object(cx, 'exe', return_value='codex.exe'):
                    msg2 = {'id': 'desktop-abcdef1234'}
                    cx.send({'id': 'thread-exec-1', 'source': 'exec', 'folder': tmp}, 'Turn 2', msg2)
                    spawned.assert_called_once()
                    args2 = spawned.call_args[0][0]
                    self.assertIn('codex-start', args2)
                    self.assertIn('--resume', args2)
                    self.assertIn('thread-exec-1', args2)

    def test_effort_schema_validation_and_sticky_headless_resume(self):
        # 1. MCP schema exposes effort on start_session
        specs = {t['name']: t for t in dial.tool_specs()}
        start_props = specs['start_session']['inputSchema']['properties']
        self.assertIn('effort', start_props)
        self.assertIn('model', start_props)

        # 2. Invalid effort value is rejected cleanly
        with self.assertRaises(dial.BridgeError):
            dial.tool_start_session({'app': 'claude', 'prompt': 'hi', 'effort': 'bad;rm -rf'})

        # 3. Claude & Codex persist model + effort on start and replay them on resume
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(dial, 'DATA', tmp), \
                 mock.patch.object(dial, 'HOME', tmp), \
                 mock.patch.object(dial, 'SELF', 'desktop'), \
                 mock.patch.object(dial, 'spawn_detached') as spawned:
                c = dial.Claude()
                with mock.patch.object(c, 'exe', return_value='claude.exe'):
                    msg1 = {'id': 'desktop-1111111111'}
                    rec = c.start('Turn 1', tmp, 'Effort Test', 'sonnet', 'low', msg1)
                    start_cmd = spawned.call_args[0][0]
                    self.assertIn('--model', start_cmd)
                    self.assertIn('sonnet', start_cmd)
                    self.assertIn('--effort', start_cmd)
                    self.assertIn('low', start_cmd)

                    spawned.reset_mock()
                    msg2 = {'id': 'desktop-2222222222'}
                    c.send({'id': rec['id'], 'headless': True, 'folder': tmp}, 'Turn 2', msg2)
                    resume_cmd = spawned.call_args[0][0]
                    self.assertIn('--resume', resume_cmd)
                    self.assertIn('--model', resume_cmd)
                    self.assertIn('sonnet', resume_cmd)
                    self.assertIn('--effort', resume_cmd)
                    self.assertIn('low', resume_cmd)

                spawned.reset_mock()
                cx = dial.Codex()
                cx._record_headless('thread-effort-1', model='gpt-5.4-mini', effort='low')
                with mock.patch.object(cx, 'exe', return_value='codex.exe'):
                    msg3 = {'id': 'desktop-3333333333'}
                    cx.send({'id': 'thread-effort-1', 'source': 'exec', 'folder': tmp}, 'Turn 2', msg3)
                    cx_resume = spawned.call_args[0][0]
                    self.assertIn('--resume', cx_resume)
                    self.assertIn('--model', cx_resume)
                    self.assertIn('gpt-5.4-mini', cx_resume)
                    self.assertIn('--effort', cx_resume)
                    self.assertIn('low', cx_resume)


if __name__ == '__main__':
    unittest.main()
