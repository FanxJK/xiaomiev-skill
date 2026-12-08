"""Display the supported Xiaomi assistant cards without executing their UI actions."""

import math
import re
from urllib.parse import quote, urlencode

LAYOUTS = {'Container', 'Column', 'Row', 'Card', 'Section', 'List', 'ListItem'}
MAP_NODES = LAYOUTS | {'Text', 'Paragraph', 'Label', 'Heading', 'Spacer', 'Divider', 'Icon', 'Map'}
TASK_BUTTONS = {'hyperTask': 'submit_hyper_task_approval', 'scheduledTask': 'scheduled_task_confirm'}
TASK_LABELS = {'hyperTask': '超级任务', 'scheduledTask': '计划任务'}
DRAFT_LABELS = {'delete': '删除预览', 'update': '修改草稿'}
MAP_QUERY = {'src': 'xiaomiev-skill', 'callnative': '0'}
DISPLAY_FIELDS = {'content_text', 'text', 'title', 'subtitle', 'description', 'label', 'displayValue'}
VEHICLE_CONTROL = 'vehicle_control'
VEHICLE_CONTROL_BUTTON = 'vehicle_control_confirm'


def obj(value):
    return value if isinstance(value, dict) else {}


def rows(value):
    return value if isinstance(value, list) else []


def display(value, credentials):
    if not isinstance(value, str) or any(secret in value for secret in credentials if len(secret) >= 5):
        return ''
    return re.sub(r'([\\`*_{}\[\]()<>#+\-.!|~:@&])', r'\\\1', value.strip())


def at_path(value, path):
    keys = path.split('/') if isinstance(path, str) else []
    if not keys:
        return None
    for key in keys:
        value = obj(value).get(key)
    return value


def resolve(value, state, item=None, fields=None):
    if not isinstance(value, dict) or len(value) != 1:
        return value
    key, path = next(iter(value.items()))
    if not isinstance(path, str) or (fields is not None and path.split('/')[-1] not in fields):
        return None
    if key == '$state' and path.startswith('/'):
        return at_path(state, path[1:])
    if key == '$item':
        return at_path(item, path)
    return None


def walk(spec):
    elements = obj(spec.get('elements'))
    pending = [(spec.get('root'), ())]
    seen = set()
    while pending:
        key, ancestors = pending.pop()
        if not isinstance(key, str) or key in ancestors:
            raise ValueError('invalid card tree')
        if key in seen:
            continue
        node = obj(elements.get(key))
        children = node.get('children', [])
        if not isinstance(node.get('type'), str) or not isinstance(children, list):
            raise ValueError('invalid card node')
        seen.add(key)
        if node.get('visible') is False:
            continue
        yield node, tuple(elements[parent] for parent in ancestors)
        pending.extend((child, (*ancestors, key)) for child in reversed(children))


def is_visible(node, state, item=None):
    visible = node.get('visible', True)
    if isinstance(visible, dict) and 'eq' in visible:
        actual = resolve({key: value for key, value in visible.items() if key != 'eq'}, state, item)
        return type(actual) is type(visible['eq']) and actual == visible['eq']
    return visible is True


def point(value):
    coords = [obj(value).get(key) for key in ('longitude', 'latitude')]
    numbers = []
    for value, limit in zip(coords, (180, 90)):
        if type(value) not in (str, int, float) or not re.fullmatch(r'-?\d+(?:\.\d+)?', str(value)):
            return ''
        number = float(str(value))
        if not math.isfinite(number) or abs(number) > limit:
            return ''
        numbers.append(f'{number or 0:.15g}')
    return ','.join(numbers)


def named_route_point(position, poi, credentials):
    name = paragraph(obj(poi).get('name'), credentials).strip()
    # Amap splits on commas and can forward +, & and # unescaped in its desktop redirect.
    if name and name.isprintable() and name not in credentials and not any(c in ',+&#' for c in name):
        return f'{position},{name}'
    return position


def route_link(data, credentials):
    pois = rows(data.get('pois'))
    if len(pois) not in (2, 3):
        return None
    label = obj(pois[0]).get('label')
    if (label is not None and not isinstance(label, str)
            or any(obj(poi).get('label') != label for poi in pois)):
        return None
    positions = [point(poi) for poi in pois]
    if not all(positions) or '0,0' in positions or (len(positions) == 2 and positions[0] == positions[-1]):
        return None
    points = [named_route_point(position, poi, credentials) for position, poi in zip(positions, pois)]
    query = {'from': points[0], 'to': points[-1]}
    if len(points) == 3:
        query['via'] = points[1]
    query.update({'mode': 'car', **MAP_QUERY})
    link = '[在高德地图查看路线](https://uri.amap.com/navigation?' + urlencode(query, quote_via=quote) + ')'
    return tuple(positions), link


