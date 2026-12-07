"""Validate and store the workspace actions offered by Xiaomi task cards."""

from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from uuid import uuid4

from assistant_cards import obj

ID = re.compile(r'[A-Za-z0-9_.:-]{1,256}')
REF = re.compile(r'[a-f0-9]{32}')
DIGEST = re.compile(r'[a-f0-9]{64}')
PREVIEW_STAGES = {'progress', 'internal_link', 'phoenix_trace_link', 'text', 'thinking', 'thinking_chunk', 'runtime_log'}
ACTION_FIELDS = {'item_id', 'card_id', 'intent', 'draft_state', 'draft_version'}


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


def commit_data(draft):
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
        if not REF.fullmatch(ref) or set(obj(record)) not in ({'binding', 'payload'}, {'binding', 'payload', 'target'}):
            raise ValueError('invalid draft record')
        binding, payload = record['binding'], record['payload']
        if not isinstance(binding, str) or not DIGEST.fullmatch(binding):
            raise ValueError('invalid draft binding')
        target = obj(record.get('target'))
        if 'target' in record and (set(target) != {'vid', 'chatId', 'binding'}
                                   or not valid_vid(target['vid']) or not valid_vid(target['chatId'])
                                   or not isinstance(target['binding'], str) or not DIGEST.fullmatch(target['binding'])):
            raise ValueError('invalid draft target')
        if (set(obj(payload)) != {'commit', 'query', 'intent', 'title'} or not valid_id(payload['query'])
                or not nonempty(payload['title'])
                or not valid_commit(obj(payload['commit']), payload['intent'], payload['title'])):
            raise ValueError('invalid draft payload')
        item = payload['commit']['workspaceAction']['item_id']
        key = binding, target.get('vid'), target.get('chatId'), item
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
        raise DraftError('draft_storage', '无法访问本地任务草稿。') from None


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
        raise DraftError('draft_storage', '无法访问本地任务草稿。') from None
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def remove_binding_locked(path, binding):
    records, _ = read_registry_locked(path)
    remaining = {ref: record for ref, record in records.items() if record['binding'] != binding}
    if len(remaining) != len(records):
        write_registry_locked(path, remaining)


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
    session_binding = binding_key(app, vid, chat_id)
    binding = default_binding or session_binding
    target = {'vid': vid, 'chatId': chat_id, 'binding': session_binding} if default_binding else {}
    records, by_item = read_registry_locked(path)
    initial_count = len(records)
    entries = []
    for draft in drafts:
        data = commit_data(draft)
        if data is None:
            continue
        payload = {'commit': data, 'query': query, 'intent': draft['intent'], 'title': draft['name']}
        encoded = json.dumps(payload, ensure_ascii=False)
        if any(secret in encoded for secret in app.values() if len(secret) >= 5):
            continue
        item = data['workspaceAction']['item_id']
        key = binding, target.get('vid'), target.get('chatId'), item
        ref = by_item.get(key)
        if ref is None:
            ref = uuid4().hex
            if ref in records:
                continue
            by_item[key] = ref
            record = {'binding': binding, 'payload': payload}
            if target:
                record['target'] = target
            records[ref] = record
        elif json.dumps(records[ref]['payload'], ensure_ascii=False) != encoded:
            continue
        entries.append({'ref': ref, 'kind': draft['kind'], 'intent': draft['intent'], 'title': draft['name']})
    if len(records) != initial_count:
        write_registry_locked(path, records)
    return entries


def find_draft_locked(path, binding, ref):
    if REF.fullmatch(ref):
        records, _ = read_registry_locked(path)
        record = records.get(ref)
        if record is not None:
            if record['binding'] != binding:
                raise DraftError('draft_binding_changed', '这份草稿属于旧的登录状态或绑定，请重新获取并确认草稿。')
            return records, record
    raise DraftError('draft_unavailable', '找不到这份可操作的草稿，或草稿已处理。')
