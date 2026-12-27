"""Бюджет командования, штабы/задержка приказов и делегирование мандата."""

from world_simulation.core.graph import distance_graph, shortest_distances
from world_simulation.core.model import integer, require
from world_simulation.forces.records import UnitOrder


BUDGET_CATEGORIES = frozenset({'military', 'diplomacy', 'economy', 'general'})
DEFAULT_DELAY_ACTIONS = ['move', 'march', 'attack', 'besiege', 'defend', 'retreat']


def stage_category(sim, actor, stage):
    op = stage.op
    if op == 'action' and sim.council is not None:
        action = next((a for a in sim.council.actions.get(actor, ()) if a.id == stage.args.get('action')), None)
        kind = action.kind if action is not None else ''
        if kind in ('propose_accord', 'sign_accord', 'reject_accord', 'leave_accord', 'offer_service',
                    'accept_service', 'decline_service', 'end_service', 'join_coalition', 'leave_coalition',
                    'declare_war', 'treaty', 'request', 'ultimatum', 'diplomacy'):
            return 'diplomacy'
        if kind in ('issue_group_order', 'group_order'):
            return 'military'
        return 'economy' if kind in ('produce',) else 'military'
    if op in ('grant', 'decline', 'offer', 'survey'):
        return 'diplomacy' if op in ('grant', 'decline') else 'military'
    if op in ('action',):
        return 'military'
    return 'military' if op != 'wait' else 'general'


def payload_category(payload):
    if hasattr(payload, 'stage'):
        return stage_category_from_op(payload.stage.op)
    kind = getattr(payload, 'kind', None)
    if kind in ('propose_accord', 'sign_accord', 'reject_accord', 'leave_accord', 'declare_war',
                'offer_service', 'accept_service', 'end_service', 'treaty', 'ultimatum', 'request'):
        return 'diplomacy'
    if kind in ('produce', 'request_resource'):
        return 'economy'
    if kind == 'deploy':
        return 'military'
    if kind in ('grant', 'decline'):
        return 'diplomacy'
    return 'economy' if kind is None else 'military'


def stage_category_from_op(op):
    return 'military' if op not in ('action', 'offer', 'grant', 'decline', 'wait') else 'general'


