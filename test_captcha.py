import json
import os
import time
import unittest
from unittest.mock import Mock, patch

from test_fudan_lims import ReservationClient, FORM_HTML


class CaptchaTests(unittest.TestCase):
    def prepare(self, dry_run=False):
        c = ReservationClient([[]], open_response=(200, json.dumps({
            'dialog': {'data': FORM_HTML.replace('</form>', '<input name="captcha" value="" /></form>')}})))
        original_post = c._post
        c._post = Mock(side_effect=lambda path, data, headers=None:
            (200, json.dumps({'data': '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>'}))
            if data.get('_object') == 'get_captcha' else original_post(path, data, headers))
        c._cookie_header_for = Mock(return_value='test-session')
        c._submit_prepared_reservation = Mock(return_value=({'confirmed_in_schedule': True}, 'OK'))
        result, message = c.create_reservation(88, '2026-09-16 20:42', '2026-09-16 21:00', dry_run=dry_run)
        if result and result.get('captcha_path'):
            self.addCleanup(os.unlink, result['captcha_path'])
        return c, result, message

    def test_prepare_does_not_submit_and_resume_keeps_form(self):
        c, result, _ = self.prepare()
        self.assertEqual(result['status'], 'captcha_required')
        c._submit_prepared_reservation.assert_not_called()
        calls = c._post.call_count
        c.submit_reservation_captcha(result['challenge_id'], ' human-code ')
        self.assertEqual(c._post.call_count, calls)
        self.assertEqual(c._submit_prepared_reservation.call_args.kwargs['submit_data']['captcha'], 'human-code')
        self.assertIsNone(c.submit_reservation_captcha(result['challenge_id'], 'again')[0])
        c._submit_prepared_reservation.assert_called_once()

    def test_expired_or_changed_session_never_submits(self):
        for reason in ('expired', 'changed'):
            c, result, _ = self.prepare()
            if reason == 'expired':
                c._pending_captcha['expires_at'] = time.time() - 1
            else:
                c._cookie_header_for.return_value = 'different-session'
            self.assertIsNone(c.submit_reservation_captcha(result['challenge_id'], 'code')[0])
            c._submit_prepared_reservation.assert_not_called()

    def test_dry_run_reports_requirement_without_fetch(self):
        c, result, message = self.prepare(dry_run=True)
        self.assertTrue(result['captcha_required'])
        self.assertIn('仍需', message)
        self.assertEqual(c._post.call_count, 1)

    def test_uncertain_failure_cannot_replay(self):
        c, result, _ = self.prepare()
        c._submit_prepared_reservation.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            c.submit_reservation_captcha(result['challenge_id'], 'code')
        self.assertIsNone(c.submit_reservation_captcha(result['challenge_id'], 'code')[0])

    def test_mcp_site_separation_and_context_guard(self):
        import mcp_server
        c, result, _ = self.prepare()
        account_key, _ = mcp_server.lims_accounts.resolve_account('polymer')
        with patch.dict(mcp_server.pending_captchas, {('polymer', account_key): (c, time.time() + 300)}, clear=True):
            wrong_site = mcp_server.handle_tool_call('lims_submit_reservation_captcha', {
                'site': 'nanofab', 'challenge_id': result['challenge_id'], 'captcha': 'code'})
            self.assertEqual(wrong_site['status'], 'error')
            blocked = mcp_server.handle_tool_call('lims_get_equipment_schedule', {'site': 'polymer', 'equipment_id': 88})
            self.assertEqual(blocked['status'], 'error')
            ok = mcp_server.handle_tool_call('lims_submit_reservation_captcha', {
                'site': 'polymer', 'challenge_id': result['challenge_id'], 'captcha': 'code'})
            self.assertEqual(ok['status'], 'success')


    def test_auto_solve_captcha_success(self):
        c = ReservationClient([[]], open_response=(200, json.dumps({
            'dialog': {'data': FORM_HTML.replace('</form>', '<input name="captcha" value="" /></form>')}})))
        original_post = c._post
        c._post = Mock(side_effect=lambda path, data, headers=None:
            (200, json.dumps({'data': '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>'}))
            if data.get('_object') == 'get_captcha' else original_post(path, data, headers))
        c._cookie_header_for = Mock(return_value='test-session')
        c._submit_prepared_reservation = Mock(return_value=({'confirmed_in_schedule': True}, 'OK'))
        with patch('captcha_solver.solve_captcha_svg', return_value='AUTO'):
            result, message = c.create_reservation(88, '2026-09-16 20:42', '2026-09-16 21:00', auto_solve_captcha=True)
            self.assertIsNotNone(result)
            self.assertTrue(result.get('auto_captcha'))
            self.assertEqual(result.get('captcha_code'), 'AUTO')
            self.assertIn('已自动识别', message)
            c._submit_prepared_reservation.assert_called_once()
            self.assertEqual(c._submit_prepared_reservation.call_args.kwargs['submit_data']['captcha'], 'AUTO')
            self.assertIsNone(getattr(c, '_pending_captcha', None))

    def test_auto_solve_captcha_fallback_on_failure(self):
        c = ReservationClient([[]], open_response=(200, json.dumps({
            'dialog': {'data': FORM_HTML.replace('</form>', '<input name="captcha" value="" /></form>')}})))
        original_post = c._post
        c._post = Mock(side_effect=lambda path, data, headers=None:
            (200, json.dumps({'data': '<svg xmlns="http://www.w3.org/2000/svg"><path d="M0 0"/></svg>'}))
            if data.get('_object') == 'get_captcha' else original_post(path, data, headers))
        c._cookie_header_for = Mock(return_value='test-session')
        c._submit_prepared_reservation = Mock(return_value=(None, '验证码错误'))
        with patch('captcha_solver.solve_captcha_svg', return_value='WRNG'):
            result, message = c.create_reservation(88, '2026-09-16 20:42', '2026-09-16 21:00', auto_solve_captcha=True)
            if result and result.get('captcha_path'):
                self.addCleanup(os.unlink, result['captcha_path'])
            self.assertEqual(result['status'], 'captcha_required')
            self.assertIn('请人工读取验证码', message)
            self.assertIsNotNone(c._pending_captcha)


if __name__ == '__main__':
    unittest.main()
