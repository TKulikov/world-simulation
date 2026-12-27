"""Восстановление отношений и итоги военных действий по записям ходов."""

from dataclasses import asdict

from world_simulation.core.model import require
from world_simulation.core.persistence import fingerprint
from world_simulation.forces.battles import OCCUPATION
from world_simulation.politics.accords import ACCORD_ACTIONS
from world_simulation.politics.wars import WarEvent


DECISIONS = ('declare_war', *ACCORD_ACTIONS)
OPERATIONS = {
    'siege_started': ('blockades', 'owner', 'opponent'),
    'siege_surrender': ('surrenders', 'defender', 'recipient'),
    'actor_raid': ('raids', 'subject', 'target'),
}


def track_scene(wars, entry, pending):
    key = entry['subject'], entry.get('objective')
    if entry['kind'] == 'contact_pending':
        sides, metric = entry.get('sides'), entry.get('metric')
        military = metric == 'combat' or key[1] == OCCUPATION
        require(isinstance(sides, dict) and len(sides) >= 2 and metric in ('combat', 'control')
                and (not military or wars.combat_allowed(sides)), 'Недопустимые участники открытой сцены')
        pending[key] = sorted(sides), military
        return
    sides, military = pending.pop(key, ([], False))
    if entry['kind'] == 'contact_cancelled':
        third_party = key[1] == OCCUPATION and isinstance(entry.get('holder'), str) and entry['holder'] not in sides
        require(military and entry.get('sides') == sides and (third_party or not wars.combat_allowed(sides)),
                'Некорректное прекращение военной сцены')
    elif entry.get('decision_source') == 'gm':
        expected = wars.reference(sides) if military else {}
        require(sides and (entry.get('winner') is None or entry['winner'] in sides)
                and (not military or wars.combat_allowed(sides)) and 'sides' not in entry
                and {k: entry[k] for k in entry.keys() & {'war'}} == expected,
                'Исход ведущего расходится с открытой сценой или состоянием войны')


def check_engagement(wars, entry, state):
    kind = entry['kind']
    if kind in OPERATIONS:
        _, first, second = OPERATIONS[kind]
        require(isinstance(entry.get(first), str) and isinstance(entry.get(second), str)
                and wars.hostile(entry[first], entry[second]), 'Военное действие вне состояния войны')
        return
    if kind == 'battle' and 'wars' in entry:
        sides = entry.get('sides')
        war_keys = entry.get('wars')
        forms = state.get('units', state.get('contacts', {})).get('formations', {})
        owners = list(sides) if isinstance(sides, dict) else []
        expected_wars = {wars.between(a, b) for i, a in enumerate(owners) for b in owners[i + 1:]
                         if wars.between(a, b) is not None and wars.hostile(a, b)}
        require(isinstance(sides, dict) and len(sides) >= 2 and isinstance(war_keys, list)
                and set(war_keys) == expected_wars and len(war_keys) == len(set(war_keys))
                and all(wars.states.get(key, {}).status == 'war' for key in war_keys)
                and entry.get('coalition') is True
                and isinstance(entry.get('control_recipient'), str) and entry['control_recipient'] in sides
                and (entry.get('winner') is None or entry['winner'] in sides)
                and isinstance(entry.get('rolls'), dict)
                and all(isinstance(group, list) and all(
                    isinstance(unit, str) and unit in forms and forms[unit]['owner'] == side
                    for unit in group) and len(group) == len(set(group)) for side, group in sides.items())
                and isinstance(entry.get('troop_losses', {}), dict)
                and entry.get('troop_losses', {}).keys() <= {u for group in sides.values() for u in group},
                'Участники союзного боя расходятся с парами wars')
        return
    key = entry.get('war')
    if kind == 'contact' and entry.get('metric') != 'combat' and entry.get('objective') != OCCUPATION:
        require('war' not in entry, 'Мирный спор отнесён к войне')
        return
    sides = entry.get('sides')
    forms = state.get('units', state.get('contacts', {})).get('formations', {})
    require(isinstance(sides, dict) and len(sides) == 2 and isinstance(key, str)
            and wars.between(*sides) == key and wars.hostile(*sides)
            and (entry.get('winner') is None or isinstance(entry['winner'], str) and entry['winner'] in sides)
            and isinstance(entry.get('rolls'), dict)
            and all(isinstance(group, list) and all(isinstance(unit, str) and unit in forms
                    and forms[unit]['owner'] == side for unit in group) and len(group) == len(set(group))
                    for side, group in sides.items())
            and isinstance(entry.get('troop_losses', {}), dict)
            and entry.get('troop_losses', {}).keys() <= {unit for group in sides.values() for unit in group},
            'Участники боя расходятся с состоянием войны')


