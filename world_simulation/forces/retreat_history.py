"""Сверка отходов и пленных без повторных бросков и запросов к контроллерам."""

from collections import Counter
from dataclasses import replace

from world_simulation.core.model import combat_rating, integer, require
from world_simulation.core.persistence import fingerprint
from world_simulation.forces.retreats import Withdrawal


def check_snapshot(retreats, state, posts, tracked=True):
    units = state['units']
    require(not tracked or posts == state['contacts'].get('posts', {}),
            'Смена караула или оставление поста расходится с журналом')
    saved = {name: units[name] for name in ('withdrawals', 'prisoners') if name in units}
    require(fingerprint(saved) == fingerprint(retreats.snapshot()),
            'Состояние отхода или пленных расходится с журналом')
    for key, record in retreats.active.items():
        form, unit = units['formations'].get(key), units['units'].get(key)
        require(form and form['node'] == record.node and form['owner'] == record.owner and form['troops']
                and unit and retreats.sim.mobility.ground_capable(key)
                and (unit['target'] is None and not unit['retreating']
                     or unit['target'] is not None and unit['retreating'] and not record.blocked_turns
                     and unit['target'] not in record.approaches)
                and key not in state['contacts'].get('posts', {}).values()
                and all(key not in units.get(name, {}) for name in (
                    'marches', 'sieges', 'assaults', 'reinforcement_transfers'))
                and record.blocked_turns < retreats.rules[record.war].capture_after
                and state['wars'][record.war]['status'] == 'war',
                f'{key}: недопустимое состояние отступающего отряда')
    require(all(state['wars'][war]['status'] != 'peace' for war, _ in retreats.prisoners.held),
            'После заключения мира остались пленные')


def check_defeat(retreats, turn, event, battle, state, reports):
    key, owner, war = event['subject'], event.get('owner'), event.get('war')
    opponent, node, before = event.get('opponent'), event.get('node'), event.get('before')
    form = state['units']['formations'].get(key)
    unit = state['units']['units'].get(key)
    require(battle and isinstance(war, str) and war in retreats.rules and battle.get('war') == war
            and isinstance(owner, str) and isinstance(opponent, str)
            and battle['winner'] == opponent and retreats.sim.wars.between(owner, opponent) == war
            and key in battle['sides'].get(owner, ()) and form and form['owner'] == owner
            and node == form['node'] and unit and retreats.sim.mobility.ground_capable(key)
            and combat_rating(before), 'Неверные участники отхода после боя')
    withdrawal = not battle.get('crossing') and node == battle['subject']
    require(event.get('withdrawal') is withdrawal and combat_rating(event.get('readiness'))
            and reports.pop(key, None) == event['readiness']
            and event.get('readiness') == retreats.rules[war].after_defeat(before),
            'Последствия поражения расходятся с правилами отхода')
    if withdrawal:
        approaches = event.get('approaches')
        require(key not in retreats.active and isinstance(approaches, list)
                and approaches == battle.get('approaches', [])
                and all(isinstance(place, str) and place in retreats.units.graph.get(node, {})
                        for place in approaches) and approaches == sorted(set(approaches)),
                'Некорректные направления отхода после боя')
        retreats.active[key] = Withdrawal(war, owner, opponent, node, turn, approaches)


def check_capture(retreats, event, state, orders, previous, surrendered):
    key, war, owner = event['subject'], event.get('war'), event.get('owner')
    captor, node, counts = event.get('captor'), event.get('node'), event.get('troops')
    form = state['units']['formations'].get(key)
    unit = state['units']['units'].get(key)
    troops = retreats.units.troops
    rules_wars = retreats.sim.wars.rules
    require(isinstance(war, str) and war in rules_wars and state['wars'][war]['status'] == 'war'
            and isinstance(owner, str) and isinstance(captor, str)
            and retreats.sim.wars.between(owner, captor) == war and form and form['owner'] == owner
            and form['node'] == node and not form['troops'] and unit and retreats.sim.mobility.ground_capable(key)
            and unit['target'] is None and not unit['readiness'] and counts and troops.valid_counts(counts)
            and integer(event.get('people'), 1) and event['people'] == sum(counts.values())
            and event.get('branches') == troops.by_branch(counts),
            'Некорректный состав пленных или сторона захвата')
    record = retreats.active.pop(key, None)
    reason = event.get('reason')
    if reason == 'siege_surrender':
        require((node, owner, captor) in surrendered and record is None,
                'Сдача гарнизона в плен не соответствует капитуляции узла')
    else:
        require(war in retreats.rules, 'Война не входит в правила плена')
        if record:
            require((record.war, record.owner, record.node) == (war, owner, node),
                    'Сдача не соответствует окружению')
        if reason == 'surrender':
            require((key, node, captor) in orders and (record or any(
                p['actor'] == owner and key in p['units'] for p in previous.get('pockets', []))),
                'Нет приказа сдаться или окружения отряда')
            orders.remove((key, node, captor))
        else:
            require(reason == 'encirclement' and record
                    and record.blocked_turns == retreats.rules[war].capture_after,
                    'Нарушен срок сдачи окружённого отряда')
    retreats.prisoners.held.setdefault((war, owner), Counter()).update(counts)


