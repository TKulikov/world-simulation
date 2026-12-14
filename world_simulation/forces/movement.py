from dataclasses import replace
from heapq import heappop, heappush
from typing import TYPE_CHECKING

from world_simulation.core.graph import shortest_distances
from world_simulation.forces.encounters import Contact
from world_simulation.forces.records import LocalMarch, UnitOrder

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class Movement:
    def __init__(self, roster: "Units"):
        self.roster = roster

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

    def allowed(self, unit, edge, owner):
        roster = self.roster
        return (edge not in roster.simulation.closed and roster.simulation.road_hazard(edge) is None
                and roster.sieges.blockade(edge, owner) is None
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
        for edge, road in sim.edges.items():
            if not self.allowed(unit, edge, form.owner):
                continue
            left, right = road.nodes
            graph.setdefault(left, []).append((right, road.cost, edge))
            graph.setdefault(right, []).append((left, road.cost, edge))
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
                if (target in visited or sim.scales.focus.get(target) == 'pf2e'
                        or roster.entry_restricted(target, form.owner)
                        or not sim.politics.allows_move(form.owner, target, unit)):
                    continue
                heappush(pending, (turns + -(-cost // speed), distance + cost,
                                   (*path, (target, edge)), target))
        return None

    def start_march(self, key, order, note):
        roster = self.roster
        unit = roster.units[key]
        if (unit.mobility != 'ground' or unit.target is not None or unit.reserve < unit.upkeep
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
                    or key in roster.battles.assaults
                    or key in roster.contacts.holders.values()):
                continue
            if unit.mobility == 'flight':
                choices.update((key, target) for target, cost in self.air_distances(form.node).items()
                               if target != form.node and unit.reserve >= -(-cost // speed) * unit.upkeep
                               and roster.simulation.politics.allows_move(form.owner, target, unit))
                continue
            for route_id in unit.routes:
                route = roster.simulation.routes[route_id]
                if not self.route_allowed(route_id, form.owner, known=True):
                    continue
                for edge in route.edges:
                    endpoints = roster.simulation.edges[edge].nodes
                    if form.node in endpoints:
                        target = endpoints[1 - endpoints.index(form.node)]
                        if roster.simulation.politics.allows_move(form.owner, target, unit):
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
        if key not in roster.battles.assaults and roster.entry_restricted(unit.target, owner):
            return False
        march = roster.marches.get(key)
        if march is not None and march.action == 'march' and (
                sim.allegiances.commander(key, owner) != march.authority):
            return False
        return self.allowed(unit, unit.edge, owner) and (
            unit.reserve >= unit.upkeep or unit.retreating
            and roster.supply_crises.allows_withdrawal(key, unit.target)
            and sim.edges[unit.edge].cost <= speed and sim.scales.focus.get(unit.target) != 'pf2e')

    def resolve_crossings(self, turn, note):
        roster = self.roster
        approaches = {}
        for key, unit in sorted(roster.units.items()):
            if (unit.edge is not None and key not in roster.battles.assaults
                    and roster.simulation.scales.focus.get(unit.target) != 'pf2e'
                    and self.can_advance(key, unit)):
                approaches.setdefault(unit.edge, []).append(key)
        occupied = set()
        for edge, groups in sorted(approaches.items()):
            cost = roster.simulation.edges[edge].cost
            reach = {key: roster.units[key].progress + self.speed(key) for key in groups}
            sides = {}
            for key in groups:
                owner = roster.forms[key].owner
                if any(roster.forms[other].owner != owner
                       and roster.units[other].target != roster.units[key].target
                       and (turn <= roster.contacts.legacy_through or reach[key] + reach[other] >= cost)
                       for other in groups):
                    sides.setdefault(owner, []).append(key)
            if not sides:
                continue
            contact = Contact(turn, edge, 'встречный переход', 'combat', sides)
            winner = roster.contacts.resolve(contact, occupied, note, track_pending=False)
            for owner, groups in sides.items():
                if owner != winner:
                    for key in groups:
                        self.stop(roster.units[key])
                        roster.marches.pop(key, None)
        return occupied

    def advance_unit(self, key, unit, arrivals, note):
        roster = self.roster
        form = roster.forms[key]
        assault_arrival = False
        if unit.target is not None:
            flying = unit.mobility == 'flight'
            hazard = None if flying else roster.simulation.road_hazard(unit.edge)
            blockade = None if flying else roster.sieges.blockade(unit.edge, form.owner)
            if not self.can_advance(key, unit):
                self.stop(unit)
                roster.marches.pop(key, None)
                assault = roster.battles.assaults.get(key)
                if assault is not None and not assault.committed:
                    roster.battles.cancel(key)
                note('unit_blocked', key, 'Перелёт прерван' if flying else 'Формирование остановлено на ребре',
                     **({'crisis': hazard} if hazard is not None else {}),
                     **({'siege': blockade} if blockade is not None else {}))
            elif roster.simulation.scales.focus.get(unit.target) != 'pf2e':
                cost = (self.air_distances(form.node)[unit.target] if flying
                        else roster.simulation.edges[unit.edge].cost)
                speed = self.speed(key)
                unit.progress += speed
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
                        note('unit_move', key, 'Формирование прибыло', node=form.node)
                    self.stop(unit)
        return assault_arrival
