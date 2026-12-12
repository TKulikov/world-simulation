from dataclasses import replace
from typing import TYPE_CHECKING

from world_simulation.core.graph import shortest_distances
from world_simulation.forces.encounters import Contact
from world_simulation.forces.records import UnitOrder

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

    def known_moves(self, actor):
        roster = self.roster
        choices = set()
        for key, unit in roster.units.items():
            form = roster.forms[key]
            if (roster.simulation.allegiances.commander(key, form.owner) != actor
                    or unit.target is not None or not unit.speed or unit.reserve < unit.upkeep
                    or key in roster.battles.assaults
                    or key in roster.contacts.holders.values()):
                continue
            if unit.mobility == 'flight':
                choices.update((key, target) for target, cost in self.air_distances(form.node).items()
                               if target != form.node and unit.reserve >= -(-cost // unit.speed) * unit.upkeep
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
            order = UnitOrder(turn, march.authority, key, march.action, destination, via=march.path[:-1] or None)
            if not roster.commands.issue(key, order, note):
                del roster.marches[key]
                note('unit_blocked', key, 'Внутрирегиональный переход прерван',
                     node=roster.forms[key].node, target=march.path[0])

    def resolve_crossings(self, turn, note):
        roster = self.roster
        approaches = {}
        for key, unit in roster.units.items():
            owner = roster.forms[key].owner
            if (unit.edge is not None and key not in roster.battles.assaults
                    and roster.sieges.blockade(unit.edge, owner) is None):
                approaches.setdefault(unit.edge, {}).setdefault(owner, []).append(key)
        occupied = set()
        for edge, sides in sorted(approaches.items()):
            targets = {roster.units[key].target for group in sides.values() for key in group}
            if len(sides) < 2 or len(targets) < 2 or edge in roster.simulation.closed:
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
            emergency = (unit.retreating and unit.reserve < unit.upkeep
                         and roster.supply_crises.allows_withdrawal(key, unit.target)
                         and roster.simulation.edges[unit.edge].cost <= unit.speed
                         and roster.simulation.scales.focus.get(unit.target) != 'pf2e')
            if (unit.reserve < unit.upkeep and not emergency
                    or not flying and not self.allowed(unit, unit.edge, form.owner)
                    or not roster.simulation.politics.allows_move(form.owner, unit.target, unit)):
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
                unit.progress += unit.speed
                if unit.progress >= cost:
                    assault_arrival = key in roster.battles.assaults
                    if assault_arrival:
                        arrivals.add(key)
                    else:
                        form = replace(form, node=unit.target)
                        roster.forms[key] = form
                        if unit.retreating:
                            roster.contacts.clear_losses(key)
                        note('unit_move', key, 'Формирование прибыло', node=form.node)
                    self.stop(unit)
        return assault_arrival
