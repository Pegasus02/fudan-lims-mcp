#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only nanofab LIMS check: login, user info, reservations, search, one schedule.

Uses LIMS_NANOFAB_PASSWORD (and LIMS_NANOFAB_USERNAME or LIMS_USERNAME).
Does not print the password. Does not create, update, or cancel reservations.
Nanofab is reached directly (no VPN/proxy).
"""

import json
import os
import re
import sys
from datetime import date, timedelta


def main():
    from lims_accounts import credentials_from_env
    from lims_sites import get_site
    from fudan_lims import FudanLIMSClient

    username, password = credentials_from_env('nanofab')
    if not username or not password:
        print('Set LIMS_USERNAME (or LIMS_NANOFAB_USERNAME) and LIMS_NANOFAB_PASSWORD first. Password is read from the environment and never printed.', file=sys.stderr)
        return 2

    site = get_site('nanofab')
    print('site', site.key)
    print('base_url', site.base_url)
    print('proxy', site.proxy or '(none)')
    print('use_proxy', site.use_proxy)
    print('username', username)

    client = FudanLIMSClient(site='nanofab', account=username)
    ok, message = client.login(username, password)
    print('login_ok', ok)
    print('login_message', message)
    if not ok:
        return 1

    code, page = client._get('!equipments')
    user_id = client._own_user_id(page) or ''
    user_name = ''
    match = re.search(r'sidebar_current_user.*?<span class="name"><a[^>]*>(.*?)</a>', page or '', re.S)
    if match:
        user_name = match.group(1).strip()
    print('user_name', user_name)
    print('user_id', user_id)

    reservations, res_message = client.get_my_reservations()
    if reservations is None:
        print('reservations_ok', False)
        print('reservations_message', res_message)
        return 1
    rows = reservations.get('reservations') or []
    print('reservations_ok', True)
    print('reservations_user_id', reservations.get('user_id'))
    print('reservations_count', reservations.get('count', len(rows)))
    print('reservations_scope', reservations.get('scope'))
    summary = []
    for row in rows[:10]:
        summary.append({
            'equipment': row.get('equipment') or row.get('name') or row.get('equipment_name'),
            'equipment_id': row.get('equipment_id'),
            'component_id': row.get('component_id'),
            'start_time': row.get('start_time'),
            'end_time': row.get('end_time'),
            'can_edit': row.get('can_edit'),
        })
    print('reservations_sample', json.dumps(summary, ensure_ascii=False))

    candidates = []
    for keyword in ('激光直写', '电子束曝光'):
        results, search_message = client.search_equipments(keyword)
        if results is None:
            print('search_ok', False)
            print('search_keyword', keyword)
            print('search_message', search_message)
            return 1
        print('search_ok', True)
        print('search_keyword', keyword)
        print('search_count', len(results))
        print('search_results', json.dumps(results, ensure_ascii=False))
        for item in results:
            candidates.append((keyword, item))

    if not candidates:
        print('schedule_skipped', 'no equipment id from search')
        return 0

    # Prefer the exposure/process tool over a coater, and skip missing calendars.
    candidates.sort(key=lambda pair: (1 if '匀胶' in (pair[1].get('name') or '') else 0))
    start = date.today()
    end = start + timedelta(days=7)
    last_error = None
    for keyword, equipment in candidates:
        equipment_id = equipment['id']
        schedule, sched_message = client.get_equipment_schedule(
            equipment_id,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
        )
        if schedule is None:
            print('schedule_skip', equipment_id, equipment.get('name'), sched_message)
            last_error = sched_message
            continue
        print('schedule_ok', True)
        print('schedule_keyword', keyword)
        print('schedule_equipment_id', equipment_id)
        print('schedule_equipment_name', equipment.get('name'))
        print('schedule_range', start.isoformat(), end.isoformat())
        if isinstance(schedule, dict):
            entries = schedule.get('reservations') or schedule.get('entries') or schedule.get('items') or schedule
            print('schedule_type', 'dict', 'keys', sorted(schedule.keys()))
        else:
            entries = schedule
            print('schedule_type', type(schedule).__name__)
        if isinstance(entries, list):
            print('schedule_count', len(entries))
            print('schedule_sample', json.dumps(entries[:5], ensure_ascii=False, default=str))
        else:
            print('schedule_raw_preview', json.dumps(schedule, ensure_ascii=False, default=str)[:1500])
        return 0
    print('schedule_ok', False)
    print('schedule_message', last_error)
    return 1


if __name__ == '__main__':
    sys.exit(main())
