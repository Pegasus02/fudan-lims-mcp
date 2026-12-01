#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fudan University Physics Nanofabrication LIMS Client (Pure HTTP / Headless)
Target: https://nanofab.fudan.edu.cn/lims/
Author: DSH Secretary
"""

import sys
import os
import re
import json
import ssl
import time
import secrets
import tempfile
import xml.etree.ElementTree as ET
import shutil
import subprocess
import html as html_module
import urllib.request
import urllib.parse
import urllib.error
import http.cookiejar
from email.message import Message
from urllib.response import addinfourl
from io import BytesIO
from datetime import datetime, timedelta
from reservation_management import ReservationManagement
from lims_sites import get_site, pace_request, POLYMER_PUBLIC_HOSTS

BASE_URL = "https://nanofab.fudan.edu.cn/lims"
SOCKET_ORIGIN = "https://nanofab.fudan.edu.cn"

def _rewrite_public_polymer_url(url, site):
    """If an OAuth redirect still points at the public hostname, keep it on the configured base."""
    if getattr(site, 'key', None) != 'polymer' or not site.base_url:
        return url
    configured = urllib.parse.urlsplit(site.base_url)
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname not in POLYMER_PUBLIC_HOSTS:
        return url
    if parsed.hostname == configured.hostname:
        return url
    return urllib.parse.urlunsplit((
        configured.scheme or parsed.scheme, configured.netloc, parsed.path,
        parsed.query, parsed.fragment,
    ))


def _request_url(url, site=None):
    """Drop URL fragments and rewrite public polymer hosts before any request.

    HTTP proxies must never be given a request-target that contains '#'.
    urllib's ProxyHandler otherwise forwards SPA redirects such as
    /uno/#/login?... verbatim, and the proxy returns 404 Not Found.
    """
    if site is not None:
        url = _rewrite_public_polymer_url(url, site)
    parsed = urllib.parse.urlsplit(url)
    if not parsed.fragment:
        return url
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ''))


class _SiteRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, site):
        self._site = site

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(
            req, fp, code, msg, headers, _request_url(newurl, self._site)
        )


def _opener_for_site(site, cookie_jar, ssl_context):
    handlers = [
        urllib.request.HTTPCookieProcessor(cookie_jar),
        urllib.request.HTTPSHandler(context=ssl_context),
        _SiteRedirectHandler(site),
    ]
    if site.proxy:
        handlers.append(urllib.request.ProxyHandler({'http': site.proxy, 'https': site.proxy}))
    elif not site.use_proxy:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)



class FudanLIMSClient(ReservationManagement):
    def __init__(self, cookie_file=None, session_cookie=None, site="nanofab", account=None):
        self.site = get_site(site)
        self.account = account
        if cookie_file is None:
            from lims_accounts import resolve_account
            self.account_key, account_info = resolve_account(self.site.key, account)
            cookie_file = account_info.get("cookie_file") or self.site.cookie_file
        else:
            self.account_key = account or "default"
        if not os.path.isabs(cookie_file):
            cookie_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), cookie_file)
        self.cookie_file = cookie_file
        self.cj = http.cookiejar.LWPCookieJar(filename=self.cookie_file)
        
        if os.path.exists(self.cookie_file):
            try:
                self.cj.load(ignore_discard=True, ignore_expires=True)
            except Exception:
                pass

        self.ctx = ssl.create_default_context()

        self.opener = _opener_for_site(self.site, self.cj, self.ctx)
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.0.0 Safari/537.36",
            "Referer": f"{self.base_url}/"
        }

        if session_cookie:
            self.set_raw_cookie(session_cookie)

    @property
    def base_url(self):
        return getattr(self, "site", get_site("nanofab")).base_url

    @property
    def socket_origin(self):
        if getattr(self, "site", get_site("nanofab")).key == "nanofab":
            return SOCKET_ORIGIN
        parsed = urllib.parse.urlsplit(self.base_url)
        return parsed.scheme + "://" + parsed.netloc

    def _refresh_session_from_persistent_cookie(self):
        persistent_cookie = next(
            (cookie for cookie in self.cj if cookie.name == self.site.session_cookie + "_lt"),
            None,
        )
        if persistent_cookie is None:
            return False, "没有可用于刷新会话的持久登录令牌"

        fresh_jar = http.cookiejar.LWPCookieJar(filename=self.cookie_file)
        for cookie in self.cj:
            if cookie.name != self.site.session_cookie:
                fresh_jar.set_cookie(cookie)
        fresh_opener = _opener_for_site(self.site, fresh_jar, self.ctx)
        request = urllib.request.Request(
            f"{self.base_url}/!equipments",
            headers=dict(self.headers),
        )
        try:
            response = fresh_opener.open(request, timeout=15)
            code = response.getcode()
            page_html = response.read().decode("utf-8", errors="ignore")
        except urllib.error.HTTPError as exc:
            code = exc.code
            page_html = exc.read().decode("utf-8", errors="ignore")
        except (urllib.error.URLError, TimeoutError) as exc:
            return False, f"刷新登录会话失败: {exc}"

        new_session = next(
            (cookie for cookie in fresh_jar if cookie.name == self.site.session_cookie),
            None,
        )
        if code != 200 or "login_form" in page_html or new_session is None:
            return False, "持久登录令牌未能签发新的有效 Session"

        self.cj = fresh_jar
        self.opener = fresh_opener
        try:
            self.cj.save(ignore_discard=True, ignore_expires=True)
        except OSError as exc:
            return False, f"新 Session 已签发但保存失败: {exc}"
        return True, "登录 Session 已刷新"

    def set_raw_cookie(self, cookie_value):
        """设置 session_lims2_cf-lite_fudanphys Cookie 值"""
        ck = http.cookiejar.Cookie(
            version=0, name=self.site.session_cookie, value=cookie_value,
            port=None, port_specified=False, domain=urllib.parse.urlsplit(self.base_url).hostname,
            domain_specified=True, domain_initial_dot=False, path="/",
            path_specified=True, secure=self.base_url.startswith("https:"), expires=int(time.time()) + 86400 * 7,
            discard=False, comment=None, comment_url=None, rest={}, rfc2109=False
        )
        self.cj.set_cookie(ck)
        self.cj.save(ignore_discard=True, ignore_expires=True)

    def _cookie_header_for(self, url):
        request = urllib.request.Request(url)
        self.cj.add_cookie_header(request)
        return request.get_header("Cookie") or ""

    def _save_cookies(self):
        if self.cj.filename:
            self.cj.save(ignore_discard=True, ignore_expires=True)
            os.chmod(self.cj.filename, 0o600)

    def _absolute_request(self, method, url, data=None, headers=None, timeout=35):
        """Use one cookie-aware transport, including cookies set on redirects/errors."""
        pace_request(getattr(self, 'site', get_site('nanofab')))
        request_headers = dict(self.headers)
        request_headers.update(headers or {})
        body = data.encode("utf-8") if isinstance(data, str) else data
        url = _request_url(url, getattr(self, "site", None))
        request = urllib.request.Request(url, data=body, headers=request_headers, method=method)
        try:
            response = self.opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        except (urllib.error.URLError, TimeoutError):
            return 599, "网络请求失败"
        try:
            with response:
                result = response.getcode(), response.read().decode("utf-8", errors="replace")
            self._save_cookies()
            return result
        except (OSError, TimeoutError):
            return 599, "响应读取或会话保存失败"

    def _get(self, path, params=None, headers=None):
        url = f"{self.base_url}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return self._absolute_request("GET", url, headers=headers)

    def _post(self, path, data, headers=None):
        body = urllib.parse.urlencode(data).encode("utf-8") if isinstance(data, dict) else data
        return self._absolute_request("POST", f"{self.base_url}/{path.lstrip('/')}", body, headers)

    def _socket_cookie_seed(self):
        """Pass scoped cookies through stdin, never process arguments or diagnostics."""
        return [{
            "key": cookie.name, "value": cookie.value, "domain": cookie.domain.lstrip("."),
            "path": cookie.path, "secure": cookie.secure,
            "hostOnly": not cookie.domain_specified,
            "expires": cookie.expires,
            "httpOnly": cookie.has_nonstandard_attr("HttpOnly"),
        } for cookie in self.cj]

    def _import_socket_cookies(self, updates):
        for update in updates:
            url = update["url"]
            if urllib.parse.urlsplit(url).netloc != urllib.parse.urlsplit(self.socket_origin).netloc:
                raise ValueError("Socket Cookie 来源无效")
            headers = Message()
            for value in update["setCookie"]:
                headers.add_header("Set-Cookie", value)
            with addinfourl(BytesIO(), headers, url, 200) as response:
                self.cj.extract_cookies(response, urllib.request.Request(url))
        self._save_cookies()

    @staticmethod
    def _decode_engine_payload(payload):
        if not payload:
            return []
        if not payload[0].isdigit():
            return [payload]

        packets = []
        position = 0
        while position < len(payload):
            separator = payload.find(":", position)
            if separator < 0 or not payload[position:separator].isdigit():
                raise ValueError("Engine.IO payload length prefix is invalid")
            length = int(payload[position:separator])
            packet_start = separator + 1
            packet_end = packet_start + length
            if packet_end > len(payload):
                raise ValueError("Engine.IO payload is truncated")
            packets.append(payload[packet_start:packet_end])
            position = packet_end
        return packets

    @staticmethod
    def _encode_engine_payload(packets):
        return "".join(f"{len(packet)}:{packet}" for packet in packets)

    @staticmethod
    def _decode_javascript_string(value):
        return json.loads('"' + value + '"')

    @classmethod
    def _parse_socket_reservation_script(cls, script):
        emit_match = re.search(
            r"socket\.emit\(\s*['\"]yiqikong-reserv['\"]\s*,\s*\{\s*"
            r"form:\s*\"((?:\\.|[^\"\\])*)\"\s*,\s*"
            r"ticket:\s*\"((?:\\.|[^\"\\])*)\"",
            script or "",
            re.S,
        )
        user_match = re.search(r"userName:\s*'((?:\\.|[^'\\])*)'", script or "", re.S)
        path_match = re.search(r"path:\s*'([^']+)'", script or "")
        if not emit_match or not user_match:
            return None, "预约排队脚本结构无法识别"
        try:
            form_json = cls._decode_javascript_string(emit_match.group(1))
            form = json.loads(form_json)
            ticket = cls._decode_javascript_string(emit_match.group(2))
            user_name = user_match.group(1).replace(r"\'", "'")
        except (TypeError, ValueError, json.JSONDecodeError):
            return None, "预约排队脚本中的票据或表单无法解析"
        if not isinstance(form, dict):
            return None, "预约排队脚本中的表单结构无效"
        required = ("currentUserId", "ticketId", "uuid")
        missing = [key for key in required if not form.get(key)]
        if missing:
            return None, f"预约排队表单缺少字段: {', '.join(missing)}"
        # Parse the actual connection query, not inferred values from the event form.
        query_match = re.search(r"\bquery\s*:\s*\{([^{}]*)\}", script or "", re.S)
        if not query_match:
            return None, "预约脚本缺少连接查询参数"
        query = {}
        field_pattern = r"""([A-Za-z_$][\w$]*)\s*:\s*('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")\s*,?\s*"""
        query_source = query_match.group(1).strip()
        position = 0
        try:
            for field in re.finditer(field_pattern, query_source):
                if field.start() != position or field.group(1) in query:
                    raise ValueError("unrecognized query")
                literal = field.group(2)
                if literal.startswith("'"):
                    inner = literal[1:-1].replace(r"\'", "'").replace('"', r'\"')
                    value = cls._decode_javascript_string(inner)
                else:
                    value = json.loads(literal)
                query[field.group(1)] = value
                position = field.end()
            if position != len(query_source) or not all(query.get(key) for key in ("userId", "userName", "ticket", "ticketId")):
                raise ValueError("incomplete query")
        except ValueError:
            return None, "预约连接参数无法安全解析"
        return {
            "query": query,
            "path": path_match.group(1) if path_match else "/socket.iov2",
            "user_name": user_name,
            "ticket": ticket,
            "form": form,
            "form_json": form_json,
        }, "OK"

    def _exchange_socket_event(self, socket_data, form_json, equipment_id):
        node = shutil.which("node")
        if not node:
            return None, "预约需要 Node.js 和 npm ci 安装的 Socket.IO 依赖"
        bridge = os.path.join(os.path.dirname(os.path.abspath(__file__)), "socket_bridge.cjs")
        request = {
            "origin": self.socket_origin, "path": socket_data["path"],
            "query": socket_data["query"],
            "form": form_json, "ticket": socket_data["ticket"],
            "cookies": self._socket_cookie_seed(),
            "headers": {
                "User-Agent": self.headers["User-Agent"], "Origin": self.socket_origin,
                "Referer": f"{self.base_url}/!equipments/equipment/index.{equipment_id}.reserv",
            },
        }
        if getattr(self.site, "proxy", None):
            request["proxy"] = self.site.proxy
        self._last_socket_transport = "socket.io-client/polling"
        self._last_socket_upgrade_error = None
        try:
            completed = subprocess.run(
                [node, bridge], input=json.dumps(request).encode("utf-8"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=65,
            )
            if completed.returncode:
                return None, "Socket.IO 运行失败，请检查 Node.js 并执行 npm ci；请先核对排期再重试"
            result = json.loads(completed.stdout)
            self._import_socket_cookies(result.get("cookies", []))
            self._last_socket_trace = result.get("trace", [])
            if result.get("error"):
                return None, result["error"]
            return result.get("reply"), "OK"
        except subprocess.TimeoutExpired:
            return None, "Socket.IO 超时，预约结果待核实，请先查询排期再重试"
        except (OSError, ValueError, TypeError, KeyError):
            return None, "Socket.IO 回执或会话保存异常，预约结果待核实，请先查询排期再重试"

    def _run_socket_reservation(self, script, equipment_id, ajax_headers, form_overrides=None):
        socket_data, message = self._parse_socket_reservation_script(script)
        if socket_data is None:
            return None, message
        form = dict(socket_data["form"])
        overrides = {key: value for key, value in (form_overrides or {}).items() if value is not None}
        form = {**overrides, **form}
        form.update(overrides)
        form_json = json.dumps(form, ensure_ascii=True, separators=(",", ":"))
        reply, message = self._exchange_socket_event(socket_data, form_json, equipment_id)
        if not isinstance(reply, dict):
            return None, message
        if reply.get("uuid") and reply["uuid"] != form["uuid"]:
            return None, "收到其他预约的回执，当前预约结果待核实"
        if not reply.get("success"):
            error_message = str(reply.get("error_msg") or "预约服务器拒绝请求")
            self._post("!calendars/calendar", {
                "_ajax": "1", "_object": "reservComponentFailed", "_event": "click",
                "errorMsg": error_message, "uuid": str(form["uuid"]),
                "parentId": str(equipment_id), "parentName": "equipment",
            }, headers=ajax_headers)
            return None, error_message
        refresh_data = dict(reply)
        refresh_data.update({
            "_ajax": "1", "_object": "refreshComponent", "_event": "click", "form": form_json,
        })
        code, response = self._post("!calendars/calendar", refresh_data, headers=ajax_headers)
        if not 200 <= code < 300:
            return None, f"队列已受理，但预约确认失败 (HTTP {code})；请先核对排期"
        try:
            payload = json.loads(response)
        except (TypeError, ValueError):
            return None, "队列已受理，但预约确认返回无效响应；请先核对排期"
        if not isinstance(payload, dict):
            return None, "队列已受理，但预约确认格式无效；请先核对排期"
        alert = re.search(r"""(?:Q\.)?alert\(["'](.*?)["']\)""", str(payload.get("script", "")), re.S)
        if alert:
            return None, alert.group(1)
        return reply, "OK"

    def login(self, username, password):
        """登录系统并持久化会话"""
        code, html = self._get("login")
        if code != 200:
            return False, '登录页访问失败，未发送账号密码'
        if self.site.key == 'polymer':
            from uno_auth import login_uno
            return login_uno(self, username, password, html)
        vt_match = re.search(r'name="verify_token"\s+value="([^"]+)"', html)
        if not vt_match:
            return False, "未能提取到 verify_token 防伪令牌"

        post_data = {
            "token": username,
            "token_backend": "database",
            "password": password,
            "verify_token": vt_match.group(1),
            "submit": "登录",
            "persist": "on"
        }
        code, post_html = self._post("login", post_data)
        if code == 401:
            err = re.findall(r'<div class="message message_[^"]+">(.*?)</div>', post_html, re.S)
            msg = re.sub(r'<[^>]+>', '', err[0]).strip() if err else "账号或密码错误"
            return False, f"登录失败: {msg}"

        if "logout" in post_html or "登出" in post_html:
            self.cj.save(ignore_discard=True, ignore_expires=True)
            return True, "登录成功"

        return False, "登录未确认，请检查网络或账号"

    def check_logged_in(self):
        code, html = self._get("!equipments")
        return 200 <= code < 300 and "login_form" not in html and ("logout" in html or "登出" in html)

    @staticmethod
    def _clean_html_text(fragment):
        text = re.sub(r'<[^>]+>', ' ', fragment or '')
        text = html_module.unescape(text)
        return re.sub(r'\s+', ' ', text).strip()

    @staticmethod
    def _parse_reservation_range(time_range):
        match = re.match(
            r'(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2})\s*-\s*(\d{2}:\d{2}:\d{2})',
            time_range or ''
        )
        if not match:
            return None

        start = datetime.strptime(match.group(1), '%Y/%m/%d %H:%M:%S')
        end = datetime.strptime(
            f"{match.group(1).split()[0]} {match.group(2)}",
            '%Y/%m/%d %H:%M:%S'
        )
        if end <= start:
            end += timedelta(days=1)
        return start, end

    @staticmethod
    def _coerce_date(value, field_name):
        if value is None:
            return None
        if isinstance(value, datetime):
            return value.date()
        if hasattr(value, 'year') and hasattr(value, 'month') and hasattr(value, 'day'):
            return value
        if isinstance(value, str):
            try:
                return datetime.strptime(value, '%Y-%m-%d').date()
            except ValueError:
                pass
        raise ValueError(f"{field_name} 必须是 YYYY-MM-DD 格式")

    def _get_calendar_context(self, equipment_id):
        reserv_path = f"!equipments/equipment/index.{equipment_id}.reserv"
        code, page_html = self._get(reserv_path)
        if code == 401 or "login_form" in page_html:
            return None, "未登录，无法访问设备预约页面"
        if code < 200 or code >= 300:
            return None, f"设备预约页面请求失败 (HTTP {code})"

        match = re.search(r'!calendars/calendar/(\d+)\?([^"\']+)', page_html)
        if not match:
            return None, f"未在设备页面中找到关联的日历组件 (equipment_id: {equipment_id})"

        calendar_id = match.group(1)
        raw_query = html_module.unescape(match.group(2))
        params = dict(urllib.parse.parse_qsl(raw_query))
        params["calendar_id"] = calendar_id
        params["equipment_id"] = str(equipment_id)

        # The calendar widget generates a per-view DOM id (for example
        # `#calweek_...`).  It is submitted back as `cal_week_rel` and is
        # retained in the queued Socket.IO form.  It is not present in the
        # equipment-page link, so obtain it from the calendar view itself.
        calendar_path = f"!calendars/calendar/{calendar_id}"
        # The .list schedule read persists the selected view in the session.
        # Explicitly load .week; the bare URL may otherwise render a list.
        calendar_code, calendar_html = self._get(calendar_path + ".week", params=params)
        week_match = re.search(r'<table\b[^>]*\bid=["\'](calweek_[A-Za-z0-9_]+)["\']', calendar_html)
        if calendar_code == 200 and not week_match:
            # This deployment can apply the view selection only to the next render.
            calendar_code, calendar_html = self._get(calendar_path, params=params)
            week_match = re.search(r'<table\b[^>]*\bid=["\'](calweek_[A-Za-z0-9_]+)["\']', calendar_html)
        if calendar_code != 200 or not week_match:
            return None, f"无法加载预约周视图，未建立有效日历上下文 (HTTP {calendar_code})"
        params["cal_week_rel"] = f"#{week_match.group(1)}"
        return {
            "calendar_id": calendar_id,
            "calendar_path": calendar_path,
            "params": params,
        }, "OK"

    @staticmethod
    def _extract_form_values(form_html):
        values = {}
        for tag in re.findall(r'<input\b[^>]*>', form_html or '', re.I):
            if re.search(r'\sdisabled(?:\s|=|/?>)', tag, re.I):
                continue
            name_match = re.search(r'\bname=["\']([^"\']+)["\']', tag, re.I)
            if not name_match:
                continue
            type_match = re.search(r'\btype=["\']([^"\']+)["\']', tag, re.I)
            if type_match and type_match.group(1).lower() in ("submit", "button", "image", "file"):
                continue
            if type_match and type_match.group(1).lower() in ("checkbox", "radio") and not re.search(r'\schecked(?:\s|=|/?>)', tag, re.I):
                continue
            value_match = re.search(r'\bvalue=["\']([^"\']*)["\']', tag, re.I)
            values[name_match.group(1)] = html_module.unescape(value_match.group(1) if value_match else "")

        for area in re.finditer(r'<textarea\b[^>]*\bname=["\']([^"\']+)["\'][^>]*>(.*?)</textarea>', form_html or '', re.I | re.S):
            values[area.group(1)] = html_module.unescape(area.group(2))

        for select_match in re.finditer(
            r'<select\b[^>]*\bname=["\']([^"\']+)["\'][^>]*>(.*?)</select>',
            form_html or '',
            re.I | re.S
        ):
            option_attrs = re.findall(r'<option\b([^>]*)>', select_match.group(2), re.I | re.S)
            option_values = []
            selected_value = None
            for attrs in option_attrs:
                value_match = re.search(r'\bvalue=["\']([^"\']*)["\']', attrs, re.I)
                value = html_module.unescape(value_match.group(1) if value_match else "")
                option_values.append(value)
                if re.search(r'\bselected\b', attrs, re.I):
                    selected_value = value
            if selected_value is None:
                selected_value = option_values[0] if option_values else ""
            values[select_match.group(1)] = selected_value
        return values

    def _get_calendar_components(self, context, start_dt, end_dt):
        calendar_url = context["calendar_path"] + "?" + urllib.parse.urlencode(context["params"])
        ajax_headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }
        request_data = {
            "_ajax": "1",
            "_object": "week_components",
            "_event": "get",
            "dtstart": str(int(time.mktime(start_dt.timetuple()))),
            "dtend": str(int(time.mktime(end_dt.timetuple()))),
            "calendar": context["calendar_id"],
            "start": "0",
            "step": "200",
        }
        code, response = self._post(calendar_url, request_data, headers=ajax_headers)
        if code < 200 or code >= 300:
            return None, f"日历组件请求失败 (HTTP {code})"
        try:
            payload = json.loads(response)
        except (TypeError, ValueError):
            return None, "日历组件未返回有效 JSON"
        if not isinstance(payload, dict) or not isinstance(payload.get("components", []), list):
            return None, "日历组件响应结构无效"

        reservations = []
        for component in payload.get("components", []):
            if str(component.get("id", "")) in ("", "0"):
                continue
            try:
                component_start = datetime.fromtimestamp(int(component["dtStart"]))
                component_end = datetime.fromtimestamp(int(component["dtEnd"]))
            except (KeyError, TypeError, ValueError, OSError):
                continue
            if max(start_dt, component_start) >= min(end_dt, component_end):
                continue

            content = component.get("content", "")
            user_match = re.search(r'!people/profile/index\.(\d+)[^>]*>([^<]+)</a>', content)
            user = self._clean_html_text(user_match.group(2)) if user_match else ""
            user = re.sub(r'-\d{6,}$', '', user).strip()
            reservations.append({
                "id": str(component.get("id", "")),
                "user_id": user_match.group(1) if user_match else "",
                "date_label": component_start.strftime("%m/%d"),
                "user": user,
                "time": (
                    component_start.strftime("%Y/%m/%d %H:%M:%S")
                    + " - "
                    + component_end.strftime("%H:%M:%S")
                ),
                "status": "已预约",
                "notes": "",
            })
        return reservations, "OK"

    def search_equipments(self, keyword=""):
        """搜索仪器列表"""
        pending_offsets = [0]
        visited_offsets = set()
        equipment_names = {}

        while pending_offsets and len(visited_offsets) < 100:
            offset = pending_offsets.pop(0)
            if offset in visited_offsets:
                continue
            visited_offsets.add(offset)

            params = {"st": offset} if offset else None
            if getattr(self, 'site', get_site('nanofab')).key == 'polymer' and offset == 0:
                # Use this deployment's observed search form instead of fetching
                # every equipment page for each keyword (which triggers HTTP 429).
                code, page_html = self._post("!equipments/index", {'name': keyword, 'search': '搜索'})
            else:
                if getattr(self, 'site', get_site('nanofab')).key == 'polymer':
                    time.sleep(0.4)
                code, page_html = self._get("!equipments/index", params=params)
            if code == 401 or "login_form" in page_html:
                return None, "未登录或登录已过期，请先提供凭证登录"
            if code < 200 or code >= 300:
                return None, f"设备列表请求失败 (HTTP {code})"

            for match in re.finditer(
                r'href=["\'][^"\']*!equipments/equipment/index\.(\d+)["\'][^>]*>(.*?)</a>',
                page_html,
                re.I | re.S
            ):
                equipment_id = int(match.group(1))
                name = self._clean_html_text(match.group(2))
                if not name:
                    continue
                previous = equipment_names.get(equipment_id, "")
                if len(name) > len(previous):
                    equipment_names[equipment_id] = name

            for href in re.findall(r'href=["\']([^"\']+)["\']', page_html, re.I):
                href = html_module.unescape(href)
                if "!equipments/index" not in href or "?" not in href:
                    continue
                query = urllib.parse.urlsplit(href).query
                try:
                    next_offset = int(dict(urllib.parse.parse_qsl(query)).get("st", "0"))
                except ValueError:
                    continue
                if next_offset >= 0 and next_offset not in visited_offsets and next_offset not in pending_offsets:
                    pending_offsets.append(next_offset)

        normalized_keyword = keyword.casefold()
        results = [
            {"id": equipment_id, "name": name}
            for equipment_id, name in equipment_names.items()
            if not normalized_keyword or normalized_keyword in name.casefold()
        ]
        return results, "OK"

    def get_equipment_schedule(self, equipment_id, start_date=None, end_date=None):
        """
        获取指定仪器的预约排期日程
        """
        context, message = self._get_calendar_context(equipment_id)
        if context is None:
            return None, message
        calendar_id = context["calendar_id"]
        params = dict(context["params"])

        # 2. 计算时间戳范围
        today = datetime.now().date()
        try:
            start_date = self._coerce_date(start_date, "start_date") or today
            end_date = self._coerce_date(end_date, "end_date") or (start_date + timedelta(days=6))
        except ValueError as exc:
            return None, str(exc)
        if end_date < start_date:
            return None, "end_date 不能早于 start_date"

        st_ts = int(time.mktime(datetime(start_date.year, start_date.month, start_date.day, 0, 0, 0).timetuple()))
        ed_ts = int(time.mktime(datetime(end_date.year, end_date.month, end_date.day, 23, 59, 59).timetuple()))

        params["st"] = str(st_ts)
        params["ed"] = str(ed_ts)

        # 3. 请求列表视图
        list_path = f"!calendars/calendar/{calendar_id}.list"
        code, list_html = self._get(list_path, params=params)
        if code == 401 or "login_form" in list_html:
            return None, "未登录，无法查看预约日程"
        if code < 200 or code >= 300:
            return None, f"预约日程请求失败 (HTTP {code})"

        # 4. 解析预约条目
        reservations = []
        rows = re.findall(r'<tr[^>]*>(.*?)</tr>', list_html, re.S)
        current_date_header = ""
        for r in rows:
            # 检查是否有日期小标题，例如 09/15 或 今天
            date_match = re.search(r'<td[^>]*class="[^"]*header[^"]*"[^>]*>(.*?)</td>', r, re.S) or \
                         re.search(r'<td[^>]*colspan="[^"]*"[^>]*>(.*?)</td>', r, re.S)
            if date_match:
                header_text = re.sub(r'<[^>]+>', '', date_match.group(1)).strip()
                if any(c in header_text for c in ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "今天"]):
                    current_date_header = header_text

            tds = re.findall(r'<td[^>]*>(.*?)</td>', r, re.S)
            if len(tds) >= 3:
                # 寻找预约者和时间
                user_match = re.search(r'!people/profile/index\.\d+[^>]*>([^<]+)</a>', r)
                time_match = re.search(r'(\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}\s*-\s*\d{2}:\d{2}:\d{2})', r)
                if user_match and time_match:
                    user_name = user_match.group(1).strip()
                    time_range = time_match.group(1).strip()
                    # 提取状态和备注
                    texts = [re.sub(r'<[^>]+>', '', td).strip() for td in tds]
                    status = texts[2] if len(texts) > 2 else "已预约"
                    notes = texts[4] if len(texts) > 4 else (texts[3] if len(texts) > 3 else "")
                    reservations.append({
                        "date_label": current_date_header,
                        "user": user_name,
                        "time": time_range,
                        "status": status,
                        "notes": notes
                    })

        range_start = datetime(start_date.year, start_date.month, start_date.day, 0, 0, 0)
        range_end = datetime(end_date.year, end_date.month, end_date.day, 23, 59, 59)
        component_reservations, _ = self._get_calendar_components(context, range_start, range_end)
        if component_reservations:
            existing_ranges = {item.get("time") for item in reservations}
            reservations.extend(
                item for item in component_reservations
                if item.get("time") not in existing_ranges
            )
            reservations.sort(key=lambda item: item.get("time", ""))

        return {
            "equipment_id": equipment_id,
            "calendar_id": calendar_id,
            "start_date": str(start_date),
            "end_date": str(end_date),
            "reservations": reservations
        }, "OK"

    def create_reservation(self, equipment_id, start_time, end_time, notes="", dry_run=False, auto_solve_captcha=True):
        """
        预约指定仪器的机时。
        参数：
            equipment_id: 设备内部ID（如 50 为 RIE-10NR）
            start_time: 起始时间，格式 YYYY-MM-DD HH:MM[:SS]
            end_time: 结束时间，格式 YYYY-MM-DD HH:MM[:SS]
            notes: 预约备注/实验样品说明（可选）
            auto_solve_captcha: 是否自动识别验证码（如高分子平台，默认 True）
        """
        if not self.check_logged_in():
            return None, "未登录或登录已失效，无法提交预约"

        def parse_dt(dt_str):
            for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y/%m/%d %H:%M:%S', '%Y/%m/%d %H:%M'):
                try:
                    return datetime.strptime(dt_str.strip(), fmt)
                except ValueError:
                    pass
            return None

        st_dt = parse_dt(start_time)
        ed_dt = parse_dt(end_time)
        if not st_dt or not ed_dt:
            return None, "时间格式无效，请提供 YYYY-MM-DD HH:MM[:SS] 格式（如 2026-09-15 14:00:00）"
        if ed_dt <= st_dt:
            return None, "结束时间必须晚于起始时间"

        sched_res, sched_message = self.get_equipment_schedule(
            equipment_id,
            start_date=st_dt.date(),
            end_date=ed_dt.date()
        )
        if sched_res is None:
            return None, f"预约前排期检查失败: {sched_message}"

        for reservation in sched_res.get('reservations', []):
            try:
                parsed_range = self._parse_reservation_range(reservation.get('time', ''))
            except ValueError:
                parsed_range = None
            if parsed_range and max(st_dt, parsed_range[0]) < min(ed_dt, parsed_range[1]):
                return None, (
                    f"预约冲突：该时段内已有用户 {reservation.get('user')} 的预约记录"
                    f"（{reservation.get('time')}，状态: {reservation.get('status', '未知')}）"
                )

        context, context_message = self._get_calendar_context(equipment_id)
        if context is None:
            return None, f"无法打开预约表单: {context_message}"

        calendar_id = context["calendar_id"]
        calendar_params = dict(context["params"])
        calendar_url = context["calendar_path"] + "?" + urllib.parse.urlencode(calendar_params)
        st_ts = int(time.mktime(st_dt.timetuple()))
        ed_ts = int(time.mktime(ed_dt.timetuple()))
        ajax_headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }

        open_form_data = {
            "_ajax": "1",
            "_object": "",
            "_event": "insert_component",
            "id": "",
            "dtstart": str(st_ts),
            "dtend": str(ed_ts),
        }
        if calendar_params.get("cal_week_rel"):
            open_form_data["cal_week_rel"] = calendar_params["cal_week_rel"]
        code, form_response = self._post(calendar_url, open_form_data, headers=ajax_headers)
        if code < 200 or code >= 300:
            return None, f"打开预约表单失败 (HTTP {code})"
        try:
            form_payload = json.loads(form_response)
        except (TypeError, ValueError):
            return None, "打开预约表单失败：服务端未返回有效 JSON"
        if not isinstance(form_payload, dict):
            return None, "打开预约表单失败：服务端返回了非对象 JSON"

        dialog = form_payload.get("dialog")
        form_html = dialog.get("data", "") if isinstance(dialog, dict) else ""
        if "object:component_form" not in form_html or "<form" not in form_html:
            return None, "打开预约表单失败：响应中缺少 component_form"

        form_values = self._extract_form_values(form_html)
        captcha_required = "captcha" in form_values
        required_fields = ("mode", "component_id", "calendar_id", "name")
        missing_fields = [field for field in required_fields if field not in form_values]
        if missing_fields:
            return None, f"预约表单结构不完整，缺少字段: {', '.join(missing_fields)}"

        if dry_run:
            return {
                "equipment_id": equipment_id,
                "calendar_id": calendar_id,
                "start_time": st_dt.strftime('%Y-%m-%d %H:%M:%S'),
                "end_time": ed_dt.strftime('%Y-%m-%d %H:%M:%S'),
                "notes": notes,
                "status": "预约表单预检通过，未提交",
                "dry_run": True,
                "captcha_required": captcha_required,
                "confirmed_in_schedule": False,
            }, ("预约表单预检通过；仍需人工验证码，未提交预约" if captcha_required
                else "预约预检成功；dry_run 模式未提交真实预约")

        submit_data = dict(form_values)
        submit_data.update({
            "_ajax": "1",
            "_object": "component_form",
            "_event": "submit",
            "dtstart": str(st_ts),
            "dtend": str(ed_ts),
            "description": notes,
            "submit": "save",
        })
        if calendar_params.get("cal_week_rel"):
            submit_data["cal_week_rel"] = calendar_params["cal_week_rel"]
        prepared = dict(calendar_url=calendar_url, submit_data=submit_data,
                        ajax_headers=ajax_headers, context=context,
                        equipment_id=equipment_id, st_dt=st_dt, ed_dt=ed_dt, notes=notes)
        if captcha_required:
            # Fetch once, then keep this exact client and form until human input.
            self._pending_captcha = None
            code, body = self._post('/!eq_reserv/index', {
                '_ajax': '1', '_object': 'get_captcha', '_event': 'click'
            }, headers=ajax_headers)
            try:
                svg = json.loads(body)['data']
            except (ValueError, KeyError, TypeError):
                return None, '验证码接口返回无效，未提交预约'
            if code != 200 or not isinstance(svg, str) or not svg.lstrip().startswith('<svg'):
                return None, '未获取到验证码图片，未提交预约'
            # Only passive vector geometry is needed; never expose executable SVG.
            try:
                root = ET.fromstring(svg)
                for element in root.iter():
                    if element.tag.split('}')[-1] not in {'svg', 'path', 'g', 'line', 'rect', 'circle', 'ellipse', 'polyline', 'polygon'}:
                        raise ValueError('unsupported SVG element')
                    if any(k.lower().startswith('on') or 'href' in k.lower() or k == 'style'
                           or 'url(' in v.lower() for k, v in element.attrib.items()):
                        raise ValueError('unsafe SVG attribute')
            except (ET.ParseError, ValueError):
                return None, '验证码图片格式不受支持，未提交预约'

            # 智能自动识别模块（ddddocr / 干扰线过滤）
            if auto_solve_captcha:
                try:
                    from captcha_solver import solve_captcha_svg
                    auto_code = solve_captcha_svg(svg)
                except Exception:
                    auto_code = None

                if auto_code:
                    prepared_auto = dict(prepared)
                    prepared_auto['submit_data'] = dict(prepared['submit_data'])
                    prepared_auto['submit_data']['captcha'] = auto_code
                    auto_res, auto_msg = self._submit_prepared_reservation(**prepared_auto)
                    if auto_res is not None:
                        auto_res['auto_captcha'] = True
                        auto_res['captcha_code'] = auto_code
                        return auto_res, f"验证码已自动识别 ({auto_code}) 并成功提交预约"

                    # 自动提交未成功（如服务端报告验证码错误），刷新并重新拉取验证码以优雅降级到人工
                    code_retry, body_retry = self._post('/!eq_reserv/index', {
                        '_ajax': '1', '_object': 'get_captcha', '_event': 'click'
                    }, headers=ajax_headers)
                    if code_retry == 200:
                        try:
                            svg_retry = json.loads(body_retry).get('data')
                            if isinstance(svg_retry, str) and svg_retry.lstrip().startswith('<svg'):
                                svg = svg_retry
                        except Exception:
                            pass

            with tempfile.NamedTemporaryFile(mode='w', suffix='.svg', prefix='lims-captcha-',
                                             encoding='utf-8', delete=False) as artifact:
                artifact.write(svg)
                captcha_path = artifact.name
            challenge_id = secrets.token_urlsafe(24)
            self._pending_captcha = dict(prepared=prepared, challenge_id=challenge_id,
                expires_at=time.time() + 300,
                cookie=self._cookie_header_for(self.base_url + '/'))
            return {'status': 'captcha_required', 'challenge_id': challenge_id,
                    'captcha_svg': svg, 'captcha_path': captcha_path, 'expires_in_seconds': 300,
                    'equipment_id': equipment_id, 'start_time': str(st_dt),
                    'end_time': str(ed_dt), 'confirmed_in_schedule': False}, '请人工读取验证码，并调用 lims_submit_reservation_captcha；尚未提交预约'
        return self._submit_prepared_reservation(**prepared)

    def submit_reservation_captcha(self, challenge_id, captcha):
        pending = getattr(self, '_pending_captcha', None)
        if not pending or pending['challenge_id'] != challenge_id:
            return None, '验证码请求不存在或已使用，请重新准备预约'
        if not isinstance(captcha, str) or not captcha.strip() or len(captcha) > 32:
            return None, '请输入有效的验证码'
        if time.time() >= pending['expires_at']:
            self._pending_captcha = None
            return None, '验证码已过期，请重新准备预约'
        if pending['cookie'] != self._cookie_header_for(self.base_url + '/'):
            self._pending_captcha = None
            return None, '登录会话已变化，请重新准备预约'
        # Consume before any network write, including uncertain failures: no replay.
        self._pending_captcha = None
        prepared = pending['prepared']
        prepared['submit_data']['captcha'] = captcha.strip()
        return self._submit_prepared_reservation(**prepared)

    def _submit_prepared_reservation(self, calendar_url, submit_data, ajax_headers,
                                     context, equipment_id, st_dt, ed_dt, notes):
        calendar_id = context['calendar_id']
        calendar_params = context['params']
        code, post_response = self._post(calendar_url, submit_data, headers=ajax_headers)
        if code < 200 or code >= 300:
            return None, f"预约提交失败 (HTTP {code})"
        try:
            post_payload = json.loads(post_response)
        except (TypeError, ValueError):
            return None, "预约提交结果不明确：服务端未返回有效 JSON，请人工核对排期"
        if not isinstance(post_payload, dict):
            return None, "预约提交结果不明确：服务端返回了非对象 JSON，请人工核对排期"

        dialog_payload = post_payload.get("dialog")
        dialog_html = dialog_payload.get("data", "") if isinstance(dialog_payload, dict) else ""
        script = str(post_payload.get("script", "")) + "\n" + dialog_html
        alert_match = re.search(r'(?:Q\.)?alert\(["\'](.*?)["\']\)', script, re.S)
        if alert_match:
            alert_message = alert_match.group(1).replace(r'\n', ' ').replace(r'\"', '"')
            return None, f"预约提交失败: {alert_message}"

        expected_user_id = None
        expected_component_id = None
        if "yiqikong-reserv" in script:
            socket_context, context_message = self._parse_socket_reservation_script(script)
            if socket_context is None:
                return None, context_message
            expected_user_id = str(socket_context["form"]["currentUserId"])
            socket_overrides = {"cal_week_rel": calendar_params.get("cal_week_rel")}
            if submit_data.get("captcha"):
                # The queue form from the submit script may omit the solved captcha.
                socket_overrides["captcha"] = submit_data["captcha"]
            socket_reply, socket_message = self._run_socket_reservation(
                script,
                equipment_id,
                ajax_headers,
                form_overrides=socket_overrides,
            )
            if socket_reply is None:
                transport = getattr(self, "_last_socket_transport", "未知传输")
                upgrade_error = getattr(self, "_last_socket_upgrade_error", None)
                detail = f"（传输: {transport}）"
                if upgrade_error:
                    detail += f"；WebSocket 升级原因: {upgrade_error}"
                return None, f"预约实时排队失败{detail}: {socket_message}"
            if socket_reply.get("component_id"):
                expected_component_id = str(socket_reply["component_id"])

        response_text = self._clean_html_text(json.dumps(post_payload, ensure_ascii=False))
        if isinstance(dialog_payload, dict) and "yiqikong-reserv" not in script:
            dialog_text = self._clean_html_text(dialog_html)
            return None, f"预约提交未通过表单校验: {dialog_text or response_text}"

        confirmed_reservation = None
        for attempt in range(3):
            if attempt:
                time.sleep(1)
            component_schedule, _ = self._get_calendar_components(context, st_dt, ed_dt)
            if component_schedule is None:
                continue
            for reservation in component_schedule:
                try:
                    parsed_range = self._parse_reservation_range(reservation.get("time", ""))
                except ValueError:
                    parsed_range = None
                if parsed_range == (st_dt, ed_dt) and (
                    expected_user_id is None or reservation.get("user_id") == expected_user_id
                ) and (
                    expected_component_id is None or reservation.get("id") == expected_component_id
                ):
                    confirmed_reservation = reservation
                    break
            if confirmed_reservation:
                break

        if confirmed_reservation is None:
            return None, "预约提交结果不明确：未在排期中精确找到该时段，请人工核对后再操作"

        return {
            "equipment_id": equipment_id,
            "calendar_id": calendar_id,
            "start_time": st_dt.strftime('%Y-%m-%d %H:%M:%S'),
            "end_time": ed_dt.strftime('%Y-%m-%d %H:%M:%S'),
            "notes": notes,
            "status": "已成功列入排期",
            "dry_run": False,
            "confirmed_in_schedule": True,
            "schedule_entry": confirmed_reservation,
        }, "预约已提交并在排期中精确确认"
