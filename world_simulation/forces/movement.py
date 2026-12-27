from collections import defaultdict
from dataclasses import replace
from heapq import heappop, heappush
from itertools import combinations
from typing import TYPE_CHECKING, NamedTuple

from world_simulation.core.graph import component, shortest_distances
from world_simulation.forces.encounters import Contact
from world_simulation.forces.records import LocalMarch, UnitOrder

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class Column(NamedTuple):
    owner: str
    target: str
    progress: int
    reach: int


class Movement:
    def __init__(self, roster: "Units"):
        self.roster = roster
        self.arrived: set[str] = set()
        self.moved: set[str] = set()

    def speed(self, key):
        return self.roster.troops.speed(self.roster.forms[key], self.roster.units[key])

    def air_distances(self, node):
        roster = self.roster
        if node not in roster.distances:
            roster.distances[node] = shortest_distances(roster.graph, node)
        return roster.distances[node]

    def route_allowed(self, route, owner, *, known=False):
        roster = self.roster
        record = roster.simulation.routes[route]
        if record.authorized is None or owner in record.authorized:
            return True
        return route in roster.simulation.allegiances.accords.transit(owner, known=known, military=True)

    def local_path(self, path):
        roster = self.roster
        if roster.simulation.map is None:
            return False
        places = roster.simulation.map['places']
        if any(not isinstance(node, str) or node not in places for node in path):
            return False
        regions = {places[node].get('region') for node in path}
        return (len(regions) == 1 and None not in regions and len(set(path)) == len(path)
                and all(end in roster.graph.get(start, {}) for start, end in zip(path, path[1:])))

    def allowed(self, unit, edge, owner, *, live=False):
        roster = self.roster
        policy = getattr(roster.simulation, 'occupation_policy', None)
        naval = getattr(roster.simulation, 'naval', None)
        wf = getattr(roster.simulation, 'warfare', None)
        return ((wf is None or wf.allows_edge(unit, edge, owner, live=live))
                and (policy is None or policy.road_allowed(edge, owner))
                and (naval is None or naval.unit_edge_ok(unit, edge, owner))
                and edge not in roster.simulation.closed and roster.simulation.road_hazard(edge) is None
                and roster.sieges.blockade(edge, owner, live=live) is None
                and any(edge in roster.simulation.routes[route].edges and self.route_allowed(route, owner)
                        for route in unit.routes))

    def march_path(self, key, destination):
        """На каждом ребре требуется целое число ходов. При равенстве важна длина."""
        roster = self.roster
        sim = roster.simulation
        form, unit = roster.forms[key], roster.units[key]
        speed = self.speed(key)
        if not speed or destination == form.node:
            return None
        graph = {}
        seasons = getattr(sim, 'seasons', None)
        for edge, road in sim.edges.items():
            if not self.allowed(unit, edge, form.owner):
                continue
            left, right = road.nodes
            weight = seasons.edge_cost(edge) if seasons is not None else road.cost
            graph.setdefault(left, []).append((right, weight, edge))
            graph.setdefault(right, []).append((left, weight, edge))
        pending = [(0, 0, (), form.node)]
        visited = set()
        while pending:
            turns, distance, path, node = heappop(pending)
            if node == destination:
                return turns, path
            if node in visited:
                continue
            visited.add(node)
            for target, cost, edge in graph.get(node, ()):
                if (target in visited or sim.scales.is_tactical(target)
                        or roster.entry_restricted(target, form.owner)
                        or not sim.politics.allows_move(form.owner, target, unit)):
                    continue
                heappush(pending, (turns + -(-cost // speed), distance + cost,
                                   (*path, (target, edge)), target))
        return None

    def start_march(self, key, order, note):
        roster = self.roster
        unit = roster.units[key]
        if (not roster.mobility.can_march(key) or unit.target is not None or unit.reserve < unit.upkeep
                or key in roster.contacts.holders.values()):
            return False
        plan = self.march_path(key, order.target)
        if plan is None:
            return False
        turns, steps = plan
        path = [node for node, _ in steps]
        unit.target, unit.edge = steps[0]
        unit.progress, unit.retreating = 0, False
        march = LocalMarch(order.authority, 'march', path)
        if roster.marches.get(key) != march:
            note('unit_march', key, 'Выбран маршрут марша', node=roster.forms[key].node,
                 path=path, speed=self.speed(key), turns=turns)
        roster.marches[key] = march
        return True

    def known_moves(self, actor):
        roster = self.roster
        choices = set()
        for key, unit in roster.units.items():
            form = roster.forms[key]
            speed = self.speed(key)
            if (roster.simulation.allegiances.commander(key, form.owner) != actor
                    or unit.target is not None or not speed or unit.reserve < unit.upkeep
                    or key in roster.retreats.active
                    or key in roster.battles.assaults
                    or key in roster.contacts.holders.values()):
                continue
            if unit.mobility == 'flight':
                choices.update((key, target) for target, cost in self.air_distances(form.node).items()
                               if target != form.node and unit.reserve >= -(-cost // speed) * unit.upkeep
                               and roster.simulation.politics.allows_move(form.owner, target, unit))
                continue
            naval = getattr(roster.simulation, 'naval', None)
            for route_id in unit.routes:
                route = roster.simulation.routes[route_id]
                if not self.route_allowed(route_id, form.owner, known=True):
                    continue
                for edge in route.edges:
                    if naval is not None and not naval.unit_edge_ok(unit, edge, form.owner):
                        continue
                    endpoints = roster.simulation.edges[edge].nodes
                    if form.node in endpoints:
                        target = endpoints[1 - endpoints.index(form.node)]
                        if (roster.simulation.politics.allows_move(form.owner, target, unit)
                                and not (roster.simulation.wars.enabled and roster.entry_restricted(target, form.owner))):
                            choices.add((key, target))
        return frozenset(choices)

    def deploy(self, actor, key, target, turn, note):
        roster = self.roster
        if any(order.turn == turn and order.unit == key for order in roster.orders):
            return False
        applied = roster.commands.issue(key, UnitOrder(turn, actor, key, 'move', target), note)
        note('actor_deploy', actor, 'Отдан приказ на переход' if applied else 'Переход отклонён',
             unit=key, target=target, applied=applied)
        return applied

    def stop(self, unit):
        unit.edge, unit.target, unit.progress, unit.retreating = None, None, 0, False

    def advance_assaults(self, turn, note):
        roster = self.roster
        roster.battles.prune(note)
        arrivals = set()
        for key, assault in sorted(roster.battles.assaults.items()):
            unit, form = roster.units[key], roster.forms[key]
            if (roster.battles.ready(key)
                    and roster.simulation.allegiances.commander(key, form.owner) == assault.authority):
                if unit.target is not None:
                    continue
                if form.node == assault.target:
                    arrivals.add(key)
                    continue
                order = UnitOrder(turn, assault.authority, key, 'attack', assault.target,
                                  opponent=assault.opponent, committed=assault.committed)
                if roster.commands.issue(key, order, note, continuing=True):
                    continue
                if assault.committed:
                    note('unit_blocked', key, 'Захват приостановлен до доступного перехода', target=assault.target)
                    continue
            self.stop(unit)
            roster.battles.cancel(key)
            note('unit_blocked', key, 'Приказ на захват прекращён', target=assault.target)
        return arrivals

    def recent_arrivals(self):
        roster = self.roster
        journal = roster.simulation.journal
        if not journal:
            return set()
        completed = journal[-1]
        previous = completed['state']['units']['formations']
        origins = (journal[-2]['state']['units']['formations']
                   if len(journal) > 1 else roster.simulation.scenario['formations'])
        arrivals = set()
        for entry in completed['entries']:
            if entry['kind'] != 'unit_move':
                continue
            key, node = entry['subject'], entry['node']
            unit = roster.units.get(key)
            if unit is None or not roster.battles.ready(key) or unit.target is not None:
                continue
            form = roster.forms[key]
            observed = previous.get(key)
            if (observed is not None and observed['owner'] == form.owner
                    and observed['node'] == form.node == node and origins.get(key, {}).get('node') != node):
                arrivals.add((form.owner, node))
        return arrivals

    def resume_marches(self, turn, rested, note):
        roster = self.roster
        for key, march in sorted(roster.marches.items()):
            if roster.units[key].target is not None or key in rested:
                continue
            destination = march.path[-1]
            via = None if march.action == 'march' else march.path[:-1] or None
            order = UnitOrder(turn, march.authority, key, march.action, destination, via=via)
            if not roster.commands.issue(key, order, note):
                del roster.marches[key]
                automatic = march.action == 'march'
                note('unit_blocked', key, 'Марш прерван' if automatic else 'Внутрирегиональный переход прерван',
                     node=roster.forms[key].node, target=destination if automatic else march.path[0])

    def can_advance(self, key, unit):
        roster = self.roster
        sim = roster.simulation
        owner = roster.forms[key].owner
        speed = self.speed(key)
        if not speed or not sim.politics.allows_move(owner, unit.target, unit):
            return False
        if unit.mobility == 'flight':
            return unit.reserve >= unit.upkeep
        if key in roster.retreats.active and (
                sim.scales.is_tactical(roster.forms[key].node)
                or not roster.retreats.safe_destination(key, unit.target)):
            return False
        if key not in roster.battles.assaults and roster.entry_restricted(unit.target, owner):
            return False
        march = roster.marches.get(key)
        if march is not None and march.action == 'march' and (
                sim.allegiances.commander(key, owner) != march.authority):
            return False
        return self.allowed(unit, unit.edge, owner) and (
            unit.reserve >= unit.upkeep or unit.retreating
            and roster.supply_crises.allows_withdrawal(key, unit.target)
            and sim.edges[unit.edge].cost <= speed and not sim.scales.is_tactical(unit.target))

    def crossing_sides(self, turn, edge, groups):
        """Разделяем независимые встречи. В прежних сценариях был один контакт на ребро."""
        roster = self.roster
        wars = roster.simulation.wars
        cost = roster.simulation.edges[edge].cost
        # Отряды одной стороны, проходящие один участок в одном направлении, встречают тех же противников.
        columns = defaultdict(list)
        for key in groups:
            unit = roster.units[key]
            column = Column(roster.forms[key].owner, unit.target, unit.progress, unit.progress + self.speed(key))
            columns[column].append(key)
        meetings = defaultdict(set)
        for left, right in combinations(columns, 2):
            if (left.target == right.target or not wars.hostile(left.owner, right.owner)
                    or wars.enabled and left.progress + right.progress >= cost
                    or turn > roster.contacts.legacy_through and left.reach + right.reach < cost):
                continue
            meetings[left].add(right)
            meetings[right].add(left)
        pending = set(meetings)
        for first in columns:
            if first not in pending:
                continue
            participants = component([first], meetings) if wars.enabled else set(meetings)
            pending.difference_update(participants)
            sides = {}
            for key in sorted(key for column in participants for key in columns[column]):
                sides.setdefault(roster.forms[key].owner, []).append(key)
            yield sides

    def resolve_crossings(self, turn, note):
        roster = self.roster
        approaches = {}
        escorts = roster.simulation.convoys.escorts if roster.simulation.convoys is not None else {}
        for key, unit in sorted(roster.units.items()):
            if (unit.edge is not None and key not in escorts
                    and (roster.simulation.wars.enabled or key not in roster.battles.assaults)
                    and not roster.simulation.scales.is_tactical(unit.target)
                    and self.can_advance(key, unit)):
                approaches.setdefault(unit.edge, []).append(key)
        occupied = set()
        for edge, groups in sorted(approaches.items()):
            for sides in self.crossing_sides(turn, edge, groups):
                contact = Contact(turn, edge, 'встречный переход', 'combat', sides)
                winner = roster.contacts.resolve(contact, occupied, note, track_pending=False)
                for owner, members in sides.items():
                    if owner == winner:
                        continue
                    for key in members:
                        self.stop(roster.units[key])
                        roster.marches.pop(key, None)
                        if key in roster.battles.assaults:
                            roster.battles.cancel(key)
                            note('unit_blocked', key, 'Штурм прерван встречным столкновением', edge=edge,
                                 cancelled='attack')
        return occupied

    def blocked_moves(self):
        """Проверяем выходы после встреч на рёбрах, до перемещения первой колонны."""
        roster = self.roster
        moving = {key: unit for key, unit in roster.units.items() if unit.target is not None}
        blocked = {key for key, unit in moving.items() if not self.can_advance(key, unit)}
        withdrawing = (moving.keys() & roster.retreats.active.keys()) - blocked
        if not withdrawing:
            return blocked
        # Закрыть выход может отряд, который прибывает другим путём в этот же ход.
        # Исход обычного штурма определится позже, в бою за узел.
        positions = defaultdict(set)
        for key, unit in moving.items():
            form = roster.forms[key]
            if key in blocked:
                positions[form.node].add(form.owner)
            elif key not in roster.battles.assaults and unit.progress + self.speed(key) >= self.cost(form, unit):
                positions[unit.target].add(form.owner)
        for key in withdrawing:
            if any(roster.simulation.wars.hostile(roster.forms[key].owner, other)
                   for other in positions[moving[key].target]):
                blocked.add(key)
        return blocked

    def cost(self, form, unit):
        if unit.mobility == 'flight':
            return self.air_distances(form.node)[unit.target]
        seasons = getattr(self.roster.simulation, 'seasons', None)
        if seasons is not None:
            return seasons.edge_cost(unit.edge)
        return self.roster.simulation.edges[unit.edge].cost

    def advance_unit(self, key, unit, arrivals, note, *, fought, blocked):
        roster = self.roster
        form = roster.forms[key]
        assault_arrival = False
        if unit.target is not None:
            if key in roster.retreats.active and any(
                    roster.simulation.scales.is_tactical(node) for node in (form.node, unit.target)):
                # Ведущий временно ведёт сцену на одном из концов дороги. Пройденная часть сохраняется.
                return False
            flying = unit.mobility == 'flight'
            hazard = None if flying else roster.simulation.road_hazard(unit.edge)
            blockade = None if flying else roster.sieges.blockade(unit.edge, form.owner)
            if blocked:
                self.stop(unit)
                roster.marches.pop(key, None)
                assault = roster.battles.assaults.get(key)
                if assault is not None and not assault.committed:
                    roster.battles.cancel(key)
                note('unit_blocked', key, 'Перелёт прерван' if flying else 'Формирование остановлено на ребре',
                     **({'crisis': hazard} if hazard is not None else {}),
                     **({'siege': blockade} if blockade is not None else {}))
            elif not roster.simulation.scales.is_tactical(unit.target):
                cap = roster.simulation.capacity
                if (cap is not None and not flying and unit.edge in cap.limits
                        and not cap.take('unit', key, unit.edge)):
                    used, limit = cap.stats(unit.edge)
                    note('capacity_queue', key, 'Ожидание очереди на проход по ребру',
                         edge=unit.edge, node=form.node, target=unit.target,
                         used=used, limit=limit, progress=unit.progress)
                    return False
                cost = self.cost(form, unit)
                speed = self.speed(key)
                before_progress = unit.progress
                care = getattr(roster.simulation, 'care', None)
                step = (care.march_step(key, speed)
                        if care is not None and care.outcomes is not None and not flying else speed)
                if roster.simulation.service is not None and not flying:
                    step = roster.simulation.service.march_step(key, step)
                unit.progress += step
                if unit.progress > before_progress:
                    self.moved.add(key)
                if fought and key in roster.battles.assaults and unit.progress >= cost:
                    # Последний шаг в узел требует отдельного боя. Сохраняем пройденную часть ребра.
                    unit.progress = cost - 1
                    note('assault_delayed', key, 'После встречного боя штурм отложен до следующего хода',
                         edge=unit.edge, target=unit.target)
                if unit.progress < cost and roster.simulation.turn > roster.contacts.legacy_through:
                    note('unit_progress', key, 'Формирование в пути', node=form.node, target=unit.target,
                         edge=unit.edge, progress=unit.progress, cost=cost, speed=speed,
                         remaining_turns=-(-(cost - unit.progress) // speed))
                if unit.progress >= cost:
                    assault_arrival = key in roster.battles.assaults
                    if assault_arrival:
                        arrivals.add(key)
                    else:
                        form = replace(form, node=unit.target)
                        roster.forms[key] = form
                        march = roster.marches.get(key)
                        if march is not None and march.action == 'march':
                            if len(march.path) == 1:
                                del roster.marches[key]
                            else:
                                roster.marches[key] = replace(march, path=march.path[1:])
                        if unit.retreating:
                            roster.contacts.clear_losses(key)
                        self.arrived.add(key)
                        note('unit_move', key, 'Формирование прибыло', node=form.node)
                        if key in roster.retreats.active:
                            roster.retreats.end(key, 'arrived', note)
                    self.stop(unit)
        return assault_arrival
