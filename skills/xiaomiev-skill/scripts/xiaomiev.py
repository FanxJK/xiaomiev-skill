#!/usr/bin/env python3
import argparse
from base64 import b64decode, b64encode
from contextlib import contextmanager
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from typing import Any

from assistant_cards import render_card
from parking_photos import extract_parking_card, parking_reply
from task_drafts import DraftError, commit_body, register_drafts, take_draft, valid_id


HOST = 'mobile.iccc.xiaomiev.com'
CHAT_HOST = 'chat.iccc.xiaomiev.com'
LIST = '/mobile/clientbusiness/IcccUserAuthService/getUserCarListV3'
SUBSCRIPTIONS = '/mobile/clientbusiness/IcccCarControlService/subscriptions'
OWNER = '/mobile/physicalkey/physical-key/batch-query'
ODOMETER = '13.2.1'
CREDENTIALS = ('serviceToken', 'cUserId', 'mobileid')
LABELS = {'name': '车辆昵称', 'model': '型号', 'carPlate': '车牌',
          'otaVersion': 'OTA 版本', 'version': '车机完整版本',
          'ownerNickname': '车主昵称', 'mileageKm': '累计里程（公里）'}
AUTH_MESSAGE = '小米拒绝了当前登录状态，请更新 .env 后重新运行 bind。'
INCOMPLETE_CONTENT = '本次回复有部分内容未能显示，或有操作未能确认。'


class CliError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def app_fields(fields):
    app = {}
    for key in CREDENTIALS:
        value = fields.get(key)
        if key == 'mobileid' and not value:
            continue
        if not isinstance(value, str) or not re.fullmatch(r'[\x21-\x7e]{1,4096}', value):
            raise ValueError('credential')
        if any(char in value for char in '";,\\'):
            raise ValueError('credential')
        app[key] = value
    return app


def read_settings(path):
    try:
        with path.open(encoding='utf-8-sig') as stream:
            fields = {}
            for line in stream:
                key, separator, value = line.partition('=')
                key = key.strip()
                if key in (*CREDENTIALS, 'vid', 'chatId'):
                    if not separator or key in fields:
                        raise ValueError('assignment')
                    fields[key] = value.strip()
        app = app_fields(fields)
        vid, chat_id = fields.get('vid') or None, fields.get('chatId') or None
        if any(value is not None and not valid_vid(value) for value in (vid, chat_id)):
            raise ValueError('binding')
        return app, vid, chat_id
    except FileNotFoundError:
        raise CliError('not_bound', '请在技能目录创建 .env，填写小米汽车 App 凭据后运行 bind。') from None
    except OSError:
        raise CliError('storage_unavailable', '无法读取技能目录中的 .env，请检查文件是否可读。') from None
    except ValueError:
        raise CliError('invalid_credentials', '请检查技能目录中的 .env，每行填写一个字段，且字段不可重复。') from None


def settings_path():
    return Path(__file__).resolve().parents[1] / '.env'


def valid_vid(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[^\s\x00-\x1f\x7f]{1,256}', value))


def save_settings(path, app, vid, chat_id):
    temp = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, prefix='.env.',
                               delete=False) as stream:
            temp = Path(stream.name)
            fields = {key: app.get(key, '') for key in CREDENTIALS}
            for key, value in {**fields, 'vid': vid, 'chatId': chat_id or ''}.items():
                stream.write(f'{key}={value}\n')
        temp.replace(path)
        temp = None
    except OSError:
        raise CliError('storage_unavailable', '无法保存技能目录中的 .env，请检查目录权限。') from None
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


@contextmanager
def post(host, route, body, headers, timeout):
    connection = HTTPSConnection(host, timeout=timeout)
    try:
        connection.request('POST', route, json.dumps(body), {'Content-Type': 'application/json', **headers})
        with connection.getresponse() as response:
            if response.status in (401, 403):
                raise CliError('upstream_auth', AUTH_MESSAGE)
            if response.status != 200:
                raise CliError('upstream_error', '小米服务未返回成功响应。')
            yield response
    finally:
        connection.close()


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
        with post(HOST, route, body, headers, timeout) as response:
            payload = json.load(response)
    except TimeoutError:
        raise CliError('upstream_timeout', '查询小米汽车服务超时。') from None
    except (HTTPException, OSError, ValueError, RecursionError):
        raise CliError('upstream_error', '无法读取小米汽车服务响应。') from None

    if not isinstance(payload, dict):
        raise CliError('upstream_error', '小米汽车服务返回了无法识别的响应。')
    code = payload.get('code')
    if code in (401, 403, '401', '403'):
        raise CliError('upstream_auth', AUTH_MESSAGE)
    data = payload.get('data')
    if code not in (None, 0, 200) or not isinstance(data, dict):
        raise CliError('upstream_error', '小米汽车服务未返回有效数据。')
    return data


