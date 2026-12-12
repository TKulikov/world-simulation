"""Построение графа и расчёт кратчайших расстояний."""

from heapq import heappop, heappush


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
