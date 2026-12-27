"""Речные, морские и воздушные операции: водные пути, переправа, высадка, перехват и базы."""

from collections import deque

from world_simulation.core.model import (
    combat_points, combat_rating, combat_value, integer, require,
)


class Naval:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and {'edges', 'bases'} <= set(data)
                <= {'edges', 'bases', 'base_range', 'ferry', 'intercept_loss'}
                and sim.units is not None, 'naval: нужны edges, bases и раздел units')
        water = data['edges']
        require(isinstance(water, dict) and water
                and all(isinstance(e, str) and e in sim.edges and v in ('river', 'sea')
                        for e, v in water.items()),
                'naval.edges: известные рёбра со значением river или sea')
        bases = data['bases']
        require(isinstance(bases, dict) and bases and all(
            isinstance(owner, str) and isinstance(nodes, list) and nodes
            and all(isinstance(n, str) and n in sim.nodes for n in nodes)
            and len(set(nodes)) == len(nodes) for owner, nodes in bases.items()),
            'naval.bases: непустые списки известных узлов баз по сторонам')
        base_range = data.get('base_range', 1)
        require(integer(base_range, 1), 'naval.base_range: целое >= 1')
        ferry = data.get('ferry', {})
        loss = data.get('intercept_loss', 0.5)
        require(isinstance(ferry, dict) and all(
            key in sim.units.units and sim.units.units[key].mobility == 'naval' and integer(value, 1)
            for key, value in ferry.items())
            and combat_rating(loss),
            'naval: ferry задаётся для naval-юнитов положительной вместимостью, intercept_loss >= 0')
        self.water = dict(sorted(water.items()))
        self.bases = {owner: sorted(nodes) for owner, nodes in sorted(bases.items())}
        self.base_range = base_range
        self.ferry = dict(sorted(ferry.items()))
        self.intercept_loss = loss

        self.water_graph = {}
        for edge in self.water:
            left, right = sim.edges[edge].nodes
            self.water_graph.setdefault(left, set()).add(right)
            self.water_graph.setdefault(right, set()).add(left)
        self.base_dist = {owner: self._distances(nodes) for owner, nodes in self.bases.items()}

        for key, unit in sim.units.units.items():
            if unit.mobility == 'naval':
                require(sim.units.forms[key].owner in self.bases,
                        f'{key}: для naval-формирования нужны базы владельца в naval.bases')

    def _distances(self, starts):
        dist = {node: 0 for node in starts}
        queue = deque(sorted(starts))
        while queue:
            node = queue.popleft()
            for neighbor in sorted(self.water_graph.get(node, ())):
                if neighbor not in dist:
                    dist[neighbor] = dist[node] + 1
                    queue.append(neighbor)
        return dist

    def _key_of(self, unit):
        for key, other in self.sim.units.units.items():
            if other is unit:
                return key
        return None

    def unit_edge_ok(self, unit, edge, owner):
        wf = getattr(self.sim, 'warfare', None)
        if wf is not None and wf.handles_naval_bases() and unit.mobility == 'naval':
            return wf.naval_edge_ok(self, unit, edge, owner)
        if unit.mobility == 'flight':
            return True
        if unit.mobility == 'naval':
            if edge not in self.water:
                return False
            key = self._key_of(unit)
            form = self.sim.units.forms.get(key) if key is not None else None
            side = form.owner if form is not None else owner
            dist = self.base_dist.get(side, {})
            left, right = self.sim.edges[edge].nodes
            if (dist.get(left, 10 ** 6) > self.base_range or dist.get(right, 10 ** 6) > self.base_range):
                return False
            if unit.target is not None:
                holder = self.sim.units.node_holder(unit.target)
                wars = self.sim.wars
                if (holder is not None and holder != side
                        and wars.enabled and wars.hostile(side, holder)):
                    return False
            return True
        if edge in self.water:
            key = self._key_of(unit)
            form = self.sim.units.forms.get(key) if key is not None else None
            if form is None or not form.troops:
                return False
            return self.ferry_available(form.node, owner) >= sum(form.troops.values())
        return True

    def ferry_available(self, node, owner):
        units = self.sim.units
        wf = getattr(self.sim, 'warfare', None)
        return sum(int(self.ferry.get(key, 0) * (wf.ferry_factor(key) if wf is not None else 1.0))
                   for key, unit in units.units.items()
                   if unit.mobility == 'naval' and units.forms[key].owner == owner
                   and units.forms[key].troops and key not in units.retreats.active
                   and units.contacts.present(key, node))

    def _covers(self, unit_key, edge_key, endpoints):
        form = self.sim.units.forms[unit_key]
        unit = self.sim.units.units[unit_key]
        if unit.mobility != 'naval' or unit.readiness <= 0 or unit_key in self.sim.units.retreats.active:
            return False
        if unit.edge is not None:
            return unit.edge == edge_key
        return form.node in endpoints and self.sim.units.contacts.present(unit_key, form.node)

    def after_movement(self, on_water, note):
        units = self.sim.units
        wars = self.sim.wars
        for key, edge_key in sorted(on_water.items()):
            if key in self.movement_arrived(units):
                form = units.forms[key]
                if self.sim.mobility.ground_capable(key):
                    note('naval_landing', key, 'Высадка с переправы через водное ребро',
                         edge=edge_key, node=form.node, owner=form.owner)

        wf = getattr(self.sim, 'warfare', None)
        if wf is not None and wf.skip_legacy_water_intercept():
            return
        for key, unit in sorted(units.units.items()):
            edge_key = unit.edge
            if edge_key not in self.water or unit.target is None:
                continue
            endpoints = set(self.sim.edges[edge_key].nodes)
            cross_owner = units.forms[key].owner
            by_owner = {}
            cover_points = 0
            for other_key, other_unit in units.units.items():
                if not self._covers(other_key, edge_key, endpoints):
                    continue
                other_side = units.forms[other_key].owner
                points = combat_points(other_unit.readiness)
                if other_side == cross_owner:
                    cover_points += points
                elif not wars.enabled or wars.hostile(other_side, cross_owner):
                    slot = by_owner.setdefault(other_side, [0, []])
                    slot[0] += points
                    slot[1].append(other_key)
            if not by_owner:
                continue
            captor, (raider_points, raiders) = min(by_owner.items(), key=lambda item: (-item[1][0], item[0]))
            if cover_points >= raider_points and cover_points > 0:
                note('naval_defended', key, 'Водный переход прикрыт от перехвата', edge=edge_key,
                     node=units.forms[key].node, captor=captor, raiders=sorted(raiders),
                     cover_strength=combat_value(cover_points),
                     attacker_strength=combat_value(raider_points))
                continue
            units.movement.stop(unit)
            units.battles.cancel(key)
            units.marches.pop(key, None)
            before = combat_points(unit.readiness)
            after = max(0, before - combat_points(self.intercept_loss))
            unit.readiness = combat_value(after)
            note('naval_intercepted', key, 'Водный переход перехвачен противником', edge=edge_key,
                 node=units.forms[key].node, owner=cross_owner, captor=captor, raiders=sorted(raiders),
                 cover_strength=combat_value(cover_points),
                 attacker_strength=combat_value(raider_points),
                 readiness_before=combat_value(before), readiness=combat_value(after))

    @staticmethod
    def movement_arrived(units):
        return units.movement.arrived
