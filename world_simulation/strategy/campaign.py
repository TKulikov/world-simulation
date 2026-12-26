"""Встроенное управление кампанией по целям войны и доставленным донесениям, без внешнего API."""

from collections import deque
import json

from world_simulation.strategy.plans import PlanError, Reply, decision_template, parse_plan


def goal_node_ids(goal):
    if goal.get('node') is not None:
        return [goal['node']]
    if goal.get('settlement') is not None:
        return [goal['settlement']]
    return list(goal.get('nodes', []))


def bfs_distances(graph, start, blocked):
    distances = {start: 0}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for neighbor in sorted(graph.get(node, ())):
            if neighbor not in distances and (neighbor not in blocked or neighbor == start):
                distances[neighbor] = distances[node] + 1
                queue.append(neighbor)
    return distances


def next_step_toward(graph, start, target):
    if start == target:
        return None
    parent = {start: None}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for neighbor in sorted(graph.get(node, ())):
            if neighbor not in parent:
                parent[neighbor] = node
                if neighbor == target:
                    current = target
                    while parent[current] != start:
                        current = parent[current]
                    return current
                queue.append(neighbor)
    return None


def make_graph(edges):
    graph = {}
    for left, right in edges:
        graph.setdefault(left, set()).add(right)
        graph.setdefault(right, set()).add(left)
    return graph