def apply_decision(entry, permits, wars, accords, turn, note, planning):
    choice = entry.get('choice')
    require(isinstance(choice, dict), 'Неизвестное решение актора в журнале войны')
    if choice.get('kind') not in DECISIONS:
        return
    actor, saved = entry['subject'], choice.get('action')
    require(not planning and isinstance(saved, dict) and isinstance(saved.get('id'), str),
            'Неверное решение о войне или соглашении')
    action = permits.get((actor, saved['id']))
    require(action is not None and action.kind == choice['kind'] and turn >= action.starts
            and fingerprint(saved) == fingerprint(asdict(action)),
            'Нет полномочий на решение о войне или соглашении')
    if action.kind == 'declare_war':
        require(wars.declare(actor, action.resource, turn, note), 'Некорректное объявление войны в журнале')
    else:
        require(accords.record(actor, action, turn, note), 'Некорректное решение по соглашению в журнале')


def restore_wars(sim, data):
    """Сверяем решения без повторного боя, расхода ресурсов или запроса к API."""
    wars, accords = sim.wars, sim.allegiances.accords
    actions = sim.council.actions if sim.council is not None else {}
    permits = {(actor, action.id): action for actor, available in actions.items()
               for action in available if action.kind in DECISIONS}
    pending = {}
    turns = list(data['journal'])
    if 'planning' in data:
        turns.append({'turn': data['turn'], 'entries': data['planning'], 'state': data['state']})
    extra_events = []
    for row in turns:
        for entry in row['entries']:
            if entry['kind'] == 'wd_war_calendar':
                extra_events.append(WarEvent(turn=entry['effective'], war=entry['war'],
                                             status=entry['status'], cause=entry['cause']))
    wars.events = list(wars.events) + extra_events
    for turn, row in enumerate(turns, 1):
        expected = []

        def collect(kind, subject, text, **fields):
            expected.append(dict(kind=kind, subject=subject, text=text, **fields))

        require(row['turn'] == turn, 'Нарушен календарь войны')
        planning = turn > len(data['journal'])
        protections = accords.protections(turn)
        for entry in row['entries']:
            if entry['kind'] == 'war_protections':
                for wk, rows in entry.get('protections', {}).items():
                    protections.setdefault(wk, {}).update(rows)
        wars.advance(turn, protections, collect)
        recorded = []
        for entry in row['entries']:
            kind = entry['kind']
            if kind in ('contact_pending', 'contact_cancelled', 'contact'):
                track_scene(wars, entry, pending)
            if kind == 'war_opened':
                require(not planning and isinstance(entry.get('war'), str)
                        and isinstance(entry.get('parties'), list) and entry.get('initial') in ('war', 'peace')
                        and isinstance(entry.get('origin'), str) and isinstance(entry.get('cause'), str)
                        and entry['subject'] == entry['war'],
                        'Некорректное событие открытия пары войны')
                ok, _ = wars.add_pair(entry['war'], entry['parties'], entry['initial'], turn)
                require(ok, 'Открытие пары войны в журнале противоречит составу пар')
                expected.append({key: value for key, value in entry.items() if key != 'order_id'})
            if kind in ('war_status', 'war_declared', 'diplomatic_accord', 'war_opened'):
                recorded.append({key: value for key, value in entry.items() if key != 'order_id'})
            if kind == 'diplomatic_accord' and 'target' in entry:
                accords.breach(entry.get('accord'), entry['subject'], entry['target'], turn, collect)
            elif kind == 'actor_action':
                apply_decision(entry, permits, wars, accords, turn, collect, planning)
            elif kind in OPERATIONS or kind in ('battle', 'contact'):
                require(not planning, 'Военное действие до окончания планирования')
                if kind != 'contact' or entry.get('decision_source') != 'gm':
                    check_engagement(wars, entry, row['state'])
        contacts = row['state'].get('contacts', {})
        require(contacts.get('pending', []) == [[*key, sides] for key, (sides, _) in sorted(pending.items())]
                and contacts.get('pending_combat', []) == [list(key) for key in sorted(pending) if pending[key][1]],
                'Открытые сцены расходятся с журналом войны')
        talks = row['state'].get('allegiances', {}).get('accords', {})
        require(fingerprint(talks) == fingerprint(accords.snapshot()),
                'Состояние переговоров расходится с решениями сторон')
        require(fingerprint(recorded) == fingerprint(expected)
                and fingerprint(row['state'].get('wars')) == fingerprint(wars.snapshot()),
                'Состояние войны расходится с календарём или журналом')
    require(fingerprint(data['state'].get('wars')) == fingerprint(wars.snapshot()),
            'Некорректное состояние войны в сохранении')