def check_partial_capture(retreats, event, state):
    war, owner, captor = event.get('war'), event.get('owner'), event.get('captor')
    counts = event.get('troops')
    require(isinstance(war, str) and war in retreats.sim.wars.rules
            and state['wars'][war]['status'] != 'peace'
            and isinstance(owner, str) and isinstance(captor, str) and owner != captor
            and isinstance(counts, dict) and counts and retreats.units.troops.valid_counts(counts)
            and integer(event.get('people'), 1) and event['people'] == sum(counts.values()),
            'Некорректная запись частичного пленения в бою')
    retreats.prisoners.held.setdefault((war, owner), Counter()).update(counts)


def check_release(retreats, event, state):
    war, owner = event.get('war'), event['subject']
    require(isinstance(war, str) and war in retreats.sim.wars.rules, 'Неизвестная война при освобождении пленных')
    counts = retreats.prisoners.held.pop((war, owner), None)
    require(counts and state['wars'][war]['status'] == 'peace'
            and event.get('troops') == dict(counts) and event.get('people') == sum(counts.values()),
            'Некорректное освобождение пленных')
    pool = state.get('council', {}).get('resources', {}).get(owner, {})
    reserves = Counter()
    for kind, value in counts.items():
        resource = retreats.units.troops.types[kind].recruit_from
        if resource in pool:
            reserves[resource] += value
    require(event.get('reserves') == dict(reserves)
            and event.get('demobilized') == sum(counts.values()) - sum(reserves.values()),
            'Неверный возврат пленных в резерв')


def check_exchange(retreats, event, state):
    from world_simulation.forces.prisoners import take_counts
    war, owner = event.get('war'), event.get('subject')
    require(isinstance(war, str) and war in retreats.sim.wars.rules, 'Неизвестная война при обмене пленными')
    counts = retreats.prisoners.held.get((war, owner))
    require(counts and integer(event.get('people'), 1)
            and state['wars'][war]['status'] != 'peace',
            'Обмен пленными невозможен для этой войны и состояния мира')
    expected, remaining = take_counts(counts, event['people'])
    require(event.get('troops') == expected and sum(expected.values()) == event['people'],
            'Состав обменянных пленных расходится с лимитом и составом плена')
    if remaining:
        retreats.prisoners.held[(war, owner)] = Counter(remaining)
    else:
        del retreats.prisoners.held[(war, owner)]
    pool = state.get('council', {}).get('resources', {}).get(owner, {})
    reserves = Counter()
    for kind, value in expected.items():
        resource = retreats.units.troops.types[kind].recruit_from
        if resource in pool:
            reserves[resource] += value
    require(event.get('reserves') == dict(reserves)
            and event.get('demobilized') == event['people'] - sum(reserves.values()),
            'Неверный возврат обменянных пленных в резерв')


def check_end(retreats, event, state, moves):
    key, reason, node = event['subject'], event.get('reason'), event.get('node')
    record = retreats.active.pop(key, None)
    require(record and record.war == event.get('war') and record.owner == event.get('owner')
            and isinstance(node, str), 'Нет соответствующего отхода')
    form = state['units']['formations'].get(key)
    fighting = state['wars'][record.war]['status'] == 'war'
    if reason == 'arrived':
        require(fighting and moves.get(key) == node and node in retreats.units.graph[record.node]
                and node not in record.approaches, 'Нет подходящего перехода при завершении отхода')
    else:
        require(node == record.node and (
            reason == 'ceasefire' and not fighting or reason == 'relief' and fighting
            or reason == 'owner' and (not form or form['owner'] != record.owner)
            or reason == 'disbanded' and form and not form['troops']),
            'Некорректная причина завершения отхода')


