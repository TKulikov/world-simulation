"""Состояние кризисов и записи о вмешательствах."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Personality:
    source: str
    node: str | None
    capabilities: list[str]
    disabled: list[str]
    condition: str
    equipment: str | None = None


@dataclass(frozen=True)
class Kit:
    owner: str
    source: str
    mandate: str
    carrier: str | None = None
    resource: str = 'singularity'
    overload: str | None = None
    scene: str | None = None


@dataclass(frozen=True)
class KitOrder:
    turn: int
    kit: str
    authority: str
    carrier: str
    warehouse: str
    crisis: str
    action: str = 'issue'


@dataclass(frozen=True)
class Condition:
    actor: str
    resource: str
    minimum: int


@dataclass(frozen=True)
class FrontTransfer:
    sender: str
    recipient: str
    resource: str
    amount: int


@dataclass(frozen=True)
class Crisis:
    subject: str
    node: str
    source: str
    mode: str
    earliest: int
    interval: int
    effects: dict[str, dict[str, int]]
    witnesses: dict[str, int]
    domain: dict | None = None
    trigger: Condition | None = None
    trigger_all: list[dict] = field(default_factory=list)
    counter: Condition | None = None
    mana_loss: dict[str, int] = field(default_factory=dict)
    inventory_loss: dict[str, int] = field(default_factory=dict)
    scene: str | None = None
    author_intent: str | None = None
    toward: str | None = None
    confirmation: str | None = None
    presence_required: str | None = None
    mine_blockade: list[str] = field(default_factory=list)
    transfers: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Intervention:
    turn: int
    crisis: str
    decision: str
    finding: str | None = None
    location: str | None = None
    public_report: str | None = None
    effects: dict[str, dict[str, int]] = field(default_factory=dict)


@dataclass
class Front:
    status: str = 'possible'
    next_turn: int | None = None
    changes: int = 0
    confirmation: str | None = None
    outcome: str | None = None
    active_since: int | None = None
    location: str | None = None
