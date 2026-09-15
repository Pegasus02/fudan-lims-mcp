import time
import unittest
from unittest.mock import Mock, patch

import mcp_server as m
from lims_sites import get_site


class AccountIsolationTests(unittest.TestCase):
    def setUp(self):
        self.resolver = patch.object(m.lims_accounts, 'resolve_account',
            side_effect=lambda site, account=None: (
                'A' if account in (None, 'alias-A', 'A') else account, {}))
        self.resolver.start()
        self.addCleanup(self.resolver.stop)
        self.pending = patch.dict(m.pending_captchas, {}, clear=True)
        self.pending.start()
        self.addCleanup(self.pending.stop)
        self.c = Mock()
        self.c._pending_captcha = {'challenge_id': 'challenge-A'}
        m.pending_captchas[('polymer', 'A')] = (self.c, time.time() + 300)

    def test_other_account_cannot_submit_even_with_challenge_id(self):
        result = m.handle_tool_call('lims_submit_reservation_captcha', {
            'site': 'polymer', 'account': 'B', 'challenge_id': 'challenge-A', 'captcha': 'human'})
        self.assertEqual(result['status'], 'error')
        self.c.submit_reservation_captcha.assert_not_called()
        self.assertIn(('polymer', 'A'), m.pending_captchas)

    def test_default_explicit_and_alias_share_guard(self):
        with patch.object(m, 'get_client') as factory:
            for account in (None, 'A', 'alias-A'):
                result = m.handle_tool_call('lims_check_status', {'site': 'polymer', 'account': account})
                self.assertEqual(result['status'], 'error')
            factory.assert_not_called()

    def test_alias_submission_uses_original_client(self):
        self.c.submit_reservation_captcha.return_value = ({'confirmed_in_schedule': True}, 'mock')
        result = m.handle_tool_call('lims_submit_reservation_captcha', {
            'site': 'polymer', 'account': 'alias-A', 'challenge_id': 'challenge-A', 'captcha': 'human'})
        self.assertEqual(result['status'], 'success')
        self.c.submit_reservation_captcha.assert_called_once_with('challenge-A', 'human')

    def test_expiring_one_account_preserves_other_account(self):
        m.pending_captchas[('polymer', 'B')] = (Mock(), time.time() - 1)
        with patch.object(m, 'get_client', return_value=Mock()):
            m.handle_tool_call('lims_check_status', {'site': 'polymer', 'account': 'B'})
        self.assertIn(('polymer', 'A'), m.pending_captchas)
        self.assertNotIn(('polymer', 'B'), m.pending_captchas)

    def test_reload_failure_never_uses_default_account(self):
        with patch.object(m.importlib, 'reload', side_effect=RuntimeError('reload failed')), \
             patch.dict(m.clients_cache, {}, clear=True), \
             patch.object(m, 'client', Mock(site=get_site('polymer'))):
            with self.assertRaises(RuntimeError):
                m.get_client('polymer', 'B')

    def test_reload_failure_can_use_exact_account_cache(self):
        cached = Mock(site=get_site('polymer'))
        with patch.object(m.importlib, 'reload', side_effect=RuntimeError('reload failed')), \
             patch.dict(m.clients_cache, {('polymer', 'B'): cached}, clear=True):
            self.assertIs(m.get_client('polymer', 'B'), cached)


if __name__ == '__main__':
    unittest.main()
