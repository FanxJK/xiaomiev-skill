"""Validate and store the workspace actions offered by Xiaomi task cards."""

from contextlib import contextmanager
from hashlib import sha256
import json
import re
import sqlite3
import time
from uuid import uuid4

from assistant_cards import obj

ID = re.compile(r'[A-Za-z0-9_.:-]{1,256}')
REF = re.compile(r'[a-f0-9]{32}')
TTL = 15 * 60
PREVIEW_STAGES = {'progress', 'internal_link', 'phoenix_trace_link', 'text', 'thinking', 'thinking_chunk', 'runtime_log'}
ACTION_FIELDS = {'item_id', 'card_id', 'intent', 'draft_state', 'draft_version'}


class DraftError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def valid_id(value):
    return isinstance(value, str) and bool(ID.fullmatch(value))


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def commit_body(draft, vid, chat_id):
    return {'vid': vid, 'chatId': chat_id, 'requestType': 'chat', **draft['commit']}


def commit_data(draft):
    workspace = draft['task']['workspace']
    intent = draft['intent']
    hyper = draft['kind'] == 'hyperTask'
    action = workspace if hyper else obj(workspace.get('workspaceAction'))
    extra = 'allowed_actions' if hyper else 'action'
    if (set(action) != ACTION_FIELDS | {extra} or not valid_id(action.get('item_id'))
            or not valid_id(action.get('card_id')) or action.get('draft_state') != 'draft'
            or type(action.get('draft_version')) is not int or action['draft_version'] != 1
            or action.get('intent') != intent or intent not in (('create', 'delete') if hyper else ('create',))):
        return None
    if hyper:
        allowed = action['allowed_actions']
        if (not isinstance(allowed, list) or not allowed or not all(
                obj(entry).get('type') == 'commit' and nonempty(entry.get('value'))
                and all(type(value) in (type(None), str, int, float, bool) for value in entry.values()) for entry in allowed)):
            return None
        if intent == 'create' and not any(label == '动作' and value for label, value in draft['fields']):
            return None
        if intent == 'delete' and re.fullmatch(r'(?:确认)?(?:删除|移除)?(?:这(?:些|个)|所选)?(?:超级)?任务(?:确认)?', draft['name']):
            return None
        return {'workspaceAction': {**action, 'action': 'commit'}}
    updates = workspace.get('cardUpdates')
    if (set(workspace) != {'workspaceAction', 'cardUpdates'} or action['action'] != 'commit'
            or not isinstance(updates, list) or len(updates) != 1):
        return None
    update = obj(updates[0])
    data = obj(update.get('update_data'))
    trigger = obj(data.get('trigger'))
    actions = data.get('actions')
    if (set(update) != {'item_id', 'update_data'} or update['item_id'] != action['item_id']
            or data.get('title') != draft['name'] or not all(nonempty(trigger.get(field)) for field in
                ('scheduler_type', 'scheduler_value', 'display_time', 'repeat_type'))
            or not isinstance(actions, list) or not actions or not all(
                nonempty(obj(entry).get('action_key')) and nonempty(entry.get('value')) for entry in actions)):
        return None
    return {'workspaceAction': action, 'cardUpdates': updates}


def binding_key(app, vid, chat_id):
    material = json.dumps([app, vid, chat_id], sort_keys=True).encode()
    return sha256(material).hexdigest()


@contextmanager
def registry(path):
    directory = path.parent / '.task-drafts'
    connection = None
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        connection = sqlite3.connect(directory / 'drafts.sqlite3')
        with connection:
            connection.execute('''CREATE TABLE IF NOT EXISTS drafts (
                ref TEXT PRIMARY KEY, binding TEXT NOT NULL, item TEXT NOT NULL,
                expires REAL NOT NULL, payload TEXT, UNIQUE(binding, item))''')
            yield connection
    except (sqlite3.Error, OSError):
        raise DraftError('draft_storage', '无法访问本地任务草稿。') from None
    finally:
        if connection is not None:
            connection.close()


def register_drafts(path, app, vid, chat_id, frames, drafts):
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
    binding = binding_key(app, vid, chat_id)
    entries = []
    now = time.time()
    with registry(path) as db:
        db.execute('UPDATE drafts SET payload = NULL WHERE expires <= ? AND payload IS NOT NULL', (now,))
        for draft in drafts:
            data = commit_data(draft)
            if data is None:
                continue
            payload = {'commit': data, 'query': query, 'intent': draft['intent'], 'title': draft['name']}
            encoded = json.dumps(payload, ensure_ascii=False)
            if any(
                    secret in encoded for secret in app.values() if len(secret) >= 5):
                continue
            item = sha256(data['workspaceAction']['item_id'].encode()).hexdigest()
            ref = uuid4().hex
            db.execute('INSERT OR IGNORE INTO drafts VALUES (?, ?, ?, ?, ?)', (ref, binding, item, now + TTL, encoded))
            existing = db.execute('SELECT ref, payload FROM drafts WHERE binding = ? AND item = ?', (binding, item)).fetchone()
            if existing and existing[1] == encoded:
                entries.append({'ref': existing[0], 'kind': draft['kind'], 'intent': draft['intent'], 'title': draft['name']})
    return entries


def take_draft(path, app, vid, chat_id, ref):
    if REF.fullmatch(ref):
        with registry(path) as db:
            binding = binding_key(app, vid, chat_id)
            now = time.time()
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT payload FROM drafts WHERE ref = ? AND binding = ? AND expires > ?',
                             (ref, binding, now)).fetchone()
            if row and row[0] is not None:
                db.execute('UPDATE drafts SET payload = NULL WHERE ref = ?', (ref,))
                return json.loads(row[0])
    raise DraftError('draft_unavailable', '找不到这份可操作的草稿，或草稿已处理、过期。')
