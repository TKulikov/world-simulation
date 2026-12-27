"""Региональная карта и масштабы."""

from dataclasses import dataclass, field

from world_simulation.core.model import combat_rating, integer, named_records, require


@dataclass(frozen=True)
class Place:
    label: str
    source: str
    provenance: str
    terrain: str | None = None
    owner: str | None = None
    disputed: list[str] = field(default_factory=list)
    region: str | None = None
    defense_bonus: int | float = 0
    flank_bonus: int | float = 0
    siege_reduction: int | float = 0


@dataclass(frozen=True)
class Link:
    nodes: list[str]
    source: str
    provenance: str
    edge: str | None = None


def regional_map(data, nodes, edges, owners, fortifications=(), space_info=None):
    if space_info is not None:
        levels, layer_of = space_info
        require(set(data) == {'scale', 'places', 'links'} and data['scale'] in levels,
                'map: scale карты должен быть слоем из space_layers.levels')
        layer_nodes = set(nodes)
        link_layer_nodes = {node for node, layer in layer_of.items() if layer == data['scale']}
    else:
        require(set(data) == {'scale', 'places', 'links'} and data['scale'] == 'regional',
                'map: требуется региональная схема')
        layer_nodes = set(nodes)
        link_layer_nodes = layer_nodes
    places = named_records(data, 'places', Place)
    links = named_records(data, 'links', Link)
    require(set(places) == layer_nodes, 'map: для каждого узла слоя требуется описание')
    for key, place in places.items():
        require(isinstance(place.label, str) and bool(place.label) and isinstance(place.source, str)
                and bool(place.source) and place.provenance in ('canon', 'hypothesis', 'unknown')
                and (place.terrain is None or isinstance(place.terrain, str))
                and (place.region is None or isinstance(place.region, str) and place.region.strip())
                and (place.owner is None or place.owner in owners)
                and all(combat_rating(value) for value in
                        (place.defense_bonus, place.flank_bonus, place.siege_reduction))
                and (key in fortifications or place.siege_reduction <= place.defense_bonus)
                and isinstance(place.disputed, list) and all(owner in owners for owner in place.disputed),
                f'{key}: некорректное описание узла')
    mapped_edges = set()
    for key, link in links.items():
        require(isinstance(link.nodes, list) and len(link.nodes) == 2 and link.nodes[0] != link.nodes[1]
                and all(node in places for node in link.nodes) and isinstance(link.source, str)
                and bool(link.source) and link.provenance in ('canon', 'hypothesis', 'unknown')
                and (link.edge is None or link.provenance != 'unknown' and link.edge in edges
                     and set(edges[link.edge].nodes) == set(link.nodes) and link.edge not in mapped_edges),
                f'{key}: неизвестную связь нельзя использовать как проезжее ребро')
        if link.edge is not None:
            mapped_edges.add(link.edge)
    expected_edges = {key for key, edge in edges.items() if set(edge.nodes) <= link_layer_nodes}
    require(mapped_edges == expected_edges, 'map: не обозначено происхождение проезжего ребра')
    return data


from world_simulation.core.compat import LEGACY_SCALE_NAMES, legacy_tactical_scale


@dataclass(frozen=True)
class ScaleEvent:
    turn: int
    node: str
    scale: str


class Scales:
    def __init__(self, data, nodes):
        self.nodes = set(nodes)
        self.tactical_profile = data.get('tactical_profile', legacy_tactical_scale())
        extra = data.get('allowed_scales', [])
        require(isinstance(self.tactical_profile, str) and self.tactical_profile
                and isinstance(extra, list) and all(isinstance(s, str) and s for s in extra),
                'scale: некорректный тактический профиль или список масштабов')
        self.allowed = set(LEGACY_SCALE_NAMES) | set(extra) | {self.tactical_profile}
        self.tactical = frozenset({self.tactical_profile})
        self.focus: dict[str, str] = {}
        self.events = [ScaleEvent(**record) for record in data.get('scale_events', [])]
        self.validate(self.events)

    def is_tactical(self, node):
        return self.focus.get(node) in self.tactical

    def tactical_nodes(self):
        return {node for node in self.focus if self.is_tactical(node)}

    def validate(self, events):
        seen = set()
        for event in events:
            key = (event.turn, event.node)
            require(integer(event.turn, 1) and event.node in self.nodes and event.scale in self.allowed
                    and key not in seen, 'Некорректная или повторная смена масштаба')
            seen.add(key)

    def step(self, turn, note):
        for event in self.events:
            if event.turn == turn:
                self.focus[event.node] = event.scale
                note('scale', event.node, 'Изменён масштаб разрешения', scale=event.scale)

    def restore(self, focus):
        require(isinstance(focus, dict) and focus.keys() <= self.nodes
                and all(scale in self.allowed for scale in focus.values()), 'Некорректный масштаб сохранения')
        self.focus = dict(focus)
