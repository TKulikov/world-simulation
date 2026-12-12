"""Схемы состояния и приказов транспортной симуляции."""

from copy import deepcopy
from dataclasses import dataclass, field
from heapq import heappop, heappush
from typing import Any


@dataclass(frozen=True)
class Edge:
    nodes: list[str]
    cost: int = 1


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


@dataclass(frozen=True)
class Route:
    edges: list[str]
    authority: str
    toll: int = 0
    grant_delay: int | None = None
    duration: int | None = None
    authorized: list[str] | None = None
    reply_delay: int | None = 0


@dataclass
class Store:
    owner: str
    node: str
    grain: int
    minimum: int = 0
    issue_per_turn: int = 0
    issued: int = 0
    missed: int = 0
    resource: str = "grain"


@dataclass(frozen=True)
class Offer:
    source: str
    amount: int
    price: int
    authorized: list[str] | None = None
    buyer_priority: dict[str, int] = field(default_factory=dict)
    payment_delay: int = 0

    def permits(self, buyer: str) -> bool:
        return self.authorized is None or buyer in self.authorized


@dataclass
class Caravan:
    owner: str
    node: str
    destination: str
    supply_nodes: list[str]
    permits: dict[str, int | None]
    allowed_routes: list[str]
    reserve: int
    speed: int = 1
    toll_limit: int = 0
    edge: str | None = None
    heading: str | None = None
    progress: int = 0
    cargo: int = 0
    blocked: list[str] = field(default_factory=list)
    pending: str | None = None
    offered_passes: list[str] = field(default_factory=list)
    observed_roads: dict[str, int] = field(default_factory=dict)
    denied_passes: list[str] = field(default_factory=list)
    suspended_routes: list[str] = field(default_factory=list)
    capacity: int | None = None
    profile: str = "обоз"
    priority: int = 0
    aid_recipients: list[str] = field(default_factory=list)
    evacuation_price: int | None = None
    help_since: int | None = None
    observed_permits: dict[str, int] = field(default_factory=dict)
    permit_issued: dict[str, int] = field(default_factory=dict)
    offer_issued: dict[str, int] = field(default_factory=dict)


@dataclass
class Depot:
    owner: str
    node: str
    profile: str
    stock: int
    authorized: list[str] = field(default_factory=list)
    price: int = 0


@dataclass(frozen=True)
class RoadEvent:
    turn: int
    edge: str
    open: bool
    notify: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class PermitEvent:
    turn: int
    route: str
    caravan: str
    authority: str
    active: bool
    notify_delay: int = 0


@dataclass(frozen=True)
class DestinationEvent:
    turn: int
    caravan: str
    authority: str
    destination: str


@dataclass(frozen=True)
class Order:
    action: str
    detail: str
    target: str | None = None
    itinerary: tuple[str, ...] = ()
    movement_target: str | None = None
    load_turn: int | None = None
    arrival: int | None = None


@dataclass(frozen=True)
class Reservation:
    offer: str
    expires: int
    arrival: int
    created: int = 0


@dataclass(frozen=True)
class Evacuation:
    passenger: str
    haven: str
    price: int


@dataclass(frozen=True)
class Debt:
    debtor: str
    creditor: str
    principal: int
    due: int


@dataclass(frozen=True)
class Journey:
    cost: int
    edges: tuple[str, ...]
    reserve: int


def named_records(data: dict, key: str, model: type) -> dict:
    records = data[key]
    if (not isinstance(records, dict) or not all(isinstance(name, str) and name and isinstance(entry, dict)
                                                for name, entry in records.items())):
        raise ValueError(f'{key}: ожидается объект с непустыми идентификаторами и записями')
    try:
        return {name: model(**deepcopy(entry)) for name, entry in records.items()}
    except TypeError as error:
        raise ValueError(f'{key}: {error}') from error


def integer(value: Any, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


COMBAT_SCALE = 10


def combat_rating(value: Any) -> bool:
    return integer(value) or (type(value) is float and 0 <= value < float('inf')
                              and value == round(value, 1))


def combat_points(value: int | float) -> int:
    return round(value * COMBAT_SCALE)


def combat_value(points: int) -> int | float:
    whole, fraction = divmod(points, COMBAT_SCALE)
    return whole if fraction == 0 else points / COMBAT_SCALE


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)
