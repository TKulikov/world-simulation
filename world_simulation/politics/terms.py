"""Действия сторон и условия службы."""

from dataclasses import dataclass


SERVICE_ACTIONS = ('offer_service', 'accept_service', 'decline_service', 'end_service')
COALITION_ACTIONS = ('join_coalition', 'leave_coalition')
CONTROL_ACTIONS = ('cede_control', 'assume_control')
FEUDAL_ACTIONS = SERVICE_ACTIONS + COALITION_ACTIONS + CONTROL_ACTIONS


@dataclass(frozen=True)
class ServiceTerms:
    proposer: str
    patron: str
    vassal: str
    unit: str
    duration: int
    price: dict[str, int]
    concession: str | None = None
    counter_to: str | None = None
    demand: bool = False


@dataclass
class ServiceDecision:
    offered: int
    answer: str | None = None
    answered: int | None = None
    ended: int | None = None