class CampaignAgent:
    """Детерминированный контроллер кампании: оборона, продвижение, снабжение, отход и переговоры."""

    def decide(self, context):
        view = json.loads(context.json)
        actor = context.actor
        operations = view.get('operations', {})
        units = view.get('units', {})
        wars = view.get('wars', {})
        actions = view.get('actions', {})
        limits_now = view.get('action_limits_now', {})

        goal_nodes = []
        achieved_wars = set()
        for war_key, war in sorted(wars.items()):
            for _, goal in sorted(war.get('goals', {}).items()):
                if goal.get('side') != actor:
                    continue
                if goal.get('status') == 'achieved':
                    achieved_wars.add(war_key)
                else:
                    goal_nodes.extend(goal_node_ids(goal))
        goal_nodes = sorted(set(goal_nodes))

        help_nodes = sorted({u['node'] for _, u in units.items()
                            if u.get('withdrawal') or u.get('supply_crisis') or u.get('morale_crisis')})

        map_edges = view.get('map_edges', {})
        closed_pairs = {frozenset(map_edges[name]) for name in view.get('closed_edges', [])
                        if name in map_edges}
        full_graph = make_graph(map_edges.values())

        failed_targets = set()
        last_unit, last_op = None, None
        previous = view.get('previous') or {}
        proposal = previous.get('proposal') or {}
        statuses = previous.get('status') or {}
        for step in proposal.get('steps', []):
            if statuses.get(step['id']) == 'failed' and step['op'] == 'attack':
                failed_targets.add((step['args'].get('unit'), step['args'].get('node')))
        if proposal.get('steps'):
            last_step = proposal['steps'][-1]
            last_unit, last_op = last_step['args'].get('unit'), last_step['op']

        def unit_order():
            return sorted(units, key=lambda key: (key == last_unit, key))

        candidates = []

        for key, unit in sorted(units.items()):
            withdrawal = unit.get('withdrawal')
            if (withdrawal and withdrawal.get('exits') and unit.get('target') is None
                    and 'retreat' in operations):
                candidates.append(('retreat', {'unit': key, 'node': withdrawal['exits'][0]},
                                   'отряд вынужден выходить из окружения или с проигранной позиции',
                                   'сохранить боеспособный отряд'))

        for key, unit in sorted(units.items()):
            depots = unit.get('field_issue_per_turn') or {}
            if (unit.get('reserve', 0) < 2 * unit.get('upkeep', 1) and depots
                    and unit.get('target') is None and 'resupply' in operations):
                depot = sorted(depots)[0]
                candidates.append(('resupply', {'unit': key, 'depot': depot},
                                   'полевой запас ниже двух ходов содержания', 'пополнить запас отряда'))

        costly_wars = {war_key for war_key, row in view.get('war_cost', {}).items()
                       if row.get('own', 0) >= row.get('threshold', float('inf'))}
        for accord_key, terms in sorted(view.get('diplomatic_accords', {}).items()):
            war_key = terms.get('peace') or terms.get('truce')
            if (war_key not in achieved_wars and war_key not in costly_wars) or wars.get(war_key, {}).get('status') != 'war':
                continue
            for aid, action in sorted(actions.items()):
                if (action.get('kind') in ('propose_accord', 'sign_accord')
                        and action.get('resource') == accord_key and limits_now.get(aid) is None
                        and 'action' in operations):
                    reason = (f'высокая цена войны {war_key} — основание для переговоров'
                              if war_key in costly_wars else
                              f'цель по войне {war_key} достигнута — основание для переговоров')
                    candidates.append(('action', {'action': aid}, reason, 'заключить перемирие или мир'))

        for key in unit_order():
            unit = units[key]
            failed_here = any(unit_id == key for unit_id, _ in failed_targets)
            if ('rest' in operations and unit.get('target') is None and unit.get('field_issue_per_turn')
                    and not unit.get('recovery_remaining') and unit.get('readiness', 0) > 0
                    and unit['node'] not in (unit.get('conflict_targets') or {})
                    and failed_here):
                candidates.append(('rest', {'unit': key},
                                   'отдых после неисполненного штурма и снятие накопленной усталости спора',
                                   'восстановить положение отряда'))

        for key in unit_order():
            unit = units[key]
            targets = unit.get('conflict_targets', {})
            if (not targets or 'attack' not in operations or unit.get('target') is not None
                    or unit.get('readiness', 0) <= 0 or unit.get('reserve', 0) < unit.get('upkeep', 1)
                    or key == last_unit and last_op == 'attack'):
                continue
            pool = {node: sides for node, sides in targets.items()
                    if (key, node) not in failed_targets}
            if not pool:
                continue
            node = next((goal for goal in goal_nodes if goal in pool), sorted(pool)[0])
            opponent = sorted(pool[node])[0]
            candidates.append(('attack', {'unit': key, 'node': node, 'opponent': opponent},
                               f'доставленные сведения указывают противника {opponent} в {node}; цель кампании',
                               'захватить или ослабить сопротивление в узле цели'))

        priority_targets = sorted(set(help_nodes + goal_nodes), key=lambda node: (
            node not in help_nodes, node))
        for key in unit_order():
            unit = units[key]
            if (unit.get('target') is not None or unit.get('posted') or unit.get('speed', 0) <= 0
                    or unit.get('reserve', 0) < unit.get('upkeep', 1)
                    or 'assault' in unit or 'withdrawal' in unit or 'move' not in operations
                    or key == last_unit and last_op == 'move'):
                continue
            own_pairs = {frozenset(pair) for pair in unit.get('edges', [])}
            blocked = set(unit.get('restricted_entry', ()))
            open_edges = [(left, right) for left, right in map_edges.values()
                          if frozenset((left, right)) in own_pairs
                          and frozenset((left, right)) not in closed_pairs]
            graph = make_graph(open_edges)
            for target in priority_targets:
                if target == unit['node'] or target in blocked:
                    continue
                hop = next_step_toward(graph, unit['node'], target)
                if hop is None or hop in blocked:
                    continue
                direct_pair = frozenset((unit['node'], target))
                direct_open = direct_pair not in closed_pairs and direct_pair in own_pairs
                reason = (f'резерв продвигается к {target} по открытой дороге' if direct_open
                          else f'прямой путь к {target} закрыт или идёт через чужой узел — обход через {hop}')
                candidates.append(('move', {'unit': key, 'node': hop}, reason,
                                   f'подойти к узлу {target}'))
                break

        for key, unit in sorted(units.items()):
            if 'defend' in operations and unit.get('target') is None and unit.get('readiness', 0) > 0:
                reason = ('удержание узла цели для выполнения условия удержания'
                          if unit['node'] in goal_nodes else 'оборона текущей позиции при недоступных маршрутах')
                candidates.append(('defend', {'unit': key, 'node': unit['node']}, reason,
                                   'сохранить контроль над позицией'))

        candidates.append(('wait', {}, 'нет безопасных доступных приказов в этом ходу', 'сохранить силы и запасы'))

        last_proposal = None
        for index, (op, args, reason, objective) in enumerate(candidates):
            item = decision_template(actor, context.turn, context.snapshot)
            item.update(reason=reason, objective=objective, review_turn=context.turn + 1,
                        evidence=[], steps=[{'id': f'campaign-{index}', 'op': op, 'args': args,
                                'after': [], 'earliest': context.turn}])
            last_proposal = item
            try:
                parse_plan(item, context)
            except PlanError:
                continue
            return Reply(item, {'provider': 'campaign', 'model': 'campaign-rules'})
        return Reply(last_proposal, {'provider': 'campaign', 'model': 'campaign-rules'})
