#!/usr/bin/env python3
import argparse
from base64 import b64decode, b64encode
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from http.client import HTTPSConnection, HTTPException
from io import StringIO
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from typing import Any

from assistant_cards import VEHICLE_CONTROL, render_card
from parking_photos import extract_parking_card, parking_reply
from service_renewal import MOBILE_HOST, RENEWAL_FIELDS, RenewalError, exchange_session, valid_cookie
from task_drafts import (PREVIEW_STAGES, RESOLUTION_FIELDS, DraftError, binding_key, commit_body,
                         consume_draft_locked, find_draft_locked, register_drafts_locked,
                         remove_binding_locked, valid_id, valid_vid)


CHAT_HOST = 'chat.iccc.xiaomiev.com'
LIST = '/mobile/clientbusiness/IcccUserAuthService/getUserCarListV3'
SUBSCRIPTIONS = '/mobile/clientbusiness/IcccCarControlService/subscriptions'
OWNER = '/mobile/physicalkey/physical-key/batch-query'
ODOMETER = '13.2.1'
CREDENTIALS = ('serviceToken', 'cUserId', 'mobileid')
LABELS = {'name': '车辆昵称', 'model': '型号', 'carPlate': '车牌',
          'otaVersion': 'OTA 版本', 'version': '车机完整版本',
          'ownerNickname': '车主昵称', 'mileageKm': '累计里程（公里）', 'vin': 'VIN'}
AUTH_MESSAGE = '小米拒绝了当前 serviceToken。请在本机更新已授权的凭据。'
FORBIDDEN_MESSAGE = '小米拒绝了这项请求的访问权限（403）。'
RENEWED_MESSAGE = '已续期并保留现有车辆和助手会话设置。旧的待确认项目已失效，请重新获取并确认。'
SUBMISSION_MESSAGE = '本次请求仅发送了一次，结果可能已生效。请先回查状态，再决定是否重新操作。'
INCOMPLETE_CONTENT = '本次回复有部分内容未能显示，或有操作未能确认。'
VEHICLE_CONTROL_UNVERIFIED = '未能验证车辆操作结果。请先查看车辆实际状态，再决定是否重新操作。'


class CliError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Settings:
    app: dict[str, str] = field(repr=False)
    vid: str | None = field(repr=False)
    chat_id: str | None = field(repr=False)
    renewal: dict[str, str] = field(repr=False)
    original: bytes = field(repr=False)

    @property
    def draft_binding(self):
        return binding_key(self.app, self.vid, self.chat_id)


def app_fields(fields):
    app = {}
    for key in CREDENTIALS:
        value = fields.get(key)
        if key == 'mobileid' and not value:
            continue
        if not valid_cookie(value):
            raise ValueError('credential')
        app[key] = value
    return app


def read_settings(path):
    try:
        original = path.read_bytes()
        fields = {}
        for line in StringIO(original.decode('utf-8-sig'), newline=None):
            key, separator, value = line.partition('=')
            key = key.strip()
            if key in (*CREDENTIALS, *RENEWAL_FIELDS, 'vid', 'chatId'):
                if not separator or key in fields:
                    raise ValueError('assignment')
                fields[key] = value.strip()
        app = app_fields(fields) if any(fields.get(key) for key in CREDENTIALS[:2]) else {}
        vid, chat_id = fields.get('vid') or None, fields.get('chatId') or None
        if any(value is not None and not valid_vid(value) for value in (vid, chat_id)):
            raise ValueError('binding')
        renewal = {key: fields[key] for key in RENEWAL_FIELDS if fields.get(key)}
        return Settings(app, vid, chat_id, renewal, original)
    except FileNotFoundError:
        raise CliError('not_bound', '请在技能目录创建 .env，填写小米汽车 App 凭据后运行 bind。') from None
    except OSError:
        raise CliError('storage_unavailable', '无法读取技能目录中的 .env，请检查文件是否可读。') from None
    except ValueError:
        raise CliError('invalid_credentials', '请检查技能目录中的 .env，每行填写一个字段，且字段不可重复。') from None


def settings_path():
    return Path(__file__).resolve().parents[1] / '.env'


def photo_cache():
    root = os.environ.get('XDG_CACHE_HOME')
    base = Path(root) if root and Path(root).is_absolute() else Path.home() / '.cache'
    return base.expanduser() / 'xiaomiev-skill' / 'parking-photos'


