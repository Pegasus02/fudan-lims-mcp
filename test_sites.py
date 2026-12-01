import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

from fudan_lims import FudanLIMSClient, _request_url, _rewrite_public_polymer_url
from reservation_management import ReservationManagement
from lims_sites import get_site
from uno_auth import login_uno
from test_reservation_management import HEADER, card, MemoryClient
import mcp_server


def _polymer_origin():
    parsed = urlsplit(get_site('polymer').base_url)
    return parsed.scheme + '://' + parsed.netloc


def _polymer_login_html(callback_origin=None):
    origin = _polymer_origin()
    callback = (callback_origin or origin) + '/lims/fudan/login/auth?source=gateway'
    href = origin + '/uno/oauth/authorize?client_id=fudan-lims&amp;redirect_uri=' + quote(callback, safe='')
    return '<a href="' + href + '">登录</a>'


LOGIN = _polymer_login_html()


class SiteTests(unittest.TestCase):
    def test_request_pacing_survives_client_recreation(self):
        import lims_sites
        with patch.dict(lims_sites._request_times, {}, clear=True), \
             patch('lims_sites.time.monotonic', side_effect=[100, 100, 100.1, 100.4]), \
             patch('lims_sites.time.sleep') as sleep:
            lims_sites.pace_request(get_site('polymer'))
            lims_sites.pace_request(get_site('nanofab'))
            lims_sites.pace_request(get_site('polymer'))
        sleep.assert_called_once()
        self.assertAlmostEqual(sleep.call_args.args[0], 0.3)

    def test_separate_cookie_names_domains_and_files(self):
        with tempfile.TemporaryDirectory() as folder:
            clients = [FudanLIMSClient(os.path.join(folder, get_site(k).cookie_file), site=k) for k in ('nanofab', 'polymer')]
            for client in clients:
                client.set_raw_cookie('dummy-test-session')
            first, second = clients
            self.assertNotEqual(first.cookie_file, second.cookie_file)
            self.assertEqual(list(first.cj)[0].name, 'session_lims2_cf-lite_fudanphys')
            self.assertEqual(list(second.cj)[0].name, 'session_lims2_cf-lite_fudan_gao')
            self.assertTrue(list(first.cj)[0].secure)
            self.assertFalse(list(second.cj)[0].secure)
            self.assertEqual(first._cookie_header_for(second.base_url), '')
            self.assertEqual(second._cookie_header_for(first.base_url), '')

    def test_requests_use_instance_site_without_changing_default(self):
        with tempfile.TemporaryDirectory() as folder:
            for key in ('polymer', 'nanofab'):
                client = FudanLIMSClient(os.path.join(folder, key), site=key)
                with patch.object(client, '_absolute_request', return_value=(200, '{}')) as request:
                    client._get('!equipments')
                    self.assertEqual(request.call_args.args[1], get_site(key).base_url + '/!equipments')
                    client._post('!calendars/calendar', {})
                    self.assertEqual(request.call_args.args[1], get_site(key).base_url + '/!calendars/calendar')

    def test_personal_edit_actions_are_site_scoped(self):
        page = HEADER + '<div class="calendar_list">' + card() + '</div>'
        polymer = get_site('polymer').base_url
        with self.assertRaises(ValueError):
            ReservationManagement._parse_personal_page(page, '1563', polymer)
        page = page.replace(get_site('nanofab').base_url, polymer)
        _, rows = ReservationManagement._parse_personal_page(page, '1563', polymer)
        self.assertEqual(rows[0]['component_id'], '70890')

    def test_noneditable_card_keeps_time_without_inventing_id(self):
        page = '<div class="calendar_list"><div class="date_sep">2026/09/15</div><div class="component"><p>11:05 - 11:58</p><a href="!equipments/equipment/index.88">激光直写</a></div></div>'
        _, rows = ReservationManagement._parse_personal_page(page, '29354659', get_site('polymer').base_url)
        self.assertEqual(rows[0]['start_time'], '2026-09-15 11:05:00')
        self.assertFalse(rows[0]['can_edit'])
        self.assertIsNone(rows[0]['component_id'])

    def test_mcp_routes_explicit_site_and_labels_results(self):
        with patch.object(mcp_server, 'get_client', return_value=MemoryClient()) as factory:
            result = mcp_server.handle_tool_call('lims_get_my_reservations', {'site': 'polymer'})
        self.assertEqual(factory.call_args[0][0], 'polymer')
        self.assertEqual(result['site'], 'polymer')
        self.assertEqual(result['status'], 'success')

    def test_unknown_site_rejected(self):
        with self.assertRaises(ValueError):
            FudanLIMSClient(site='not-a-site')

    def test_nanofab_is_direct_and_ignores_env_proxy(self):
        site = get_site('nanofab')
        self.assertEqual(site.base_url, 'https://nanofab.fudan.edu.cn/lims')
        self.assertFalse(site.use_proxy)
        self.assertEqual(site.proxy, '')

    def test_uno_encrypts_password_and_follows_verified_callback(self):
        with tempfile.TemporaryDirectory() as folder:
            client = FudanLIMSClient(os.path.join(folder, 'cookies'), site='polymer')
            responses = [(200, '<html>UNO</html>'), (200, '-----BEGIN PUBLIC KEY-----\nfake\n'),
                         (200, '{}'), (200, json.dumps({'accessToken': 'test-token'})), (200, 'LIMS')]
            with patch.object(client, '_absolute_request', side_effect=responses) as request, \
                 patch.object(client, 'check_logged_in', return_value=True), \
                 patch('uno_auth.shutil.which', return_value='/node'), \
                 patch('uno_auth.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'encrypted-test', b'')) as encrypt:
                ok, _ = login_uno(client, 'test-user', 'test-password', LOGIN)
            self.assertTrue(ok)
            login_data = json.loads(request.call_args_list[3].kwargs['data'])
            self.assertEqual(login_data['password'], 'encrypted-test')
            self.assertEqual(login_data['key'], 'database')
            self.assertNotIn('verification_code', login_data)
            self.assertNotIn('test-password', str(encrypt.call_args.args))
            sign = request.call_args_list[4].args[1]
            self.assertEqual(parse_qs(urlsplit(sign).query)['client_id'], ['fudan-lims'])

    def test_uno_never_sends_credentials_to_other_callback(self):
        with tempfile.TemporaryDirectory() as folder:
            client = FudanLIMSClient(os.path.join(folder, 'cookies'), site='polymer')
            other = _polymer_login_html('http://other.example')
            with patch.object(client, '_absolute_request') as request:
                ok, _ = login_uno(client, 'user', 'test-password', other)
            self.assertFalse(ok)
            request.assert_not_called()

    def test_uno_stops_for_required_password_change(self):
        with tempfile.TemporaryDirectory() as folder:
            client = FudanLIMSClient(os.path.join(folder, 'cookies'), site='polymer')
            with patch.object(client, '_absolute_request', side_effect=[(200, ''), (200, '-----BEGIN PUBLIC KEY-----'),
                (200, '{}'), (200, json.dumps({'accessToken': 'test', 'needChangePassword': True}))]) as request, \
                patch('uno_auth.shutil.which', return_value='/node'), \
                patch('uno_auth.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'encrypted', b'')):
                ok, _ = login_uno(client, 'user', 'test-password', LOGIN)
            self.assertFalse(ok)
            self.assertEqual(request.call_count, 4)



    def test_uno_includes_solved_captcha_on_login(self):
        with tempfile.TemporaryDirectory() as folder:
            client = FudanLIMSClient(os.path.join(folder, 'cookies'), site='polymer')
            captcha = json.dumps({'code': 'data:image/jpeg;base64,QQ==', 'signature': 'sig-test'})
            responses = [(200, '<html>UNO</html>'), (200, '-----BEGIN PUBLIC KEY-----\nfake\n'),
                         (200, captcha), (200, json.dumps({'accessToken': 'test-token'})), (200, 'LIMS')]
            with patch.object(client, '_absolute_request', side_effect=responses) as request, \
                 patch.object(client, 'check_logged_in', return_value=True), \
                 patch('uno_auth.shutil.which', return_value='/node'), \
                 patch('uno_auth.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'encrypted-test', b'')), \
                 patch('uno_auth.solve_captcha_image', return_value='ABCD'):
                ok, _ = login_uno(client, 'test-user', 'test-password', LOGIN)
            self.assertTrue(ok)
            login_data = json.loads(request.call_args_list[3].kwargs['data'])
            self.assertEqual(login_data['verification_code'], 'ABCD')
            self.assertEqual(login_data['signature'], 'sig-test')
            origin = _polymer_origin()
            self.assertEqual(request.call_args_list[2].args[1], origin + '/gapper/gateway/captcha')



    def test_socket_bridge_request_includes_site_proxy(self):
        with tempfile.TemporaryDirectory() as folder:
            client = FudanLIMSClient(os.path.join(folder, 'cookies'), site='polymer')
            captured = {}
            def fake_run(args, input=None, stdout=None, stderr=None, timeout=None):
                captured['payload'] = json.loads(input.decode('utf-8'))
                body = json.dumps({'reply': {'success': True, 'uuid': 'u1'}, 'cookies': [], 'trace': []}).encode()
                return subprocess.CompletedProcess(args, 0, body, b'')
            with patch('fudan_lims.shutil.which', return_value='/node'), \
                 patch('fudan_lims.subprocess.run', side_effect=fake_run):
                reply, message = client._exchange_socket_event(
                    {'path': '/socket.iov2', 'query': {'userId': '1'}, 'ticket': 't'},
                    '{"uuid":"u1"}', 88)
            self.assertEqual(message, 'OK')
            self.assertEqual(reply['uuid'], 'u1')
            self.assertEqual(captured['payload']['origin'], client.socket_origin)
            self.assertEqual(captured['payload']['proxy'], get_site('polymer').proxy)

    def test_socket_bridge_request_omits_proxy_for_direct_sites(self):
        with tempfile.TemporaryDirectory() as folder:
            client = FudanLIMSClient(os.path.join(folder, 'cookies'), site='nanofab')
            captured = {}
            def fake_run(args, input=None, stdout=None, stderr=None, timeout=None):
                captured['payload'] = json.loads(input.decode('utf-8'))
                body = json.dumps({'reply': {'success': True, 'uuid': 'u1'}, 'cookies': [], 'trace': []}).encode()
                return subprocess.CompletedProcess(args, 0, body, b'')
            with patch('fudan_lims.shutil.which', return_value='/node'), \
                 patch('fudan_lims.subprocess.run', side_effect=fake_run):
                client._exchange_socket_event(
                    {'path': '/socket.iov2', 'query': {'userId': '1'}, 'ticket': 't'},
                    '{"uuid":"u1"}', 50)
            self.assertNotIn('proxy', captured['payload'])

    def test_request_url_strips_fragment_and_rewrites_public_host(self):
        site = get_site('polymer')
        configured = urlsplit(site.base_url)
        url = 'http://www.polymerpicc.fudan.edu.cn/uno/#/login?mode=oauth&client_id=fudan-lims'
        prepared = _request_url(url, site)
        parsed = urlsplit(prepared)
        self.assertEqual(parsed.scheme, configured.scheme)
        self.assertEqual(parsed.hostname, configured.hostname)
        self.assertEqual(parsed.path, '/uno/')
        self.assertEqual(parsed.query, '')
        self.assertEqual(parsed.fragment, '')
        # Hash-router query lives in the fragment; only the document path is requested.
        kept = _request_url('http://10.158.166.2/path?a=1#frag', site)
        self.assertEqual(kept, 'http://10.158.166.2/path?a=1')
        # Rewrite helper still preserves fragment; _request_url is what the opener uses.
        rewritten = _rewrite_public_polymer_url(url, site)
        self.assertTrue(urlsplit(rewritten).fragment.startswith('/login'))

