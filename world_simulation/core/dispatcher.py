"""Приказы и сроки обязательств общего календаря."""

from collections.abc import Callable
from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from typing import Any, Generic, Iterator, TypeVar
from urllib.parse import quote

from world_simulation.core.command import payload_category


Payload = TypeVar('Payload')


def record_id(*parts: str | int) -> str:
    return '/'.join(quote(str(part), safe='') for part in parts)


def order_id(turn: int, domain: str, subject: str) -> str:
    return record_id(turn, domain, subject)


@dataclass(frozen=True)
class PlannedOrder(Generic[Payload]):
    id: str
    owner: str
    subject: str
    payload: Payload
    new_business: bool
    category: str | None = None


@dataclass(frozen=True)
class Commitment:
    id: str
    kind: str
    owner: str
    due: int | None
    subject: str
    beneficiary: str | None = None


class OrderBudget:
    """Legacy: одно new_business на владельца. С rules: лимиты категорий и суммарного лимита."""

    def __init__(self, rules: dict | None = None):
        self.rules = rules
        self.assigned: set[str] = set()
        self.used: dict[str, dict[str, int]] = {}

    def category(self, order: PlannedOrder) -> str:
        if order.category is not None:
            return order.category
        if order.payload.__class__.__name__ == 'Order':
            return 'economy'
        return payload_category(order.payload)

    def cost(self, category: str) -> int:
        return self.rules.get('costs', {}).get(category, 1) if self.rules else 1

    def group_cost(self, unit_count: int) -> int:
        if not self.rules:
            return 1
        base = self.rules.get('group_cost', 1)
        return base * unit_count if self.rules.get('group_per_unit') else base

    def can_fit(self, owner: str, category: str, cost: int = 1) -> bool:
        if not self.rules:
            return owner not in self.assigned
        limits = self.rules.get('categories', {})
        owner_used = self.used.get(owner, {})
        total_limit = self.rules.get('limit')
        if total_limit is not None and sum(owner_used.values()) + cost > total_limit:
            return False
        if category in limits and owner_used.get(category, 0) + cost > limits[category]:
            return False
        return True

    def can_group(self, owner: str, unit_count: int) -> bool:
        return self.can_fit(owner, 'military', self.group_cost(unit_count))

    def consume_group(self, owner: str, unit_count: int) -> None:
        if not self.rules:
            self.assigned.add(owner)
            return
        cost = self.group_cost(unit_count)
        row = self.used.setdefault(owner, {})
        row['military'] = row.get('military', 0) + cost
        self.assigned.add(owner)

    def dispatch(
        self, order: PlannedOrder[Payload], execute: Callable[[PlannedOrder[Payload]], bool],
        defer: Callable[[PlannedOrder[Payload]], None],
    ) -> None:
        if not order.new_business:
            execute(order)
            return
        category = self.category(order)
        cost = self.cost(category)
        if not self.can_fit(order.owner, category, cost):
            defer(order)
            return
        if execute(order):
            self.assigned.add(order.owner)
            if self.rules:
                row = self.used.setdefault(order.owner, {})
                row[category] = row.get(category, 0) + cost


class MessageQueue:
    """Delivery order within a channel is due turn followed by insertion order."""

    def __init__(self) -> None:
        self.entries: list[tuple[Any, ...]] = []
        self.serial = 0

    def put(self, due: int, *payload: Any) -> None:
        self.serial += 1
        heappush(self.entries, (due, self.serial, *payload))

    def ready(self, turn: int) -> Iterator[tuple[Any, ...]]:
        while self.entries and self.entries[0][0] <= turn:
            yield heappop(self.entries)

    def restore(self, entries: list[tuple[Any, ...]], serial: int, turn: int) -> None:
        sequence = {entry[1] for entry in entries}
        if (type(serial) is not int or serial < 0 or len(sequence) != len(entries)
                or any(type(due) is not int or due <= turn
                       or type(index) is not int or not 1 <= index <= serial
                       for due, index, *_ in entries)):
            raise ValueError('Некорректная очередь доставки')
        self.entries = list(entries)
        self.serial = serial
        heapify(self.entries)
