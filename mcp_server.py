#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fudan University Nanofabrication LIMS - Standard Model Context Protocol (MCP) Server
Runs over stdio (Python 3.8+; reservations use the Node.js Socket.IO bridge)
Supports multi-account and multi-site configuration.
"""

import sys
import os
import json
import re
import logging
import importlib
import time
from datetime import datetime, timedelta

# 导入底层 LIMS 客户端逻辑
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fudan_lims
import reservation_management
import lims_accounts
from lims_sites import get_site, SITES
from fudan_lims import FudanLIMSClient

# 配置日志（输出到 stderr，切勿写入 stdout 以免污染 stdio 协议通信）
logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

DEFAULT_SITE = os.environ.get('LIMS_SITE', 'nanofab')
cookie_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), get_site(DEFAULT_SITE).cookie_file)
client = FudanLIMSClient(site=DEFAULT_SITE)
clients_cache = {}
# In-memory only: retain exact session/form across the two tool calls.
pending_captchas = {}

def get_client(site=None, account=None):
    """获取客户端实例，支持多账号、底层逻辑热重载与最新凭证读取"""
    global client
    selected = site or DEFAULT_SITE
    get_site(selected)
    account_key, account_info = lims_accounts.resolve_account(selected, account)
    cache_key = (selected, account_key)

    try:
        importlib.reload(reservation_management)
        importlib.reload(fudan_lims)
        client_inst = fudan_lims.FudanLIMSClient(site=selected, account=account_key)
        clients_cache[cache_key] = client_inst
        if not account or account_key == lims_accounts.resolve_account(selected)[0]:
            client = client_inst
        return client_inst
    except Exception as e:
        cached = clients_cache.get(cache_key)
        if cached and getattr(cached, 'site', None) == get_site(selected):
            logging.warning("Hot-reload failed, using the existing client for the same site and account")
            return cached
        raise

TOOLS = [
    {
        "name": "lims_list_accounts",
        "description": "列出已配置/已登录的所有账号、别名、绑定姓名及各站点的默认账号。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "site": {
                    "type": "string",
                    "enum": list(SITES),
                    "description": "可选的站点过滤，省略列出所有站点的账号。"
                }
            }
        }
    },
    {
        "name": "lims_switch_default_account",
        "description": "切换指定站点的默认操作账号。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account": {
                    "type": "string",
                    "description": "要设为默认的账号学工号、别名或姓名"
                },
                "site": {
                    "type": "string",
                    "enum": list(SITES),
                    "description": "站点：nanofab 微纳平台；polymer 高分子平台。省略使用当前默认站点。"
                }
            },
            "required": ["account"]
        }
    },
    {
        "name": "lims_check_status",
        "description": "检查所选 LIMS 站点当前账号的会话认证状态与登录有效性。",
        "inputSchema": {
            "type": "object",
            "properties": {}
        }
    },
    {
        "name": "lims_login",
        "description": "使用所选 LIMS 站点的账号和密码登录，支持多账号集成，成功后保存独立会话凭证，不保存密码。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "username": {"type": "string", "description": "LIMS登录账号/学工号。省略时使用 LIMS_NANOFAB_USERNAME 或 LIMS_POLYMER_USERNAME，否则 LIMS_USERNAME"},
                "password": {"type": "string", "description": "LIMS登录密码。省略时微纳使用 LIMS_NANOFAB_PASSWORD，高分子使用 LIMS_POLYMER_PASSWORD 或 LIMS_PASSWORD。密码不回显、不落盘"},
                "alias": {"type": "string", "description": "账号别名，例如'张三'、'主账号'等（可选）"},
                "set_default": {"type": "boolean", "description": "是否设为该站点的默认账号，默认为 true"}
            }
        }
    },
    {
        "name": "lims_set_cookie",
        "description": "手动设置或更新所选 LIMS 站点账号的会话 Cookie（无需输入账密）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cookie": {"type": "string", "description": "所选站点的会话 Cookie 值；可用 lims_list_sites 确认站点"},
                "alias": {"type": "string", "description": "账号别名（可选）"}
            },
            "required": ["cookie"]
        }
    },
    {
        "name": "lims_search_equipments",
        "description": "在所选 LIMS 站点按关键词检索仪器列表，获取该站点的设备内部 ID。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "仪器搜索关键词（例如：de400、光刻机、刻蚀机、电镜等），留空列出所有设备"}
            }
        }
    },
    {
        "name": "lims_get_equipment_schedule",
        "description": "查询指定仪器的预约排期日程，返回该仪器在指定日期范围内的所有已预约占用时段、预约人、状态及备注。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "equipment_id": {"type": "integer", "description": "仪器内部ID编号（可通过 lims_search_equipments 查询获得，如 DE400 为 31，RIE-10NR 为 50）"},
                "start_date": {"type": "string", "description": "起始日期，格式 YYYY-MM-DD，默认为今天"},
                "end_date": {"type": "string", "description": "截止日期，格式 YYYY-MM-DD，默认查询一周"}
            },
            "required": ["equipment_id"]
        }
    },
    {
        "name": "lims_create_reservation",
        "description": "在所选 LIMS 站点预约指定仪器的机时。支持设备内部ID、起止时间及备注，自动检测冲突。dry_run=true 仅预检，不提交预约。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "equipment_id": {
                    "type": "integer",
                    "description": "仪器内部ID编号（如 RIE-10NR 为 50，DE400 为 31）"
                },
                "start_time": {
                    "type": "string",
                    "description": "预约起始时间，格式 YYYY-MM-DD HH:MM:SS 或 YYYY-MM-DD HH:MM（例如 2026-09-15 14:00:00）"
                },
                "end_time": {
                    "type": "string",
                    "description": "预约结束时间，格式 YYYY-MM-DD HH:MM:SS 或 YYYY-MM-DD HH:MM（例如 2026-09-15 15:00:00）"
                },
                "notes": {
                    "type": "string",
                    "description": "实验样品说明或预约备注信息（可选）"
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "设为 true 时只完成登录、冲突检查和预约表单预检，不提交真实预约（默认 false）",
                    "default": False
                },
                "auto_solve_captcha": {
                    "type": "boolean",
                    "description": "是否启用验证码自动识别（如高分子平台，默认 true）。识别成功后直接提交预约；识别失败自动降级为人工验证码。",
                    "default": True
                }
            },
            "required": ["equipment_id", "start_time", "end_time"]
        }
    }
]

TOOLS.extend([
    {"name": "lims_submit_reservation_captcha", "description": "提交用户手动读取的验证码，继续原预约并核验。必须与准备请求使用同一 MCP 进程和站点；请求五分钟有效且只能提交一次。",
     "inputSchema": {"type": "object", "required": ["challenge_id", "captcha"], "properties": {
         "challenge_id": {"type": "string"}, "captcha": {"type": "string", "description": "用户手动读取并提供的验证码"}}}},
    {"name": "lims_get_my_reservations", "description": "获取当前登录用户个人页显示的已预约设备、组件ID和时段。修改/取消时使用返回的 component_id。",
     "inputSchema": {"type": "object", "properties": {
         "equipment_id": {"type": "integer", "minimum": 1},
         "start_date": {"type": "string", "description": "可选，YYYY-MM-DD"},
         "end_date": {"type": "string", "description": "可选，YYYY-MM-DD"}}}},
    {"name": "lims_update_reservation", "description": "修改当前用户已有预约的时间或备注。省略字段保持原值；notes为空字符串表示清空。dry_run仅预检。",
     "inputSchema": {"type": "object", "required": ["component_id"], "properties": {
         "component_id": {"type": "string", "description": "我的预约查询返回的日历组件ID"},
         "start_time": {"type": "string", "description": "中国标准时间 YYYY-MM-DD HH:MM:SS"},
         "end_time": {"type": "string", "description": "中国标准时间 YYYY-MM-DD HH:MM:SS"},
         "notes": {"type": "string"}, "dry_run": {"type": "boolean", "default": False}}}},
    {"name": "lims_cancel_reservation", "description": "取消当前用户已有预约。真实调用将提交平台删除确认；dry_run仅打开表单检查删除权限，不提交取消。",
     "inputSchema": {"type": "object", "required": ["component_id"], "properties": {
         "component_id": {"type": "string", "description": "我的预约查询返回的日历组件ID"},
         "dry_run": {"type": "boolean", "default": False}}}},
])

TOOLS.append({"name": "lims_list_sites", "description": "列出支持的 LIMS 站点及验证状态，不返回凭证。",
              "inputSchema": {"type": "object", "properties": {}}})

for tool in TOOLS:
    if tool['name'] != 'lims_list_sites':
        if 'site' not in tool['inputSchema']['properties']:
            tool['inputSchema']['properties']['site'] = {
                'type': 'string', 'enum': list(SITES),
                'description': '站点：nanofab 微纳平台；polymer 高分子平台。省略使用 MCP 配置的默认站点。'}
    if tool['name'] not in ('lims_list_sites', 'lims_list_accounts', 'lims_switch_default_account'):
        tool['inputSchema']['properties']['account'] = {
            'type': 'string',
            'description': '操作所使用的账号/学工号或别名，省略使用当前站点的默认账号。'}

def _handle_tool_call(name, args):
    args = dict(args)
    try:
        if name == 'lims_list_sites':
            return {'status': 'success', 'default_site': DEFAULT_SITE, 'sites': [
                {'site': s.key, 'name': s.name, 'url': s.base_url,
                 'verification': '已实测预约及取消；修改保存未实测' if s.key == 'nanofab' else '已实测登录、搜索、个人预约、排期及人工验证码新增预约；修改、取消写入未实测', 'proxy': s.proxy or None} for s in (get_site(k) for k in SITES)]}

        if name == 'lims_list_accounts':
            return {'status': 'success', 'data': lims_accounts.list_accounts(args.get('site'))}

        if name == 'lims_switch_default_account':
            site = args.get('site') or DEFAULT_SITE
            account = args.get('account')
            if not account:
                return {'status': 'error', 'message': '必须提供 account 参数'}
            ok, msg = lims_accounts.set_default_account(site, account)
            return {'status': 'success' if ok else 'error', 'message': msg}

        site = args.pop('site', None)
        account = args.pop('account', None)
        selected = site or DEFAULT_SITE
        account_key, _ = lims_accounts.resolve_account(selected, account)
        pending_key = (selected, account_key)
        pending = pending_captchas.get(pending_key)
        if pending and time.time() >= pending[1]:
            pending_captchas.pop(pending_key, None)
            pending = None

        if name == 'lims_submit_reservation_captcha':
            if not pending:
                return {'status': 'error', 'message': '没有待提交的验证码，或已过期/服务已重启；请重新准备预约'}
            res, msg = pending[0].submit_reservation_captcha(args.get('challenge_id'), args.get('captcha'))
            if getattr(pending[0], '_pending_captcha', None) is None:
                pending_captchas.pop(pending_key, None)
            return {'status': 'success' if res is not None else 'error', 'message': msg,
                    **({'reservation': res} if res is not None else {})}

        if pending:
            return {'status': 'error', 'message': '该账号/站点当前有待输入验证码的预约，请先提交验证码或等待五分钟过期，避免改变原会话和日历上下文'}

        active_client = get_client(selected, account=account_key)

        if name in ("lims_get_my_reservations", "lims_update_reservation", "lims_cancel_reservation"):
            allowed = {
                "lims_get_my_reservations": {"equipment_id", "start_date", "end_date"},
                "lims_update_reservation": {"component_id", "start_time", "end_time", "notes", "dry_run"},
                "lims_cancel_reservation": {"component_id", "dry_run"},
            }[name]
            if set(args) - allowed:
                return {"status": "error", "message": "存在不支持的参数"}
            if 'dry_run' in args and not isinstance(args['dry_run'], bool):
                return {"status": "error", "message": "dry_run 必须是布尔值"}
            if name != 'lims_get_my_reservations' and not re.fullmatch(r'[1-9]\d*', str(args.get('component_id', ''))):
                return {"status": "error", "message": "必须提供有效的 component_id"}
            for key in ('start_time', 'end_time', 'notes', 'start_date', 'end_date'):
                if key in args and not isinstance(args[key], str):
                    return {"status": "error", "message": f"{key} 必须是字符串"}
            method = getattr(active_client, name[5:])
            result, message = method(**args)
            return {"status": "success" if result is not None else "error", "message": message,
                    **({"data": result} if result is not None else {})}

        elif name == "lims_check_status":
            is_logged_in = active_client.check_logged_in()
            if is_logged_in:
                return {"status": "success", "logged_in": True, "message": "已登录，会话有效，可直接操作设备查询与预约。"}
            else:
                return {"status": "error", "logged_in": False, "message": "未登录或会话已过期。请调用 lims_login 或 lims_set_cookie 提供认证。"}

        elif name == "lims_login":
            username = args.get("username", "").strip()
            password = args.get("password", "").strip()
            env_user, env_password = lims_accounts.credentials_from_env(selected)
            username = username or env_user
            password = password or env_password
            alias = args.get("alias", "").strip() or None
            set_default = args.get("set_default", True)
            if not username or not password:
                if selected == 'nanofab':
                    hint = '请提供账号和密码，或设置 LIMS_USERNAME（或 LIMS_NANOFAB_USERNAME）和 LIMS_NANOFAB_PASSWORD'
                else:
                    hint = '请提供账号和密码，或设置 LIMS_USERNAME（或 LIMS_POLYMER_USERNAME）和 LIMS_PASSWORD（或 LIMS_POLYMER_PASSWORD）'
                return {"status": "error", "message": hint}
            login_client = get_client(selected, account=username)
            ok, msg = login_client.login(username, password)
            if ok:
                real_name = ""
                try:
                    code, page = login_client._get('!equipments')
                    m = re.search(r'sidebar_current_user.*?<span class="name"><a[^>]*>(.*?)</a>', page, re.S)
                    if m:
                        real_name = m.group(1).strip()
                except Exception:
                    pass
                rel_cookie = os.path.relpath(login_client.cookie_file, os.path.dirname(os.path.abspath(__file__)))
                lims_accounts.register_account(
                    selected,
                    username=username,
                    alias=alias or real_name or username,
                    user_name=real_name,
                    cookie_file=rel_cookie,
                    set_default=set_default
                )
            return {"status": "success" if ok else "error", "message": msg}

        elif name == "lims_set_cookie":
            cookie = args.get("cookie", "").strip()
            alias = args.get("alias", "").strip() or None
            if not cookie:
                return {"status": "error", "message": "Cookie 值不能为空"}
            active_client.set_raw_cookie(cookie)
            if active_client.check_logged_in():
                real_name = ""
                user_id = ""
                try:
                    code, page = active_client._get('!equipments')
                    m = re.search(r'sidebar_current_user.*?<span class="name"><a[^>]*>(.*?)</a>', page, re.S)
                    if m:
                        real_name = m.group(1).strip()
                    user_id = active_client._own_user_id(page) or ""
                except Exception:
                    pass
                acc_name = account or user_id or "default"
                rel_cookie = os.path.relpath(active_client.cookie_file, os.path.dirname(os.path.abspath(__file__)))
                lims_accounts.register_account(
                    selected,
                    username=acc_name,
                    alias=alias or real_name or acc_name,
                    user_name=real_name,
                    cookie_file=rel_cookie,
                    set_default=False
                )
                return {"status": "success", "message": "Cookie 设置成功，登录验证通过！"}
            else:
                return {"status": "warning", "message": "Cookie 已设置，但服务端返回未登录，请确认该 Cookie 是否有效。"}

        elif name == "lims_search_equipments":
            keyword = args.get("keyword", "").strip()
            eqs, msg = active_client.search_equipments(keyword)
            if eqs is None:
                return {"status": "error", "message": msg}
            return {
                "status": "success",
                "count": len(eqs),
                "equipments": eqs
            }

        elif name == "lims_get_equipment_schedule":
            eq_id = int(args.get("equipment_id"))
            start_date_str = args.get("start_date")
            end_date_str = args.get("end_date")

            start_date = datetime.strptime(start_date_str, "%Y-%m-%d").date() if start_date_str else datetime.now().date()
            end_date = datetime.strptime(end_date_str, "%Y-%m-%d").date() if end_date_str else (start_date + timedelta(days=6))

            sched, msg = active_client.get_equipment_schedule(eq_id, start_date=start_date, end_date=end_date)
            if sched is None:
                return {"status": "error", "message": msg}
            return {
                "status": "success",
                "schedule": sched
            }

        elif name == "lims_create_reservation":
            eq_id = int(args.get("equipment_id"))
            start_time = str(args.get("start_time", "")).strip()
            end_time = str(args.get("end_time", "")).strip()
            notes = str(args.get("notes", "")).strip()
            dry_run = bool(args.get("dry_run", False))

            if not start_time or not end_time:
                return {"status": "error", "message": "预约起始时间与结束时间不能为空"}

            auto_solve_captcha = args.get("auto_solve_captcha", True)
            res, msg = active_client.create_reservation(
                eq_id,
                start_time,
                end_time,
                notes=notes,
                dry_run=dry_run,
                auto_solve_captcha=auto_solve_captcha
            )
            if res is None:
                return {"status": "error", "message": msg}
            if res.get('status') == 'captcha_required':
                pending_captchas[pending_key] = (active_client, active_client._pending_captcha['expires_at'])
            return {
                "status": "captcha_required" if res.get('status') == 'captcha_required' else "success",
                "message": msg,
                "reservation": res
            }

        else:
            return {"status": "error", "message": f"未知工具: {name}"}

    except Exception as e:
        logging.exception(f"Error handling tool {name}")
        return {"status": "error", "message": str(e)}

def handle_tool_call(name, args):
    result = _handle_tool_call(name, args)
    if name != 'lims_list_sites':
        result['site'] = args.get('site', DEFAULT_SITE)
    if 'account' in args:
        result['account'] = args['account']
    return result

def send_response(response):
    """向标准输出发送 JSON-RPC 响应，严格使用换行符分隔"""
    body = json.dumps(response, ensure_ascii=False)
    sys.stdout.write(body + "\n")
    sys.stdout.flush()

def main():
    logging.info(f"Fudan LIMS MCP Server started (Default Site: {DEFAULT_SITE}).")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            logging.error(f"Invalid JSON received: {line}")
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {})

        # 1. 协商初始化 initialize
        if method == "initialize":
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {
                        "name": "fudan-lims-mcp",
                        "version": "1.3.0"
                    },
                    "capabilities": {
                        "tools": {}
                    }
                }
            })

        # 2. 客户端完成握手通知 notifications/initialized
        elif method == "notifications/initialized":
            logging.info("Client handshake completed.")
            continue

        # 3. 探活 ping
        elif method == "ping":
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {}
            })

        # 4. 列出工具 tools/list
        elif method == "tools/list":
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "tools": TOOLS
                }
            })

        # 5. 调用工具 tools/call
        elif method == "tools/call":
            tool_name = params.get("name")
            tool_args = params.get("arguments", {})
            result = handle_tool_call(tool_name, tool_args)
            send_response({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(result, ensure_ascii=False, indent=2)
                        }
                    ],
                    "isError": result.get("status") == "error"
                }
            })

        else:
            if req_id is not None:
                send_response({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32601,
                        "message": f"Method not found: {method}"
                    }
                })

if __name__ == "__main__":
    main()