def restore_retreats(retreats, data):
    previous = {}
    posts = {key: post.roster[0] for key, post in retreats.units.contacts.posts.items()}
    tracked = bool(retreats.rules or any(war.surrender is not None for war in retreats.sim.wars.rules.values()))
    turns = list(data['journal'])
    if 'planning' in data:
        turns.append({'turn': data['turn'], 'entries': data['planning'], 'state': data['state']})
    for row in turns:
        turn, state = row['turn'], row['state']
        orders, vacated, surrendered = set(), set(), set()
        reports, moves = {}, {}
        battle, counted = None, set()
        for event in row['entries']:
            kind, key = event['kind'], event['subject']
            if kind == 'siege_surrender':
                surrendered.add((key, event.get('defender'), event.get('recipient')))
            elif kind == 'unit_order' and event.get('action') == 'surrender_unit' and event.get('applied'):
                require(isinstance(event.get('target'), str) and isinstance(event.get('opponent'), str),
                        'Не указаны место или противник при сдаче')
                orders.add((key, event['target'], event['opponent']))
            elif kind == 'unit_move' and tracked:
                moves[key] = event['node']
                if event.get('reason') == 'surrender_exit':
                    vacated.discard(key)
            elif kind == 'unit_disarmed' and tracked:
                form = state['units']['formations'].get(key)
                troops = event.get('troops')
                require(form and not form['troops'] and isinstance(troops, dict) and troops
                        and retreats.units.troops.valid_counts(troops)
                        and event.get('people') == sum(troops.values()),
                        'Некорректное разоружение гарнизона в журнале')
                vacated.discard(key)
            elif kind == 'actor_post' and tracked:
                require(event.get('post') in posts, 'Неизвестный пост при смене караула')
                posts[event['post']] = event['formation']
            elif kind == 'post_vacated':
                post = event.get('post')
                require(tracked and isinstance(post, str) and posts.get(post) == key
                        and event.get('node') == retreats.units.contacts.posts[post].node,
                        'Пост оставило другое формирование')
                posts[post] = None
                vacated.add(key)
            elif kind in ('battle_report', 'contact_report') and retreats.rules:
                reports[event['unit']] = event.get('readiness')
            elif kind == 'battle' or kind == 'contact' and event.get('metric') == 'combat':
                battle = event
            elif kind == 'unit_routed':
                check_defeat(retreats, turn, event, battle, state, reports)
                if event['withdrawal']:
                    vacated.discard(key)
            elif kind in ('unit_encircled', 'withdrawal_open'):
                record = retreats.active.get(key)
                require(record and key not in counted and record.war == event.get('war')
                        and record.node == event.get('node') and record.owner == event.get('owner')
                        and record.opponent == event.get('opponent')
                        and event.get('capture_after') == retreats.rules[record.war].capture_after
                        and state.get('scales', {}).get(record.node) not in retreats.sim.scales.tactical,
                        'Некорректная запись об окружении отряда')
                counted.add(key)
                turns_blocked = record.blocked_turns + 1 if kind == 'unit_encircled' else 0
                require(integer(event.get('blocked_turns')) and event['blocked_turns'] == turns_blocked,
                        'Нарушен счётчик окружения')
                retreats.active[key] = replace(record, blocked_turns=turns_blocked)
            elif kind == 'withdrawal_ended':
                check_end(retreats, event, state, moves)
            elif kind == 'unit_captured':
                check_capture(retreats, event, state, orders, previous, surrendered)
                vacated.discard(key)
            elif kind == 'unit_taken_prisoner':
                check_partial_capture(retreats, event, state)
            elif kind == 'prisoners_released':
                check_release(retreats, event, state)
            elif kind in ('prisoners_exchanged', 'wd_prisoners_returned'):
                check_exchange(retreats, event, state)
        require(not vacated and not orders, 'Не подтверждено оставление поста или выбытие сдавшегося отряда')
        check_snapshot(retreats, state, posts, tracked)
        previous = state
    check_snapshot(retreats, data['state'], posts, tracked)
