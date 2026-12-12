"""Validate and store the pending actions offered by Xiaomi assistant cards."""

from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from uuid import uuid4

from assistant_cards import VEHICLE_CONTROL, obj

ID = re.compile(r'[A-Za-z0-9_.:-]{1,256}')
REF = re.compile(r'[a-f0-9]{32}')
DIGEST = re.compile(r'[a-f0-9]{64}')
PREVIEW_STAGES = {'progress', 'internal_link', 'phoenix_trace_link', 'text', 'thinking', 'thinking_chunk', 'runtime_log'}
ACTION_FIELDS = {'item_id', 'card_id', 'intent', 'draft_state', 'draft_version'}
RESOLUTION_FIELDS = {'state_version', 'action_hash', 'approval_token', 'pending_state_ref'}


class DraftError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def valid_id(value):
    return isinstance(value, str) and bool(ID.fullmatch(value))


def valid_vid(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[^\s\x00-\x1f\x7f]{1,256}', value))


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def commit_body(draft, vid, chat_id):
    return {'vid': vid, 'chatId': chat_id, 'requestType': 'chat', **draft['commit']}


def valid_action(action, intent):
    return (valid_id(action.get('item_id')) and valid_id(action.get('card_id'))
            and action.get('draft_state') == 'draft' and type(action.get('draft_version')) is int
            and action['draft_version'] == 1 and action.get('intent') == intent
            and action.get('action') == 'commit')


def valid_commit(commit, intent, title):
    action = obj(commit.get('workspaceAction'))
    if not valid_action(action, intent):
        return False
    if set(commit) == {'workspaceAction'}:
        allowed = action.get('allowed_actions')
        return (set(action) == ACTION_FIELDS | {'action', 'allowed_actions'}
                and intent in ('create', 'delete', 'update') and isinstance(allowed, list) and bool(allowed)
                and all(obj(entry).get('type') == 'commit' and nonempty(entry.get('value'))
                        and all(type(value) in (type(None), str, int, float, bool) for value in entry.values())
                        for entry in allowed))
    updates = commit.get('cardUpdates')
    if (set(commit) != {'workspaceAction', 'cardUpdates'} or set(action) != ACTION_FIELDS | {'action'}
            or intent != 'create' or not isinstance(updates, list) or len(updates) != 1):
        return False
    update = obj(updates[0])
    data = obj(update.get('update_data'))
    trigger = obj(data.get('trigger'))
    actions = data.get('actions')
    return (set(update) == {'item_id', 'update_data'} and update['item_id'] == action['item_id']
            and data.get('title') == title and all(nonempty(trigger.get(field)) for field in
                ('scheduler_type', 'scheduler_value', 'display_time', 'repeat_type'))
            and isinstance(actions, list) and bool(actions)
            and all(nonempty(obj(entry).get('action_key')) and nonempty(entry.get('value')) for entry in actions))


def valid_vehicle_commit(commit):
    if set(commit) != {'content_blocks', 'interactionResolution', 'cardUpdates'}:
        return False
    blocks, resolution, updates = commit['content_blocks'], obj(commit['interactionResolution']), commit['cardUpdates']
    if (not isinstance(blocks, list) or len(blocks) != 1 or set(obj(blocks[0])) != {'type', 'text'}
            or blocks[0]['type'] != 'text' or not nonempty(blocks[0]['text'])
            or set(resolution) != RESOLUTION_FIELDS | {'action'} or resolution['action'] != 'approve'
            or not all(nonempty(resolution[key]) for key in RESOLUTION_FIELDS)
            or not isinstance(updates, list) or not updates):
        return False
    for update in map(obj, updates):
        data = obj(update.get('update_data'))
        controls = data.get('controls')
        if (set(update) != {'pending_state_ref', 'update_data'}
                or update['pending_state_ref'] != resolution['pending_state_ref'] or set(data) != {'controls'}
                or not isinstance(controls, list) or not controls):
            return False
        for control in map(obj, controls):
            value = control.get('value')
            if (set(control) != {'ability_id', 'value'} or type(control['ability_id']) is not int
                    or type(value) not in (int, str, bool, float)
                    or (type(value) is float and not isfinite(value))):
                return False
    return True


def vehicle_control_item(commit):
    return sha256(commit['interactionResolution']['pending_state_ref'].encode()).hexdigest()


def commit_data(draft):
    if draft['kind'] == VEHICLE_CONTROL:
        commit = draft['commit']
        return commit if valid_vehicle_commit(commit) else None
    workspace = draft['task']['workspace']
    intent, title = draft['intent'], draft['name']
    if draft['kind'] == 'hyperTask':
        if ('action' in workspace
                or (intent in ('create', 'update') and not any(label == '动作' and value for label, value in draft['fields']))
                or (intent == 'delete' and re.fullmatch(r'(?:确认)?(?:删除|移除)?(?:这(?:些|个)|所选)?(?:超级)?任务(?:确认)?', title))):
            return None
        commit = {'workspaceAction': {**workspace, 'action': 'commit'}}
    else:
        if set(workspace) != {'workspaceAction', 'cardUpdates'}:
            return None
        commit = {'workspaceAction': workspace['workspaceAction'], 'cardUpdates': workspace['cardUpdates']}
    return commit if valid_commit(commit, intent, title) else None


def binding_key(app, vid, chat_id):
    material = json.dumps([app, vid, chat_id], sort_keys=True).encode()
    return sha256(material).hexdigest()


def draft_binding_key(app, vid, chat_id):
    return binding_key({key: value for key, value in app.items() if key != 'serviceToken'}, vid, chat_id)


def registry_path(path):
    return path.parent / '.task-drafts' / 'drafts.json'


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate JSON key')
    return result


def finite_float(value):
    number = float(value)
    if not isfinite(number):
        raise ValueError('invalid JSON number')
    return number


def drafts_by_item(records):
    if not isinstance(records, dict):
        raise ValueError('invalid draft records')
    by_item = {}
    for ref, record in records.items():
        record = obj(record)
        kind = record.get('kind')
        handled = kind == VEHICLE_CONTROL and 'item' in record
        fields = {'binding', 'item' if handled else 'payload'}
        if kind == VEHICLE_CONTROL:
            fields.add('kind')
        if not REF.fullmatch(ref) or set(record) not in (fields, fields | {'target'}):
            raise ValueError('invalid draft record')
        binding = record['binding']
        if not isinstance(binding, str) or not DIGEST.fullmatch(binding):
            raise ValueError('invalid draft binding')
        target = obj(record.get('target'))
        if 'target' in record and (set(target) != {'vid', 'chatId', 'binding'}
                                   or not valid_vid(target['vid']) or not valid_vid(target['chatId'])
                                   or not isinstance(target['binding'], str) or not DIGEST.fullmatch(target['binding'])):
            raise ValueError('invalid draft target')
        if handled:
            item = record['item']
            if not isinstance(item, str) or not DIGEST.fullmatch(item):
                raise ValueError('invalid handled interaction')
        else:
            payload = obj(record['payload'])
            if (set(payload) != {'commit', 'query', 'intent', 'title'} or not valid_id(payload['query'])
                    or not nonempty(payload['title'])):
                raise ValueError('invalid draft payload')
            commit = obj(payload['commit'])
            if kind == VEHICLE_CONTROL:
                if payload['intent'] != 'approve' or not valid_vehicle_commit(commit):
                    raise ValueError('invalid vehicle control payload')
                item = vehicle_control_item(commit)
            else:
                if not valid_commit(commit, payload['intent'], payload['title']):
                    raise ValueError('invalid task payload')
                item = commit['workspaceAction']['item_id']
        key = binding, target.get('vid'), target.get('chatId'), kind, item
        if key in by_item:
            raise ValueError('duplicate draft item')
        by_item[key] = ref
    return by_item


# All registry operations run under the caller's settings lock, including reads.
def read_registry_locked(path):
    file = registry_path(path)
    try:
        try:
            stream = file.open(encoding='utf-8')
        except FileNotFoundError:
            if file.is_symlink() or (not file.parent.exists() and file.parent.is_symlink()):
                raise
            return {}, {}
        with stream:
            document = json.load(stream, object_pairs_hook=unique_object,
                                 parse_float=finite_float, parse_constant=finite_float)
        if set(obj(document)) != {'drafts'}:
            raise ValueError('invalid draft registry')
        records = document['drafts']
        return records, drafts_by_item(records)
    except (OSError, ValueError, RecursionError):
        raise DraftError('draft_storage', '无法访问本地待确认记录。') from None


def write_registry_locked(path, records):
    file = registry_path(path)
    temp = None
    try:
        file.parent.mkdir(mode=0o700, exist_ok=True)
        with NamedTemporaryFile(dir=file.parent, prefix='.drafts.', delete=False,
                                mode='w', encoding='utf-8') as stream:
            temp = Path(stream.name)
            json.dump({'drafts': records}, stream, ensure_ascii=False, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        temp.replace(file)
        temp = None
        if os.name != 'nt':
            directory = os.open(file.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    except (OSError, ValueError, RecursionError):
        raise DraftError('draft_storage', '无法访问本地待确认记录。') from None
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def remove_binding_locked(path, *bindings):
    records, _ = read_registry_locked(path)
    remaining = {ref: record for ref, record in records.items() if record['binding'] not in bindings}
    if len(remaining) != len(records):
        write_registry_locked(path, remaining)


def migrate_binding_locked(path, app, vid, chat_id):
    legacy = binding_key(app, vid, chat_id)
    binding = draft_binding_key(app, vid, chat_id)
    records, _ = read_registry_locked(path)
    changed = False
    for record in records.values():
        if record['binding'] != legacy:
            continue
        if target := record.get('target'):
            target_vid, target_chat = target['vid'], target['chatId']
            if target['binding'] != binding_key(app, target_vid, target_chat):
                raise DraftError('draft_storage', '无法验证本地待确认记录的车辆会话。')
            target['binding'] = draft_binding_key(app, target_vid, target_chat)
        record['binding'] = binding
        changed = True
    if changed:
        write_registry_locked(path, records)


def register_drafts_locked(path, app, vid, chat_id, frames, drafts, *, default_binding=None):
    if len(frames) < 3:
        return []
    query = frames[0].get('query_id')
    if frames[0].get('type') != 'query_created' or not valid_id(query) or frames[-1].get('query_id') != query:
        return []
    ui = [frame for frame in frames[1:-1] if frame.get('type') == 'agent_response']
    if (len(ui) != 1 or ui[0].get('query_id') != query or ui[0].get('response_type') != 'gen_ui'
            or any(frame.get('type') not in PREVIEW_STAGES | {'agent_response'} or frame.get('query_id') not in (None, query)
                   for frame in frames[1:-1])):
        return []
    session_binding = draft_binding_key(app, vid, chat_id)
    binding = default_binding or session_binding
    target = {'vid': vid, 'chatId': chat_id, 'binding': session_binding} if default_binding else {}
    records, by_item = read_registry_locked(path)
    initial_count = len(records)
    entries = []
    for draft in drafts:
        data = commit_data(draft)
        if data is None:
            continue
        kind = draft['kind']
        vehicle = kind == VEHICLE_CONTROL
        if vehicle and (frames[-1].get('done') is not True or any(
                frame.get('chat_id', chat_id if frame.get('type') in PREVIEW_STAGES else None) != chat_id
                for frame in frames)):
            continue
        payload = {'commit': data, 'query': query, 'intent': draft['intent'], 'title': draft['name']}
        encoded = json.dumps(payload, ensure_ascii=False)
        if any(secret in encoded for secret in app.values() if len(secret) >= 5):
            continue
        item = vehicle_control_item(data) if vehicle else data['workspaceAction']['item_id']
        key = binding, target.get('vid'), target.get('chatId'), VEHICLE_CONTROL if vehicle else None, item
        ref = by_item.get(key)
        if ref is None:
            ref = uuid4().hex
            if ref in records:
                continue
            by_item[key] = ref
            record = {'binding': binding, 'payload': payload}
            if target:
                record['target'] = target
            if vehicle:
                record['kind'] = VEHICLE_CONTROL
            records[ref] = record
        elif 'payload' not in records[ref] or json.dumps(records[ref]['payload'], ensure_ascii=False) != encoded:
            continue
        entry = {'ref': ref, 'kind': kind, 'intent': draft['intent'], 'title': draft['name']}
        if vehicle:
            entry['actions'] = [{'label': label, 'value': value} for label, value in draft['fields']]
        entries.append(entry)
    if len(records) != initial_count:
        write_registry_locked(path, records)
    return entries


def find_draft_locked(path, binding, ref, kind=None):
    if REF.fullmatch(ref):
        records, _ = read_registry_locked(path)
        record = records.get(ref)
        if record is not None and record.get('kind') == kind and 'payload' in record:
            if record['binding'] != binding:
                raise DraftError('draft_binding_changed', '这份确认属于旧的车辆绑定，请重新获取并确认。')
            return records, record
    raise DraftError('draft_unavailable', '找不到这份待确认记录，或记录已处理。')


def consume_draft_locked(path, records, ref, record):
    if record.get('kind') == VEHICLE_CONTROL:
        # Remember the handled interaction without retaining its approval token.
        records[ref] = {key: value for key, value in record.items() if key != 'payload'}
        records[ref]['item'] = vehicle_control_item(record['payload']['commit'])
    else:
        del records[ref]
    write_registry_locked(path, records)
