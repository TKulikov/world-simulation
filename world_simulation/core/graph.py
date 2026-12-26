"""Построение графа и расчёт кратчайших расстояний."""

from heapq import heappop, heappush


def component(start, graph):
    """Вершины, достижимые из заданных в графе со списками соседей в виде множеств."""
    reached = set(start)
    pending = list(reached)
    while pending:
        new = graph.get(pending.pop(), set()) - reached
        reached.update(new)
        pending.extend(new)
    return reached


def distance_graph(edges):
    graph = {}
    for (first, second), cost in edges:
        if cost < graph.get(first, {}).get(second, cost + 1):
            graph.setdefault(first, {})[second] = graph.setdefault(second, {})[first] = cost
    return graph


def shortest_distances(graph, start, end=None):
    frontier, best = [(0, start)], {start: 0}
    while frontier:
        cost, node = heappop(frontier)
        if cost > best[node]:
            continue
        if node == end:
            break
        for neighbor, step in graph.get(node, {}).items():
            total = cost + step
            if total < best.get(neighbor, total + 1):
                best[neighbor] = total
                heappush(frontier, (total, neighbor))
    return best