def marker_link(data, credentials):
    pois = rows(data.get('pois'))
    positions = [point(poi) for poi in pois]
    if not positions or not all(positions):
        return None
    markers = []
    for position, poi in zip(positions, pois):
        name = obj(poi).get('name', obj(poi).get('label'))
        if (not isinstance(name, str) or not display(name, credentials) or position == '0,0'
                or any(c in ',|' for c in name)):
            return None
        markers.append(f'{position},{name.strip()}')
    query = urlencode({'markers': '|'.join(markers[:10]), **MAP_QUERY})
    link = '[在高德地图查看](https://uri.amap.com/marker?' + query + ')'
    return link + ('\n\n地图仅展示前 10 个地点。' if len(markers) > 10 else '')


def paragraph(value, credentials):
    if (isinstance(value, str) and value.strip()
            and not any(value == secret or len(secret) >= 5 and secret in value for secret in credentials)):
        return value
    return ''


def paragraph_text(node, state, credentials):
    value = resolve(obj(node.get('props')).get('text'), state, fields={'content_text'})
    return paragraph(value, credentials)


def text_card(nodes, state, credentials):
    if any(node['type'] not in LAYOUTS | {'Paragraph'} or node.get('visible', True) is not True
           or node.get('repeat') or node.get('on') for node in nodes):
        return ''
    parts = (paragraph_text(node, state, credentials) for node in nodes if node['type'] == 'Paragraph')
    return '\n\n'.join(dict.fromkeys(filter(None, parts)))


def map_card(reply, nodes, state, credentials):
    if not all(node['type'] in MAP_NODES for node in nodes):
        return ''
    links = []
    routes = {}
    parts = []

    for node in nodes:
        props = obj(node.get('props'))
        if node['type'] == 'Map':
            data = obj(resolve(props.get('data'), state, fields={'map_data'}))
            if props.get('type') in (None, 'route') and data.get('type') == 'map_route':
                route_key, link = route_link(data, credentials) or (None, None)
                if route_key in routes:
                    continue
                routes[route_key] = link
            elif props.get('type') == 'marker' and data.get('type') == 'map_pois':
                link = marker_link(data, credentials)
                if not link:
                    return ''
            else:
                return ''
            links.append(link)
        elif node['type'] == 'Paragraph':
            parts.append(paragraph_text(node, state, credentials))
    if not links:
        return ''
    if len(routes) > 1:
        links = [link for link in links if link not in routes.values()]
    intro = paragraph(reply.get('text'), credentials)
    if routes and intro:
        parts = [part for part in parts if part not in intro]
    return '\n\n'.join(dict.fromkeys(part for part in [intro, *parts, *links] if part))


def draft_fields(kind, task, scope, clean):
    if kind == 'hyperTask':
        ui = obj(task.get('ui'))
        preview = obj(task.get('preview'))

        def labels(items):
            fields = (' — '.join(filter(None, (clean(obj(item).get('name')), clean(obj(item).get('value')))))
                      for item in rows(items))
            return '；'.join(filter(None, fields))

        return [('触发', labels(ui.get('triggers')) or labels([preview.get('trigger')])),
                ('条件', labels(ui.get('conditions'))), ('动作', labels(ui.get('actions')) or labels(preview.get('actions'))),
                ('重复日期', clean(ui.get('repeat_date'))), ('时间范围', clean(ui.get('time_range'))),
                ('频率', clean(ui.get('frequency')))]
    fields = []
    for row in map(obj, rows(obj(scope.get('form_state')).get('rows'))):
        if row.get('type') == 'time':
            value = obj(row.get('value'))
            fields.extend([('日期', clean(value.get('date'))), ('时间', clean(value.get('time')))])
        elif row.get('type') == 'text':
            fields.append(('执行内容', clean(row.get('displayValue')) or clean(row.get('value'))))
    return fields


