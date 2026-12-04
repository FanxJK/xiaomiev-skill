"""Exchange an existing Xiaomi account session for an EV service token."""

from base64 import b64encode
from hashlib import sha1
from http.client import HTTPSConnection, HTTPException
import json
import re
from urllib.parse import parse_qsl, quote, urlsplit


MOBILE_HOST = 'mobile.iccc.xiaomiev.com'
ACCOUNT_HOST = 'account.xiaomi.com'
SID = 'iccc_app_api'
ACCOUNT_ROUTE = f'/pass/serviceLogin?_json=true&appName=com.mi.car.mobile&sid={SID}&_locale=zh_CN'
RENEWAL_FIELDS = ('passToken', 'userId', 'deviceId')
REAUTHORIZE = '小米账号登录态已失效或需要额外验证，请在本机 .env 中更新 passToken、userId 和 deviceId。'


class RenewalError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def valid_cookie(value):
    return (isinstance(value, str) and bool(re.fullmatch(r'[\x21-\x7e]{1,4096}', value))
            and not any(char in value for char in '";,\\'))


def get(host, route, headers):
    connection = HTTPSConnection(host, timeout=10)
    try:
        connection.request('GET', route, headers=headers)
        with connection.getresponse() as response:
            if 300 <= response.status < 400:
                raise RenewalError('renewal_unsafe_redirect', '已拒绝小米续期服务的 HTTP 跳转。')
            if host == ACCOUNT_HOST and response.status == 401:
                raise RenewalError('reauthorization_required', REAUTHORIZE)
            if response.status != 200:
                raise RenewalError('renewal_unavailable', '小米续期服务未返回成功响应。')
            if host == ACCOUNT_HOST:
                return response.read(65537)
            return response.headers.get_all('Set-Cookie', [])
    except TimeoutError:
        raise RenewalError('renewal_timeout', '请求小米续期服务超时。') from None
    except (OSError, HTTPException, ValueError):
        raise RenewalError('renewal_unavailable', '无法读取小米续期服务响应。') from None
    finally:
        connection.close()


def account_session(credentials):
    headers = {'Accept': 'application/json',
               'Cookie': '; '.join(f'{key}={credentials[key]}' for key in RENEWAL_FIELDS)}
    body = get(ACCOUNT_HOST, ACCOUNT_ROUTE, headers)
    try:
        if len(body) > 65536:
            raise ValueError('size')
        data = json.loads(body.removeprefix(b'&&&START&&&'))
        if not isinstance(data, dict):
            raise ValueError('shape')
    except (ValueError, RecursionError):
        raise RenewalError('renewal_unavailable', '小米账号服务返回了无法识别的响应。') from None
    code = data.get('code')
    if code in (1, '1', 401, '401', 70016, '70016') or data.get('notificationUrl'):
        raise RenewalError('reauthorization_required', REAUTHORIZE)
    if type(code) is not int or code != 0:
        raise RenewalError('renewal_unavailable', '小米账号服务未接受续期请求。')
    return data


def exchange_route(data):
    location = data.get('location')
    try:
        if not isinstance(location, str) or not re.fullmatch(r'[\x21-\x7e]{1,8192}', location):
            raise ValueError('location')
        parts = urlsplit(location)
        if (parts.scheme != 'https' or parts.netloc.lower() not in (MOBILE_HOST, f'{MOBILE_HOST}:443')
                or not parts.path.startswith('/') or parts.path.startswith('//') or '#' in location
                or '\\' in location or any(key == 'clientSign' for key, _ in parse_qsl(parts.query))):
            raise ValueError('location')
    except ValueError:
        raise RenewalError('renewal_unsafe_redirect', '已拒绝不受信任的小米汽车续期地址。') from None

    nonce, security = data.get('nonce'), data.get('ssecurity')
    if not ((type(nonce) is int or valid_cookie(nonce)) and valid_cookie(security)):
        raise RenewalError('renewal_unavailable', '小米账号服务未返回有效的续期参数。')
    # Xiaomi's STS protocol signs the nonce with the issued session secret.
    signature = b64encode(sha1(f'nonce={nonce}&{security}'.encode()).digest()).decode('ascii')
    query = f'{parts.query}&' if parts.query else ''
    return f'{parts.path}?{query}clientSign={quote(signature, safe="")}'


def exchange_session(credentials, *, expected_c_user_id=None):
    if not all(valid_cookie(credentials.get(key)) for key in RENEWAL_FIELDS):
        raise RenewalError('renewal_not_configured', '请在本机 .env 中填写有效的 passToken、userId 和 deviceId。')

    data = account_session(credentials)
    identity_error = RenewalError('renewal_identity_mismatch', '小米返回的账号凭据未能确认同一小米账号。')
    if 'userId' in data and str(data['userId']) != credentials['userId']:
        raise identity_error
    account_c_user_id = str(data['cUserId']) if 'cUserId' in data else None
    if expected_c_user_id is not None and account_c_user_id not in (None, expected_c_user_id):
        raise identity_error

    headers = get(MOBILE_HOST, exchange_route(data), {})
    session = {}
    for header in headers:
        name, _, value = header.partition(';')[0].strip().partition('=')
        if name not in ('serviceToken', f'{SID}_serviceToken', 'cUserId'):
            continue
        if name in session or not valid_cookie(value):
            raise RenewalError('renewal_unavailable', '小米汽车服务返回的续期凭据无效。')
        session[name] = value
    c_user_id = session.get('cUserId')
    if (c_user_id is None or (expected_c_user_id is not None and c_user_id != expected_c_user_id)
            or account_c_user_id not in (None, c_user_id)):
        raise identity_error
    tokens = {session.get(key) for key in ('serviceToken', f'{SID}_serviceToken')} - {None}
    if len(tokens) != 1:
        raise RenewalError('renewal_unavailable', '小米汽车服务未返回唯一有效的 serviceToken。')
    return {'serviceToken': tokens.pop(), 'cUserId': c_user_id}
