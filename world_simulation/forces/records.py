"""Профили, приказы и записи о перемещениях формирований."""

from dataclasses import asdict, dataclass, field


PARK_ORDERS = ('deploy_park', 'use_park')


@dataclass
class Unit:
    role: str
    profile: str
    speed: int
    reserve: int
    capacity: int
    readiness: int | float
    upkeep: int = 1
    routes: list[str] = field(default_factory=list)
    edge: str | None = None
    target: str | None = None
    progress: int = 0
    retreating: bool = False
    review_after: int | None = None
    missed_streak: int = 0
    mobility: str = 'ground'
    recovery_remaining: int = 0


@dataclass(frozen=True)
class UnitOrder:
    turn: int
    authority: str
    unit: str
    action: str
    target: str | None = None
    share: dict[str, int | float] | None = None
    via: list[str] | None = None
    opponent: str | None = None
    committed: bool = False
    when: dict[str, bool] | None = None

    def record(self):
        fields = asdict(self)
        if self.via is None:
            del fields['via']
        if self.opponent is None:
            del fields['opponent']
        if not self.committed:
            del fields['committed']
        if self.when is None:
            del fields['when']
        return fields


@dataclass(frozen=True)
class LocalMarch:
    authority: str
    action: str
    path: list[str]


@dataclass(frozen=True)
class Recruitment:
    actor: str
    resource: str
    cost: int
    authorized: list[str] = field(default_factory=list)
    origin: str | None = None
    speed: int = 1


@dataclass(frozen=True)
class ReinforcementTransfer:
    node: str
    owner: str
    started: int
    due: int


@dataclass(frozen=True)
class ReinforcementSite:
    store: str
    cost: int
    amount: int | float
    max_combat: int | float
    recruitment: Recruitment | None = None
