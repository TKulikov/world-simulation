"""Согласование приказов и снабжения всех обозов за один ход."""

from __future__ import annotations

from typing import TYPE_CHECKING

from world_simulation.core.dispatcher import OrderBudget, PlannedOrder
from world_simulation.transport.aid import FieldAid
from world_simulation.transport.execution import CaravanExecution
from world_simulation.transport.navigation import Navigation
from world_simulation.transport.planning import CaravanPlanner
from world_simulation.transport.records import Order
from world_simulation.transport.reports import RoadReports
from world_simulation.transport.supply import CaravanSupply

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class Fleet:
    def __init__(self, sim: Simulation):
        self.sim = sim
        self.reports = RoadReports(sim)
        self.navigation = Navigation(sim)
        self.supply = CaravanSupply(sim)
        self.planner = CaravanPlanner(sim)
        self.aid = FieldAid(sim)
        self.execution = CaravanExecution(sim)

    def plan(self) -> tuple[dict[str, Order], list[PlannedOrder[Order]]]:
        self.sim.trade.announce_market()
        orders = self.planner.plan_caravans()
        # Приоритет фиксируется до исполнения приказов акторов.
        return orders, self.planner.caravan_queue(orders)

    def dispatch(self, drafts: list[PlannedOrder[Order]], budget: OrderBudget) -> None:
        for draft in drafts:
            budget.dispatch(draft, self.execution.apply_caravan_order, self.execution.defer_caravan_order)

    def finish(self, orders: dict[str, Order]) -> None:
        self.supply.upkeep(orders)
        self.sim.depot_supply.advance()
        self.aid.sync_evacuation()
        self.aid.transfer_aid(orders)
