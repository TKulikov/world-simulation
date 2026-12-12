"""Приказы и сроки обязательств общего календаря."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from heapq import heapify, heappop, heappush
from typing import Any, Generic, TypeVar
from urllib.parse import quote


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


@dataclass(frozen=True)
class Commitment:
    id: str
    kind: str
    owner: str
    due: int | None
    subject: str
    beneficiary: str | None = None


class OrderBudget:
    """Accepted continuation orders leave the owner's new-business slot free."""

    def __init__(self) -> None:
        self.assigned: set[str] = set()

    def dispatch(
        self, order: PlannedOrder[Payload], execute: Callable[[PlannedOrder[Payload]], bool],
        defer: Callable[[PlannedOrder[Payload]], None],
    ) -> None:
        if order.new_business and order.owner in self.assigned:
            defer(order)
        elif execute(order) and order.new_business:
            self.assigned.add(order.owner)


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
