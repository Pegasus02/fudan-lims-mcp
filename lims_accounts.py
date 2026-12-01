"""
Multi-account management for Fudan LIMS MCP.
Scopes credentials, cookies, and aliases per site.
"""
import os
import json
import re
import threading
from typing import Dict, Any, Optional, Tuple

from lims_sites import get_site, SITES

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS_FILE = os.path.join(BASE_DIR, "accounts.json")
COOKIES_DIR = os.path.join(BASE_DIR, "cookies")

_lock = threading.Lock()


def _sanitize_filename(name: str) -> str:
    return re.sub(r'[^a-zA-Z0-9_\-\.]', '_', name)


def credentials_from_env(site_key: str) -> Tuple[str, str]:
    """Return (username, password) from site-specific environment variables.

    Passwords are never logged or returned to callers except as this tuple.
    The nanofab site uses only LIMS_NANOFAB_PASSWORD; it does not fall back
    to LIMS_PASSWORD, which is reserved for polymer.
    """
    if site_key not in SITES:
        raise ValueError('未知站点，请使用 nanofab 或 polymer')
    if site_key == 'nanofab':
        username = (os.environ.get('LIMS_NANOFAB_USERNAME') or os.environ.get('LIMS_USERNAME') or '').strip()
        password = (os.environ.get('LIMS_NANOFAB_PASSWORD') or '').strip()
    else:
        username = (os.environ.get('LIMS_POLYMER_USERNAME') or os.environ.get('LIMS_USERNAME') or '').strip()
        password = (os.environ.get('LIMS_POLYMER_PASSWORD') or os.environ.get('LIMS_PASSWORD') or '').strip()
    return username, password


def load_accounts_data() -> dict:
    with _lock:
        if os.path.exists(ACCOUNTS_FILE):
            try:
                with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        # Default bootstrap template
        data = {
            "nanofab": {
                "default": "default",
                "accounts": {
                    "default": {
                        "username": "default",
                        "alias": "默认账号",
                        "user_name": "",
                        "cookie_file": "lims_cookie.txt"
                    }
                }
            },
            "polymer": {
                "default": "default",
                "accounts": {
                    "default": {
                        "username": "default",
                        "alias": "默认账号",
                        "user_name": "",
                        "cookie_file": "lims_polymer_cookie.txt"
                    }
                }
            }
        }
        return data


def save_accounts_data(data: dict):
    with _lock:
        os.makedirs(os.path.dirname(ACCOUNTS_FILE), exist_ok=True)
        tmp_file = ACCOUNTS_FILE + ".tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_file, ACCOUNTS_FILE)


def resolve_account(site_key: str, account_query: Optional[str] = None) -> Tuple[str, dict]:
    """
    Resolve account identifier and account dict for a given site.
    Returns (account_key, account_info).
    If account_query is None or empty, returns the site default account.
    """
    data = load_accounts_data()
    site_conf = data.get(site_key, {"default": "default", "accounts": {}})
    accounts = site_conf.get("accounts", {})

    if not account_query:
        default_key = site_conf.get("default")
        if default_key and default_key in accounts:
            return default_key, accounts[default_key]
        if accounts:
            first_k = next(iter(accounts))
            return first_k, accounts[first_k]
        def_file = get_site(site_key).cookie_file
        return "default", {
            "username": "default",
            "alias": "默认账号",
            "user_name": "",
            "cookie_file": def_file
        }

    query = str(account_query).strip()
    # 1. Exact match on username or key
    if query in accounts:
        return query, accounts[query]
    for k, info in accounts.items():
        if str(info.get("username", "")).strip() == query:
            return k, info
    # 2. Match on alias or user_name
    for k, info in accounts.items():
        if info.get("alias") == query or info.get("user_name") == query:
            return k, info
    # 3. Case-insensitive match
    lower_query = query.lower()
    for k, info in accounts.items():
        if (k.lower() == lower_query or
            str(info.get("username", "")).lower() == lower_query or
            str(info.get("alias", "")).lower() == lower_query or
            str(info.get("user_name", "")).lower() == lower_query):
            return k, info

    # If not registered yet, prepare a new prospective account entry
    os.makedirs(COOKIES_DIR, exist_ok=True)
    cookie_file = os.path.join("cookies", f"{site_key}_{_sanitize_filename(query)}.txt")
    new_info = {
        "username": query,
        "alias": query,
        "user_name": "",
        "cookie_file": cookie_file
    }
    return query, new_info


def register_account(site_key: str, username: str, alias: Optional[str] = None,
                     user_name: Optional[str] = None, cookie_file: Optional[str] = None,
                     set_default: bool = False) -> dict:
    """Register or update an account entry in accounts.json."""
    data = load_accounts_data()
    if site_key not in data:
        data[site_key] = {"default": username, "accounts": {}}
    site_conf = data[site_key]
    accounts = site_conf.setdefault("accounts", {})

    if not cookie_file:
        os.makedirs(COOKIES_DIR, exist_ok=True)
        cookie_file = os.path.join("cookies", f"{site_key}_{_sanitize_filename(username)}.txt")

    existing = accounts.get(username, {})
    account_info = {
        "username": username,
        "alias": alias or existing.get("alias") or username,
        "user_name": user_name or existing.get("user_name") or "",
        "cookie_file": cookie_file
    }
    accounts[username] = account_info
    if set_default or not site_conf.get("default") or len(accounts) == 1:
        site_conf["default"] = username
    save_accounts_data(data)
    return account_info


def set_default_account(site_key: str, account_query: str) -> Tuple[bool, str]:
    """Switch default account for a given site."""
    data = load_accounts_data()
    site_conf = data.get(site_key)
    if not site_conf:
        return False, f"未配置该站点: {site_key}"
    accounts = site_conf.get("accounts", {})
    target_key, info = resolve_account(site_key, account_query)
    if target_key not in accounts:
        return False, f"站点 {site_key} 中未找到已注册账号: {account_query}"
    site_conf["default"] = target_key
    save_accounts_data(data)
    alias_label = info.get("alias") or info.get("user_name") or target_key
    return True, f"已将站点 {site_key} 的默认账号切换为: {alias_label} ({target_key})"


def list_accounts(site_key: Optional[str] = None) -> dict:
    """List all accounts with their metadata, aliases, and default state."""
    data = load_accounts_data()
    sites_to_show = [site_key] if site_key else list(SITES.keys())
    result = {}
    for sk in sites_to_show:
        site_conf = data.get(sk, {"default": None, "accounts": {}})
        def_k = site_conf.get("default")
        acc_list = []
        for k, info in site_conf.get("accounts", {}).items():
            acc_list.append({
                "account_id": k,
                "username": info.get("username", k),
                "alias": info.get("alias", ""),
                "user_name": info.get("user_name", ""),
                "is_default": (k == def_k),
                "cookie_file": info.get("cookie_file", "")
            })
        result[sk] = {
            "site_name": get_site(sk).name if sk in SITES else sk,
            "default_account": def_k,
            "accounts": acc_list
        }
    return result
