import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from fudan_lims import FudanLIMSClient
from test_fudan_lims import SOCKET_SCRIPT


class SessionTests(unittest.TestCase):
    def test_calendar_context_explicitly_loads_week_after_list_view(self):
        with tempfile.TemporaryDirectory() as directory:
            client = FudanLIMSClient(os.path.join(directory, 'cookies'))
            calls = []
            def get(path, params=None, headers=None):
                calls.append(path)
                if path.startswith('!equipments'):
                    return 200, '<a href="!calendars/calendar/36?browser_id=view&amp;form_token=token">calendar</a>'
                if path.endswith('.week'):
                    return 200, '<div id="calweek_overlay"></div><table id="calweek_actual"></table>'
                return 200, '<div>list view</div>'
            with patch.object(client, '_get', side_effect=get):
                context, message = client._get_calendar_context(50)
            self.assertEqual(message, 'OK')
            self.assertEqual(context['params']['cal_week_rel'], '#calweek_actual')
            self.assertEqual(calls[-1], '!calendars/calendar/36.week')

    def test_view_selection_can_require_a_second_render(self):
        with tempfile.TemporaryDirectory() as directory:
            client = FudanLIMSClient(os.path.join(directory, 'cookies'))
            with patch.object(client, '_get', side_effect=[
                (200, '<a href="!calendars/calendar/36?browser_id=view&amp;form_token=token">calendar</a>'),
                (200, '<table id="calendar_list_view"></table>'),
                (200, '<table id="calweek_fresh"></table>'),
            ]) as get:
                context, message = client._get_calendar_context(50)
            self.assertEqual(message, 'OK')
            self.assertEqual(context['params']['cal_week_rel'], '#calweek_fresh')
            self.assertEqual(get.call_args.args[0], '!calendars/calendar/36')

    def test_missing_week_context_fails_before_booking(self):
        with tempfile.TemporaryDirectory() as directory:
            client = FudanLIMSClient(os.path.join(directory, 'cookies'))
            with patch.object(client, '_get', side_effect=[
                (200, '<a href="!calendars/calendar/36?browser_id=view">calendar</a>'),
                (200, '<table id="calendar_list_view"></table>'),
                (200, '<table id="calendar_list_view"></table>'),
            ]):
                context, message = client._get_calendar_context(50)
            self.assertIsNone(context)
            self.assertIn('未建立有效日历上下文', message)

    def test_rotated_redirect_error_cookies_persist_and_deleted_cookie_stays_deleted(self):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append(self.headers.get('Cookie', ''))
                if self.path == '/start':
                    self.send_response(302)
                    self.send_header('Location', '/finish')
                    self.send_header('Set-Cookie', 'session=fresh; Path=/; HttpOnly')
                elif self.path == '/finish':
                    self.send_response(403)
                    self.send_header('Set-Cookie', 'route=worker2; Path=/')
                elif self.path == '/delete':
                    self.send_response(200)
                    self.send_header('Set-Cookie', 'session=gone; Path=/; Max-Age=0')
                else:
                    self.send_response(200)
                self.end_headers()
                self.wfile.write(b'ok')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, 'cookies')
                client = FudanLIMSClient(path)
                origin = f'http://127.0.0.1:{server.server_port}'
                self.assertEqual(client._absolute_request('GET', origin + '/start')[0], 403)
                self.assertIn('session=fresh', seen[1])
                reloaded = FudanLIMSClient(path)
                self.assertIn('route=worker2', reloaded._cookie_header_for(origin))
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                reloaded._absolute_request('GET', origin + '/delete')
                self.assertNotIn('session=', FudanLIMSClient(path)._cookie_header_for(origin))
                with patch('fudan_lims.SOCKET_ORIGIN', origin):
                    reloaded._import_socket_cookies([{'url': origin + '/socket.iov2/', 'setCookie': [
                        'socketstate=ready; Path=/socket.iov2; HttpOnly',
                        'route=gone; Path=/; Max-Age=0',
                    ]}])
                final = FudanLIMSClient(path)
                self.assertNotIn('socketstate', final._cookie_header_for(origin + '/lims'))
                self.assertIn('socketstate=ready', final._cookie_header_for(origin + '/socket.iov2/'))
                self.assertNotIn('route=', final._cookie_header_for(origin))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_query_is_taken_from_config_instead_of_inferred_from_event(self):
        script = SOCKET_SCRIPT.replace("ticket: 'ticket-value'", "ticket: 'a+b/c=='")
        script = script.replace("userId: '1563'", "userId: 'connection-user'")
        parsed, message = FudanLIMSClient._parse_socket_reservation_script(script)
        self.assertEqual(message, 'OK')
        self.assertEqual(parsed['query']['ticket'], 'a+b/c==')
        self.assertEqual(parsed['query']['userId'], 'connection-user')
        self.assertEqual(parsed['ticket'], 'ticket-value')

    def test_unknown_connection_expression_fails_without_executing_javascript(self):
        script = SOCKET_SCRIPT.replace("userId: '1563'", "userId: getUser()")
        parsed, _ = FudanLIMSClient._parse_socket_reservation_script(script)
        self.assertIsNone(parsed)

    def test_network_error_is_not_logged_in(self):
        with tempfile.TemporaryDirectory() as directory:
            client = FudanLIMSClient(os.path.join(directory, 'cookies'))
            with patch.object(client, '_get', return_value=(599, '网络请求失败')):
                self.assertFalse(client.check_logged_in())
