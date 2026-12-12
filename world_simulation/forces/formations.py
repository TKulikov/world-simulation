"""Движение и учёт обычных формирований на общей карте."""

from dataclasses import asdict, dataclass, field, replace

from world_simulation.core.model import (
    COMBAT_SCALE, combat_points, combat_rating, combat_value, integer, named_records, require,
)
from world_simulation.core.graph import distance_graph, shortest_distances
from world_simulation.forces.encounters import Contact, Formation
from world_simulation.forces.battles import OCCUPATION, Assault, Battles
from world_simulation.forces.sieges import Sieges
from world_simulation.forces.supply_crisis import SupplyCrises


PARK_ORDERS = ('deploy_park', 'use_park')


@dataclass
class Unit:
    role: str
    profile: str
    speed: int
    reserve: int
    capacity: int
    readiness: int | float
    upkeep: int = 1
    routes: list[str] = field(default_factory=list)
    edge: str | None = None
    target: str | None = None
    progress: int = 0
    retreating: bool = False
    review_after: int | None = None
    missed_streak: int = 0
    mobility: str = 'ground'
    recovery_remaining: int = 0


@dataclass(frozen=True)
class UnitOrder:
    turn: int
    authority: str
    unit: str
    action: str
    target: str | None = None
    share: dict[str, int | float] | None = None
    via: list[str] | None = None
    opponent: str | None = None
    committed: bool = False
    when: dict[str, bool] | None = None

    def record(self):
        fields = asdict(self)
        if self.via is None:
            del fields['via']
        if self.opponent is None:
            del fields['opponent']
        if not self.committed:
            del fields['committed']
        if self.when is None:
            del fields['when']
        return fields


@dataclass(frozen=True)
class LocalMarch:
    authority: str
    action: str
    path: list[str]


@dataclass(frozen=True)
class Recruitment:
    actor: str
    resource: str
    cost: int
    authorized: list[str] = field(default_factory=list)
    origin: str | None = None
    speed: int = 1


@dataclass(frozen=True)
class ReinforcementTransfer:
    node: str
    owner: str
    started: int
    due: int


@dataclass(frozen=True)
class ReinforcementSite:
    store: str
    cost: int
    amount: int | float
    max_combat: int | float
    recruitment: Recruitment | None = None


