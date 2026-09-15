"""Personal reservation operations using the platform's own edit form."""
import json
import re
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, parse_qsl, urlencode

ORIGIN = 'https://nanofab.fudan.edu.cn'
BASE = ORIGIN + '/lims/'
CHINA = timezone(timedelta(hours=8))
AJAX = {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'}


class Element:
    def __init__(self, tag='', attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []

    def find(self, tag=None, cls=None):
        for child in self.children:
            if isinstance(child, Element):
                if (tag is None or child.tag == tag) and (cls is None or cls in child.attrs.get('class', '').split()):
                    yield child
                yield from child.find(tag, cls)

    def text(self):
        return ' '.join(c.text() if isinstance(c, Element) else c for c in self.children).strip()


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Element()
        self.stack = [self.root]
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = Element(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in {'input', 'img', 'br', 'hr', 'meta', 'link', 'area', 'source', 'wbr', 'embed', 'col', 'base', 'param'}:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def local_time(value):
    return datetime.fromtimestamp(int(value), CHINA).strftime('%Y-%m-%d %H:%M:%S')


class ReservationManagement:
    @staticmethod
    def _own_user_id(page):
        root = Document(page).root
        for node in root.find(cls='sidebar_current_user'):
            for link in node.find('a'):
                match = re.search(r'!people/profile/index\.(\d+)(?:$|[.?])', link.attrs.get('href', ''))
                if match:
                    return match.group(1)
        return None

    @staticmethod
    def _parse_personal_page(page, user_id, base_url=BASE.rstrip('/')):
        root = Document(page).root
        rows = []
        if not list(root.find(cls='calendar_list')):
            if '没有仪器预约记录' in page or '没有预约记录' in page:
                return root, []
            raise ValueError('个人预约页结构无法识别，不能判断是否为空')
        date_label = ''
        for card in root.find():
            classes = card.attrs.get('class', '').split()
            if 'date_sep' in classes:
                date_label = card.text().strip()
            if 'component' not in classes:
                continue
            equipment_links = [(a, re.search(r'!equipments/equipment/index\.(\d+)', a.attrs.get('href', ''))) for a in card.find('a')]
            equipment_links = [(a, m) for a, m in equipment_links if m]
            if not equipment_links:
                raise ValueError('预约条目缺少设备信息')
            link, match = next(((a, m) for a, m in equipment_links if a.text()), equipment_links[0])
            action = next((a for a in card.find('a') if a.attrs.get('q-object') == 'edit_component'), None)
            row = {'component_id': None, 'equipment_id': int(match.group(1)), 'equipment_name': link.text(),
                   'user_id': user_id, 'start_time': None, 'end_time': None,
                   'display_text': ' '.join(card.text().split()), 'can_edit': action is not None,
                   'status': '列于我的当前预约', 'date_label': date_label,
                   'can_cancel': None if action is not None else False}
            if action is None:
                # Some deployments omit the edit link for non-editable bookings.
                # Still return their displayed time, without inventing an ID.
                relative_days = {'今天': 0, '明天': 1, '昨天': -1}
                date = None
                if date_label in relative_days:
                    date = (datetime.now(CHINA) + timedelta(days=relative_days[date_label])).date()
                elif re.fullmatch(r'\d{4}[/\-]\d{2}[/\-]\d{2}', date_label):
                    date = datetime.strptime(date_label.replace('/', '-'), '%Y-%m-%d').date()
                paragraph = next(card.find('p'), None)
                match_time = re.fullmatch(r'(\d{2}:\d{2}(?::\d{2})?)\s*-\s*(\d{2}:\d{2}(?::\d{2})?)', paragraph.text().strip() if paragraph else '')
                if date and match_time:
                    start = datetime.fromisoformat(f'{date} {match_time.group(1)}')
                    end = datetime.fromisoformat(f'{date} {match_time.group(2)}')
                    if end < start:
                        end += timedelta(days=1)
                    row.update(start_time=start.strftime('%Y-%m-%d %H:%M:%S'), end_time=end.strftime('%Y-%m-%d %H:%M:%S'))
            if action is not None:
                target = urlsplit(urljoin(base_url + '/', action.attrs.get('q-src', '')))
                if target.netloc != urlsplit(base_url).netloc or target.path != urlsplit(base_url).path + '/!calendars/calendar' or target.query:
                    raise ValueError('预约操作地址不符合已支持的接口')
                data = dict(parse_qsl(action.attrs.get('q-static', '')))
                for key in ('id', 'calendar_id', 'dtstart', 'dtend'):
                    if not data.get(key, '').isdigit():
                        raise ValueError('预约条目缺少有效标识或时间')
                if action.attrs.get('q-event') != 'click':
                    raise ValueError('预约编辑事件无法识别')
                row.update(component_id=data['id'], calendar_id=data['calendar_id'],
                           start_time=local_time(data['dtstart']), end_time=local_time(data['dtend']),
                           _edit_data=data)
            rows.append(row)
        return root, rows

    def _read_my_reservations(self):
        code, page = self._get('!equipments')
        user_id = self._own_user_id(page) if code == 200 and 'login_form' not in page else None
        if not user_id:
            return None, '无法确认当前登录人，未读取或操作预约'
        path = f'!people/profile/index.{user_id}.eq_reserv'
        pending, visited, rows, ids = [path], set(), [], set()
        try:
            while pending:
                current = pending.pop(0)
                if current in visited:
                    continue
                if len(visited) >= 100:
                    return None, '个人预约分页过多，未能完整读取'
                visited.add(current)
                code, page = self._get(current)
                if code != 200 or self._own_user_id(page) != user_id or 'login_form' in page:
                    return None, '个人预约读取失败或登录身份变化'
                root, entries = self._parse_personal_page(page, user_id, self.base_url)
                for entry in entries:
                    key = entry['component_id']
                    if key is None or key not in ids:
                        rows.append(entry)
                        ids.add(key)
                for a in root.find('a'):
                    url = urlsplit(urljoin(self.base_url + '/', a.attrs.get('href', '')))
                    if url.netloc == urlsplit(self.base_url).netloc and url.path == urlsplit(self.base_url).path + '/' + path and url.query:
                        query = dict(parse_qsl(url.query))
                        if set(query) <= {'st', 'page'} and query and all(v.isdigit() for v in query.values()):
                            candidate = path + '?' + urlencode(query)
                            if candidate not in visited:
                                pending.append(candidate)
            return {'user_id': user_id, 'reservations': rows}, 'OK'
        except (ValueError, OverflowError, OSError):
            return None, '个人预约页结构或时间无法识别，未返回不完整结果'

    def get_my_reservations(self, equipment_id=None, start_date=None, end_date=None):
        start = self._coerce_date(start_date, 'start_date') if start_date else None
        end = self._coerce_date(end_date, 'end_date') if end_date else None
        if start and end and end < start:
            return None, '结束日期不能早于开始日期'
        result, message = self._read_my_reservations()
        if result is None:
            return None, message
        rows = []
        for row in result['reservations']:
            if equipment_id is not None and row['equipment_id'] != int(equipment_id):
                continue
            if (start or end) and row['start_time'] is None:
                return None, '存在时间无法解析的条目，无法可靠执行日期筛选'
            if start and row['end_time'][:10] < start.isoformat():
                continue
            if end and row['start_time'][:10] > end.isoformat():
                continue
            rows.append({k: v for k, v in row.items() if not k.startswith('_')})
        return {'user_id': result['user_id'], 'count': len(rows), 'reservations': rows,
                'scope': '个人页显示的当前预约，不包含未在该页展示的历史记录'}, 'OK'

    def _prepare_existing_reservation(self, component_id):
        result, message = self._read_my_reservations()
        if result is None:
            return None, message
        row = next((r for r in result['reservations'] if r['component_id'] == str(component_id)), None)
        if row is None or not row['can_edit']:
            return None, '未在当前用户可编辑的预约中找到该组件，未执行操作'
        payload = dict(row['_edit_data'], _ajax='1', _object='edit_component', _event='click')
        code, raw = self._post('!calendars/calendar', payload, headers=AJAX)
        try:
            response = json.loads(raw) if code == 200 else {}
            form_html = response.get('dialog', {}).get('data', '')
            if 'object:component_form' not in form_html:
                return None, '平台未返回可编辑预约表单'
            values = self._extract_form_values(form_html)
            form_root = Document(form_html).root
            names = [n.attrs['name'] for n in form_root.find() if n.tag in ('input', 'select', 'textarea')
                     and n.attrs.get('name') and n.attrs.get('type') not in ('submit', 'button')]
            if len(names) != len(set(names)) or any(n.tag == 'select' and 'multiple' in n.attrs for n in form_root.find()):
                return None, '该预约包含尚未支持的多值表单字段，未执行修改或取消'
            if values.get('component_id') != str(component_id) or values.get('calendar_id') != row['calendar_id']:
                return None, '编辑表单与目标预约不匹配'
            buttons = {n.attrs.get('name') for n in Document(form_html).root.find('input')
                       if n.attrs.get('type') == 'submit' and 'disabled' not in n.attrs}
            return {'row': row, 'values': values, 'buttons': buttons}, 'OK'
        except (TypeError, ValueError, AttributeError):
            return None, '编辑表单返回格式无效'

    @staticmethod
    def _management_response(code, raw):
        if code != 200:
            raise ValueError('预约操作网络异常，结果待核实，请先查询再重试')
        try:
            data = json.loads(raw)
        except ValueError:
            raise ValueError('预约操作响应无法解析，结果待核实') from None
        if not isinstance(data, dict):
            raise ValueError('预约操作回执无效，结果待核实')
        script = str(data.get('script', ''))
        if re.search(r'(?:Q\.)?alert\s*\(', script):
            raise ValueError('平台拒绝该预约操作，请检查取消/修改规则')
        return data

    def update_reservation(self, component_id, start_time=None, end_time=None, notes=None, dry_run=False):
        if start_time is None and end_time is None and notes is None:
            return None, '至少提供开始时间、结束时间或备注之一'
        prepared, message = self._prepare_existing_reservation(component_id)
        if prepared is None:
            return None, message
        row, values = prepared['row'], prepared['values']
        if 'save' not in prepared['buttons']:
            return None, '平台未允许保存该预约'
        try:
            for value in (start_time, end_time):
                if value is not None and not re.fullmatch(r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?', value):
                    return None, '时间格式应为 YYYY-MM-DD HH:MM[:SS]，使用中国标准时间'
            begin = datetime.fromisoformat(start_time or local_time(values['dtstart'])).replace(tzinfo=CHINA)
            end = datetime.fromisoformat(end_time or local_time(values['dtend'])).replace(tzinfo=CHINA)
            if begin >= end:
                return None, '结束时间必须晚于开始时间'
            context, message = self._get_calendar_context(row['equipment_id'])
            if context is None:
                return None, message
            entries, message = self._get_calendar_components(context, begin.replace(tzinfo=None), end.replace(tzinfo=None))
            if entries is None:
                return None, message
            if any(r['id'] != str(component_id) for r in entries):
                return None, '修改后的时间与其他预约冲突'
            wanted_notes = values.get('description', '') if notes is None else notes
            preview = {'component_id': str(component_id), 'equipment_id': row['equipment_id'],
                       'start_time': begin.strftime('%Y-%m-%d %H:%M:%S'), 'end_time': end.strftime('%Y-%m-%d %H:%M:%S'),
                       'notes': wanted_notes, 'dry_run': dry_run}
            if dry_run:
                return preview, '修改预检通过，未保存'
            payload = dict(values, _ajax='1', _object='component_form', _event='submit', submit='save',
                           dtstart=str(int(begin.timestamp())), dtend=str(int(end.timestamp())), description=wanted_notes,
                           cal_week_rel=row['_edit_data'].get('cal_week_rel', '1'))
            response = self._management_response(*self._post('!calendars/calendar', payload, headers=AJAX))
            dialog = response.get('dialog')
            script = str(response.get('script', '')) + (dialog.get('data', '') if isinstance(dialog, dict) else '')
            if 'yiqikong-reserv' in script:
                queued, message = self._parse_socket_reservation_script(script)
                if queued is None or str(queued['form'].get('component_id')) != str(component_id) or str(queued['form'].get('currentUserId')) != row['user_id']:
                    return None, '修改队列的组件或用户与目标不一致，未发送队列事件'
                reply, message = self._run_socket_reservation(script, row['equipment_id'], AJAX,
                    form_overrides={'cal_week_rel': payload['cal_week_rel']})
                if reply is None:
                    return None, message
            elif isinstance(dialog, dict):
                return None, '平台返回表单校验信息，修改未确认'
            actual, message = self._prepare_existing_reservation(component_id)
            if actual is None:
                return None, '修改后无法读回目标预约，结果待核实'
            current = actual['values']
            if (int(current['dtstart']), int(current['dtend']), current.get('description', '')) != (
                    int(begin.timestamp()), int(end.timestamp()), wanted_notes):
                return None, '修改后读回的字段不一致，结果待核实'
            return dict(preview, verified=True), '预约修改已读回确认'
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            return None, str(exc)

    def cancel_reservation(self, component_id, dry_run=False):
        prepared, message = self._prepare_existing_reservation(component_id)
        if prepared is None:
            return None, message
        if 'delete' not in prepared['buttons']:
            return None, '平台未允许删除该预约'
        row = prepared['row']
        preview = {k: v for k, v in row.items() if not k.startswith('_')}
        preview.update(dry_run=dry_run, action='cancel')
        preview['can_cancel'] = True
        if dry_run:
            return preview, '取消预检通过，未提交删除或确认请求'
        payload = dict(prepared['values'], _ajax='1', _object='component_form', _event='submit', submit='delete',
                       cal_week_rel=row['_edit_data'].get('cal_week_rel', '1'))
        try:
            response = self._management_response(*self._post('!calendars/calendar', payload, headers=AJAX))
            script = str(response.get('script', ''))
            confirmation = re.fullmatch(r'\s*Q\.retrigger\(\{(confirm[0-9a-f]{32}):confirm\("(?:\\.|[^"\\])*"\)\}\);?\s*', script)
            if confirmation:
                # Exactly one platform confirmation round-trip; never evaluate JS.
                payload[confirmation.group(1)] = 'true'
                response = self._management_response(*self._post('!calendars/calendar', payload, headers=AJAX))
            elif 'confirm' in script or 'retrigger' in script:
                return None, '取消确认格式无法识别，未继续确认'
            current, message = self._read_my_reservations()
            if current is None or current['user_id'] != row['user_id']:
                return None, '取消后无法读取预约列表，结果待核实'
            if any(r['component_id'] == str(component_id) for r in current['reservations']):
                return None, '目标仍在预约列表，取消未确认'
            context, message = self._get_calendar_context(row['equipment_id'])
            if context is None:
                return None, '取消后无法读取设备日历，结果待核实'
            entries, message = self._get_calendar_components(context, datetime.fromisoformat(row['start_time']), datetime.fromisoformat(row['end_time']))
            if entries is None or any(r['id'] == str(component_id) for r in entries):
                return None, '目标日历组件的删除尚未确认'
            return dict(preview, verified=True), '预约已取消，并确认不再出现在个人预约和原时段日历中'
        except (ValueError, TypeError, KeyError) as exc:
            return None, str(exc)
