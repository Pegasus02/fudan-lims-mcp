#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import unittest

from fudan_lims import FudanLIMSClient


FORM_HTML = """
<form class="view object:component_form" method="post">
  <input type="hidden" name="mode" value="week" />
  <input type="hidden" name="component_id" value="0" />
  <input type="hidden" name="calendar_id" value="36" />
  <input name="name" value="仪器使用预约" />
  <input name="dtstart" value="2026/09/15 14:00:00" />
  <input name="dtend" value="2026/09/15 15:00:00" />
  <textarea name="description"></textarea>
  <select name="project"><option value="0" selected>--</option><option value="21">微纳加工</option></select>
  <input type="submit" name="save" value="确认" />
</form>
"""

SOCKET_SCRIPT = r'''
var config = {
  path: '/socket.iov2',
  query: { userId: '1563', userName: '测试用户', ticket: 'ticket-value', ticketId: 'ticket-id' }
};
socket.emit('yiqikong-reserv', { form: "{\"currentUserId\":\"1563\",\"ticketId\":\"ticket-id\",\"uuid\":\"uuid-test\",\"dtstart\":\"1789452000\",\"dtend\":1789455600}", ticket: "ticket-value" });
'''


class SearchClient(FudanLIMSClient):
    def __init__(self):
        pass

    def _get(self, path, params=None, headers=None):
        offset = int((params or {}).get("st", 0))
        if offset == 0:
            return 200, """
                <a href="!equipments/equipment/index.50"><img src="rie.png"></a>
                <a href="!equipments/equipment/index.50">反应离子刻蚀RIE-10NR RIE-10NR</a>
                <a href="!equipments/index?st=20">下一页</a>
            """
        if offset == 20:
            return 200, """
                <a href="!equipments/equipment/index.31"><img src="de400.png"></a>
                <a href="!equipments/equipment/index.31">电子束蒸发 DE400</a>
                <a href="!equipments/index?st=0">上一页</a>
            """
        return 404, ""


