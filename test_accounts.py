import json
import os
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import lims_accounts
import mcp_server
from test_reservation_management import MemoryClient


class MultiAccountTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.accounts_file = os.path.join(self.temp_dir.name, "accounts.json")
        self.cookies_dir = os.path.join(self.temp_dir.name, "cookies")
        self.patch_file = patch.object(lims_accounts, 'ACCOUNTS_FILE', self.accounts_file)
        self.patch_dir = patch.object(lims_accounts, 'COOKIES_DIR', self.cookies_dir)
        self.patch_file.start()
        self.patch_dir.start()

    def tearDown(self):
        self.patch_file.stop()
        self.patch_dir.stop()
        self.temp_dir.cleanup()

    def test_default_bootstrap_and_resolve(self):
        # When accounts.json does not exist, it bootstraps default accounts
        acc_key, info = lims_accounts.resolve_account('nanofab', None)
        self.assertEqual(acc_key, 'default')
        self.assertIn('cookie_file', info)

        p_key, p_info = lims_accounts.resolve_account('polymer', None)
        self.assertEqual(p_key, 'default')
        self.assertIn('cookie_file', p_info)

    def test_register_and_match_by_alias_or_username(self):
        lims_accounts.register_account(
            'nanofab',
            username='21200000001',
            alias='张三',
            user_name='张三实名',
            cookie_file='cookies/nanofab_21200000001.txt',
            set_default=False
        )
        # Match by username
        k1, info1 = lims_accounts.resolve_account('nanofab', '21200000001')
        self.assertEqual(k1, '21200000001')
        self.assertEqual(info1['alias'], '张三')

        # Match by alias
        k2, info2 = lims_accounts.resolve_account('nanofab', '张三')
        self.assertEqual(k2, '21200000001')

        # Match case-insensitively
        k3, info3 = lims_accounts.resolve_account('nanofab', 'ZHANGSAN')
        # ZHANGSAN does not match chinese, but test with english username:
        lims_accounts.register_account('nanofab', username='Alice_Lab', alias='Alice')
        k4, info4 = lims_accounts.resolve_account('nanofab', 'alice_lab')
        self.assertEqual(k4, 'Alice_Lab')

    def test_switch_default_account(self):
        lims_accounts.register_account('nanofab', username='user_a', alias='甲')
        lims_accounts.register_account('nanofab', username='user_b', alias='乙')

        ok, msg = lims_accounts.set_default_account('nanofab', '乙')
        self.assertTrue(ok)
        def_k, _ = lims_accounts.resolve_account('nanofab', None)
        self.assertEqual(def_k, 'user_b')

        # Invalid account fails cleanly
        ok2, msg2 = lims_accounts.set_default_account('nanofab', '不存在的账号')
        self.assertFalse(ok2)

    def test_list_accounts_formatting(self):
        lims_accounts.register_account('nanofab', username='u1', alias='主号', set_default=True)
        lims_accounts.register_account('nanofab', username='u2', alias='小号', set_default=False)

        res = lims_accounts.list_accounts('nanofab')
        self.assertIn('nanofab', res)
        accounts = res['nanofab']['accounts']
        self.assertTrue(any(a['username'] == 'u1' and a['is_default'] for a in accounts))
        self.assertTrue(any(a['username'] == 'u2' and not a['is_default'] for a in accounts))

    def test_mcp_list_accounts_and_switch_tools(self):
        r1 = mcp_server.handle_tool_call('lims_list_accounts', {'site': 'nanofab'})
        self.assertEqual(r1['status'], 'success')
        self.assertIn('data', r1)

        lims_accounts.register_account('nanofab', username='partner_99', alias='搭档账号')
        r2 = mcp_server.handle_tool_call('lims_switch_default_account', {
            'site': 'nanofab', 'account': '搭档账号'
        })
        self.assertEqual(r2['status'], 'success')

        def_acc, _ = lims_accounts.resolve_account('nanofab', None)
        self.assertEqual(def_acc, 'partner_99')

    def test_mcp_routes_explicit_account_to_client(self):
        with patch.object(mcp_server, 'get_client', return_value=MemoryClient()) as factory:
            result = mcp_server.handle_tool_call('lims_get_my_reservations', {
                'site': 'nanofab', 'account': 'partner_99'
            })
        factory.assert_called_once_with('nanofab', account='partner_99')
        self.assertEqual(result['site'], 'nanofab')
        self.assertEqual(result['account'], 'partner_99')
        self.assertEqual(result['status'], 'success')

    def test_multi_account_captcha_isolation(self):
        # An in-progress captcha on account A should NOT block account B on the same site
        mock_client_a = Mock()
        mock_client_a._pending_captcha = {'challenge_id': 'cid_123', 'expires_at': time.time() + 300}
        mock_client_b = MemoryClient()

        with patch.dict(mcp_server.pending_captchas, {('polymer', 'acc_a'): (mock_client_a, time.time() + 300)}, clear=True), \
             patch.object(mcp_server, 'get_client', return_value=mock_client_b):

            # Call with account A should be blocked by its pending captcha
            blocked = mcp_server.handle_tool_call('lims_get_my_reservations', {
                'site': 'polymer', 'account': 'acc_a'
            })
            self.assertEqual(blocked['status'], 'error')
            self.assertIn('待输入验证码', blocked['message'])

            # Call with account B should NOT be blocked
            allowed = mcp_server.handle_tool_call('lims_get_my_reservations', {
                'site': 'polymer', 'account': 'acc_b'
            })
            self.assertEqual(allowed['status'], 'success')

    def test_credentials_from_env_keeps_site_passwords_separate(self):
        env = {
            'LIMS_USERNAME': 'shared-user',
            'LIMS_PASSWORD': 'polymer-secret',
            'LIMS_NANOFAB_PASSWORD': 'nanofab-secret',
        }
        with patch.dict(os.environ, env, clear=False):
            for key in ('LIMS_NANOFAB_USERNAME', 'LIMS_POLYMER_USERNAME', 'LIMS_POLYMER_PASSWORD'):
                os.environ.pop(key, None)
            n_user, n_pass = lims_accounts.credentials_from_env('nanofab')
            p_user, p_pass = lims_accounts.credentials_from_env('polymer')
        self.assertEqual(n_user, 'shared-user')
        self.assertEqual(p_user, 'shared-user')
        self.assertEqual(n_pass, 'nanofab-secret')
        self.assertEqual(p_pass, 'polymer-secret')
        self.assertNotEqual(n_pass, p_pass)

        with patch.dict(os.environ, {
            'LIMS_NANOFAB_USERNAME': 'nano-user',
            'LIMS_POLYMER_USERNAME': 'poly-user',
            'LIMS_USERNAME': 'shared-user',
            'LIMS_NANOFAB_PASSWORD': 'nanofab-secret',
            'LIMS_POLYMER_PASSWORD': 'polymer-override',
            'LIMS_PASSWORD': 'polymer-secret',
        }, clear=False):
            self.assertEqual(lims_accounts.credentials_from_env('nanofab'), ('nano-user', 'nanofab-secret'))
            self.assertEqual(lims_accounts.credentials_from_env('polymer'), ('poly-user', 'polymer-override'))

        with patch.dict(os.environ, {'LIMS_USERNAME': 'shared-user', 'LIMS_PASSWORD': 'polymer-secret'}, clear=False):
            os.environ.pop('LIMS_NANOFAB_PASSWORD', None)
            os.environ.pop('LIMS_NANOFAB_USERNAME', None)
            user, password = lims_accounts.credentials_from_env('nanofab')
            self.assertEqual(user, 'shared-user')
            self.assertEqual(password, '')

    def test_mcp_login_reads_nanofab_password_from_env(self):
        login = Mock(return_value=(True, '登录成功'))
        login_client = Mock()
        login_client.login = login
        login_client.cookie_file = os.path.join(self.temp_dir.name, 'lims_cookie.txt')
        login_client._get.return_value = (200, '<div class="sidebar_current_user"><span class="name"><a>测试用户</a></span></div>')
        env = {
            'LIMS_USERNAME': 'shared-user',
            'LIMS_PASSWORD': 'polymer-secret',
            'LIMS_NANOFAB_PASSWORD': 'nanofab-secret',
        }
        with patch.dict(os.environ, env, clear=False), \
             patch.object(mcp_server, 'get_client', return_value=login_client) as factory, \
             patch.object(lims_accounts, 'register_account') as register:
            for key in ('LIMS_NANOFAB_USERNAME', 'LIMS_POLYMER_USERNAME', 'LIMS_POLYMER_PASSWORD'):
                os.environ.pop(key, None)
            result = mcp_server.handle_tool_call('lims_login', {'site': 'nanofab'})
        self.assertEqual(result['status'], 'success')
        factory.assert_any_call('nanofab', account='shared-user')
        login.assert_called_once_with('shared-user', 'nanofab-secret')
        self.assertEqual(login.call_args[0][1], 'nanofab-secret')
        self.assertNotEqual(login.call_args[0][1], 'polymer-secret')
        register.assert_called_once()


if __name__ == '__main__':
    unittest.main()
