#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only polymer LIMS check: login, search, my reservations, one 7-day schedule.

Requires LIMS_USERNAME and LIMS_PASSWORD in the environment. Does not print the
password. Does not create, update, or cancel reservations.

Optional:
  LIMS_POLYMER_BASE_URL  default http://10.158.166.2/lims
  LIMS_POLYMER_PROXY     default http://127.0.0.1:1056
  LIMS_SEARCH_KEYWORD    default 激光直写 (empty string searches the form as-is)
"""

import json
import os
import sys
from datetime import date, timedelta


def main():
    username = os.environ.get('LIMS_USERNAME', '').strip()
    password = os.environ.get('LIMS_PASSWORD', '').strip()
    if not username or not password:
        print('Set LIMS_USERNAME and LIMS_PASSWORD first. Password is read from the environment and never printed.', file=sys.stderr)
        return 2

    # Import after env so site config (base URL / proxy) is applied.
    from lims_sites import get_site
    from fudan_lims import FudanLIMSClient

    site = get_site('polymer')
    print('site', site.key)
    print('base_url', site.base_url)
    print('proxy', site.proxy or '(none)')
    print('username', username)

    client = FudanLIMSClient(site='polymer', account=username)
    ok, message = client.login(username, password)
    print('login_ok', ok)
    print('login_message', message)
    if not ok:
        return 1

    keyword = os.environ.get('LIMS_SEARCH_KEYWORD', '激光直写')
    results, search_message = client.search_equipments(keyword)
    if results is None:
        print('search_ok', False)
        print('search_message', search_message)
        return 1
    print('search_ok', True)
    print('search_keyword', keyword)
    print('search_count', len(results))
    print('search_sample', json.dumps(results[:8], ensure_ascii=False))

    reservations, res_message = client.get_my_reservations()
    if reservations is None:
        print('reservations_ok', False)
        print('reservations_message', res_message)
        return 1
    if isinstance(reservations, dict) and 'reservations' in reservations:
        rows = reservations.get('reservations') or []
        print('reservations_ok', True)
        print('reservations_user_id', reservations.get('user_id'))
        print('reservations_count', reservations.get('count', len(rows)))
        print('reservations_scope', reservations.get('scope'))
    else:
        rows = reservations if isinstance(reservations, list) else []
        print('reservations_ok', True)
        print('reservations_count', len(rows))
    # Avoid dumping large raw pages; keep a short summary.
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

    if not results:
        print('schedule_skipped', 'no equipment id from search')
        return 0

    equipment_id = results[0]['id']
    start = date.today()
    end = start + timedelta(days=7)
    schedule, sched_message = client.get_equipment_schedule(
        equipment_id,
        start_date=start.isoformat(),
        end_date=end.isoformat(),
    )
    if schedule is None:
        print('schedule_ok', False)
        print('schedule_message', sched_message)
        return 1
    print('schedule_ok', True)
    print('schedule_equipment_id', equipment_id)
    print('schedule_equipment_name', results[0].get('name'))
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


if __name__ == '__main__':
    sys.exit(main())
