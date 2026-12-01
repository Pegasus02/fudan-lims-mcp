"""UNO database login and OAuth callback, without browser execution."""
import base64
import json
import os
import shutil
import subprocess
from urllib.parse import urlsplit, urljoin, parse_qsl, urlencode

from reservation_management import Document
from captcha_solver import solve_captcha_image


def _uno_error_message(body):
    try:
        message = ((json.loads(body) or {}).get('error') or {}).get('message')
    except (ValueError, TypeError, AttributeError):
        return ''
    return message if isinstance(message, str) else ''


def _decode_data_url_image(code):
    if not isinstance(code, str) or not code.startswith('data:image/') or ',' not in code:
        return None
    header, data = code.split(',', 1)
    if ';base64' not in header:
        return None
    try:
        return base64.b64decode(data)
    except (ValueError, TypeError):
        return None


def _gapper_gateway(origin):
    parsed = urlsplit(origin)
    return parsed.scheme + '://' + parsed.netloc + '/gapper/gateway'


def _solve_uno_captcha(client, origin, attempts=3):
    """Fetch a UNO captcha through the same cookie jar and OCR it. Never log the code."""
    captcha_url = _gapper_gateway(origin) + '/captcha'
    for _ in range(attempts):
        code, body = client._absolute_request('GET', captcha_url, timeout=15)
        if code != 200:
            continue
        try:
            payload = json.loads(body)
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        signature = payload.get('signature')
        image = _decode_data_url_image(payload.get('code'))
        if not isinstance(signature, str) or not signature or not image:
            # A 200 without a captcha payload is not worth retrying.
            return None
        text = solve_captcha_image(image)
        if text:
            return {'verification_code': text, 'signature': signature}
    return None


def login_uno(client, username, password, page):
    origin = client.socket_origin
    links = [urljoin(client.base_url + '/', a.attrs.get('href', '')) for a in Document(page).root.find('a')]
    authorize = next((u for u in links if urlsplit(u).path == '/uno/oauth/authorize' and urlsplit(u).netloc == urlsplit(origin).netloc), None)
    if not authorize:
        return False, '未识别到本站 UNO 登录入口'
    query = dict(parse_qsl(urlsplit(authorize).query))
    callback = query.get('redirect_uri', '')
    if urlsplit(callback).netloc != urlsplit(origin).netloc or urlsplit(callback).path != '/lims/fudan/login/auth':
        return False, 'UNO 登录回调地址无法识别，未发送账号密码'
    if not query.get('client_id'):
        return False, 'UNO 登录入口缺少 client_id'
    try:
        authorize = origin + '/uno/oauth/authorize?' + urlencode(query)
        code, _ = client._absolute_request('GET', authorize, timeout=15)
        if code != 200:
            return False, 'UNO 登录跳转失败，未发送账号密码'
        code, public_key = client._absolute_request('GET', origin + '/uno/rsa.pub', timeout=15)
        if code != 200 or not public_key.startswith('-----BEGIN PUBLIC KEY-----'):
            return False, '无法获取 UNO 密码加密公钥，未发送账号密码'
        node = shutil.which('node')
        if not node:
            return False, 'UNO 登录需要 Node.js 进行 RSA 加密'
        process = subprocess.run([node, os.path.join(os.path.dirname(__file__), 'uno_crypto.cjs')],
            input=json.dumps({'publicKey': public_key, 'password': password}).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10)
        if process.returncode:
            return False, 'UNO 密码加密失败，未发送账号密码'
        payload = {'username': username, 'password': process.stdout.decode().strip(), 'key': 'database'}
        captcha = _solve_uno_captcha(client, origin)
        if captcha:
            payload.update(captcha)
        last_code = None
        body = ''
        for attempt in range(5):
            last_code, body = client._absolute_request('POST', origin + '/uno/api/v1/gapper/token/account',
                data=json.dumps(payload), headers={'Content-Type': 'application/json;charset=UTF-8'}, timeout=20)
            if last_code == 200:
                break
            if _uno_error_message(body) != 'verification_code check failed':
                # Do not echo server responses that could contain authentication data.
                return False, f'UNO 登录未通过 (HTTP {last_code})；请核对账号或登录验证要求'
            captcha = _solve_uno_captcha(client, origin)
            if not captcha:
                continue
            payload.update(captcha)
        else:
            return False, f'UNO 登录未通过 (HTTP {last_code})；请核对账号或登录验证要求'
        session = json.loads(body)
        if session.get('needChangePassword') or session.get('checkComplementInfo'):
            return False, 'UNO 要求修改密码或补充个人资料，请先在官方页面处理'
        token = session.get('accessToken')
        if not isinstance(token, str) or not token:
            return False, 'UNO 未返回有效登录令牌'
        sign = origin + '/uno/oauth/sign?' + urlencode({
            'access_token': token, 'client_id': query['client_id'], 'redirect_uri': callback})
        code, _ = client._absolute_request('GET', sign, timeout=20)
        if code != 200 or not client.check_logged_in():
            return False, 'UNO 登录后 LIMS 会话未确认，请核对站点绑定状态'
        return True, '高分子平台登录成功，独立会话已保存'
    except (ValueError, TypeError, AttributeError, OSError, subprocess.TimeoutExpired):
        return False, 'UNO 登录响应或网络异常，未保存账号密码'