class CommandPolicy:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict)
                and set(data) <= {'budget', 'parallel', 'staffs', 'comms', 'delegates'},
                'command: неизвестные поля блока')
        self.budget = data.get('budget')
        if self.budget is not None:
            require(isinstance(self.budget, dict)
                    and set(self.budget) <= {'limit', 'categories', 'costs', 'group_cost', 'group_per_unit'}
                    and ('limit' in self.budget or 'categories' in self.budget),
                    'command.budget: нужен limit или categories и допустимые поля')
            limit = self.budget.get('limit')
            require(limit is None or integer(limit, 1), 'command.budget.limit: целое >= 1')
            categories = self.budget.get('categories', {})
            costs = self.budget.get('costs', {})
            require(isinstance(categories, dict) and all(
                isinstance(k, str) and integer(v, 1) for k, v in categories.items()), 'command.budget.categories')
            require(isinstance(costs, dict) and all(
                isinstance(k, str) and integer(v, 1) for k, v in costs.items()), 'command.budget.costs')
            require(integer(self.budget.get('group_cost', 1), 1)
                    and type(self.budget.get('group_per_unit', False)) is bool,
                    'command.budget: неверные параметры группового приказа')
        self.parallel = data.get('parallel', True)
        require(type(self.parallel) is bool, 'command.parallel: требуется bool')
        self.staffs = data.get('staffs', {})
        require(isinstance(self.staffs, dict) and all(
            isinstance(a, str) and isinstance(nodes, list) and nodes
            and all(isinstance(n, str) and n in sim.nodes for n in nodes)
            and len(set(nodes)) == len(nodes) for a, nodes in self.staffs.items()
        ), 'command.staffs: ожидается {authority: [узлы штабов]} известных узлов')
        self.comms = data.get('comms', {})
        require(isinstance(self.comms, dict) and set(self.comms) <= {
            'hop_delay', 'base_delay', 'free_hops', 'delay_schedule', 'actions',
        }, 'command.comms: неизвестные поля')
        self.hop_delay = self.comms.get('hop_delay', 0)
        self.base_delay = self.comms.get('base_delay', 0)
        self.free_hops = self.comms.get('free_hops', 1)
        self.delay_schedule = self.comms.get('delay_schedule', False)
        self.delay_actions = tuple(self.comms.get('actions', list(DEFAULT_DELAY_ACTIONS)))
        require(integer(self.hop_delay) and integer(self.base_delay) and integer(self.free_hops)
                and type(self.delay_schedule) is bool
                and isinstance(self.delay_actions, tuple) and all(isinstance(a, str) for a in self.delay_actions)
                and len(set(self.delay_actions)) == len(self.delay_actions),
                'command.comms: неверные параметры задержки связи')
        self.delay_enabled = bool(self.staffs and (self.hop_delay or self.base_delay))
        self.graph = distance_graph(((edge.nodes, 1) for edge in sim.edges.values()))

        self.delegates = data.get('delegates', [])
        require(isinstance(self.delegates, list), 'command.delegates: ожидается список записей')
        council_actors = set(sim.council.resources) if sim.council is not None else set(sim.wallets)
        unit_keys = set(sim.units.units) if sim.units is not None else set()
        seen_delegate_units = set()
        for entry in self.delegates:
            require(isinstance(entry, dict)
                    and set(entry) <= {'authority', 'delegate', 'units', 'actions', 'exclusive', 'auto', 'mission'}
                    and {'authority', 'delegate', 'units'} <= entry.keys(),
                    'command.delegates: неверные поля записи')
            authority, delegate = entry['authority'], entry['delegate']
            units = entry['units']
            actions = entry.get('actions', list(DEFAULT_DELAY_ACTIONS) + ['attack', 'rest', 'stop'])
            require(authority in council_actors and delegate in council_actors
                    and isinstance(units, list) and units and all(u in unit_keys for u in units)
                    and isinstance(actions, list) and actions and all(isinstance(a, str) for a in actions)
                    and type(entry.get('exclusive', False)) is bool and type(entry.get('auto', False)) is bool,
                    'command.delegates: неверный участник, список отрядов или действий')
            require(not (seen_delegate_units & set(units)), 'command.delegates: отряд делегирован дважды')
            seen_delegate_units.update(units)
            mission = entry.get('mission')
            require(mission is None or (isinstance(mission, dict)
                    and mission.get('action') in ('move', 'defend')
                    and (mission['action'] == 'defend' or mission.get('target') in sim.nodes)),
                    'command.delegates.mission: требуется action move с target узлом или defend')

    def active_staff_nodes(self, authority):
        nodes = self.staffs.get(authority) or []
        units = self.sim.units
        result = []
        for node in nodes:
            holder = units.node_holder(node)
            owner = self.sim.map['places'][node].get('owner') if self.sim.map is not None else None
            if holder == authority or (holder is None and owner in (None, authority)):
                result.append(node)
        return result

    def staff_delay(self, key, authority):
        if not self.delay_enabled or self.sim.units is None:
            return 0
        nodes = self.active_staff_nodes(authority)
        if not nodes:
            return self.base_delay if self.base_delay else 0
        form = self.sim.units.forms.get(key)
        if form is None or form.node in nodes:
            return 0
        dist = shortest_distances(self.graph, form.node)
        nearest = min((dist[n] for n in nodes if n in dist), default=None)
        if nearest is None:
            return 0
        return self.base_delay + self.hop_delay * max(0, nearest - self.free_hops)

    def should_delay(self, key, order, *, continuing, from_schedule):
        if not self.delay_enabled or continuing or order.action not in self.delay_actions:
            return False
        if from_schedule and not self.delay_schedule:
            return False
        return order.turn == self.sim.turn and self.staff_delay(key, order.authority) > 0

    def mandate_allows(self, key, actor, action):
        for entry in self.delegates:
            if entry['delegate'] == actor and key in entry['units'] and action in entry.get(
                    'actions', list(DEFAULT_DELAY_ACTIONS) + ['attack', 'rest', 'stop']):
                return True
        return False

    def delegated_units_for(self, actor):
        result = set()
        for entry in self.delegates:
            if entry['delegate'] == actor:
                result.update(entry['units'])
        return result

    def is_exclusive(self, key):
        return any(entry.get('exclusive') and key in entry['units'] for entry in self.delegates)

    def order_permitted(self, key, commander, authority, action):
        owner_only = ('split', 'merge', 'surrender', 'surrender_unit')
        owner = self.sim.units.forms[key].owner
        if action in owner_only and commander != owner:
            return False
        if authority == commander:
            if self.is_exclusive(key) and action not in ('retreat', 'surrender_unit', 'stop', 'hold'):
                return False
            return True
        if action in owner_only:
            return False
        return self.mandate_allows(key, authority, action)

    def auto_orders(self, turn, already_ordered):
        result = []
        units = self.sim.units
        if units is None:
            return result
        for entry in self.delegates:
            if not entry.get('auto') or not entry.get('mission'):
                continue
            mission = entry['mission']
            for key in sorted(entry['units']):
                if key not in units.units or key in already_ordered:
                    continue
                form = units.forms[key]
                unit = units.units[key]
                if not form.troops or unit.target is not None or unit.reserve < unit.upkeep or unit.readiness <= 0:
                    continue
                if key in units.retreats.active or key in units.battles.assaults:
                    continue
                authority = entry['delegate']
                if mission['action'] == 'defend':
                    if units.field_battle is not None and units.field_battle.defend.get(key, {}).get('node') == form.node:
                        continue
                    action = 'defend'
                    target = form.node
                else:
                    plan = units.movement.march_path(key, mission['target'])
                    if plan is None or not plan[1]:
                        continue
                    target = plan[1][0][0]
                    if target == form.node:
                        continue
                    action = 'move'
                order = UnitOrder(turn, authority, key, action, target)
                if self.order_permitted(key, self.sim.allegiances.commander(key, form.owner), authority, action):
                    result.append(order)
        return result
