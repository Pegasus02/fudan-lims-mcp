#!/usr/bin/env python3
"""Read-only by default; --prepare-form prepares AJAX forms but never emits a reservation."""
import argparse
import json

from fudan_lims import FudanLIMSClient


class AuditClient(FudanLIMSClient):
    def _get_calendar_context(self, equipment_id):
        context, message = super()._get_calendar_context(equipment_id)
        self.context = context
        return context, message

    def _exchange_socket_event(self, socket_data, form_json, equipment_id):
        form = json.loads(form_json)
        query = socket_data["query"]
        context = self.context or {}
        params = context.get("params", {})
        print(json.dumps({
            "phase": "prepared_form_no_socket_event",
            "socket_path": socket_data["path"],
            "query_keys": sorted(query),
            "form_keys": sorted(form),
            "checks": {
                "query_user_matches_form": query["userId"] == str(form["currentUserId"]),
                "query_ticket_matches_event": query["ticket"] == socket_data["ticket"],
                "ticket_id_matches_form": query["ticketId"] == str(form["ticketId"]),
                "calendar_matches_page": str(form.get("calendar_id")) == str(context.get("calendar_id")),
                "form_token_matches_page": form.get("form_token") == params.get("form_token"),
                "browser_id_matches_page": form.get("browser_id") == params.get("browser_id"),
            },
            "cookies": [{"name": c.name, "domain": c.domain, "path": c.path, "secure": c.secure} for c in self.cj],
        }, ensure_ascii=False, indent=2))
        return None, "诊断在发送 Socket 事件前停止，未执行预约队列提交"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--equipment", type=int, default=50)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--prepare-form", action="store_true",
                        help="执行两步预约表单 AJAX，生成临时票据，但不发送 Socket 预约事件")
    args = parser.parse_args()
    if args.prepare_form and not (args.start and args.end):
        parser.error("--prepare-form requires --start and --end")
    client = AuditClient()
    logged_in = client.check_logged_in()
    print(json.dumps({"logged_in": logged_in, "queue_event_enabled": False}))
    if not logged_in:
        return 1
    if args.prepare_form:
        _, message = client.create_reservation(args.equipment, args.start, args.end)
        print(message)
    else:
        result, message = client.get_equipment_schedule(args.equipment)
        print(json.dumps({"equipment_id": args.equipment, "message": message,
                          "reservation_count": len((result or {}).get("reservations", []))}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