@contextmanager
def settings_lock(path):
    fd = os.open(path.with_name(f'{path.name}.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def updated_settings(original, updates):
    remaining = updates.copy()
    lines = []
    for line in StringIO(original.decode('utf-8'), newline=''):
        key, _, _ = line.partition('=')
        name = key.removeprefix('\ufeff').strip()
        if name in remaining:
            end = len(line.rstrip('\r\n'))
            line = f'{key}={remaining.pop(name)}{line[end:]}'
        lines.append(line)
    if remaining:
        if lines and not lines[-1].endswith(('\r', '\n')):
            lines.append('\n')
        lines.extend(f'{key}={value}\n' for key, value in remaining.items())
    return ''.join(lines).encode('utf-8')


def save_settings(path, settings, updates, new_binding):
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix='.env.', delete=False) as stream:
            temp = Path(stream.name)
            stream.write(updated_settings(settings.original, updates))
            stream.flush()
            os.fsync(stream.fileno())
        with settings_lock(path):
            try:
                current = path.read_bytes()
            except FileNotFoundError:
                current = None
            if current != settings.original:
                raise CliError('settings_changed', '技能目录中的 .env 已被修改，请检查当前配置后重试。')
            temp.replace(path)
            temp = None
            if settings.app and settings.vid is not None and settings.chat_id is not None:
                previous_binding = settings.draft_binding
                if previous_binding != new_binding:
                    try:
                        remove_binding_locked(path, previous_binding)
                    except DraftError:
                        # The configuration has already been replaced successfully.
                        pass
    except OSError:
        raise CliError('storage_unavailable', '无法保存技能目录中的 .env，请检查目录权限。') from None
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


@contextmanager
def current_draft_binding(path, binding):
    try:
        with settings_lock(path):
            # An in-flight response may have started before this binding was removed.
            yield read_settings(path).draft_binding == binding
    except OSError:
        raise DraftError('draft_storage', '无法访问本地待确认记录。') from None


def token_expired(payload):
    return any(payload.get(key) == 'token_expired' for key in ('code', 'status'))


@contextmanager
def post(host, route, body, headers, timeout):
    connection = HTTPSConnection(host, timeout=timeout)
    try:
        connection.request('POST', route, json.dumps(body), {'Content-Type': 'application/json', **headers})
        with connection.getresponse() as response:
            if response.status == 401:
                raise CliError('upstream_auth', AUTH_MESSAGE)
            if response.status == 403:
                try:
                    payload = json.loads(response.read(8193))
                except (HTTPException, OSError, ValueError, RecursionError):
                    payload = None
                if isinstance(payload, dict) and token_expired(payload):
                    raise CliError('upstream_auth', AUTH_MESSAGE)
                raise CliError('upstream_forbidden', FORBIDDEN_MESSAGE)
            if response.status != 200:
                raise CliError('upstream_error', '小米服务未返回成功响应。')
            yield response
    finally:
        connection.close()


def auth_failed(payload):
    code = payload.get('code')
    return (token_expired(payload) or code in (401, '401')
            or (code is None and payload.get('status') == 'unauthorized'))


def request_data(route, body, app, *, timeout=10):
    cookies = [f'{key}={app[key]}' for key in CREDENTIALS[:2]]
    headers = {'Accept': 'application/json'}
    if 'mobileid' in app:
        if route == LIST:
            headers['mobileid'] = app['mobileid']
        if route in (OWNER, SUBSCRIPTIONS):
            cookies.append(f"mobileId={app['mobileid']}")
    headers['Cookie'] = '; '.join(cookies)

    try:
        with post(MOBILE_HOST, route, body, headers, timeout) as response:
            payload = json.load(response)
    except TimeoutError:
        raise CliError('upstream_timeout', '查询小米汽车服务超时。') from None
    except (HTTPException, OSError, ValueError, RecursionError):
        raise CliError('upstream_error', '无法读取小米汽车服务响应。') from None

    if not isinstance(payload, dict):
        raise CliError('upstream_error', '小米汽车服务返回了无法识别的响应。')
    if auth_failed(payload):
        raise CliError('upstream_auth', AUTH_MESSAGE)
    code = payload.get('code')
    if code in (403, '403'):
        raise CliError('upstream_forbidden', FORBIDDEN_MESSAGE)
    data = payload.get('data')
    if code not in (None, 0, 200) or not isinstance(data, dict):
        raise CliError('upstream_error', '小米汽车服务未返回有效数据。')
    return data


def vehicles(app):
    data = request_data(LIST, {'viewList': ['SIDE_VIEW_DARK', 'TOP_VIEW_DARK',
                                           'OBLIQUE_VIEW_HALF', 'SIDE_VIEW_DARK_HD']}, app)
    groups = [data[key] for key in ('ownCarList', 'authorizedCarList') if key in data]
    if not groups or any(not isinstance(group, list) for group in groups):
        raise CliError('vehicle_list_unavailable', '小米未返回有效车辆列表。')
    by_id = {}
    for group in groups:
        for car in group:
            if not isinstance(car, dict) or not valid_vid(car.get('vid')):
                raise CliError('vehicle_list_unavailable', '小米未返回有效车辆列表。')
            by_id.setdefault(car['vid'], car)
    return by_id


def resolve_car(cars, hint):
    selector = hint.strip().casefold()
    if not selector:
        raise CliError('vehicle_not_found', '请提供有效的车辆名、车型、车牌或 VIN。')
    exact, partial = [], []
    for vid, car in cars.items():
        labels = [car.get('carName'), car.get('carModel'), car.get('carPlate'), vehicle_vin(car)]
        labels = [label.strip().casefold() for label in labels if isinstance(label, str)]
        if selector == vid.strip().casefold() or selector in labels:
            exact.append(vid)
        elif any(selector in label for label in labels):
            partial.append(vid)
    matches = exact or partial
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise CliError('vehicle_ambiguous', '有多辆车符合条件，请用 vehicles 查看候选车辆，再提供完整车辆名或 VIN。')
    raise CliError('vehicle_not_found', '当前账号的车辆列表中没有匹配的车辆，请用 vehicles 查看可用车辆。')


def available_car(cars, vid):
    if vid not in cars:
        raise CliError('vehicle_not_available', '目标车辆已不在当前账号的可用列表中，请检查车辆授权。')
    return cars[vid]


def display_fields(car, owner=None):
    fields = {
        'name': car.get('carName'),
        'model': car.get('carModel'),
        'carPlate': car.get('carPlate'),
        'otaVersion': car.get('otaVersion'),
        'version': car.get('version'),
        'ownerNickname': (owner or {}).get('nickName'),
    }
    return {key: value for key, value in fields.items() if value is not None and value != ''}


def select_car(cars, previous):
    if not cars:
        raise CliError('no_vehicle', '该账号下没有可绑定的车辆。')
    if len(cars) == 1:
        return next(iter(cars))
    if not sys.stdin.isatty():
        raise CliError('vehicle_selection', '该账号有多辆车，请用 bind --car 按车辆名、车型、车牌或 VIN 指定，或在本地交互终端选择。')
    options = list(cars)
    default = options.index(previous) + 1 if previous in cars else None
    for number, (vid, car) in enumerate(cars.items(), 1):
        fields = display_fields(car)
        if vin := vehicle_vin(car):
            fields['vin'] = vin
        label = ' · '.join(dict.fromkeys(str(fields[key]) for key in ('name', 'model', 'carPlate', 'vin') if key in fields))
        suffix = '（当前绑定）' if number == default else ''
        print(f'{number}. {label or "车辆"}{suffix}', file=sys.stderr)
    prompt = f'选择车辆序号，按 Enter 保留 {default}：' if default else '选择车辆序号，按 Enter 取消：'
    while True:
        print(prompt, end=' ', file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        if not line or (not line.strip() and default is None):
            raise CliError('cancelled', '已取消绑定。')
        choice = line.strip()
        if not choice:
            return previous
        if re.fullmatch(r'[0-9]{1,6}', choice) and 1 <= int(choice) <= len(options):
            return options[int(choice) - 1]
        print('请输入列表中的序号。', file=sys.stderr)


def bind(path, hint=None):
    settings = read_settings(path)
    derived = {}
    if not settings.app:
        derived = {**exchange_session(settings.renewal), 'mobileid': settings.renewal['deviceId']}
    app = settings.app or derived
    cars = vehicles(app)
    vid = select_car(cars, settings.vid) if hint is None else resolve_car(cars, hint)
    chat_id = chat_session(app, vid)
    save_settings(path, settings, {**derived, 'vid': vid, 'chatId': chat_id}, binding_key(app, vid, chat_id))
    return display_fields(cars[vid])


def renew_settings(path, settings, *, selected_vid=None, hint=None, discovery=False):
    session = exchange_session(settings.renewal, expected_c_user_id=settings.app['cUserId'])
    service_token = session['serviceToken']
    if service_token == settings.app['serviceToken']:
        raise CliError('renewal_unchanged', '小米未提供新的 serviceToken，原配置已保留。')
    candidate = {**settings.app, **session}
    try:
        cars = vehicles(candidate)
    except CliError:
        raise CliError('renewal_validation_failed', '新令牌未通过车辆查询验证，原配置已保留。') from None
    if selected_vid is not None and selected_vid != settings.vid:
        available_car(cars, selected_vid)
    elif selected_vid is None and hint is not None:
        resolve_car(cars, hint)
    elif not discovery and settings.vid not in cars:
        raise CliError('renewal_vehicle_mismatch', '新令牌无法查到原绑定车辆，原配置已保留。')
    save_settings(path, settings, {'serviceToken': service_token}, binding_key(candidate, settings.vid, settings.chat_id))
    return candidate, cars


def vehicle_vin(car):
    vin = car.get('vin')
    if isinstance(vin, str) and vin:
        return vin
    encoded = car.get('encodeVin')
    if not isinstance(encoded, str):
        return None
    try:
        decoded = b64decode(encoded, validate=True)
        vin = decoded.decode('ascii')
    except ValueError:
        return None
    if re.fullmatch(r'[A-HJ-NPR-Z0-9]{17}', vin) and b64encode(decoded).decode('ascii') == encoded:
        return vin
    return None


def profile(app, vid, *, details=False, car=None):
    if car is None:
        car = available_car(vehicles(app), vid)
    owner = None
    if 'mobileid' in app:
        try:
            data = request_data(OWNER, {'vidList': [vid]}, app, timeout=2)
        except CliError as error:
            if error.code in ('upstream_auth', 'upstream_forbidden'):
                raise
        else:
            entries = data.get('keyInfos')
            if isinstance(entries, list):
                owners = [row.get('userInfo') for row in entries if isinstance(row, dict)
                          and row.get('vid') == vid and row.get('isOwner') is True]
                if len(owners) == 1 and isinstance(owners[0], dict):
                    owner = owners[0]
    fields: dict[str, Any] = display_fields(car, owner)
    if vin := vehicle_vin(car):
        fields['vin'] = vin
    if details:
        fields['vehicleDetails'] = car
    if 'mobileid' in app:
        try:
            return {**fields, **mileage(app, vid)}
        except CliError as error:
            if error.code in ('upstream_auth', 'upstream_forbidden'):
                raise
    return fields


def mileage(app, vid):
    mobile_id = app.get('mobileid')
    if not mobile_id:
        return {}
    data = request_data(SUBSCRIPTIONS, {
        'vid': vid, 'iids': [ODOMETER], 'mobileId': mobile_id, 'subId': f'{mobile_id}carControl',
        'ignoreSessionDurationLimit': False, 'topics': [],
    }, app)
    entries = data.get('properties')
    if isinstance(entries, list) and data.get('vid', vid) == vid:
        matches = [row for row in entries if isinstance(row, dict) and row.get('iid') == ODOMETER]
        if len(matches) == 1 and matches[0].get('vid', vid) == vid:
            value = matches[0].get('value')
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                try:
                    km = float(value)
                except (ValueError, OverflowError):
                    pass
                else:
                    if 0 <= km < float('inf'):
                        return {'mileageKm': int(km) if km.is_integer() else km}
    return {}


def envelope(value):
    return {'payload': b64encode(json.dumps(value).encode('utf-8')).decode('ascii')}


def unpack(value):
    content = json.loads(b64decode(value['payload'], validate=True))
    if not isinstance(content, dict):
        raise ValueError('invalid payload')
    return content


def chat_headers(app, accept):
    return {'Cookie': f"serviceToken={app['serviceToken']}", 'Accept': accept}


def check_chat_access(payload):
    if auth_failed(payload):
        raise CliError('upstream_auth', AUTH_MESSAGE)
    if payload.get('code') in (403, '403') or payload.get('status') in (403, '403', 'forbidden'):
        raise CliError('upstream_forbidden', FORBIDDEN_MESSAGE)


def chat_session(app, vid):
    headers = chat_headers(app, 'application/json')
    try:
        with post(CHAT_HOST, '/api/v1/chat/create', envelope({'vid': vid}), headers, 10) as response:
            data = json.load(response)
        if isinstance(data, dict):
            check_chat_access(data)
        session = unpack(data)
        check_chat_access(session)
        chat_id = session.get('chatId')
        if valid_vid(chat_id):
            return chat_id
    except (HTTPException, OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    raise CliError('session_setup_failed', '未能创建小米车辆助手会话，请检查 App 中的车辆助手是否可用。')


def saved_vehicle_sessions(cache, scope):
    try:
        saved = json.loads(cache.read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    sessions = saved.get('sessions') if isinstance(saved, dict) and saved.get('scope') == scope else None
    return sessions if isinstance(sessions, dict) else {}


def vehicle_session_scope(settings):
    return binding_key({'cUserId': settings.app['cUserId']}, settings.vid, settings.chat_id)


def vehicle_chat_id(path, settings, vid):
    if vid == settings.vid:
        if settings.chat_id is None:
            raise CliError('session_missing', '已有车辆绑定缺少车辆助手会话，请运行一次 bind。')
        return settings.chat_id
    scope = vehicle_session_scope(settings)
    cache = path.parent / '.car-sessions.json'
    temp = None
    try:
        with settings_lock(path):
            if read_settings(path).draft_binding != settings.draft_binding:
                raise CliError('settings_changed', '技能目录中的 .env 已被修改，请检查当前配置后重试。')
            sessions = saved_vehicle_sessions(cache, scope)
            if valid_vid(sessions.get(vid)):
                return sessions[vid]
            chat_id = chat_session(settings.app, vid)
            sessions[vid] = chat_id
            with NamedTemporaryFile(dir=path.parent, prefix='.car-sessions.', mode='w',
                                    encoding='utf-8', delete=False) as stream:
                temp = Path(stream.name)
                json.dump({'scope': scope, 'sessions': sessions}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(cache)
            temp = None
            return chat_id
    except OSError:
        raise CliError('storage_unavailable', '无法读取或保存本地车辆助手会话。') from None
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def chat_events(stream):
    event, lines = '', []
    while line := stream.readline():
        line = line.rstrip(b'\r\n').decode('utf-8')
        if not line:
            if lines:
                item = unpack(json.loads('\n'.join(lines)))
                if event not in ('', 'message', item.get('type')):
                    raise ValueError('event type mismatch')
                yield item
            event, lines = '', []
        else:
            field, _, value = line.partition(':')
            if field == 'event':
                event = value.removeprefix(' ')
            elif field == 'data':
                lines.append(value.removeprefix(' '))
    if event or lines:
        raise ValueError('unfinished event')


def chat(app, vid, chat_id, message, path=None, *, default_binding=None):
    if chat_id is None:
        raise CliError('session_missing', '已有车辆绑定缺少车辆助手会话，请运行一次 bind。')
    body = envelope({'vid': vid, 'chatId': chat_id, 'requestType': 'chat',
                     'content_blocks': [{'type': 'text', 'text': message}]})
    headers = chat_headers(app, 'text/event-stream')
    text, app_only = '', False
    cards, frames = [], []
    credentials = set(app.values())
    try:
        with post(CHAT_HOST, '/api/v1/chat/stream', body, headers, 45) as response:
            if response.headers.get_content_type() != 'text/event-stream':
                raise ValueError('content type')
            for item in chat_events(response):
                frames.append(item)
                kind, status = item.get('type'), item.get('status')
                check_chat_access(item)
                if kind == 'error' or 'error' in item:
                    break
                if kind == 'agent_response':
                    if status not in (None, '', 'success'):
                        break
                    content = item.get('response')
                    if isinstance(content, str) and item.get('response_type') in (None, '', 'text'):
                        if content.strip():
                            text = content
                    elif item.get('response_type') == 'gen_ui' and isinstance(content, dict):
                        cards.append(content)
                    else:
                        app_only = True
                if kind == 'done':
                    if status == 'success' and item.get('done', True) is True and (text or cards or app_only):
                        parking = [gallery for card in cards if (gallery := extract_parking_card(card)) is not None]
                        if parking:
                            return parking_reply(parking, text, credentials, photo_cache())
                        if any(value in text for value in credentials if len(value) >= 5):
                            break
                        parts, drafts = [], []
                        for card in cards:
                            rendered, pending = render_card(card, credentials)
                            if rendered:
                                parts.append(rendered)
                            else:
                                app_only = True
                            drafts.extend(pending)
                        if drafts:
                            # A draft card takes precedence over claims in accompanying prose.
                            text = ''
                        elif len(parts) == 1 and text.strip() and text.strip() in parts[0]:
                            text = ''
                        result = {'text': '\n\n'.join(dict.fromkeys(filter(None, [text, *parts]))),
                                  'appOnlyContent': app_only}
                        if drafts:
                            registered = []
                            if path:
                                binding = default_binding or binding_key(app, vid, chat_id)
                                with current_draft_binding(path, binding) as current:
                                    if current:
                                        registered = register_drafts_locked(path, app, vid, chat_id, frames, drafts,
                                                                            default_binding=default_binding)
                            task_drafts = [entry for entry in registered if entry['kind'] != VEHICLE_CONTROL]
                            vehicle_confirmations = [entry for entry in registered if entry['kind'] == VEHICLE_CONTROL]
                            if task_drafts:
                                result['taskDrafts'] = task_drafts
                            if vehicle_confirmations:
                                result['vehicleControlConfirmations'] = vehicle_confirmations
                            if len(registered) != len(drafts):
                                result['appOnlyContent'] = True
                        return result
                    break
    except (HTTPException, OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    raise CliError('upstream_incomplete', '未收到小米车辆助手的完整回复。请求可能已送达。')


@contextmanager
def prepare_action(path, settings, operation, ref, kind):
    binding = settings.draft_binding
    with ExitStack() as lock:
        if not lock.enter_context(current_draft_binding(path, binding)):
            raise DraftError('draft_binding_changed', '这份确认属于旧的登录状态或绑定，请重新获取并确认。')
        records, record = find_draft_locked(path, binding, ref, kind)
        vid, chat_id = settings.vid, settings.chat_id
        if target := record.get('target'):
            vid, chat_id = target['vid'], target['chatId']
            if target['binding'] != binding_key(settings.app, vid, chat_id):
                raise DraftError('draft_binding_changed', '原车辆会话已失效，请重新获取并确认。')
            if kind == VEHICLE_CONTROL and operation == 'confirm':
                sessions = saved_vehicle_sessions(path.parent / '.car-sessions.json', vehicle_session_scope(settings))
                if sessions.get(vid) != chat_id:
                    raise DraftError('draft_binding_changed', '原车辆会话已失效，请重新获取并确认。')
        if operation == 'confirm':
            if chat_id is None:
                raise CliError('session_missing', '已有车辆绑定缺少车辆助手会话，请运行一次 bind。')
            available_car(vehicles(settings.app), vid)
        consume_draft_locked(path, records, ref, record)
        # Keep a vehicle approval bound to the current settings until its one submission completes.
        if kind != VEHICLE_CONTROL:
            lock.close()
        yield vid, chat_id, record['payload']


def submission_frames(app, body, *, expected_chat=None):
    frames = []
    with post(CHAT_HOST, '/api/v1/chat/stream', envelope(body), chat_headers(app, 'text/event-stream'), 45) as response:
        if response.headers.get_content_type() != 'text/event-stream':
            raise ValueError('content type')
        for item in chat_events(response):
            check_chat_access(item)
            if expected_chat is not None and item.get('chat_id', expected_chat) != expected_chat:
                raise ValueError('unexpected chat')
            if (frames and frames[0].get('type') == 'query_created'
                    and frames[-1].get('type') != 'done'
                    and item.get('type') in PREVIEW_STAGES and 'error' not in item
                    and item.get('status') in (None, '', 'success', 'running')
                    and item.get('query_id') in (None, frames[0].get('query_id'))):
                continue
            frames.append(item)
            if len(frames) > 3 or (expected_chat is not None and item.get('type') == 'done'):
                break
    return frames


def submit_task(app, vid, chat_id, draft):
    body = commit_body(draft, vid, chat_id)
    reason = '缺少任务回执或结束事件'
    try:
        frames = submission_frames(app, body)
    except (HTTPException, OSError, KeyError, TypeError, ValueError, RecursionError):
        frames = []
        reason = '收到的响应流不完整或格式无法解析'
    if len(frames) > 3:
        reason = '响应包含额外的业务事件'
    if len(frames) == 3:
        created, business, done = frames
        query = created.get('query_id')
        result = business.get('response')
        receipt = result.get('workspace_action_result') if isinstance(result, dict) else None
        reason = '响应事件或回执与本次确认不匹配'
        if (valid_id(query) and query != draft['query']
                and all(frame.get('query_id') == query and 'error' not in frame for frame in frames)
                and [frame.get('type') for frame in frames] == ['query_created', 'agent_response', 'done']
                and business.get('response_type') == 'biz_data' and business.get('status') in (None, '', 'success')
                and isinstance(receipt, dict) and receipt.get('item_id') == body['workspaceAction']['item_id']
                and receipt.get('action') == 'commit' and done.get('done', True) is True):
            status = receipt.get('execution_status')
            if status == 'success' and done.get('status') == 'success':
                label = {'delete': '已删除', 'create': '已创建', 'update': '已修改'}[draft['intent']]
                return {'text': f'{label}「{draft["title"]}」。', 'appOnlyContent': False}
            if status in ('failed', 'failure', 'rejected', 'canceled', 'cancelled'):
                raise CliError('task_rejected', '小米未完成这项任务操作。')
            reason = '回执或结束事件未确认操作成功'
    raise CliError('task_unverified', f'未能验证任务操作结果（{reason}），请查询任务状态后再操作。')


def submit_vehicle_control(app, vid, chat_id, draft):
    body = commit_body(draft, vid, chat_id)
    try:
        frames = submission_frames(app, body, expected_chat=chat_id)
    except CliError as error:
        if error.code == 'upstream_auth':
            raise
        frames = []
    except (HTTPException, OSError, KeyError, TypeError, ValueError, RecursionError, KeyboardInterrupt):
        frames = []
    if len(frames) == 3:
        created, reply, done = frames
        query = created.get('query_id')
        text = reply.get('response')
        resolution = body['interactionResolution']
        secrets = set(app.values()) | {resolution[key] for key in RESOLUTION_FIELDS}
        if (valid_id(query) and query != draft['query']
                and [frame.get('type') for frame in frames] == ['query_created', 'agent_response', 'done']
                and all(frame.get('query_id') == query and frame.get('chat_id') == chat_id
                        and 'error' not in frame for frame in frames)
                and created.get('status') in (None, '', 'success', 'running')
                and reply.get('status') in (None, '', 'success') and reply.get('response_type') == 'text'
                and isinstance(text, str) and text.strip()
                and not any(secret == text or len(secret) >= 5 and secret in text for secret in secrets)
                and done.get('status') == 'success' and done.get('done') is True):
            return {'text': text, 'appOnlyContent': False}
    raise CliError('vehicle_control_unverified', VEHICLE_CONTROL_UNVERIFIED)


def read_message(message=None):
    try:
        value = sys.stdin.buffer.read() if message is None else message.encode('utf-8')
        if not value.strip():
            raise ValueError('message length')
        return value.decode('utf-8')
    except (ValueError, OSError):
        raise CliError('invalid_message', '请通过位置参数或标准输入提供一条 UTF-8 消息。') from None


def describe_vehicles(cars, default):
    entries = []
    for vid, car in cars.items():
        entry = {'vid': vid, **display_fields(car), 'isDefault': vid == default}
        if vin := vehicle_vin(car):
            entry['vin'] = vin
        entries.append(entry)
    return {'vehicles': entries}


def run_bound(path, settings, args):
    command = args.command
    action_command = command in ('task', 'vehicle-control')
    kind = VEHICLE_CONTROL if command == 'vehicle-control' else None
    if command == 'vehicles' and (not settings.app or settings.vid is None):
        app = settings.app
        if not app:
            app = {**exchange_session(settings.renewal), 'mobileid': settings.renewal['deviceId']}
        return describe_vehicles(vehicles(app), None)
    if not settings.app or settings.vid is None:
        raise CliError('not_bound', '请先运行 bind 绑定车辆。')
    notice = {'sessionRenewed': True, 'sessionNotice': RENEWED_MESSAGE}
    if command == 'renew':
        renew_settings(path, settings)
        return notice
    if action_command and args.operation == 'cancel':
        with prepare_action(path, settings, args.operation, args.ref, kind):
            return {'text': '已放弃本次确认。', 'appOnlyContent': False}

    hint = getattr(args, 'car', None)
    vid = settings.vid if hint is None else None
    message = read_message(args.message) if command == 'chat' else None
    submitted = False
    cars = None
    for renewed in (False, True):
        app = settings.app
        try:
            if action_command:
                with prepare_action(path, settings, args.operation, args.ref, kind) as (vid, chat_id, draft):
                    submitted = True
                    submit = submit_vehicle_control if kind == VEHICLE_CONTROL else submit_task
                    return submit(app, vid, chat_id, draft)
            if cars is None:
                cars = vehicles(app)
            if command == 'vehicles':
                result = describe_vehicles(cars, settings.vid)
            else:
                if vid is None:
                    vid = resolve_car(cars, hint)
                car = available_car(cars, vid)
                if command == 'profile':
                    result = profile(app, vid, details=args.details, car=car)
                else:
                    chat_id = vehicle_chat_id(path, settings, vid)
                    default_binding = settings.draft_binding if vid != settings.vid else None
                    submitted = True
                    result = chat(app, vid, chat_id, message, path, default_binding=default_binding)
                    confirmations = result.get('vehicleControlConfirmations')
                    if hint is not None or confirmations:
                        result['vehicle'] = {'vid': vid, **display_fields(car)}
                        if confirmations and (vin := vehicle_vin(car)):
                            result['vehicle']['vin'] = vin
            return {**result, **notice} if renewed else result
        except CliError as error:
            if error.code != 'upstream_auth' or renewed or not settings.renewal:
                if submitted and kind == VEHICLE_CONTROL and error.code == 'upstream_auth':
                    raise CliError('vehicle_control_unverified', f'{VEHICLE_CONTROL_UNVERIFIED} {error}') from None
                parts = [str(error)]
                if renewed:
                    parts.append(RENEWED_MESSAGE)
                if submitted and error.code == 'upstream_auth':
                    parts.append(SUBMISSION_MESSAGE)
                if len(parts) > 1:
                    raise CliError(error.code, ' '.join(parts)) from None
                raise
        try:
            candidate, cars = renew_settings(path, settings, selected_vid=vid, hint=hint,
                                             discovery=command == 'vehicles')
        except (CliError, RenewalError) as error:
            if submitted and kind == VEHICLE_CONTROL:
                raise CliError('vehicle_control_unverified', f'{VEHICLE_CONTROL_UNVERIFIED} {error}') from None
            if submitted:
                raise CliError(error.code, f'{error} {SUBMISSION_MESSAGE}') from None
            raise
        if submitted:
            raise CliError('session_renewed_request_unverified', f'{RENEWED_MESSAGE} {SUBMISSION_MESSAGE}')
        if action_command:
            raise DraftError('draft_binding_changed', RENEWED_MESSAGE)
        settings = replace(settings, app=candidate)


def main(argv=None):
    parser = argparse.ArgumentParser(description='小米车辆助手对话和基础车辆资料。')
    sub = parser.add_subparsers(dest='command', required=True)
    car_help = '按车辆名、车型、车牌或 VIN 选车，完整匹配优先，其次按片段唯一匹配'
    bind_command = sub.add_parser('bind', help='读取技能目录的 .env 并绑定车辆')
    bind_command.add_argument('--car', help=car_help)
    for name, description in [('vehicles', '列出当前账号的本人车辆和授权车辆'),
                              ('profile', '查询基础车辆资料'),
                              ('renew', '续期登录状态并保留原绑定'),
                              ('chat', '将原话转发给小米车辆助手')]:
        command = sub.add_parser(name, help=description)
        command.add_argument('--json', action='store_true', help='输出 JSON')
        if name in ('profile', 'chat'):
            command.add_argument('--car', help=car_help)
        if name == 'profile':
            command.add_argument('--details', action='store_true', help='一并显示所选车辆的详细字段')
        elif name == 'chat':
            command.add_argument('message', nargs='?', help='消息原文，省略时读取标准输入')
    for name, help_text in [('task', '确认或放弃指定任务草稿'), ('vehicle-control', '确认或放弃指定车辆操作')]:
        action = sub.add_parser(name, help=help_text)
        action.add_argument('operation', choices=['confirm', 'cancel'])
        action.add_argument('ref', help='已展示的确认编号')
        action.add_argument('--json', action='store_true', help='输出 JSON')
    args = parser.parse_args(argv)
    as_json = getattr(args, 'json', False)
    path = settings_path()
    try:
        if args.command == 'bind':
            fields = bind(path, args.car)
        else:
            fields = run_bound(path, read_settings(path), args)
        if as_json:
            print(json.dumps(fields, ensure_ascii=False))
        elif args.command in ('chat', 'task', 'vehicle-control'):
            if vehicle := fields.get('vehicle'):
                label = vehicle.get('carPlate') or vehicle.get('name') or vehicle.get('vin') or vehicle.get('model')
                print(f'车辆 {label}' if label else '车辆')
            if fields['text']:
                print(fields['text'])
            if fields['appOnlyContent']:
                print(INCOMPLETE_CONTENT)
            for draft in fields.get('taskDrafts', []):
                print(f'{draft["title"]} · 草稿编号 {draft["ref"]}')
            for confirmation in fields.get('vehicleControlConfirmations', []):
                print(f'车辆操作确认编号 {confirmation["ref"]}')
            if 'sessionNotice' in fields:
                print(fields['sessionNotice'])
        elif args.command == 'vehicles':
            if not fields['vehicles']:
                print('当前账号没有可用车辆。')
            for vehicle in fields['vehicles']:
                label = ' · '.join(str(vehicle[key]) for key in ('name', 'model', 'carPlate', 'vin') if key in vehicle)
                suffix = '（默认车辆）' if vehicle['isDefault'] else ''
                print(f'{label or "车辆"}{suffix}')
            if 'sessionNotice' in fields:
                print(fields['sessionNotice'])
        else:
            if args.command == 'bind':
                print('已绑定车辆。')
            elif not any(key in fields for key in (*LABELS, 'vehicleDetails')) and args.command == 'profile':
                print('小米暂未返回可展示的车辆资料。')
            for key, value in fields.items():
                if key in LABELS:
                    print(f'{LABELS[key]} {value}')
                elif key == 'vehicleDetails':
                    print('车辆详细字段')
                    print(json.dumps(value, ensure_ascii=False, indent=2))
                elif key == 'sessionNotice':
                    print(value)
    except KeyboardInterrupt:
        print('已取消。', file=sys.stderr)
        return 130
    except (CliError, DraftError, RenewalError) as error:
        message = json.dumps({'code': error.code, 'message': str(error)}, ensure_ascii=False) if as_json else str(error)
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
