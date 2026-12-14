from __future__ import annotations

from typing import TYPE_CHECKING

from world_simulation.transport.records import Caravan, Order

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class CaravanSupply:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def supply_totals(self) -> dict[str, int]:
        sim = self.sim
        totals = dict(sim.consumed_supply)
        for depot in sim.depots.values():
            totals[depot.profile] = totals.get(depot.profile, 0) + depot.stock
        if sim.version == 2:
            for caravan in sim.caravans.values():
                totals[caravan.profile] = totals.get(caravan.profile, 0) + caravan.reserve
        if sim.units is not None:
            for unit in sim.units.units.values():
                totals[unit.profile] = totals.get(unit.profile, 0) + unit.reserve
        return totals

    def depot_stock(self, key: str, *, known: bool) -> int:
        sim = self.sim
        return sim.reported_depots.get(key, 0) if known and sim.market_delay else sim.depots[key].stock

    def supply_price(self, caravan: Caravan, key: str, *, known: bool) -> int | None:
        sim = self.sim
        depot = sim.depots[key]
        if self.depot_stock(key, known=known) == 0 or depot.profile != caravan.profile:
            return None
        if depot.owner == caravan.owner:
            return 0
        if caravan.owner in depot.authorized and depot.price <= sim.trade.available_funds(caravan.owner):
            return depot.price
        return None

    def available_depots(self, caravan: Caravan, *, known: bool = False) -> list[tuple[int, str]]:
        sim = self.sim
        if caravan.edge is not None:
            return []
        available = []
        for key, depot in sim.depots.items():
            price = self.supply_price(caravan, key, known=known)
            if depot.node == caravan.node and price is not None:
                available.append((price, key))
        return sorted(available)

    def issue_supply(self, key: str, caravan: Caravan, *, refill: bool) -> bool:
        sim = self.sim
        for price, depot_id in self.available_depots(caravan):
            depot = sim.depots[depot_id]
            if refill and (depot.stock < 2 or caravan.reserve == caravan.capacity):
                continue
            amount = 2 if refill else 1
            if price * amount > sim.trade.available_funds(caravan.owner):
                continue
            depot.stock -= amount
            if price:
                sim.wallets[caravan.owner] -= price * amount
                sim.wallets[depot.owner] += price * amount
            if refill:
                caravan.reserve += 1
            sim.consumed_supply[caravan.profile] = sim.consumed_supply.get(caravan.profile, 0) + 1
            sim.note('supply', key, 'Получено обеспечение', amount=amount, refill=refill)
            return True
        return False

    def supply_points(self, caravan: Caravan, *, known: bool = True) -> set[str]:
        sim = self.sim
        return set(caravan.supply_nodes) | {
            depot.node for key, depot in sim.depots.items()
            if self.supply_price(caravan, key, known=known) is not None
        }

    def reserve_to_supply(self, caravan: Caravan, node: str, turn: int, reserve: int, *, known: bool = True) -> int | None:
        sim = self.sim
        return min(
            (journey.reserve for destination in self.supply_points(caravan, known=known)
             for journey in sim.fleet.navigation.paths(caravan, node, destination, turn=turn, reserve=reserve)),
            default=None,
        )

    def seek_safety(self, caravan: Caravan) -> Order:
        sim = self.sim
        probe = sim.fleet.navigation.plan_probe(caravan)
        if caravan.node in caravan.supply_nodes:
            return probe or Order('wait', 'на снабжающем узле: нет выполнимого пути поставки')
        routes = []
        safe_nodes = self.supply_points(caravan)
        if caravan.node in safe_nodes:
            return probe or Order('wait', 'местный склад доступен, рейс отложен')
        for node in safe_nodes:
            journey = sim.fleet.navigation.path(caravan, node)
            if journey is not None:
                routes.append((journey.cost, journey.reserve, node, journey.edges))
        if routes:
            _, _, node, itinerary = min(routes)
            return Order('retreat', 'отойти к доступному снабжению', node, itinerary)
        return Order('help', 'нет достижимого снабжения: требуется помощь или перевозка')

    def upkeep(self, orders: dict[str, Order]) -> None:
        sim = self.sim
        aboard = {ride.passenger for ride in sim.evacuations.values()}
        for key, caravan in sorted(sim.caravans.items()):
            if key in aboard:
                continue
            if sim.version == 2:
                refill = orders[key].action == 'refill'
                if self.issue_supply(key, caravan, refill=refill) or (
                        refill and self.issue_supply(key, caravan, refill=False)):
                    continue
            if caravan.reserve and (caravan.node not in caravan.supply_nodes or caravan.edge is not None):
                caravan.reserve -= 1
                if sim.version == 2:
                    sim.consumed_supply[caravan.profile] = sim.consumed_supply.get(caravan.profile, 0) + 1
                sim.note('reserve', key, f'Полевой резерв: {caravan.reserve}', reserve=caravan.reserve)
            elif not caravan.reserve and caravan.node not in caravan.supply_nodes:
                sim.note('shortage', key, 'Пропущено полевое содержание', node=caravan.node)
        for key, ride in sim.evacuations.items():
            carrier = sim.caravans[key]
            if carrier.reserve < 1:
                raise RuntimeError('Перевозка начата без выделенного обеспечения')
            carrier.reserve -= 1
            sim.consumed_supply[carrier.profile] = sim.consumed_supply.get(carrier.profile, 0) + 1
            sim.note('supply', ride.passenger, 'Содержание выделено перевозчиком', carrier=key, amount=1)
        for key, store in sorted(sim.stores.items()):
            if not store.issue_per_turn:
                continue
            issued = min(store.grain - sim.trade.reserved_stock(key), store.issue_per_turn)
            missed = store.issue_per_turn - issued
            store.grain -= issued
            store.issued += issued
            store.missed += missed
            sim.note('issue', key, f'Выдано: {issued}, недостача: {missed}', issued=issued, missed=missed,
                     **sim.settlements.record_issue(key, issued))
        sim.settlements.report_supply()