def vehicles(app):
    data = request_data(LIST, {'viewList': ['SIDE_VIEW_DARK', 'TOP_VIEW_DARK',
                                           'OBLIQUE_VIEW_HALF', 'SIDE_VIEW_DARK_HD']}, app)
    cars = data.get('ownCarList')
    if not isinstance(cars, list) or any(not isinstance(car, dict) or not valid_vid(car.get('vid')) for car in cars):
        raise CliError('vehicle_list_unavailable', '小米未返回有效车辆列表。')
    by_id = {car['vid']: car for car in cars}
    if len(by_id) != len(cars):
        raise CliError('vehicle_list_unavailable', '小米返回的车辆列表有重复车辆。')
    return by_id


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
        raise CliError('vehicle_selection', '该账号有多辆车，请在本地交互终端选择。')
    options = list(cars)
    default = options.index(previous) + 1 if previous in cars else None
    for number, car in enumerate(cars.values(), 1):
        fields = display_fields(car)
        label = ' · '.join(dict.fromkeys(fields[key] for key in ('name', 'model') if key in fields))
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


def bind(path):
    app, previous, _ = read_settings(path)
    cars = vehicles(app)
    vid = select_car(cars, previous)
    save_settings(path, app, vid, chat_session(app, vid))
    return display_fields(cars[vid])


def profile(app, vid, *, details=False):
    car = vehicles(app).get(vid)
    if car is None:
        raise CliError('vehicle_not_available', '当前账号的车辆列表中找不到已绑定车辆，请重新绑定。')
    owner = None
    if 'mobileid' in app:
        try:
            data = request_data(OWNER, {'vidList': [vid]}, app, timeout=2)
        except CliError as error:
            if error.code == 'upstream_auth':
                raise
        else:
            entries = data.get('keyInfos')
            if isinstance(entries, list):
                owners = [row.get('userInfo') for row in entries if isinstance(row, dict)
                          and row.get('vid') == vid and row.get('isOwner') is True]
                if len(owners) == 1 and isinstance(owners[0], dict):
                    owner = owners[0]
    fields: dict[str, Any] = display_fields(car, owner)
    if details:
        fields['vehicleDetails'] = car
    if 'mobileid' in app:
        try:
            return {**fields, **mileage(app, vid)}
        except CliError:
            pass
    return fields


def mileage(app, vid):
    mobile_id = app.get('mobileid')
    if not mobile_id:
        raise CliError('mileage_unavailable', '读取累计里程需要在 .env 填写 mobileid 后重新运行 bind。')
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
    raise CliError('mileage_unavailable', '小米未返回该车辆的有效里程。')


def envelope(value):
    return {'payload': b64encode(json.dumps(value).encode('utf-8')).decode('ascii')}


def unpack(value):
    content = json.loads(b64decode(value['payload'], validate=True))
    if not isinstance(content, dict):
        raise ValueError('invalid payload')
    return content


def chat_headers(app, accept):
    return {'Cookie': f"serviceToken={app['serviceToken']}", 'Accept': accept}


