import os, sys, json, urllib.parse, time, re
from datetime import datetime
sys.path.insert(0, os.getcwd())
from fudan_lims import FudanLIMSClient
c = FudanLIMSClient(cookie_file='lims_cookie.txt')
ctx, _ = c._get_calendar_context(50)
url = ctx['calendar_path'] + '?' + urllib.parse.urlencode(ctx['params'])
h = {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json, text/javascript, */*; q=0.01'}
st = int(time.mktime(datetime(2026, 9, 15, 15).timetuple()))
ed = int(time.mktime(datetime(2026, 9, 15, 16).timetuple()))
_, raw = c._post(url, {'_ajax': '1', '_object': '', '_event': 'insert_component', 'id': '', 'dtstart': str(st), 'dtend': str(ed)}, headers=h)
form = json.loads(raw)['dialog']['data']
for m in re.finditer(r'<input[^>]+name=["']dt(?:start|end)["'][^>]*>', form):
    print(m.group(0))
