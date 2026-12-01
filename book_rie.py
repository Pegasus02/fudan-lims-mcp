#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
复旦微纳加工平台 RIE-10NR 自动预约脚本
"""
import sys
import os
import json
import getpass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fudan_lims import FudanLIMSClient
from lims_accounts import credentials_from_env

equipment_id = 50  # RIE-10NR
start_time = "2026-09-15 15:30:00"
end_time = "2026-09-15 16:00:00"
notes = ""

cookie_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lims_cookie.txt")
client = FudanLIMSClient(cookie_file=cookie_file)

if not client.check_logged_in():
    username, password = credentials_from_env("nanofab")
    if not username:
        username = input("LIMS 账号: ").strip()
    if not password:
        password = getpass.getpass("LIMS 密码: ")
    print(f"[*] 正在登录复旦微纳加工平台 (账号: {username})...")
    ok, msg = client.login(username, password)
    if not ok:
        print(f"[-] 登录失败: {msg}")
        sys.exit(1)
    print(f"[+] 登录成功，Session Cookie 已自动保存至 {cookie_file}")

print(f"[*] 正在查询 RIE-10NR (ID: {equipment_id}) 2026-09-15 的排期情况...")
sched, s_msg = client.get_equipment_schedule(equipment_id, start_date="2026-09-15", end_date="2026-09-15")
if sched and "reservations" in sched:
    print(f"[*] 明天已有 {len(sched['reservations'])} 条预约记录:")
    for r in sched['reservations']:
        print(f"    - {r.get('time')} | 用户: {r.get('user')} | 状态: {r.get('status')} | 备注: {r.get('notes')}")

print(f"[*] 正在提交预约: {start_time} 至 {end_time}...")
res, r_msg = client.create_reservation(equipment_id, start_time, end_time, notes=notes)
if res is None:
    print(f"[-] 预约失败: {r_msg}")
    sys.exit(1)

print(f"[+] {r_msg}")
print(json.dumps(res, ensure_ascii=False, indent=2))
