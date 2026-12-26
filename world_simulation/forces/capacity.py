"""Необязательная пропускная способность рёбер для войск, обозов и пополнений."""

from dataclasses import dataclass
from heapq import heappop, heappush

from world_simulation.core.model import integer, require


@dataclass(frozen=True)
class EdgeLimit:
    limit: int
    unit: int = 1
    caravan: int = 1
    reinforcement: int = 1


class RoadCapacity:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'edges', 'unit', 'caravan', 'reinforcement'},
                'road_capacity: разрешены только edges, unit, caravan, reinforcement')
        default_u = data.get('unit', 1)
        default_c = data.get('caravan', 1)
        default_r = data.get('reinforcement', 1)
        require(integer(default_u, 1) and integer(default_c, 1) and integer(default_r, 1),
                'road_capacity: веса пользователей — положительные целые')
        edges = data.get('edges', {})
        require(isinstance(edges, dict), 'road_capacity.edges: ожидается объект по рёбрам')
        self.limits = {}
        for edge_key, row in edges.items():
            require(edge_key in sim.edges, f'road_capacity: неизвестное ребро {edge_key}')
            if isinstance(row, int) and not isinstance(row, bool):
                row = {'limit': row}
            require(isinstance(row, dict) and set(row) <= {'limit', 'unit', 'caravan', 'reinforcement'}
                    and integer(row.get('limit'), 1), f'{edge_key}: нужен целый limit >= 1')
            item = EdgeLimit(row['limit'], row.get('unit', default_u),
                             row.get('caravan', default_c), row.get('reinforcement', default_r))
            require(item.unit <= item.limit and item.caravan <= item.limit
                    and item.reinforcement <= item.limit,
                    f'{edge_key}: вес каждого вида пользователя не должен превышать limit')
            self.limits[edge_key] = item
        self.reset_turn()

    def reset_turn(self):
        self.used = {}
        self.taken = set()

    def take(self, kind, key, edge):
        item = self.limits.get(edge)
        if item is None:
            return True
        cost = getattr(item, kind)
        token = (kind, key, edge)
        if token in self.taken:
            return True
        used = self.used.get(edge, 0)
        if used + cost > item.limit:
            return False
        self.used[edge] = used + cost
        self.taken.add(token)
        return True

    def stats(self, edge):
        item = self.limits.get(edge)
        return (self.used.get(edge, 0), item.limit if item else None)

    def reinforcement_edges(self, roster, unit, owner, origin, node):
        if origin is None or origin == node:
            return []
        graph = {}
        for edge_key, edge in self.sim.edges.items():
            if roster.movement.allowed(unit, edge_key, owner) and all(
                    roster.node_holder(end) in (None, owner) and self.sim.scales.focus.get(end) != 'pf2e'
                    for end in edge.nodes):
                left, right = edge.nodes
                seasons = getattr(self.sim, 'seasons', None)
                cost = seasons.edge_cost(edge_key) if seasons is not None else edge.cost
                graph.setdefault(left, []).append((right, cost, edge_key))
                graph.setdefault(right, []).append((left, cost, edge_key))
        queue = [(0, (), origin)]
        visited = set()
        while queue:
            cost, path_edges, current = heappop(queue)
            if current in visited:
                continue
            visited.add(current)
            if current == node:
                return list(path_edges)
            for neighbor, edge_cost, edge_key in sorted(graph.get(current, ())):
                if neighbor not in visited:
                    heappush(queue, (cost + edge_cost, path_edges + (edge_key,), neighbor))
        return None
