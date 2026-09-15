#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fudan_lims import FudanLIMSClient

if len(sys.argv) < 3:
    print("Usage: python3 login.py <username> <password>")
    sys.exit(1)

username = sys.argv[1]
password = sys.argv[2]

cookie_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lims_cookie.txt")
client = FudanLIMSClient(cookie_file=cookie_path)
ok, msg = client.login(username, password)
print(f"Login result: {ok}, {msg}")
if ok:
    is_logged_in = client.check_logged_in()
    print(f"Session validity check: {is_logged_in}")
