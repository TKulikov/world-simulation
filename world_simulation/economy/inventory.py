from __future__ import annotations

from typing import TYPE_CHECKING

from world_simulation.core.model import integer, require

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class Inventory:
    def __init__(self, sim: Simulation):
        self.sim = sim
        self.extra_destroyed: dict[str, int] = {}

    def issue_inventory(self, key: str, amount: int) -> bool:
        sim = self.sim
        require(integer(amount, 1), 'Для выдачи со склада нужно положительное целое количество')
        store = sim.stores[key]
        if amount > store.grain - sim.trade.reserved_stock(key):
            return False
        store.grain -= amount
        store.issued += amount
        return True

    def lose_inventory(self, key: str, amount: int) -> int:
        sim = self.sim
        store = sim.stores[key]
        lost = min(store.grain, amount)
        store.grain -= lost
        target = sim.resources.destroyed if sim.resources is not None else self.extra_destroyed
        target[store.resource] = target.get(store.resource, 0) + lost
        for caravan, booking in sorted(sim.reservations.items(), key=lambda entry: (-entry[1].created, entry[0])):
            if store.grain >= sim.trade.reserved_stock(key):
                break
            if sim.offers[booking.offer].source == key:
                sim.trade.cancel_booking(caravan, 'Зарезервированный товар утрачен')
        return lost

    def inventory_totals(self) -> dict[str, int]:
        sim = self.sim
        totals: dict[str, int] = {}
        for store in sim.stores.values():
            totals[store.resource] = totals.get(store.resource, 0) + store.grain + store.issued
        for caravan in sim.caravans.values():
            totals[sim.stores[caravan.destination].resource] += caravan.cargo
        if sim.world is not None:
            for order in sim.world.allocations.values():
                totals[sim.world.kits[order.kit].resource] += 1
        if getattr(sim, 'gear', None) is not None:
            for resource, amount in sim.gear.outside_stores_totals().items():
                totals[resource] = totals.get(resource, 0) + amount
        if getattr(sim, 'convoys', None) is not None:
            for resource, amount in sim.convoys.outside_store_totals().items():
                totals[resource] = totals.get(resource, 0) + amount
        for resource, lost in sim.inventory_losses().items():
            totals[resource] += lost
        if sim.resources is not None:
            for mine in sim.resources.mines.values():
                totals[sim.stores[mine.store].resource] += mine.remaining
        return totals

    def balance_ok(self) -> bool:
        sim = self.sim
        expected = dict(sim.initial_inventory)
        for resource, amount in sim.production.totals(sim.turn).items():
            expected[resource] += amount
        for resource, amount in getattr(sim.production, 'consumed_inputs', {}).items():
            expected[resource] = expected.get(resource, 0) - amount
        expected_supply = dict(sim.initial_supply)
        for profile, amount in sim.depot_supply.totals().items():
            expected_supply[profile] += amount
        return (self.inventory_totals() == expected
                and (sim.resources is None or sim.resources.balance_ok())
                and sum(sim.wallets.values()) == sim.initial_money + getattr(sim, 'money_external', 0)
                and sim.fleet.supply.supply_totals() == expected_supply
                and all(sim.trade.reserved_stock(key) <= store.grain for key, store in sim.stores.items())
                and all(sim.trade.available_funds(owner) >= 0 and sim.trade.available_credit(owner) >= 0
                        for owner in sim.wallets))
