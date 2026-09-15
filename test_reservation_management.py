import copy
import html
import json
import unittest
from unittest.mock import patch

from fudan_lims import FudanLIMSClient
import mcp_server

HEADER = '<div class="sidebar_current_user"><a href="!people/profile/index.1563">当前用户</a></div>'


def card(component='70890', equipment=50):
    return f'''<div class="component padding_1"><p>15:30 - 16:00</p><table><tr><td>
      <a href="!equipments/equipment/index.{equipment}">RIE &amp; ICP</a>
      <a q-src="https://nanofab.fudan.edu.cn/lims/!calendars/calendar" q-object="edit_component"
         q-event="click" q-static="id={component}&amp;calendar_id=36&amp;dtstart=1789457400&amp;dtend=1789459200&amp;mode=list&amp;cal_week_rel=1">修改</a>
    </td></tr></table></div>'''


class MemoryClient(FudanLIMSClient):
    def __init__(self):
        self.values = {'mode': 'list', 'component_id': '70890', 'calendar_id': '36', 'name': '仪器使用预约',
                       'dtstart': '1789457400', 'dtend': '1789459200', 'project': '8', 'description': '原备注 & 样品'}
        self.posts = []
        self.extra = []
        self.allow_delete = True
        self.refuse_save = False
        self.lose_read = False

    def _get(self, path, params=None, headers=None):
        if path == '!equipments':
            return 200, HEADER
        if self.lose_read:
            return 599, 'network failure'
        return 200, HEADER + '<div class="calendar_list">' + (card() if self.values else '') + '</div>'

    def _post(self, path, data, headers=None):
        self.posts.append(copy.deepcopy(data))
        if data['_object'] == 'edit_component':
            inputs = ''.join(f'<input name="{k}" value="{html.escape(v, quote=True)}">' for k, v in self.values.items() if k != 'description')
            form = '<form class="object:component_form">' + inputs + '<textarea name="description">' + html.escape(self.values['description']) + '</textarea>'
            form += '<input type="submit" name="save">'
            if self.allow_delete:
                form += '<input type="submit" name="delete">'
            return 200, json.dumps({'dialog': {'data': form + '</form>'}})
        if data['submit'] == 'save':
            if not self.refuse_save:
                for key in ('dtstart', 'dtend', 'description'):
                    self.values[key] = data[key]
            return 200, '{}'
        token = 'confirm' + 'a' * 32
        if token not in data:
            return 200, json.dumps({'script': 'Q.retrigger({' + token + ':confirm("你确定要删除吗?请谨慎操作!")});'})
        self.values = None
        return 200, json.dumps({'script': 'Q.refresh();'})

    def _get_calendar_context(self, equipment):
        return {'calendar_id': '36'}, 'OK'

    def _get_calendar_components(self, context, start, end):
        return ([{'id': '70890'}] if self.values else []) + self.extra, 'OK'


