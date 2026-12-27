"""Иерархия пространств: слои карты, проекции позиций и развёртывание маршрутов."""

from heapq import heappop, heappush

from world_simulation.core.model import integer, require


def parse_space_layers(data, explicit_nodes):
    require(isinstance(data, dict) and set(data) <= {'levels', 'root', 'children'}
            and isinstance(data.get('levels'), list) and len(data['levels']) >= 1
            and all(isinstance(l, str) and l for l in data['levels'])
            and len(set(data['levels'])) == len(data['levels']),
            'space_layers: levels — непустой список уникальных имён слоёв')
    levels = list(data['levels'])
    root = data.get('root', levels[0])
    require(root in levels, 'space_layers: root должен входить в levels')
    children = data.get('children', {})
    require(isinstance(children, dict) and all(
        isinstance(p, str) and isinstance(ch, list) and ch
        and all(isinstance(c, str) and c for c in ch) and len(set(ch)) == len(ch)
        for p, ch in children.items()), 'space_layers: children — {узел: [узлы нижнего слоя]}')
    root_index = levels.index(root)
    all_child_values = {c for ch in children.values() for c in ch}
    explicit_nodes = [node for node in explicit_nodes if node not in all_child_values]
    layer_of = {node: root for node in explicit_nodes}
    processed_parents = set()
    for idx in range(root_index, len(levels) - 1):
        child_layer = levels[idx + 1]
        parents = sorted(p for p, l in layer_of.items() if l == levels[idx] and p in children)
        for parent in parents:
            processed_parents.add(parent)
            for child in children[parent]:
                require(child not in layer_of, f'{child}: узел назначен более чем одному родителю или слою')
                layer_of[child] = child_layer
    require(set(children) == processed_parents, 'space_layers: ключ children не является родителем с дочерним слоем')
    ordered = list(explicit_nodes)
    for node, level in layer_of.items():
        if node not in ordered:
            ordered.append(node)
    require(all(l in levels for l in layer_of.values()), 'space_layers: ошибка слоёв узлов')
    return ordered, layer_of, levels, root


class SpaceHierarchy:
    def __init__(self, sim, data, explicit_nodes):
        self.sim = sim
        self.nodes_ordered, self.layer_of, self.levels, self.root = parse_space_layers(data, explicit_nodes)
        self.children = {p: list(ch) for p, ch in (data.get('children') or {}).items()}
        for parent in self.children:
            require(parent in self.layer_of, f'{parent}: родитель вне дерева слоёв')

    def layer_of_node(self, node):
        return self.layer_of[node]

    def parent_of(self, node):
        layer = self.layer_of[node]
        idx = self.levels.index(layer)
        if idx == 0 or layer == self.root:
            return None
        for parent, ch in self.children.items():
            if node in ch:
                return parent
        return None

    def children_of(self, node):
        return list(self.children.get(node, []))

    def layer_nodes(self, layer):
        return sorted(node for node, l in self.layer_of.items() if l == layer)

    def leaves_under(self, node):
        result = []
        for child in self.children_of(node):
            if child in self.children:
                result.extend(self.leaves_under(child))
            else:
                result.append(child)
        if not result and node not in self.children:
            result.append(node)
        return sorted(set(result))

    def project(self, node, target_layer):
        if target_layer not in self.levels:
            return None
        cur = node
        while cur is not None:
            if self.layer_of.get(cur) == target_layer:
                return cur
            cur = self.parent_of(cur)
        return None

    def position_in_layer(self, unit_key, target_layer):
        form = self.sim.units.forms.get(unit_key) if self.sim.units is not None else None
        return self.project(form.node, target_layer) if form is not None else None

    def active_layer(self, upper_node):
        base = self.layer_of.get(upper_node, self.root)
        focus = self.sim.scales.focus.get(upper_node)
        return focus if focus in self.levels else base

    def _detail_edges(self, closed=None):
        closed = self.sim.closed if closed is None else set(closed)
        root_nodes = set(self.layer_nodes(self.root))
        adjacency = {}
        seasons = getattr(self.sim, 'seasons', None)
        for edge_key, edge in self.sim.edges.items():
            if set(edge.nodes) <= root_nodes or edge_key in closed:
                continue
            if self.sim.road_hazard(edge_key) is not None:
                continue
            weight = seasons.edge_cost(edge_key) if seasons is not None else edge.cost
            left, right = edge.nodes
            adjacency.setdefault(left, []).append((right, weight, edge_key))
            adjacency.setdefault(right, []).append((left, weight, edge_key))
        return adjacency

    def _shortest_between(self, starts, goals, adjacency):
        starts_set = set(starts) - set()
        goals_set = set(goals)
        if not starts_set or not goals_set:
            return None
        pending = []
        for s in sorted(starts_set):
            heappush(pending, (0, (s,), s))
        best = {}
        while pending:
            cost, path, node = heappop(pending)
            if node in best and best[node] <= (cost, path):
                continue
            best[node] = (cost, path)
            if node in goals_set:
                return cost, list(path)
            for nxt, weight, _ in sorted(adjacency.get(node, [])):
                if (cost + weight, (*path, nxt)) < best.get(nxt, (10 ** 18, ('\uffff',))):
                    heappush(pending, (cost + weight, (*path, nxt), nxt))
        return None

    def aggregate_cost(self, from_upper, to_upper, closed=None):
        if from_upper not in self.layer_of or to_upper not in self.layer_of:
            return None
        adjacency = self._detail_edges(closed)
        result = self._shortest_between(self.leaves_under(from_upper), self.leaves_under(to_upper), adjacency)
        return result[0] if result is not None else None

    def macro_edge_cost(self, edge_key, closed=None):
        edge = self.sim.edges[edge_key]
        return self.aggregate_cost(edge.nodes[0], edge.nodes[1], closed)

    def can_pass(self, macro_edge_key):
        return self.macro_edge_cost(macro_edge_key) is not None

    def expand_route(self, upper_nodes):
        """Разворачивает список макроузлов в связный путь детальных узлов с реальными рёбрами между соседями."""
        require(isinstance(upper_nodes, list) and len(upper_nodes) >= 1
                and all(n in self.layer_of for n in upper_nodes), 'expand_route: неизвестный узел слоя')
        if len(upper_nodes) == 1:
            leaves = self.leaves_under(upper_nodes[0])
            return leaves[:1] if leaves else []
        adjacency = self._detail_edges()
        first_leaves = self.leaves_under(upper_nodes[0])
        full_path = None
        for start in first_leaves:
            candidate = self._expand_from(start, upper_nodes[1:], adjacency)
            if candidate is not None and (full_path is None or (len(candidate), tuple(candidate)) < (len(full_path), tuple(full_path))):
                full_path = candidate
        return full_path or []

    def _expand_from(self, start_node, remaining, adjacency):
        cur = start_node
        full = [start_node]
        for target in remaining:
            res = self._shortest_between({cur}, self.leaves_under(target), adjacency)
            if res is None:
                return None
            _, seg = res
            full.extend(seg[1:])
            cur = full[-1]
        return full
