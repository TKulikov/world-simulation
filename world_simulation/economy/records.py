"""Склады, предложения, резервирование и расчёты."""

from dataclasses import asdict, dataclass, field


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
class Depot:
    owner: str
    node: str
    profile: str
    stock: int
    authorized: list[str] = field(default_factory=list)
    price: int = 0
    field_issue_per_turn: int = 0

    def record(self):
        row = asdict(self)
        if not self.field_issue_per_turn:
            del row['field_issue_per_turn']
        return row


@dataclass(frozen=True)
class Reservation:
    offer: str
    expires: int
    arrival: int
    created: int = 0


@dataclass(frozen=True)
class Debt:
    debtor: str
    creditor: str
    principal: int
    due: int