def draft_cards(nodes, state, clean):
    candidates = {}
    for slot, scope in state.items():
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', slot):
            continue
        for kind in TASK_LABELS:
            task = obj(obj(scope).get(kind))
            if isinstance(task.get('workspace'), dict):
                path = f'/{slot}/{kind}'
                title_path = path + ('/ui/rule_name' if kind == 'hyperTask' else '/title')
                candidates[path + '/workspace'] = (kind, task, scope, title_path)
    if not candidates:
        return []
    labels = [obj(obj(node.get('props')).get('text')).get('$state') for node in nodes if node['type'] == 'Label']
    drafts = []
    seen = set()
    for node in nodes:
        if node['type'] != 'Button' or obj(node.get('props')).get('disabled') is True or node.get('visible') is False:
            continue
        press = obj(obj(node.get('on')).get('press'))
        ref = obj(obj(press.get('params')).get('workspace'))
        path = ref.get('$state')
        if not isinstance(path, str) or path not in candidates or set(ref) != {'$state'}:
            continue
        kind, task, scope, title_path = candidates[path]
        if path in seen or press.get('action') != TASK_BUTTONS[kind] or title_path not in labels:
            return []
        seen.add(path)
        if (task.get('status') != 'pending_confirmation' or 'saveState' in task or 'saveState' in scope
                or task.get('actionDisabled', False) is not False):
            return []
        name = at_path(state, title_path[1:])
        if not isinstance(name, str):
            return []
        title = clean(name)
        intent = task.get('operation', task['workspace'].get('intent'))
        if not title or any(c in title for c in '\r\n'):
            return []
        fields = [('删除目标', title)] if intent == 'delete' else draft_fields(kind, task, scope, clean)
        if kind == 'scheduledTask' and intent == 'create':
            changes = rows(task['workspace'].get('cardUpdates'))
            update = obj(obj(changes[0]).get('update_data')) if len(changes) == 1 else {}
            trigger = obj(update.get('trigger'))
            actions = [clean(obj(action).get('value')) for action in rows(update.get('actions'))]
            fields.extend([('提交时间', clean(trigger.get('display_time'))),
                           ('重复规则', clean(trigger.get('repeat_type'))), ('动作', '；'.join(filter(None, actions)))])
        drafts.append({'kind': kind, 'intent': intent, 'title': title, 'name': name,
                       'fields': fields, 'task': task})
    return drafts if seen == candidates.keys() else []


def format_fields(fields):
    return '\n'.join(f'- {label}：' + ' '.join(value.splitlines()) for label, value in fields if value)


def vehicle_control_cards(tree, state, credentials):
    drafts = {}
    pending_states = set()
    for node, parents in tree:
        press = obj(obj(node.get('on')).get('press'))
        if node['type'] != 'Button' or press.get('action') != VEHICLE_CONTROL_BUTTON:
            continue
        if obj(node.get('props')).get('disabled', False) is not False or not all(
                is_visible(part, state) for part in (*parents, node)):
            continue
        repeats = [obj(part.get('repeat')).get('statePath') for part in (*parents, node) if part.get('repeat')]
        if (len(repeats) != 1 or not isinstance(repeats[0], str)
                or not re.fullmatch(r'/[A-Za-z0-9_-]{1,64}/allowed_actions', repeats[0])
                or obj(press.get('params')).get('item') != {'$item': ''}):
            return []
        slot = repeats[0].split('/')[1]
        if slot in drafts:
            return []
        scope = obj(state.get(slot))
        approvals = [entry for entry in map(obj, rows(scope.get('allowed_actions'))) if entry.get('type') == 'approve']
        resolution = obj(scope.get('interactionResolution'))
        pending_state = resolution.get('pending_state_ref')
        updates = rows(scope.get('cardUpdates'))
        if (len(approvals) != 1 or 'action' in resolution or not updates
                or not isinstance(pending_state, str) or pending_state in pending_states):
            return []
        pending_states.add(pending_state)
        form_rows = rows(obj(scope.get('form_state')).get('rows'))
        controls = [obj(control) for update in updates
                    for control in rows(obj(obj(update).get('update_data')).get('controls'))]
        if not form_rows or len(form_rows) != len(controls):
            return []
        secrets = {*credentials, *(value for value in resolution.values() if isinstance(value, str))}
        fields = []
        for row, control in zip(map(obj, form_rows), controls):
            value = row.get('value')
            label = display(row.get('title'), secrets)
            description = display(row.get('valueDescription'), secrets) or display(row.get('displayValue'), secrets)
            if (not label or not description or type(value) is not type(control.get('value'))
                    or value != control.get('value')):
                return []
            fields.append((' '.join(label.splitlines()), ' '.join(description.splitlines())))
        commit = {'content_blocks': [{'type': 'text', 'text': approvals[0].get('value')}],
                  'interactionResolution': {**resolution, 'action': 'approve'}, 'cardUpdates': updates}
        drafts[slot] = {'kind': VEHICLE_CONTROL, 'intent': 'approve', 'name': '车辆操作',
                        'fields': fields, 'commit': commit}
    return list(drafts.values())