class ReservationClient(FudanLIMSClient):
    def __init__(self, schedules, open_response=None, submit_response=None):
        self.schedules = list(schedules)
        self.open_response = open_response or (200, json.dumps({"dialog": {"data": FORM_HTML}}))
        self.submit_response = submit_response or (200, json.dumps({"dialog": "#close"}))
        self.posts = []

    def check_logged_in(self):
        return True

    def _refresh_session_from_persistent_cookie(self):
        return True, "test session refreshed"

    def get_equipment_schedule(self, equipment_id, start_date=None, end_date=None):
        index = min(len(self.posts) // 2, len(self.schedules) - 1)
        return {
            "equipment_id": equipment_id,
            "calendar_id": "36",
            "reservations": self.schedules[index],
        }, "OK"

    def _get_calendar_context(self, equipment_id):
        return {
            "calendar_id": "36",
            "calendar_path": "!calendars/calendar/36",
            "params": {
                "calendar_id": "36",
                "equipment_id": str(equipment_id),
                "form_token": "temporary-token",
                "browser_id": "browser-test",
                "cal_week_rel": "#calweek_test",
            },
        }, "OK"

    def _post(self, path, data, headers=None):
        self.posts.append((path, dict(data), dict(headers or {})))
        return self.open_response if data.get("_event") == "insert_component" else self.submit_response

    def _get_calendar_components(self, context, start_dt, end_dt):
        if len(self.posts) >= 2 and len(self.schedules) > 1:
            return self.schedules[1], "OK"
        return self.schedules[0], "OK"


class SocketProtocolClient(FudanLIMSClient):
    def __init__(self):
        self.final_posts = []
        self.event = None

    def _exchange_socket_event(self, socket_data, form_json, equipment_id):
        self.event = json.loads(form_json)
        return {"success": True, "uuid": "uuid-test", "reservationId": "123"}, "OK"

    def _post(self, path, data, headers=None):
        self.final_posts.append((path, dict(data)))
        return 200, "{}"


class FudanLIMSTests(unittest.TestCase):
    def test_engine_io_payload_round_trip(self):
        packets = ['0{"sid":"abc"}', "40", '42["event",{"ok":true}]']
        encoded = FudanLIMSClient._encode_engine_payload(packets)
        self.assertEqual(FudanLIMSClient._decode_engine_payload(encoded), packets)

    def test_socket_script_parser(self):
        parsed, message = FudanLIMSClient._parse_socket_reservation_script(SOCKET_SCRIPT)
        self.assertEqual(message, "OK")
        self.assertEqual(parsed["path"], "/socket.iov2")
        self.assertEqual(parsed["user_name"], "测试用户")
        self.assertEqual(parsed["ticket"], "ticket-value")
        self.assertEqual(parsed["form"]["ticketId"], "ticket-id")
        self.assertEqual(json.loads(parsed["form_json"])["uuid"], "uuid-test")

    def test_socket_polling_flow_receives_reply_and_refreshes(self):
        client = SocketProtocolClient()
        reply, message = client._run_socket_reservation(
            SOCKET_SCRIPT, 50, {}, form_overrides={"cal_week_rel": "#calweek_test"}
        )
        self.assertEqual(message, "OK")
        self.assertTrue(reply["success"])
        self.assertEqual(client.event["cal_week_rel"], "#calweek_test")
        self.assertEqual(client.final_posts[0][0], "!calendars/calendar")
        self.assertEqual(client.final_posts[0][1]["_object"], "refreshComponent")

    def test_search_uses_text_link_and_all_pages(self):
        client = SearchClient()
        all_equipment, message = client.search_equipments("")
        self.assertEqual(message, "OK")
        self.assertEqual([item["id"] for item in all_equipment], [50, 31])
        self.assertTrue(all(item["name"] for item in all_equipment))

        matches, _ = client.search_equipments("RIE-10NR")
        self.assertEqual(matches, [{"id": 50, "name": "反应离子刻蚀RIE-10NR RIE-10NR"}])

    def test_unrelated_socket_reply_does_not_refresh(self):
        client = SocketProtocolClient()
        client._exchange_socket_event = lambda *args: ({"success": True, "uuid": "other"}, "OK")
        reply, message = client._run_socket_reservation(SOCKET_SCRIPT, 50, {})
        self.assertIsNone(reply)
        self.assertIn("其他预约", message)
        self.assertEqual(client.final_posts, [])

    def test_socket_success_needs_matching_owner_and_component_id(self):
        entry = {"id": "123", "user_id": "other-user", "user": "其他用户",
                 "time": "2026/09/15 14:00:00 - 15:00:00"}
        client = ReservationClient(schedules=[[], [entry]], submit_response=(200, json.dumps({"script": SOCKET_SCRIPT})))
        client._exchange_socket_event = lambda *args: ({"success": True, "uuid": "uuid-test", "component_id": "123"}, "OK")
        result, message = client.create_reservation(50, "2026-09-15 14:00:00", "2026-09-15 15:00:00")
        self.assertIsNone(result)
        self.assertIn("结果不明确", message)
        entry["user_id"] = "1563"
        entry["id"] = "wrong-component"
        client.posts = []
        result, _ = client.create_reservation(50, "2026-09-15 14:00:00", "2026-09-15 15:00:00")
        self.assertIsNone(result)
        entry["id"] = "123"
        client.posts = []
        result, _ = client.create_reservation(50, "2026-09-15 14:00:00", "2026-09-15 15:00:00")
        self.assertTrue(result["confirmed_in_schedule"])

    def test_conflict_stops_before_form_request(self):
        client = ReservationClient(schedules=[[{
            "user": "测试用户",
            "time": "2026/09/15 13:00:00 - 14:00:00",
            "status": "待定",
        }]])
        result, message = client.create_reservation(
            50, "2026-09-15 13:30:00", "2026-09-15 14:30:00"
        )
        self.assertIsNone(result)
        self.assertIn("预约冲突", message)
        self.assertEqual(client.posts, [])

    def test_dry_run_opens_form_but_does_not_submit(self):
        client = ReservationClient(schedules=[[]])
        result, message = client.create_reservation(
            50,
            "2026-09-15 14:00:00",
            "2026-09-15 15:00:00",
            notes="dry run",
            dry_run=True,
        )
        self.assertTrue(result["dry_run"])
        self.assertIn("预检成功", message)
        self.assertEqual(len(client.posts), 1)
        self.assertEqual(client.posts[0][1]["_event"], "insert_component")
        self.assertEqual(client.posts[0][1]["cal_week_rel"], "#calweek_test")
        self.assertIn("form_token=temporary-token", client.posts[0][0])

    def test_non_json_form_response_fails_closed(self):
        client = ReservationClient(schedules=[[]], open_response=(200, "<html>unexpected</html>"))
        result, message = client.create_reservation(
            50, "2026-09-15 14:00:00", "2026-09-15 15:00:00"
        )
        self.assertIsNone(result)
        self.assertIn("有效 JSON", message)
        self.assertEqual(len(client.posts), 1)

    def test_success_requires_exact_schedule_confirmation(self):
        confirmed = [{
            "user": "当前用户",
            "time": "2026/09/15 14:00:00 - 15:00:00",
            "status": "待定",
        }]
        client = ReservationClient(schedules=[[], confirmed])
        result, message = client.create_reservation(
            50,
            "2026-09-15 14:00:00",
            "2026-09-15 15:00:00",
            notes="test",
        )
        self.assertTrue(result["confirmed_in_schedule"])
        self.assertEqual(result["schedule_entry"], confirmed[0])
        self.assertIn("精确确认", message)
        self.assertEqual(client.posts[1][1]["_object"], "component_form")
        self.assertEqual(client.posts[1][1]["project"], "0")
        self.assertEqual(client.posts[1][1]["cal_week_rel"], "#calweek_test")
        self.assertEqual(client.posts[1][1]["dtstart"], "1789452000")
        self.assertEqual(client.posts[1][1]["dtend"], "1789455600")

    def test_success_response_without_schedule_entry_is_error(self):
        client = ReservationClient(schedules=[[], []])
        result, message = client.create_reservation(
            50, "2026-09-15 14:00:00", "2026-09-15 15:00:00"
        )
        self.assertIsNone(result)
        self.assertIn("未在排期中精确找到", message)


if __name__ == "__main__":
    unittest.main()
