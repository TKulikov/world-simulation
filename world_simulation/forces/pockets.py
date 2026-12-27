"""Наземное окружение на связной карте симуляции."""

from collections import defaultdict
from dataclasses import asdict, dataclass

from world_simulation.core.graph import component
from world_simulation.core.model import integer, require


@dataclass(frozen=True)
class Pocket:
    actor: str
    nodes: list[str]
    units: list[str]
    cut_edges: list[str]
    since: int

    def key(self):
        return self.actor, tuple(self.nodes)


class Pockets:
    def __init__(self, simulation, anchors, owners):
        self.sim = simulation
        require(simulation.units is not None and isinstance(anchors, dict) and all(
            actor in owners and isinstance(nodes, list) and nodes
            and all(isinstance(node, str) and node in simulation.nodes for node in nodes)
            and len(nodes) == len(set(nodes)) for actor, nodes in anchors.items()
        ), 'ground_supply_anchors: нужны формирования и известные опорные узлы по владельцам')
        self.anchors = {actor: frozenset(nodes) for actor, nodes in anchors.items()}
        self.active: dict[tuple[str, tuple[str, ...]], Pocket] = {}

    def graph(self, edges):
        graph = defaultdict(set)
        for edge in edges:
            left, right = self.sim.edges[edge].nodes
            graph[left].add(right)
            graph[right].add(left)
        return graph

    def find(self, actor, anchors, *, live=False):
        sim = self.sim
        units = sim.units
        ground = {key: units.forms[key].node for key, unit in units.units.items()
                  if self.sim.mobility.ground_capable(key) and units.forms[key].owner == actor and units.forms[key].troops}
        if not ground:
            return
        roads = {edge for key, route in sim.routes.items() if units.route_allowed(key, actor)
                 for edge in route.edges if edge not in sim.closed and sim.road_hazard(edge) is None}
        blocked = roads & {siege.edge for key, siege in units.sieges.active.items()
                           if sim.wars.hostile(siege.owner, actor)
                           and (not live or units.sieges.can_hold(key, siege))}
        if not blocked:
            return
        graph = self.graph(roads - blocked)
        accessible = component(anchors, graph)
        reachable_before_blockade = component(anchors, self.graph(roads))
        positions = set(ground.values()) & (reachable_before_blockade - accessible)
        while positions:
            nodes = component((min(positions),), graph)
            cut_edges = sorted(edge for edge in blocked
                               if len(nodes.intersection(sim.edges[edge].nodes)) == 1)
            positions.difference_update(nodes)
            yield sorted(nodes), sorted(key for key, node in ground.items() if node in nodes), cut_edges

    def opponents(self, key, rules, *, verify=False):
        """Командир знает о вчерашнем кольце. Перед сдачей снова проверяем весь район."""
        pocket = next((row for row in self.active.values() if key in row.units), None)
        if pocket is None or self.sim.units.forms[key].owner != pocket.actor:
            return []
        actor = pocket.actor
        edges = pocket.cut_edges
        if verify:
            edges = next((boundary for _, groups, boundary in self.find(actor, self.anchors[actor], live=True)
                          if key in groups), ())
        opponents = {siege.owner for group, siege in self.sim.units.sieges.active.items()
                     if siege.edge in edges and self.sim.wars.hostile(actor, siege.owner)
                     and self.sim.units.sieges.can_hold(group, siege)}
        if any(self.sim.wars.between(actor, opponent) in rules for opponent in opponents):
            return sorted(opponents)
        return []

    def report(self, pocket, note, *, ended=False):
        """Один сигнал на командира. Сведения о чужих формированиях остаются у ведущего."""
        sim = self.sim
        if not any(pocket.actor in sim.wars.rules[war].parties for war in sim.units.retreats.rules):
            return
        groups = defaultdict(list)
        for key in pocket.units:
            form = sim.units.forms.get(key)
            if form and form.troops and form.owner == pocket.actor:
                groups[sim.allegiances.commander(key, form.owner)].append(key)
        for commander, members in sorted(groups.items()):
            note('field_report', commander, 'Окружение района снято' if ended else 'Отряды отрезаны от опорных узлов',
                 units=members, isolated=not ended)

    def advance(self, note):
        current = {}
        for actor, anchors in sorted(self.anchors.items()):
            for nodes, units, edges in self.find(actor, anchors):
                key = (actor, tuple(nodes))
                old = self.active.get(key)
                pocket = Pocket(actor, nodes, units, edges, self.sim.turn if old is None else old.since)
                current[key] = pocket
                if old is None:
                    note('pocket_started', actor, 'Наземные пути к опорным узлам перекрыты', **asdict(pocket))
                    self.report(pocket, note)
        for key, old in sorted(self.active.items()):
            if key not in current:
                note('pocket_ended', old.actor, 'Наземная изоляция района завершилась', **asdict(old))
                self.report(old, note, ended=True)
        self.active = current

    def snapshot(self):
        return [asdict(pocket) for _, pocket in sorted(self.active.items())]

    def restore(self, records, state, turn):
        require(isinstance(records, list) and records == state.get('pockets', [])
                and all(isinstance(record, dict) for record in records),
                'Некорректный список окружённых районов')
        unit_state = state.get('units', {})
        units = unit_state.get('units', {})
        formations = unit_state.get('formations', {})
        sieges = unit_state.get('sieges', {})
        active = {}
        for record in records:
            try:
                pocket = Pocket(**record)
            except TypeError as error:
                raise ValueError('Некорректная запись об окружённом районе') from error
            require(isinstance(pocket.actor, str) and pocket.actor in self.anchors
                    and isinstance(pocket.nodes, list) and pocket.nodes
                    and all(isinstance(node, str) and node in self.sim.nodes for node in pocket.nodes)
                    and pocket.nodes == sorted(set(pocket.nodes))
                    and isinstance(pocket.units, list) and pocket.units
                    and all(isinstance(key, str) and key in units and key in formations
                            and self.sim.mobility.ground_capable(key)
                            and formations[key]['owner'] == pocket.actor
                            and formations[key]['node'] in pocket.nodes for key in pocket.units)
                    and pocket.units == sorted(set(pocket.units))
                    and isinstance(pocket.cut_edges, list) and pocket.cut_edges
                    and all(isinstance(edge, str) and edge in self.sim.edges
                            and len(set(pocket.nodes).intersection(self.sim.edges[edge].nodes)) == 1
                            and any(siege['edge'] == edge and siege['owner'] != pocket.actor
                                    for siege in sieges.values()) for edge in pocket.cut_edges)
                    and pocket.cut_edges == sorted(set(pocket.cut_edges))
                    and integer(pocket.since, 1) and pocket.since <= turn
                    and pocket.key() not in active, 'Некорректное состояние окружения')
            active[pocket.key()] = pocket
        self.active = active