class Units:
    def __init__(self, data, simulation):
        self.simulation = simulation
        self.contacts = simulation.contacts
        self.forms = self.contacts.formations
        self.units = named_records(data, 'units', Unit)
        self.supply_crises = SupplyCrises(self, data)
        self.graph = distance_graph((edge.nodes, edge.cost) for edge in simulation.edges.values())
        self.distances = {}
        self.orders = [UnitOrder(**record) for record in data.get('unit_orders', [])]
        self.reinforcement_sites = (
            named_records(data, 'reinforcement_sites', ReinforcementSite) if 'reinforcement_sites' in data else {}
        )
        pools = simulation.council.resources if simulation.council is not None else {}
        for node, site in self.reinforcement_sites.items():
            require(node in simulation.nodes and isinstance(site.store, str) and site.store in simulation.stores
                    and simulation.stores[site.store].node == node
                    and integer(site.cost, 1) and combat_rating(site.amount) and combat_rating(site.max_combat)
                    and 0 < site.amount <= site.max_combat,
                    f'{node}: для пополнения нужны местный склад, стоимость, размер и предел боевой силы')
            if site.recruitment is None:
                continue
            terms = named_records({'recruitment': {node: site.recruitment}}, 'recruitment', Recruitment)[node]
            require(isinstance(terms.actor, str) and terms.actor in pools
                    and isinstance(terms.resource, str) and terms.resource in pools[terms.actor]
                    and integer(terms.cost, 1) and isinstance(terms.authorized, list)
                    and all(isinstance(actor, str) and actor != terms.actor
                            and (actor in pools or actor in simulation.wallets) for actor in terms.authorized)
                    and len(set(terms.authorized)) == len(terms.authorized),
                    f'{node}: для набора нужны ресурс местного актора, стоимость и допустимые стороны')
            require((terms.origin is None or isinstance(terms.origin, str) and terms.origin in simulation.nodes)
                    and integer(terms.speed, 1) and (terms.origin is not None or terms.speed == 1),
                    f'{node}: для подвоза нужны известный узел резерва и положительная целая скорость')
            self.reinforcement_sites[node] = replace(site, recruitment=terms)
        self.reinforcement_transfers: dict[str, ReinforcementTransfer] = {}
        self.marches: dict[str, LocalMarch] = {}
        self.battles = Battles(self)
        self.sieges = Sieges(self)
        self.origin = {key: self.forms[key].owner for key in self.units if key in self.forms}
        for key, unit in self.units.items():
            require(key in self.forms and self.forms[key].scale == 'ordinary'
                    and self.validate_unit(unit) and unit.readiness <= self.forms[key].combat
                    and unit.edge is None and unit.target is None and unit.progress == 0 and not unit.retreating
                    and unit.missed_streak == 0 and unit.recovery_remaining == 0,
                    f'{key}: некорректный профиль формирования')
            card = self.forms[key].card
            require(card is None or isinstance(card, dict) and set(card) == {'id', 'source', 'movement'}
                    and card['id'] == key and isinstance(card['source'], str) and card['source']
                    and card['movement'] == [unit.speed, self.forms[key].control, unit.capacity],
                    f'{key}: профиль не совпадает с исходной карточкой')
        self.validate_orders(self.orders)

    def validate_unit(self, unit):
        return (isinstance(unit.role, str) and bool(unit.role) and isinstance(unit.profile, str)
                and bool(unit.profile) and integer(unit.speed) and integer(unit.capacity)
                and integer(unit.reserve) and unit.reserve <= unit.capacity
                and combat_rating(unit.readiness) and integer(unit.upkeep, 1)
                and type(unit.retreating) is bool and integer(unit.missed_streak)
                and integer(unit.recovery_remaining)
                and unit.recovery_remaining <= self.supply_crises.recovery_turns(unit)
                and (unit.review_after is None or integer(unit.review_after, 1)) and isinstance(unit.routes, list)
                and unit.mobility in ('ground', 'flight')
                and all(route in self.simulation.routes for route in unit.routes))

    def air_distances(self, node):
        if node not in self.distances:
            self.distances[node] = shortest_distances(self.graph, node)
        return self.distances[node]

    def validate_orders(self, orders):
        owners = dict(self.origin)
        actors = set(self.simulation.wallets)
        if self.simulation.council is not None:
            actors.update(self.simulation.council.resources)
        parks = self.simulation.scenario.get('siege_parks', {})
        occurrence = set()
        for order in sorted(orders, key=lambda item: item.turn):
            key = (order.turn, order.unit)
            require(integer(order.turn, 1) and key not in occurrence and order.unit in owners
                    and owners[order.unit] == order.authority
                    and order.action in ('move', 'retreat', 'rest', 'stop', 'split', 'merge',
                                         'attack', 'defend', 'besiege', 'prepare_siege', 'surrender',
                                         'repair_fort', 'reinforce', 'cancel_reinforcement', 'hold', *PARK_ORDERS),
                    'Некорректный приказ формирования или нет полномочий')
            occurrence.add(key)
            if order.action in ('move', 'retreat', 'attack', 'defend', 'besiege', 'prepare_siege',
                                'surrender', 'repair_fort', *PARK_ORDERS):
                require(order.target in self.simulation.nodes, 'Неизвестный узел назначения формирования')
            if order.action in PARK_ORDERS:
                require(isinstance(parks, dict) and order.unit in parks,
                        'Приказу нужен осадный парк этого формирования')
            if order.action == 'reinforce':
                require(isinstance(order.target, str) and order.target in self.reinforcement_sites
                        and order.share is None, 'Приказу на пополнение нужен объявленный пункт пополнения')
            if order.action == 'cancel_reinforcement':
                require(order.target is None and order.share is None,
                        'Для отмены подвоза пополнения не нужна цель или доля')
            if order.action == 'hold':
                require(order.target is None and order.share is None, 'Для удержания позиции не нужна цель')
            require(type(order.committed) is bool and (not order.committed or order.action == 'attack')
                    and (isinstance(order.opponent, str) and order.opponent in actors
                         and order.opponent != owners[order.unit] if order.action in ('attack', 'besiege', 'surrender')
                         else order.opponent is None), 'Некорректно указана противостоящая сторона')
            require(order.when is None or isinstance(order.when, dict) and (
                order.action in ('attack', 'besiege')
                and order.when.keys() == {'opponent_arrived'} and order.when['opponent_arrived'] is True
                or order.action in ('hold', 'retreat', 'surrender')
                and order.when.keys() == {'supply_crisis'} and order.when['supply_crisis'] is True
            ), 'when: opponent_arrived требует атаки или осады, supply_crisis требует решения об обороне, отходе или сдаче')
            if order.via is not None:
                require(order.action in ('move', 'retreat') and isinstance(order.via, list) and order.via
                        and self.local_path([*order.via, order.target]),
                        'Промежуточные позиции требуют смежных узлов одного региона')
            if order.action == 'split':
                require(isinstance(order.target, str) and order.target and order.target not in owners
                        and isinstance(order.share, dict)
                        and set(order.share) == {'control', 'combat', 'reserve', 'capacity', 'readiness', 'upkeep'}
                        and all((combat_rating(value) if name in ('combat', 'readiness') else integer(value))
                                for name, value in order.share.items()),
                        'Некорректное деление формирования')
                owners[order.target] = order.authority
            if order.action == 'merge':
                require(order.target in owners and owners[order.target] == order.authority and order.target != order.unit,
                        'Объединение требует совместимых полномочий')

    def route_allowed(self, route, owner, *, known=False):
        record = self.simulation.routes[route]
        if record.authorized is None or owner in record.authorized:
            return True
        return route in self.simulation.allegiances.accords.transit(owner, known=known, military=True)

    def local_path(self, path):
        if self.simulation.map is None:
            return False
        places = self.simulation.map['places']
        if any(not isinstance(node, str) or node not in places for node in path):
            return False
        regions = {places[node].get('region') for node in path}
        return (len(regions) == 1 and None not in regions and len(set(path)) == len(path)
                and all(end in self.graph.get(start, {}) for start, end in zip(path, path[1:])))

    def allowed(self, unit, edge, owner):
        return (edge not in self.simulation.closed and self.simulation.road_hazard(edge) is None
                and self.sieges.blockade(edge, owner) is None
                and any(edge in self.simulation.routes[route].edges and self.route_allowed(route, owner)
                        for route in unit.routes))

    def known_moves(self, actor):
        choices = set()
        for key, unit in self.units.items():
            form = self.forms[key]
            if (self.simulation.allegiances.commander(key, form.owner) != actor
                    or unit.target is not None or not unit.speed or unit.reserve < unit.upkeep
                    or key in self.battles.assaults
                    or key in self.contacts.holders.values()):
                continue
            if unit.mobility == 'flight':
                choices.update((key, target) for target, cost in self.air_distances(form.node).items()
                               if target != form.node and unit.reserve >= -(-cost // unit.speed) * unit.upkeep
                               and self.simulation.politics.allows_move(form.owner, target, unit))
                continue
            for route_id in unit.routes:
                route = self.simulation.routes[route_id]
                if not self.route_allowed(route_id, form.owner, known=True):
                    continue
                for edge in route.edges:
                    endpoints = self.simulation.edges[edge].nodes
                    if form.node in endpoints:
                        target = endpoints[1 - endpoints.index(form.node)]
                        if self.simulation.politics.allows_move(form.owner, target, unit):
                            choices.add((key, target))
        return frozenset(choices)

    def deploy(self, actor, key, target, turn, note):
        if any(order.turn == turn and order.unit == key for order in self.orders):
            return False
        applied = self.issue(key, UnitOrder(turn, actor, key, 'move', target), note)
        note('actor_deploy', actor, 'Отдан приказ на переход' if applied else 'Переход отклонён',
             unit=key, target=target, applied=applied)
        return applied

    def depot(self, form, unit):
        for key, depot in sorted(self.simulation.depots.items()):
            if (depot.node == form.node and depot.profile == unit.profile and depot.stock >= unit.upkeep
                    and (depot.owner == form.owner or form.owner in depot.authorized and depot.price == 0)):
                return key, depot
        return None

    def stop(self, unit):
        unit.edge, unit.target, unit.progress, unit.retreating = None, None, 0, False

    def issue(self, key, order, note, *, continuing=False):
        applied = self.apply_order(key, order, note, continuing=continuing)
        if applied and order.action not in ('besiege', 'prepare_siege', 'cancel_reinforcement', *PARK_ORDERS):
            self.sieges.cancel(key, note)
        if applied and order.action == 'stop' and self.simulation.siege_parks is not None:
            self.simulation.siege_parks.cancel(key, note)
        return applied

    def apply_order(self, key, order, note, *, continuing=False):
        if key not in self.units:
            return False
        form, unit = self.forms[key], self.units[key]
        commander = self.simulation.allegiances.commander(key, form.owner)
        if order.authority != commander or commander != form.owner and order.action in ('split', 'merge', 'surrender'):
            return False
        if order.action == 'cancel_reinforcement':
            transfer = self.reinforcement_transfers.pop(key, None)
            if transfer is None:
                return False
            note('unit_reinforcement_cancelled', key, 'Подвоз пополнения отменён приказом',
                 node=transfer.node, reason='order')
            return True
        if order.action == 'stop':
            if unit.mobility == 'flight' and unit.target is not None:
                return False
            self.stop(unit)
            self.marches.pop(key, None)
            self.battles.cancel(key)
            return True
        if order.action == 'hold':
            if unit.target is not None or not self.supply_crises.active(unit):
                return False
            self.marches.pop(key, None)
            self.battles.cancel(key)
            note('unit_supply_hold', key, 'Командир приказал оставаться на позиции',
                 node=form.node, streak=unit.missed_streak)
            return True
        if key in self.battles.assaults and not continuing:
            return False
        if order.action == 'besiege':
            return self.sieges.start(key, order, note)
        if order.action == 'prepare_siege':
            return self.sieges.prepare_works(key, order, note)
        if order.action == 'deploy_park':
            parks = self.simulation.siege_parks
            return parks is not None and parks.deploy(key, order, note)
        if order.action == 'use_park':
            parks = self.simulation.siege_parks
            return parks is not None and parks.use(key, order, note)
        if order.action == 'surrender':
            return self.sieges.surrender(key, order, note)
        if order.action == 'repair_fort':
            fortifications = self.simulation.fortifications
            return fortifications is not None and fortifications.repair(key, order, note)
        if order.action == 'reinforce':
            return self.reinforce(key, order.target, note)
        if order.action == 'defend':
            if order.target != form.node or unit.target is not None or not unit.readiness:
                return False
            self.marches.pop(key, None)
            return True
        if order.action in ('move', 'retreat', 'attack'):
            target = order.target
            assault = None
            if order.action == 'attack':
                if (not self.battles.ready(key) or order.opponent == form.owner
                        or key in self.contacts.holders.values() or unit.reserve < unit.upkeep):
                    return False
                assault = Assault(order.authority, target, order.opponent, order.committed)
                if target == form.node and unit.target is None:
                    self.marches.pop(key, None)
                    self.battles.assaults[key] = assault
                    return True
            if order.via is not None:
                if unit.mobility != 'ground' or not self.local_path([form.node, *order.via, target]):
                    return False
                target = order.via[0]
            emergency = (order.action == 'retreat' and order.via is None and unit.reserve < unit.upkeep
                         and self.supply_crises.allows_withdrawal(key, target))
            if (not unit.speed or unit.reserve < unit.upkeep and not emergency
                    or key in self.contacts.holders.values()):
                return False
            if not self.simulation.politics.allows_move(form.owner, target, unit):
                return False
            if unit.mobility == 'flight':
                cost = self.air_distances(form.node).get(order.target)
                if (unit.target is not None or not cost
                        or unit.reserve < -(-cost // unit.speed) * unit.upkeep):
                    return False
                unit.target = order.target
                unit.retreating = order.action == 'retreat'
                return True
            candidates = [edge for edge, record in sorted(self.simulation.edges.items())
                          if set(record.nodes) == {form.node, target}]
            if emergency and self.simulation.scales.focus.get(target) == 'pf2e':
                return False
            edge = next((edge for edge in candidates if self.allowed(unit, edge, form.owner)
                         and (not emergency or self.simulation.edges[edge].cost <= unit.speed)), None)
            if edge is None:
                if blocked := next((edge for edge in candidates if self.simulation.road_hazard(edge)), None):
                    note('unit_blocked', key, 'Район на маршруте перекрыт кризисом',
                         edge=blocked, crisis=self.simulation.road_hazard(blocked))
                elif blockade := next((group for edge in candidates
                                       if (group := self.sieges.blockade(edge, form.owner)) is not None), None):
                    note('unit_blocked', key, 'Подход перекрыт осадой', siege=blockade)
                return False
            if unit.edge != edge:
                self.stop(unit)
                unit.edge, unit.target = edge, target
            unit.retreating = order.action == 'retreat'
            if emergency:
                note('unit_emergency_retreat', key, 'Начат отход без полевого запаса',
                     node=form.node, target=target, streak=unit.missed_streak)
            self.marches.pop(key, None)
            if order.via is not None:
                self.marches[key] = LocalMarch(order.authority, order.action, [*order.via[1:], order.target])
            if assault is not None:
                self.battles.assaults[key] = replace(
                    assault, position_reduction=self.sieges.reduction(key, order, edge))
            return True
        if unit.target is not None:
            return False
        if order.action == 'rest':
            if unit.recovery_remaining:
                note('unit_rest_blocked', key, 'Для отдыха нужны последовательные ходы со снабжением',
                     node=form.node, remaining=unit.recovery_remaining)
                return False
            supplied = self.depot(form, unit)
            if supplied is None:
                return False
            _, depot = supplied
            depot.stock -= unit.upkeep
            consumed = self.simulation.consumed_supply
            consumed[unit.profile] = consumed.get(unit.profile, 0) + unit.upkeep
            unit.readiness = combat_value(min(combat_points(form.combat),
                                              combat_points(unit.readiness) + COMBAT_SCALE))
            unit.missed_streak = 0
            self.contacts.clear_losses(key)
            return True
        if key in self.contacts.holders.values() or key in self.marches:
            return False
        if order.action == 'split':
            return self.split(key, order.target, order.share)
        return self.merge(key, order.target)

    def node_holder(self, node):
        sim = self.simulation
        owner = sim.map['places'][node].get('owner') if sim.map is not None else None
        return self.contacts.claims.get(node, {}).get(OCCUPATION, owner)

    def reinforcement_delay(self, unit, owner, origin, node, speed):
        sim = self.simulation
        if origin == node:
            return 0
        graph = distance_graph(
            (edge.nodes, edge.cost) for key, edge in sim.edges.items()
            if self.allowed(unit, key, owner)
            and all(self.node_holder(end) in (None, owner) and sim.scales.focus.get(end) != 'pf2e'
                    for end in edge.nodes)
        )
        distance = shortest_distances(graph, origin, node).get(node)
        return None if distance is None else (distance + speed - 1) // speed

    def reinforce(self, key, node, note, *, arriving=False):
        sim = self.simulation
        form, unit = self.forms[key], self.units[key]
        site = self.reinforcement_sites.get(node)
        if (site is None or form.node != node or unit.target is not None or key in self.marches
                or unit.missed_streak or sim.scales.focus.get(node) == 'pf2e'
                or key in self.reinforcement_transfers and not arriving):
            return False
        holder = self.node_holder(node)
        store = sim.stores[site.store]
        current = combat_points(form.combat)
        gain = min(combat_points(site.amount), combat_points(site.max_combat) - current)
        if store.owner != form.owner or holder not in (None, form.owner) or gain <= 0:
            return False
        terms = site.recruitment
        if terms is not None:
            council = sim.council
            pool = council.resources[terms.actor]
            retained = council.retained[terms.actor].get(terms.resource, 0)
            if (form.owner != terms.actor and (holder != form.owner or form.owner not in terms.authorized)
                    or pool[terms.resource] - retained < terms.cost):
                return False
            if not arriving:
                already_requested = sum(
                    other.cost for transfer in self.reinforcement_transfers.values()
                    if (other := self.reinforcement_sites[transfer.node].recruitment).actor == terms.actor
                    and other.resource == terms.resource
                )
                if pool[terms.resource] - retained - already_requested < terms.cost:
                    return False
                if terms.origin is not None and terms.origin != node:
                    delay = self.reinforcement_delay(unit, form.owner, terms.origin, node, terms.speed)
                    if delay is None:
                        return False
                    due = sim.turn + delay
                    self.reinforcement_transfers[key] = ReinforcementTransfer(node, form.owner, sim.turn, due)
                    note('unit_reinforcement_dispatched', key, 'Назначен подвоз пополнения',
                         origin=terms.origin, node=node, due=due, people=terms.cost)
                    return True
        if not sim.issue_inventory(site.store, site.cost):
            return False
        recruitment = {}
        if terms is not None:
            pool[terms.resource] -= terms.cost
            net = council.net_production
            net[terms.resource] = net.get(terms.resource, 0) - terms.cost
            recruitment = {'recruitment': {'actor': terms.actor, 'resource': terms.resource, 'spent': terms.cost}}
        self.forms[key] = replace(form, combat=combat_value(current + gain))
        note('unit_reinforced', key, 'Формирование получило пополнение', node=node,
             store=site.store, resource=store.resource, spent=site.cost, gained=combat_value(gain),
             combat=self.forms[key].combat, readiness=unit.readiness, **recruitment)
        return True

    def advance_reinforcements(self, turn, note):
        transfers = self.reinforcement_transfers
        for key, transfer in sorted(transfers.items(), key=lambda item: (item[1].due, item[0])):
            terms = self.reinforcement_sites[transfer.node].recruitment
            unit, form = self.units.get(key), self.forms.get(key)
            delay = None
            if (unit is not None and form.owner == transfer.owner and form.node == transfer.node
                    and unit.target is None and key not in self.marches and key not in self.battles.assaults):
                delay = self.reinforcement_delay(unit, form.owner, terms.origin, transfer.node, terms.speed)
            if delay is not None:
                due = max(transfer.due, transfer.started + delay)
                if due > turn:
                    if due != transfer.due:
                        transfers[key] = replace(transfer, due=due)
                        note('unit_reinforcement_delayed', key, 'Срок подвоза увеличен',
                             node=transfer.node, due=due)
                    continue
                if self.reinforce(key, transfer.node, note, arriving=True):
                    del transfers[key]
                    continue
            del transfers[key]
            note('unit_reinforcement_cancelled', key, 'Подвоз пополнения отменён', node=transfer.node)

    def split(self, key, child, share):
        form, unit = self.forms[key], self.units[key]
        available = {'control': form.control, 'combat': form.combat, 'capacity': unit.capacity,
                     'reserve': unit.reserve, 'readiness': unit.readiness, 'upkeep': unit.upkeep}
        if (child in self.forms or any(share[name] > value for name, value in available.items())
                or not 1 <= share['upkeep'] < unit.upkeep or share['readiness'] > share['combat']
                or share['reserve'] > share['capacity']
                or unit.reserve - share['reserve'] > unit.capacity - share['capacity']):
            return False
        remaining_combat = combat_points(form.combat) - combat_points(share['combat'])
        remaining_readiness = combat_points(unit.readiness) - combat_points(share['readiness'])
        if remaining_readiness > remaining_combat:
            return False
        self.forms[child] = replace(form, card=None, control=share['control'], combat=share['combat'])
        self.forms[key] = replace(form, control=form.control-share['control'], combat=combat_value(remaining_combat))
        self.units[child] = replace(unit, reserve=share['reserve'], capacity=share['capacity'],
                                    readiness=share['readiness'], upkeep=share['upkeep'])
        unit.reserve -= share['reserve']
        unit.capacity -= share['capacity']
        unit.readiness = combat_value(remaining_readiness)
        unit.upkeep -= share['upkeep']
        return True

    def merge(self, key, other):
        if other not in self.units or key == other or other in self.contacts.holders.values():
            return False
        parks = self.simulation.siege_parks
        if parks is not None and other in parks.definitions:
            return False
        form, joined = self.forms[key], self.forms[other]
        unit, added = self.units[key], self.units[other]
        if (added.target is not None or other in self.marches or other in self.battles.assaults
                or other in self.sieges.active
                or (form.node, form.owner) != (joined.node, joined.owner)
                or self.simulation.allegiances.commander(other, joined.owner) != joined.owner
                or (unit.role, unit.profile, unit.speed, unit.routes, unit.review_after, unit.mobility)
                != (added.role, added.profile, added.speed, added.routes, added.review_after, added.mobility)):
            return False
        combat = combat_value(combat_points(form.combat) + combat_points(joined.combat))
        self.forms[key] = replace(form, control=form.control+joined.control, combat=combat)
        unit.capacity += added.capacity
        unit.reserve += added.reserve
        unit.readiness = combat_value(combat_points(unit.readiness) + combat_points(added.readiness))
        unit.upkeep += added.upkeep
        unit.missed_streak = max(unit.missed_streak, added.missed_streak)
        unit.recovery_remaining = max(unit.recovery_remaining, added.recovery_remaining)
        self.contacts.merge_losses(key, other)
        del self.units[other]
        del self.forms[other]
        return True

    def advance_assaults(self, turn, note):
        arrivals = set()
        for key, assault in sorted(self.battles.assaults.items()):
            unit, form = self.units[key], self.forms[key]
            if (self.battles.ready(key)
                    and self.simulation.allegiances.commander(key, form.owner) == assault.authority):
                if unit.target is not None:
                    continue
                if form.node == assault.target:
                    arrivals.add(key)
                    continue
                order = UnitOrder(turn, assault.authority, key, 'attack', assault.target,
                                  opponent=assault.opponent, committed=assault.committed)
                if self.issue(key, order, note, continuing=True):
                    continue
                if assault.committed:
                    note('unit_blocked', key, 'Захват приостановлен до доступного перехода', target=assault.target)
                    continue
            self.stop(unit)
            self.battles.cancel(key)
            note('unit_blocked', key, 'Приказ на захват прекращён', target=assault.target)
        return arrivals

    def recent_arrivals(self):
        journal = self.simulation.journal
        if not journal:
            return set()
        completed = journal[-1]
        previous = completed['state']['units']['formations']
        origins = (journal[-2]['state']['units']['formations']
                   if len(journal) > 1 else self.simulation.scenario['formations'])
        arrivals = set()
        for entry in completed['entries']:
            if entry['kind'] != 'unit_move':
                continue
            key, node = entry['subject'], entry['node']
            unit = self.units.get(key)
            if unit is None or not self.battles.ready(key) or unit.target is not None:
                continue
            form = self.forms[key]
            observed = previous.get(key)
            if (observed is not None and observed['owner'] == form.owner
                    and observed['node'] == form.node == node and origins.get(key, {}).get('node') != node):
                arrivals.add((form.owner, node))
        return arrivals

    def resolve_order(self, order, note, *, condition_met=True):
        if order.when is not None and 'supply_crisis' in order.when:
            unit = self.units.get(order.unit)
            condition_met = unit is not None and self.supply_crises.active(unit)
        applied = condition_met and self.issue(order.unit, order, note)
        if not condition_met:
            message = 'Условие приказа не выполнено'
        else:
            message = 'Приказ формирования принят' if applied else 'Приказ формирования отклонён'
        note('unit_order', order.unit, message, action=order.action, applied=applied, target=order.target,
             **({'via': order.via} if order.via is not None else {}),
             **({'opponent': order.opponent} if order.opponent is not None else {}),
             **({'committed': order.committed} if order.action == 'attack' else {}),
             **({'when': order.when, 'condition_met': condition_met} if order.when is not None else {}))
        return applied

    def step(self, turn, note, rested=()):
        rested = set(rested)
        orders = [order for order in self.orders if order.turn == turn]
        arrivals = (self.recent_arrivals() if any(
            order.when and 'opponent_arrived' in order.when for order in orders) else set())
        surrenders = []
        repairs = []
        reinforcements = []
        for order in orders:
            if order.action == 'surrender':
                surrenders.append(order)
            elif order.action == 'repair_fort':
                repairs.append(order)
            elif order.action == 'reinforce':
                reinforcements.append(order)
            else:
                condition_met = order.when is None or (order.opponent, order.target) in arrivals
                if self.resolve_order(order, note, condition_met=condition_met) and order.action == 'rest':
                    rested.add(order.unit)
        for key, march in sorted(self.marches.items()):
            if self.units[key].target is not None or key in rested:
                continue
            destination = march.path[-1]
            order = UnitOrder(turn, march.authority, key, march.action, destination, via=march.path[:-1] or None)
            if not self.issue(key, order, note):
                del self.marches[key]
                note('unit_blocked', key, 'Внутрирегиональный переход прерван',
                     node=self.forms[key].node, target=march.path[0])
        arrivals = self.advance_assaults(turn, note)
        approaches = {}
        for key, unit in self.units.items():
            owner = self.forms[key].owner
            if (unit.edge is not None and key not in self.battles.assaults
                    and self.sieges.blockade(unit.edge, owner) is None):
                approaches.setdefault(unit.edge, {}).setdefault(owner, []).append(key)
        occupied = set()
        for edge, sides in sorted(approaches.items()):
            targets = {self.units[key].target for group in sides.values() for key in group}
            if len(sides) < 2 or len(targets) < 2 or edge in self.simulation.closed:
                continue
            contact = Contact(turn, edge, 'встречный переход', 'combat', sides)
            winner = self.contacts.resolve(contact, occupied, note, track_pending=False)
            for owner, groups in sides.items():
                if owner != winner:
                    for key in groups:
                        self.stop(self.units[key])
                        self.marches.pop(key, None)
        for key, unit in sorted(self.units.items()):
            form = self.forms[key]
            assault_arrival = False
            if unit.target is not None:
                flying = unit.mobility == 'flight'
                hazard = None if flying else self.simulation.road_hazard(unit.edge)
                blockade = None if flying else self.sieges.blockade(unit.edge, form.owner)
                emergency = (unit.retreating and unit.reserve < unit.upkeep
                             and self.supply_crises.allows_withdrawal(key, unit.target)
                             and self.simulation.edges[unit.edge].cost <= unit.speed
                             and self.simulation.scales.focus.get(unit.target) != 'pf2e')
                if (unit.reserve < unit.upkeep and not emergency
                        or not flying and not self.allowed(unit, unit.edge, form.owner)
                        or not self.simulation.politics.allows_move(form.owner, unit.target, unit)):
                    self.stop(unit)
                    self.marches.pop(key, None)
                    assault = self.battles.assaults.get(key)
                    if assault is not None and not assault.committed:
                        self.battles.cancel(key)
                    note('unit_blocked', key, 'Перелёт прерван' if flying else 'Формирование остановлено на ребре',
                         **({'crisis': hazard} if hazard is not None else {}),
                         **({'siege': blockade} if blockade is not None else {}))
                elif self.simulation.scales.focus.get(unit.target) != 'pf2e':
                    cost = (self.air_distances(form.node)[unit.target] if flying
                            else self.simulation.edges[unit.edge].cost)
                    unit.progress += unit.speed
                    if unit.progress >= cost:
                        assault_arrival = key in self.battles.assaults
                        if assault_arrival:
                            arrivals.add(key)
                        else:
                            form = replace(form, node=unit.target)
                            self.forms[key] = form
                            if unit.retreating:
                                self.contacts.clear_losses(key)
                            note('unit_move', key, 'Формирование прибыло', node=form.node)
                        self.stop(unit)
            if key in rested:
                continue
            issued = self.depot(form, unit) if unit.target is None and not assault_arrival else None
            if issued:
                _, depot = issued
                depot.stock -= unit.upkeep
            elif unit.reserve >= unit.upkeep:
                unit.reserve -= unit.upkeep
            else:
                unit.missed_streak += 1
                note('unit_shortage', key, 'Формирование пропустило снабжение', streak=unit.missed_streak)
                if (unit.review_after is not None and unit.missed_streak % unit.review_after == 0
                        and unit.readiness > 0):
                    unit.readiness = combat_value(max(0, combat_points(unit.readiness) - COMBAT_SCALE))
                    note('unit_readiness', key, 'Готовность снижена после пересмотра снабжения',
                         readiness=unit.readiness, streak=unit.missed_streak)
                self.supply_crises.shortage(key, note)
                if unit.profile in self.supply_crises.rules and not unit.readiness:
                    self.battles.cancel(key)
                    arrivals.discard(key)
                continue
            unit.missed_streak = 0
            self.supply_crises.supplied(key, note)
            consumed = self.simulation.consumed_supply
            consumed[unit.profile] = consumed.get(unit.profile, 0) + unit.upkeep
        self.battles.step(turn, arrivals, occupied, note)
        for order in surrenders:
            self.resolve_order(order, note)
        for order in sorted(repairs, key=lambda order: (order.target, order.unit)):
            self.resolve_order(order, note)
        self.advance_reinforcements(turn, note)
        for order in sorted(reinforcements, key=lambda order: (order.target, order.unit)):
            self.resolve_order(order, note)
        return occupied

    def snapshot(self):
        return {'units': {key: {field: value for field, value in asdict(unit).items()
                                if (field != 'mobility' or value != 'ground')
                                and (field != 'recovery_remaining' or value)}
                          for key, unit in self.units.items()},
                'formations': {key: asdict(form) for key, form in self.forms.items()},
                **({'reinforcement_transfers': {key: asdict(transfer)
                                                for key, transfer in self.reinforcement_transfers.items()}}
                   if self.reinforcement_transfers else {}),
                **({'assaults': self.battles.snapshot()} if self.battles.assaults else {}),
                **({'sieges': self.sieges.snapshot()} if self.sieges.active else {}),
                **({'marches': {key: asdict(march) for key, march in self.marches.items()}}
                   if self.marches else {})}

    def restore(self, state):
        units = named_records(state, 'units', Unit)
        forms = named_records(state, 'formations', Formation)
        marches = named_records(state, 'marches', LocalMarch) if 'marches' in state else {}
        transfers = (named_records(state, 'reinforcement_transfers', ReinforcementTransfer)
                     if 'reinforcement_transfers' in state else {})
        require(units.keys() <= forms.keys() and all(self.validate_unit(unit)
                    and combat_rating(forms[key].combat) and unit.readiness <= forms[key].combat
                    and (unit.edge is None and unit.target is None and unit.progress == 0
                         or unit.mobility == 'flight' and unit.edge is None and isinstance(unit.target, str)
                         and unit.target != forms[key].node
                         and unit.target in self.air_distances(forms[key].node) and integer(unit.progress)
                         and unit.progress < self.air_distances(forms[key].node)[unit.target]
                         or unit.mobility == 'ground' and unit.edge in self.simulation.edges
                         and unit.target in self.simulation.edges[unit.edge].nodes
                         and forms[key].node in self.simulation.edges[unit.edge].nodes
                         and forms[key].node != unit.target and integer(unit.progress)
                         and unit.progress < self.simulation.edges[unit.edge].cost)
                    for key, unit in units.items()), 'Некорректное состояние формирований')
        for key, march in marches.items():
            require(key in units and units[key].mobility == 'ground'
                    and isinstance(march.authority, str) and bool(march.authority)
                    and march.action in ('move', 'retreat') and isinstance(march.path, list) and march.path,
                    'Некорректный маршрут формирования в сохранении')
            unit = units[key]
            prefix = [forms[key].node] if unit.target is None else [forms[key].node, unit.target]
            require(self.local_path([*prefix, *march.path])
                    and (unit.target is None or unit.retreating == (march.action == 'retreat')),
                    'Некорректный маршрут формирования в сохранении')
        self.units = units
        self.marches = marches
        for key, transfer in transfers.items():
            require(isinstance(transfer.node, str) and transfer.node in self.reinforcement_sites
                    and key in units and isinstance(transfer.owner, str)
                    and integer(transfer.started, 1) and integer(transfer.due, transfer.started + 1)
                    and transfer.started <= self.simulation.turn and transfer.due >= self.simulation.turn,
                    'Некорректная запись о подвозе пополнения')
            terms = self.reinforcement_sites[transfer.node].recruitment
            require(terms is not None and terms.origin is not None and terms.origin != transfer.node,
                    'Для подвоза пополнения нужен удалённый резерв')
        self.reinforcement_transfers = transfers
        self.forms.clear()
        self.forms.update(forms)
        if 'assaults' in state:
            self.battles.restore(state)