def chat_session(app, vid):
    headers = chat_headers(app, 'application/json')
    try:
        with post(CHAT_HOST, '/api/v1/chat/create', envelope({'vid': vid}), headers, 10) as response:
            chat_id = unpack(json.load(response)).get('chatId')
        if valid_vid(chat_id):
            return chat_id
    except (HTTPException, OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    raise CliError('session_setup_failed', '未能创建小米车辆助手会话，请检查 App 中的车辆助手是否可用。')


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


def chat(app, vid, chat_id, message, path=None):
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
                if status in ('unauthorized', 'token_expired'):
                    raise CliError('upstream_auth', AUTH_MESSAGE)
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
                            home = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes').expanduser()
                            visual = os.environ.get('ORCA_CHAT_SCRATCH_DIR')
                            return parking_reply(parking, text, credentials, home.resolve() / 'cache/images/xiaomiev',
                                                 Path(visual) if visual else None)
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
                            registered = register_drafts(path, app, vid, chat_id, frames, drafts) if path else []
                            if registered:
                                result['taskDrafts'] = registered
                            if len(registered) != len(drafts):
                                result['appOnlyContent'] = True
                        return result
                    break
    except (HTTPException, OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    raise CliError('upstream_incomplete', '未收到小米车辆助手的完整回复。请求可能已送达。')


def task_action(path, app, vid, chat_id, operation, ref):
    if chat_id is None:
        raise CliError('session_missing', '已有车辆绑定缺少车辆助手会话，请运行一次 bind。')
    draft = take_draft(path, app, vid, chat_id, ref)
    if operation == 'cancel':
        return {'text': '已放弃本次确认。', 'appOnlyContent': False}
    body = commit_body(draft, vid, chat_id)
    frames = []
    intermediate = {'progress', 'text', 'thinking', 'thinking_chunk', 'runtime_log',
                    'internal_link', 'phoenix_trace_link'}
    reason = '缺少任务回执或结束事件'
    try:
        with post(CHAT_HOST, '/api/v1/chat/stream', envelope(body), chat_headers(app, 'text/event-stream'), 45) as response:
            if response.headers.get_content_type() != 'text/event-stream':
                raise ValueError('content type')
            for item in chat_events(response):
                if (frames and frames[0].get('type') == 'query_created'
                        and frames[-1].get('type') != 'done'
                        and item.get('type') in intermediate and 'error' not in item
                        and item.get('status') in (None, '', 'success', 'running')
                        and item.get('query_id') in (None, frames[0].get('query_id'))):
                    continue
                frames.append(item)
                if len(frames) > 3:
                    break
    except (HTTPException, OSError, KeyError, TypeError, ValueError, RecursionError):
        frames.clear()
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
                label = {'delete': '已删除', 'create': '已创建'}[draft['intent']]
                return {'text': f'{label}「{draft["title"]}」。', 'appOnlyContent': False}
            if status in ('failed', 'failure', 'rejected', 'canceled', 'cancelled'):
                raise CliError('task_rejected', '小米未完成这项任务操作。')
            reason = '回执或结束事件未确认操作成功'
    raise CliError('task_unverified', f'未能验证任务操作结果（{reason}），请查询任务状态后再操作。')


def read_message():
    try:
        value = sys.stdin.buffer.read()
        if not value.strip():
            raise ValueError('message length')
        return value.decode('utf-8')
    except (ValueError, OSError):
        raise CliError('invalid_message', '请通过标准输入提供一条 UTF-8 消息。') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description='小米车辆助手对话和基础车辆资料。')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('bind', help='读取技能目录的 .env 并绑定车辆')
    for name, description in [('profile', '查询基础车辆资料'), ('mileage', '读取累计里程'),
                              ('chat', '从标准输入读取原话并转发给小米车辆助手')]:
        command = sub.add_parser(name, help=description)
        command.add_argument('--json', action='store_true', help='输出 JSON')
        if name == 'profile':
            command.add_argument('--details', action='store_true', help='一并显示已绑定车辆的详细字段')
    action = sub.add_parser('task', help='确认或放弃指定任务草稿')
    action.add_argument('operation', choices=['confirm', 'cancel'])
    action.add_argument('ref', help='已展示草稿的 ref')
    action.add_argument('--json', action='store_true', help='输出 JSON')
    args = parser.parse_args(argv)
    as_json = getattr(args, 'json', False)
    path = settings_path()
    try:
        if args.command == 'bind':
            fields = bind(path)
        else:
            app, vid, chat_id = read_settings(path)
            if vid is None:
                raise CliError('not_bound', '请先运行 bind 绑定车辆。')
            if args.command == 'chat':
                fields = chat(app, vid, chat_id, read_message(), path)
            elif args.command == 'task':
                fields = task_action(path, app, vid, chat_id, args.operation, args.ref)
            elif args.command == 'profile':
                fields = profile(app, vid, details=args.details)
            else:
                fields = mileage(app, vid)
        if as_json:
            print(json.dumps(fields, ensure_ascii=False))
        elif args.command in ('chat', 'task'):
            if fields['text']:
                print(fields['text'])
            if 'orcaVisual' in fields:
                print(f'::orca-visual{{file={json.dumps(fields["orcaVisual"], ensure_ascii=False)}}}')
            else:
                for photo in fields.get('photos', []):
                    print(f'MEDIA:{photo["path"]}')
            if fields['appOnlyContent']:
                print(INCOMPLETE_CONTENT)
            for draft in fields.get('taskDrafts', []):
                print(f'{draft["title"]} · 草稿编号 {draft["ref"]}')
        else:
            if args.command == 'bind':
                print('已绑定车辆。')
            elif not fields:
                print('小米暂未返回可展示的车辆资料。')
            for key, value in fields.items():
                if key in LABELS:
                    print(f'{LABELS[key]} {value}')
                elif key == 'vehicleDetails':
                    print('车辆详细字段')
                    print(json.dumps(value, ensure_ascii=False, indent=2))
    except KeyboardInterrupt:
        print('已取消。', file=sys.stderr)
        return 130
    except (CliError, DraftError) as error:
        message = json.dumps({'code': error.code, 'message': str(error)}, ensure_ascii=False) if as_json else str(error)
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
