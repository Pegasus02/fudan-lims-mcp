#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对真实 LIMS 执行零写入 MCP 集成测试。"""

import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, time, timedelta


SERVER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.py")


def parse_range(value):
    match = re.match(
        r"(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s*-\s*(\d{2}:\d{2}:\d{2})",
        value or "",
    )
    if not match:
        return None
    start = datetime.strptime(match.group(1), "%Y/%m/%d %H:%M:%S")
    end = datetime.strptime(
        f"{match.group(1).split()[0]} {match.group(2)}",
        "%Y/%m/%d %H:%M:%S",
    )
    return start, end


def find_free_slot(reservations, start_date, days=14):
    occupied = [parsed for item in reservations if (parsed := parse_range(item.get("time")))]
    for day_offset in range(1, days + 1):
        current = start_date + timedelta(days=day_offset)
        for hour in range(9, 18):
            start = datetime.combine(current, time(hour, 0))
            end = start + timedelta(hours=1)
            if not any(max(start, old_start) < min(end, old_end) for old_start, old_end in occupied):
                return start, end
    raise RuntimeError("测试范围内没有找到可用于 dry_run 的空闲时段")


def main():
    process = subprocess.Popen(
        [sys.executable, SERVER_SCRIPT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    def rpc_call(request):
        process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        process.stdin.flush()
        line = process.stdout.readline()
        if not line:
            raise RuntimeError("MCP 服务意外退出: " + process.stderr.read())
        return json.loads(line)

    def tool_call(request_id, name, arguments):
        response = rpc_call({
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        })
        return json.loads(response["result"]["content"][0]["text"])

    report = {}
    try:
        initialized = rpc_call({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "safe-lims-e2e", "version": "1.0"},
            },
        })
        report["server"] = initialized["result"]["serverInfo"]
        process.stdin.write(json.dumps({
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }) + "\n")
        process.stdin.flush()

        report["ping"] = rpc_call({
            "jsonrpc": "2.0", "id": 2, "method": "ping", "params": {}
        })["result"] == {}
        tools = rpc_call({
            "jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}
        })["result"]["tools"]
        report["tools"] = [tool["name"] for tool in tools]

        status = tool_call(4, "lims_check_status", {})
        report["auth"] = status
        if not status.get("logged_in"):
            raise RuntimeError(status.get("message", "LIMS 会话无效"))

        search = tool_call(5, "lims_search_equipments", {"keyword": "RIE-10NR"})
        report["search"] = search
        if not search.get("equipments"):
            raise RuntimeError("设备搜索没有找到 RIE-10NR")
        equipment_id = search["equipments"][0]["id"]

        start_date = date.today()
        end_date = start_date + timedelta(days=14)
        schedule = tool_call(6, "lims_get_equipment_schedule", {
            "equipment_id": equipment_id,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
        })
        report["schedule"] = schedule
        reservations = schedule.get("schedule", {}).get("reservations", [])

        invalid = tool_call(7, "lims_create_reservation", {
            "equipment_id": equipment_id,
            "start_time": f"{start_date.isoformat()} 15:00:00",
            "end_time": f"{start_date.isoformat()} 14:00:00",
            "notes": "安全测试：参数校验",
        })
        report["invalid_time_rejected"] = invalid.get("status") == "error"

        if reservations:
            occupied = parse_range(reservations[0].get("time"))
            if occupied:
                conflict = tool_call(8, "lims_create_reservation", {
                    "equipment_id": equipment_id,
                    "start_time": occupied[0].strftime("%Y-%m-%d %H:%M:%S"),
                    "end_time": occupied[1].strftime("%Y-%m-%d %H:%M:%S"),
                    "notes": "安全测试：冲突拦截",
                })
                report["conflict_rejected"] = conflict.get("status") == "error"

        free_start, free_end = find_free_slot(reservations, start_date)
        dry_run = tool_call(9, "lims_create_reservation", {
            "equipment_id": equipment_id,
            "start_time": free_start.strftime("%Y-%m-%d %H:%M:%S"),
            "end_time": free_end.strftime("%Y-%m-%d %H:%M:%S"),
            "notes": "安全测试：仅预检，不提交",
            "dry_run": True,
        })
        report["dry_run"] = dry_run
        if dry_run.get("status") != "success" or not dry_run.get("reservation", {}).get("dry_run"):
            raise RuntimeError("预约 dry_run 预检失败")
    finally:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
