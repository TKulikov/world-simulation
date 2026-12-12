"""Поиск пути по известным дорогам, разрешениям и запасам."""

import heapq
from collections.abc import Iterator

from world_simulation.transport.records import Caravan, Edge, Journey


def known_paths(
    caravan: Caravan, edges: dict[str, Edge], allowed: dict[str, list[int | None]],
    start: str, destination: str, turn: int, reserve: int, required_edge: str | None,
    upkeep_cost: int,
) -> Iterator[Journey]:
    # A label excludes upkeep for a turn still in progress. At a node,
    # later labels with the same phase and no more reserve are redundant.
    speed = caravan.speed
    agenda = [(0, 0, (), start)]
    visited: dict[tuple[str, int, bool], int] = {}
    while agenda:
        cost, used, path, node = heapq.heappop(agenda)
        phase = cost % speed
        state = (node, phase, bool(path))
        if used >= visited.get(state, reserve + 1):
            continue
        visited[state] = used
        if node == destination and path:
            yield Journey(cost, path, used + upkeep_cost * int(bool(phase) and node not in caravan.supply_nodes))
            continue
        if reserve - used < upkeep_cost:
            continue
        for edge_id, limits in allowed.items():
            if not path and required_edge is not None and edge_id != required_edge:
                continue
            edge = edges[edge_id]
            if node not in edge.nodes:
                continue
            other = edge.nodes[1 - edge.nodes.index(node)]
            remaining = edge.cost - (caravan.progress if not path and required_edge else 0)
            total = cost + remaining
            last_turn = turn + (total - 1) // speed
            if not any(until is None or until >= last_turn for until in limits):
                continue
            in_transit = upkeep_cost * ((total - 1) // speed - cost // speed)
            if used + in_transit + upkeep_cost > reserve:
                continue
            consumed = used + in_transit
            if total % speed == 0 and other not in caravan.supply_nodes:
                consumed += upkeep_cost
            heapq.heappush(agenda, (total, consumed, (*path, edge_id), other))
