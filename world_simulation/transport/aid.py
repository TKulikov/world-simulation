from __future__ import annotations

from typing import TYPE_CHECKING

from world_simulation.transport.records import Caravan, Evacuation, Order

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class FieldAid:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def evacuation_destination(
        self, donor: Caravan, recipient: Caravan, turn: int, reserve: int, *, known: bool = True,
    ) -> str | None:
        sim = self.sim
        price = donor.evacuation_price
        if (price is None or donor.owner == recipient.owner or recipient.speed == 0
                or price > sim.trade.available_funds(recipient.owner) or reserve < 2):
            return None
        routes = []
        safe = sim.fleet.supply.supply_points(donor, known=known) & sim.fleet.supply.supply_points(recipient, known=known)
        for node in safe - {recipient.node}:
            trip = next(sim.fleet.navigation.paths(donor, recipient.node, node, turn=turn, reserve=reserve - 2,
                                   upkeep_cost=2), None)
            if trip is not None:
                routes.append((trip.cost, trip.reserve, node))
        return min(routes)[-1] if routes else None

    def close_evacuation(self, key: str, *, arrived: bool) -> None:
        sim = self.sim
        ride = sim.evacuations.pop(key)
        donor, recipient = sim.caravans[key], sim.caravans[ride.passenger]
        if arrived:
            sim.wallets[recipient.owner] -= ride.price
            sim.wallets[donor.owner] += ride.price
        sim.note('evacuation', key, 'Перевозка завершена' if arrived else 'Перевозка прервана, плата освобождена',
                  passenger=ride.passenger, node=donor.node, paid=ride.price if arrived else 0)

    def plan_evacuation(self, key: str) -> Order:
        sim = self.sim
        donor = sim.caravans[key]
        ride = sim.evacuations[key]
        trip = next(sim.fleet.navigation.paths(donor, donor.node, ride.haven, turn=sim.turn, reserve=donor.reserve,
                               required_edge=donor.edge, upkeep_cost=2), None)
        if trip is None:
            return Order('abort_ride', 'прервать перевозку: путь больше не обеспечен')
        return Order('carry', 'везти пассажира к снабжению', ride.haven, trip.edges)

    def board(self, key: str, order: Order) -> bool:
        sim = self.sim
        donor, recipient = sim.caravans[key], sim.caravans[order.target]
        haven = self.evacuation_destination(donor, recipient, sim.turn + 1, donor.reserve, known=False)
        if (haven is None or donor.node != recipient.node or donor.edge is not None or recipient.edge is not None
                or order.target in sim.reservations):
            sim.note('blocked', key, 'Посадка или оплата недоступна')
            return False
        sim.evacuations[key] = Evacuation(order.target, haven, donor.evacuation_price)
        recipient.help_since = None
        sim.note('evacuation', key, 'Пассажир принят, плата зарезервирована',
                  passenger=order.target, haven=haven, reserve=donor.evacuation_price)
        return True

    def sync_evacuation(self) -> None:
        sim = self.sim
        for key, ride in list(sim.evacuations.items()):
            donor, recipient = sim.caravans[key], sim.caravans[ride.passenger]
            recipient.node = donor.node
            if donor.edge is None and donor.node == ride.haven:
                supplied = donor.node in (sim.fleet.supply.supply_points(donor, known=False)
                                         & sim.fleet.supply.supply_points(recipient, known=False))
                self.close_evacuation(key, arrived=supplied)

    def dispatch_aid(self, orders: dict[str, Order]) -> None:
        sim = self.sim
        requests = sorted(
            (caravan.help_since, -caravan.priority, key)
            for key, caravan in sim.caravans.items()
            if caravan.help_since is not None and orders[key].action == 'help'
        )
        assigned: set[str] = set()
        for donor_id in sorted(orders, key=lambda key: (-sim.caravans[key].priority, key)):
            donor = sim.caravans[donor_id]
            if not donor.aid_recipients or donor.edge is not None or donor.cargo:
                continue
            if orders[donor_id].action not in ('wait', 'probe', 'refill', 'retreat'):
                continue
            for _, _, recipient_id in requests:
                recipient = sim.caravans[recipient_id]
                if (recipient_id in assigned or recipient_id == donor_id
                        or recipient.owner not in donor.aid_recipients or recipient.profile != donor.profile):
                    continue
                route = sim.fleet.navigation.path(donor, recipient.node, terminal_cost=2)
                if route is None:
                    continue
                arrival = sim.turn + sim.fleet.navigation.travel_turns(donor, route)
                # The carrier must cover a delivery turn at the site, then return under its own power.
                spare = donor.reserve - route.reserve - 1
                retreat = sim.fleet.supply.reserve_to_supply(donor, recipient.node, arrival + 1, spare - 1)
                haven = self.evacuation_destination(donor, recipient, arrival + 1, donor.reserve - route.reserve)
                if haven is None and (recipient.reserve >= recipient.capacity or retreat is None or spare <= retreat):
                    continue
                if route.edges:
                    orders[donor_id] = Order('move', 'перевезти обеспечение по запросу помощи',
                                             recipient.node, route.edges)
                elif haven is not None:
                    orders[donor_id] = Order('board', 'принять обоз в оплаченную перевозку', recipient_id)
                else:
                    orders[donor_id] = Order('aid', 'передать полевой резерв по запросу помощи', recipient_id)
                assigned.add(recipient_id)
                break

    def transfer_aid(self, orders: dict[str, Order]) -> None:
        sim = self.sim
        for donor_id, order in orders.items():
            if order.action != 'aid':
                continue
            donor, recipient = sim.caravans[donor_id], sim.caravans[order.target]
            if donor.node != recipient.node or donor.edge is not None or recipient.edge is not None:
                continue
            retreat = sim.fleet.supply.reserve_to_supply(donor, donor.node, sim.turn + 1, donor.reserve - 1, known=False)
            if retreat is None:
                sim.note('blocked', donor_id, 'Передача отложена: нет резерва для возврата')
                continue
            amount = min(recipient.capacity - recipient.reserve, donor.reserve - retreat)
            if amount <= 0:
                continue
            donor.reserve -= amount
            recipient.reserve += amount
            recipient.help_since = None
            sim.note('aid', donor_id, 'Передано профильное обеспечение',
                      recipient=order.target, amount=amount, node=donor.node)