class ManagementTests(unittest.TestCase):
    def test_query_ids_and_equipment_and_filter(self):
        client = MemoryClient()
        result, _ = client.get_my_reservations()
        row = result['reservations'][0]
        self.assertEqual(row['component_id'], '70890')
        self.assertEqual(row['equipment_name'], 'RIE & ICP')
        self.assertEqual(row['start_time'], '2026-09-15 15:30:00')
        self.assertNotIn('_edit_data', row)
        self.assertEqual(client.get_my_reservations(equipment_id=16)[0]['count'], 0)
        self.assertEqual(client.posts, [])

    def test_pagination_is_followed_and_deduplicated(self):
        client = MemoryClient()
        def get(path, **kwargs):
            if path == '!equipments': return 200, HEADER
            body = card('2', 16) if '?st=1' in path else card('1')
            return 200, HEADER + '<div class="calendar_list">' + body + '</div><a href="!people/profile/index.1563.eq_reserv?st=1">下一页</a>'
        with patch.object(client, '_get', side_effect=get):
            result, _ = client.get_my_reservations()
        self.assertEqual([r['component_id'] for r in result['reservations']], ['1', '2'])

    def test_unknown_user_record_never_opens_form(self):
        client = MemoryClient()
        self.assertIsNone(client.cancel_reservation('999')[0])
        self.assertIsNone(client.update_reservation('999', notes='x')[0])
        self.assertEqual(client.posts, [])

    def test_empty_list_differs_from_invalid_page(self):
        client = MemoryClient()
        client.values = None
        self.assertEqual(client.get_my_reservations()[0]['count'], 0)
        with patch.object(client, '_get', return_value=(200, HEADER)):
            self.assertIsNone(client.get_my_reservations()[0])

    def test_dry_runs_only_open_form(self):
        client = MemoryClient()
        old = copy.deepcopy(client.values)
        self.assertTrue(client.update_reservation('70890', notes='new', dry_run=True)[0]['dry_run'])
        self.assertTrue(client.cancel_reservation('70890', dry_run=True)[0]['can_cancel'])
        self.assertTrue(all(p['_object'] == 'edit_component' for p in client.posts))
        self.assertEqual(client.values, old)

    def test_notes_only_preserves_time_and_project(self):
        client = MemoryClient()
        result, _ = client.update_reservation('70890', notes='新 & 备注\n第二行')
        self.assertTrue(result['verified'])
        save = next(p for p in client.posts if p.get('submit') == 'save')
        self.assertEqual(save['project'], '8')
        self.assertEqual(save['dtstart'], '1789457400')
        self.assertEqual(save['component_id'], '70890')

    def test_time_only_preserves_notes_and_excludes_self_conflict(self):
        client = MemoryClient()
        result, _ = client.update_reservation('70890', end_time='2026-09-15 16:30:00')
        self.assertTrue(result['verified'])
        self.assertEqual(client.values['description'], '原备注 & 样品')
        client.extra = [{'id': 'other'}]
        count = len(client.posts)
        self.assertIsNone(client.update_reservation('70890', end_time='2026-09-15 17:00:00')[0])
        self.assertEqual(len(client.posts), count + 1)

    def test_save_without_matching_readback_is_not_success(self):
        client = MemoryClient()
        client.refuse_save = True
        self.assertIsNone(client.update_reservation('70890', notes='not saved')[0])

    def test_delete_confirmation_and_both_readbacks(self):
        client = MemoryClient()
        result, _ = client.cancel_reservation('70890')
        self.assertTrue(result['verified'])
        writes = [p for p in client.posts if p.get('submit') == 'delete']
        self.assertEqual(len(writes), 2)
        self.assertNotIn('confirm' + 'a' * 32, writes[0])
        self.assertEqual(writes[1]['confirm' + 'a' * 32], 'true')

    def test_missing_delete_permission_never_submits(self):
        client = MemoryClient()
        client.allow_delete = False
        self.assertIsNone(client.cancel_reservation('70890')[0])
        self.assertEqual(len(client.posts), 1)

    def test_unknown_delete_confirmation_never_executes_or_replays(self):
        client = MemoryClient()
        post = client._post
        def respond(path, data, headers=None):
            if data.get('submit') == 'delete':
                client.posts.append(data)
                return 200, json.dumps({'script': 'Q.retrigger(arbitraryFunction());'})
            return post(path, data, headers)
        with patch.object(client, '_post', side_effect=respond):
            self.assertIsNone(client.cancel_reservation('70890')[0])
        self.assertEqual(sum(p.get('submit') == 'delete' for p in client.posts), 1)

    def test_delete_not_verified_when_calendar_still_contains_target(self):
        client = MemoryClient()
        client.extra = [{'id': '70890'}]
        result, message = client.cancel_reservation('70890')
        self.assertIsNone(result)
        self.assertIn('删除尚未确认', message)

    def test_update_rejects_queue_for_a_different_component(self):
        from test_fudan_lims import SOCKET_SCRIPT
        client = MemoryClient()
        post = client._post
        def respond(path, data, headers=None):
            if data.get('submit') == 'save':
                return 200, json.dumps({'script': SOCKET_SCRIPT})
            return post(path, data, headers)
        with patch.object(client, '_post', side_effect=respond), patch.object(client, '_run_socket_reservation') as run:
            self.assertIsNone(client.update_reservation('70890', notes='x')[0])
        run.assert_not_called()

    def test_uncertain_delete_does_not_resubmit(self):
        client = MemoryClient()
        post = client._post
        def fail(path, data, headers=None):
            if data.get('submit') == 'delete':
                client.posts.append(data)
                return 599, 'network failure'
            return post(path, data, headers)
        with patch.object(client, '_post', side_effect=fail):
            self.assertIsNone(client.cancel_reservation('70890')[0])
        self.assertEqual(sum(p.get('submit') == 'delete' for p in client.posts), 1)

    def test_mcp_tools_and_strict_dry_run(self):
        client = MemoryClient()
        with patch.object(mcp_server, 'get_client', return_value=client):
            for name, args in [('lims_get_my_reservations', {}),
                               ('lims_update_reservation', {'component_id': '70890', 'notes': '', 'dry_run': True}),
                               ('lims_cancel_reservation', {'component_id': '70890', 'dry_run': True})]:
                self.assertEqual(mcp_server.handle_tool_call(name, args)['status'], 'success')
            self.assertEqual(mcp_server.handle_tool_call('lims_cancel_reservation', {'component_id': '70890', 'dry_run': 'false'})['status'], 'error')
            self.assertTrue(all(p['_object'] == 'edit_component' for p in client.posts))