def task_card(spec, nodes, state, credentials):
    def clean(value):
        return display(value, credentials)

    drafts = draft_cards(nodes, state, clean)
    if drafts:
        parts = []
        for draft in drafts:
            kind = TASK_LABELS[draft['kind']]
            title = draft['title']
            label = DRAFT_LABELS.get(draft['intent'], '草稿')
            heading = f'**{kind}{label} · {title}（待确认）**'
            parts.extend(filter(None, (heading, format_fields(draft['fields']))))
        return '\n\n'.join(parts), drafts
    elements = obj(spec.get('elements'))

    def render(key, item=None):
        node = elements[key]
        props = obj(node.get('props'))
        repeat = obj(node.get('repeat'))
        path = repeat.get('statePath')
        if repeat and (item is not None or not isinstance(path, str) or not path.startswith('/')):
            return
        scopes = rows(at_path(state, path[1:])) if isinstance(path, str) and repeat else [item]
        for scope in scopes:
            if not is_visible(node, state, scope):
                continue
            press = obj(node.get('on')).get('press')
            actions = [obj(action).get('action') for action in (press if isinstance(press, list) else [press])]
            get_text = lambda value: clean(resolve(value, state, scope, DISPLAY_FIELDS))
            title = get_text(props.get('title'))
            text = get_text(props.get('text'))
            subtitle = get_text(props.get('subtitle', props.get('description')))
            children = [entry for child in node.get('children', []) for entry in render(child, scope)]
            yield node['type'], title, text, subtitle, actions, isinstance(obj(scope).get('scheduledTask'), dict), children

    def flatten(entries):
        for entry in entries:
            yield entry
            yield from flatten(entry[-1])

    entries = list(flatten(render(spec['root'])))
    popular = any('recommendation_click' in entry[4] for entry in entries)
    scheduled = any(entry[5] for entry in entries)
    if popular != scheduled:
        labels = []
        for node_type, title, _, subtitle, actions, is_scheduled, children in entries:
            if node_type not in {'Card', 'ListItem'} or not (('recommendation_click' in actions) if popular else is_scheduled):
                continue
            children = list(flatten(children))
            title = title or next((child[2] for child in children if child[0] == 'Heading' and child[2]), '')
            if title:
                labels.append(' — '.join(filter(None, [title, subtitle, *(c[2] for c in children if c[0] == 'Paragraph')])))
        if labels:
            heading = '**热门超级任务**' if popular else '**计划任务列表**'
            return heading + '\n\n' + '\n'.join('- ' + label for label in dict.fromkeys(labels)), []
    details = [(kind, task, scope) for scope in (state, *state.values()) for kind in TASK_LABELS
               if (task := obj(obj(scope).get(kind))) and 'workspace' not in task]
    if len(details) == 1:
        kind, task, scope = details[0]
        title = clean(task.get('title') or scope.get('title') or obj(task.get('ui')).get('rule_name'))
        title = title or next((entry[1] or entry[2] for entry in entries if entry[0] == 'Heading'), '')
        if title:
            fields = draft_fields(kind, task, scope, clean)
            trigger = obj(task.get('trigger'))
            fields.extend([('说明', clean(task.get('description'))), ('时间', clean(trigger.get('display_time'))),
                           ('重复规则', clean(trigger.get('repeat_type')))])
            for key, label in [('conditions', '条件'), ('actions', '动作')]:
                values = [clean(obj(v).get('displayValue', obj(v).get('title', v))) for v in rows(task.get(key))]
                fields.append((label, '、'.join(filter(None, values))))
            parts = [f'**{TASK_LABELS[kind]}详情**', title, *(e[2] for e in entries if e[0] == 'Paragraph'), format_fields(fields)]
            return '\n\n'.join(dict.fromkeys(filter(None, parts))), []
    return '', []


def render_card(reply, credentials):
    reply = obj(reply)
    payload = obj(reply.get('ui_payload'))
    schema = obj(payload.get('schema'))
    if schema and schema.get('version') not in (None, '1.0'):
        return '', []
    spec = obj(schema.get('spec')) if schema else payload
    state = obj(spec.get('state', payload.get('state')))
    if not spec:
        return '', []
    try:
        tree = list(walk(spec))
        nodes = [node for node, _ in tree]
        if any(node['type'] == 'Map' for node in nodes):
            return map_card(reply, nodes, state, credentials), []
        if drafts := vehicle_control_cards(tree, state, credentials):
            parts = [format_fields(draft['fields']) for draft in drafts]
            return '\n\n'.join(['**车辆操作（待确认）**', *parts]), drafts
        text, drafts = task_card(spec, nodes, state, credentials)
        return text or text_card(nodes, state, credentials), drafts
    except (KeyError, ValueError, TypeError, RecursionError):
        return '', []