def war_summary(wars, journal):
    """Итоги для ведущего. Во время ручного выбора текущий ход ещё не завершён."""
    result = wars.visible()
    for row in result.values():
        row['totals'] = {
            'turns': {'war': 0, 'truce': 0, 'peace': 0},
            'battles': 0, 'unopposed': 0, 'contacts': 0,
            'blockades': 0, 'surrenders': 0, 'raids': 0,
            'troop_losses': dict.fromkeys(row['parties'], 0),
        }
        if 'retreat' in row or 'surrender' in row:
            for category in ('withdrawals', 'captured', 'released'):
                row['totals'][category] = dict.fromkeys(row['parties'], 0)
    for turn in journal:
        for key, state in turn['state']['wars'].items():
            result[key]['totals']['turns'][state['status']] += 1
        for entry in turn['entries']:
            kind = entry['kind']
            if kind in OPERATIONS:
                field, first, second = OPERATIONS[kind]
                key = wars.between(entry[first], entry[second])
                if key is not None:
                    result[key]['totals'][field] += 1
            elif kind == 'withdrawal_ended' and entry['reason'] == 'arrived':
                result[entry['war']]['totals']['withdrawals'][entry['owner']] += 1
            elif kind == 'unit_captured':
                result[entry['war']]['totals']['captured'][entry['owner']] += entry['people']
            elif kind == 'prisoners_released':
                result[entry['war']]['totals']['released'][entry['subject']] += entry['people']
            elif kind == 'battle' and 'wars' in entry:
                for war_key in entry['wars']:
                    totals = result[war_key]['totals']
                    totals['battles' if entry['rolls'] else 'unopposed'] += 1
                    losses = entry.get('troop_losses', {})
                    for side, units in entry.get('sides', {}).items():
                        if side not in wars.rules[war_key].parties:
                            continue
                        if war_key != next((w for w in entry['wars']
                                           if side in wars.rules[w].parties), None):
                            continue
                        totals['troop_losses'][side] += sum(
                            sum(losses.get(unit, {}).values()) for unit in units)
            elif kind in ('battle', 'contact') and 'war' in entry:
                totals = result[entry['war']]['totals']
                field = 'contacts' if kind == 'contact' else 'battles' if entry['rolls'] else 'unopposed'
                totals[field] += 1
                losses = entry.get('troop_losses', {})
                for side, units in entry.get('sides', {}).items():
                    totals['troop_losses'][side] += sum(sum(losses.get(unit, {}).values()) for unit in units)
    return result
