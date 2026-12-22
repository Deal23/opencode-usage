import unittest
from unittest.mock import patch

from opencode_usage import menu, sessions


class SessionTests(unittest.TestCase):
    def test_descendants_include_nested_children(self):
        rows = [{'id': 'ses-a'}, {'id': 'ses-b', 'parentID': 'ses-a'},
                {'id': 'ses-c', 'parentID': 'ses-b'}, {'id': 'ses-d'}]
        self.assertEqual(sessions.descendants(rows, {'ses-a'}), {'ses-a', 'ses-b', 'ses-c'})

    def test_number_ranges(self):
        self.assertEqual(sessions.parse_selection('2-3,5,7-9', 9), [1, 2, 4, 6, 7, 8])
        self.assertEqual(sessions.parse_selection('1，1-2', 3), [0, 1])
        for value in ('3-2', '0', '1-10', '1,,2', '-1', '1-'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                sessions.parse_selection(value, 9)

    def test_remote_service_is_rejected(self):
        with patch.object(sessions, 'api', return_value={'urls': ['https://example.com']}):
            with self.assertRaises(ValueError):
                sessions.local_service()

    def test_tunnel_requires_matching_local_status(self):
        info = {'urls': ['https://tunnel.example', 'http://127.0.0.1:1234']}
        with patch.object(sessions, 'api', return_value=info), \
             patch.object(sessions, 'opencode_command', return_value='opencode'), \
             patch.object(sessions.subprocess, 'run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = info['urls'][1] + '\n'
            sessions.local_service(allow_tunnel=True)
            for status in (info['urls'][0], 'http://127.0.0.1:5555', ''):
                run.return_value.stdout = status
                with self.assertRaises(ValueError):
                    sessions.local_service(allow_tunnel=True)

    def test_tunnel_deletes_only_after_checking_registered_loopback(self):
        from subprocess import CompletedProcess
        info = '{"urls":["https://tunnel.example","http://127.0.0.1:1234"]}'
        for status, code, allowed in [('http://127.0.0.1:1234', 0, True), ('http://127.0.0.1:1234', 1, False),
                                      ('http://127.0.0.1:4321', 0, False), ('https://tunnel.example', 0, False)]:
            replies = [CompletedProcess([], 0, info), CompletedProcess([], code, status), CompletedProcess([], 0, '')]
            with self.subTest(status=status, code=code), patch.object(sessions, 'opencode_command', return_value='opencode'), \
                 patch.object(sessions.subprocess, 'run', side_effect=replies) as run:
                if allowed:
                    sessions.api('delete', '/api/session/ses-a')
                else:
                    with self.assertRaises(ValueError):
                        sessions.api('delete', '/api/session/ses-a')
                expected = [['opencode', 'api', 'get', '/api/info'], ['opencode', 'service', 'status']]
                if allowed:
                    expected.append(['opencode', 'api', 'delete', '/api/session/ses-a'])
                self.assertEqual([call.args[0] for call in run.call_args_list], expected)

    def test_tunnel_rejects_other_writes_before_dispatch(self):
        with patch.object(sessions, 'opencode_command', return_value='opencode'), \
             patch.object(sessions.subprocess, 'run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '{"urls":["http://localhost:1234","https://tunnel.example"]}'
            for method, target in [('patch', '/api/session/ses-a'), ('delete', '/api/session'),
                                   ('delete', '/api/session/ses-a/messages')]:
                run.reset_mock()
                with self.assertRaises(ValueError):
                    sessions.api(method, target)
                self.assertEqual([call.args[0] for call in run.call_args_list],
                                 [['opencode', 'api', 'get', '/api/info']])

    def test_pagination_and_archived_sessions(self):
        pages = [None, {'data': [{'id': 'ses-a'}], 'cursor': {'next': 'next'}},
                 {'data': [{'id': 'ses-b'}], 'cursor': {'next': None}},
                 {'data': [{'id': 'ses-c'}], 'cursor': {'next': None}}]
        pages[0] = {'urls': ['http://127.0.0.1:1234']}
        with patch.object(sessions, 'api', side_effect=pages):
            self.assertEqual(len(sessions.list_sessions()), 3)

    def test_delete_requires_confirmation_and_includes_children(self):
        rows = [{'id': 'ses-a', 'title': 'A'}, {'id': 'ses-b', 'parentID': 'ses-a'}]
        with patch.object(sessions, 'list_sessions', side_effect=[rows, rows, rows]), \
             patch.object(sessions, 'active_ids', return_value=set()), \
             patch.object(sessions, 'api') as api, \
             patch.object(menu, 'prompt', side_effect=['d', '1', 'DELETE', '0']), \
             patch.object(menu, 'notice'):
            menu.session_menu()
        api.assert_called_once_with('delete', '/api/session/ses-a')

    def test_batch_stops_if_next_session_starts_after_first_delete(self):
        rows = [{'id': 'ses-a'}, {'id': 'ses-b'}]
        running = set()
        with patch.object(sessions, 'list_sessions', return_value=rows), \
             patch.object(sessions, 'active_ids', return_value=running), \
             patch.object(sessions, 'api', side_effect=lambda *_: running.add('ses-b')) as api, \
             patch.object(menu, 'prompt', side_effect=['d', '1-2', 'DELETE', '0']), patch.object(menu, 'notice'):
            menu.session_menu()
        api.assert_called_once_with('delete', '/api/session/ses-a')

    def test_active_child_prevents_delete(self):
        rows = [{'id': 'ses-a'}, {'id': 'ses-b', 'parentID': 'ses-a'}]
        with patch.object(sessions, 'list_sessions', return_value=rows), \
             patch.object(sessions, 'active_ids', return_value={'ses-b'}), \
             patch.object(sessions, 'api') as api, \
             patch.object(menu, 'prompt', side_effect=['d', '1', '0']), \
             patch.object(menu, 'notice'):
            menu.session_menu()
        api.assert_not_called()

    def test_rename_uses_api(self):
        rows = [{'id': 'ses-a', 'title': 'Old'}]
        with patch.object(sessions, 'list_sessions', return_value=rows), \
             patch.object(sessions, 'local_service'), patch.object(sessions, 'api') as api, \
             patch.object(menu, 'prompt', side_effect=['r', '1', 'New', '0']), \
             patch.object(menu, 'notice'):
            menu.session_menu()
        api.assert_called_once_with('patch', '/api/session/ses-a', {'title': 'New'})

    def test_open_session_uses_current_location(self):
        with patch.object(sessions, 'local_service'), \
             patch.object(sessions, 'opencode_command', return_value='opencode'), \
             patch.object(sessions, 'api', return_value={'data': {'id': 'ses-a', 'location': {'directory': '/demo'}}}):
            command = sessions.session_command({'id': 'ses-a'})
        self.assertEqual(command, ['opencode', '--session', 'ses-a', '/demo'])

    def test_windows_npm_shim_resolves_executable(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = root / 'node_modules' / '@opencode' / 'cli' / 'bin' / 'opencode.exe'
            binary.parent.mkdir(parents=True)
            binary.touch()
            with patch.object(sessions.shutil, 'which', return_value=str(root / 'opencode.cmd')):
                self.assertEqual(sessions.opencode_command(), str(binary))

    def test_unknown_batch_shim_is_rejected(self):
        with patch.object(sessions.shutil, 'which', return_value='other.cmd'):
            with self.assertRaises(ValueError):
                sessions.opencode_command()

    def test_api_preserves_arguments_and_utf8(self):
        from unittest.mock import Mock
        with patch.object(sessions, 'opencode_command', return_value='opencode.exe'), \
             patch.object(sessions.subprocess, 'run', return_value=Mock(returncode=0, stdout='{}')) as run:
            self.assertEqual(sessions.api('get', '/api/session?limit=100&archived=false'), {})
        self.assertEqual(run.call_args.args[0], ['opencode.exe', 'api', 'get', '/api/session?limit=100&archived=false'])
        self.assertEqual(run.call_args.kwargs['encoding'], 'utf-8')

    def test_open_session_rejects_missing_session(self):
        with patch.object(sessions, 'local_service'), patch.object(sessions, 'api', return_value={'data': {}}), \
             self.assertRaises(ValueError):
            sessions.session_command({'id': 'ses-a'})

    def test_main_releases_lock_before_launch(self):
        from contextlib import contextmanager
        from unittest.mock import Mock
        events = []
        @contextmanager
        def lock(_):
            events.append('locked')
            yield
            events.append('released')
        def launch(*args, **kwargs):
            events.append('launched')
            return Mock(returncode=0)
        with patch('opencode_usage.locking.workspace_lock', lock), \
             patch('opencode_usage.terminal.configure_output'), \
             patch.object(menu, '_main', return_value=['opencode', '--session', 'ses-a', '/demo']), \
             patch('subprocess.run', side_effect=launch):
            menu.main()
        self.assertEqual(events, ['locked', 'released', 'launched'])

    def test_changed_descendants_cancel_deletion(self):
        before = [{'id': 'ses-a'}]
        after = before + [{'id': 'ses-b', 'parentID': 'ses-a'}]
        with patch.object(sessions, 'list_sessions', side_effect=[before, after, after]), \
             patch.object(sessions, 'active_ids', return_value=set()), \
             patch.object(sessions, 'api') as api, \
             patch.object(menu, 'prompt', side_effect=['d', '1', 'DELETE', '0']), \
             patch.object(menu, 'notice'):
            menu.session_menu()
        api.assert_not_called()

    def test_table_shows_session_details(self):
        item = {'title': '示例会话', 'time': {'updated': 1700000000000},
                'tokens': {'input': 10, 'output': 20, 'reasoning': 3, 'cache': {'read': 40, 'write': 5}},
                'location': {'directory': '/demo/project'}}
        output = '\n'.join(sessions.table([item]))
        for value in ('会话名称', '最新使用时间', '累计 token', '工作目录', '示例会话', '0.00 M', '/demo/project'):
            self.assertIn(value, output)

    def test_tokens_right_aligned_with_two_decimals(self):
        rows = [{'tokens': {'input': n, 'cache': {}}} for n in (1234567, 12345678)]
        lines = sessions.table(rows)[2:]
        self.assertIn('1.23 M', lines[0])
        self.assertIn('12.35 M', lines[1])
        self.assertEqual(lines[0].index(' M'), lines[1].index(' M'))

    def test_table_preserves_long_directory(self):
        directory = '/demo/' + 'very-long-directory-' * 8
        self.assertIn(directory, '\n'.join(sessions.table([{'location': {'directory': directory}}])))

    def test_checkbox_selection_and_confirmation(self):
        rows = [{'id': 'ses-a'}, {'id': 'ses-b'}]
        with patch.object(sessions, 'list_sessions', return_value=rows), \
             patch.object(sessions, 'choose_checkboxes', return_value=[0, 1]), \
             patch.object(sessions, 'active_ids', return_value=set()), \
             patch.object(sessions, 'api') as api, \
             patch.object(menu, 'prompt', side_effect=['b', 'DELETE', '0']), \
             patch.object(menu, 'notice'):
            menu.session_menu()
        self.assertEqual(api.call_count, 2)


if __name__ == '__main__':
    unittest.main()
