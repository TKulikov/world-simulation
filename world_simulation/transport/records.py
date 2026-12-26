"""Дороги, обозы, события и приказы перевозчиков."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Edge:
    nodes: list[str]
    cost: int = 1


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
    origin_store: str | None = None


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
class Evacuation:
    passenger: str
    haven: str
    price: int


@dataclass(frozen=True)
class Journey:
    cost: int
    edges: tuple[str, ...]
    reserve: int
