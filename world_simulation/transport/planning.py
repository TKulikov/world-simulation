from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from world_simulation.core.dispatcher import PlannedOrder, order_id
from world_simulation.economy.records import Reservation, Store
from world_simulation.transport.records import Caravan, Order

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class CaravanPlanner:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def plan(self, key: str, caravan: Caravan) -> Order:
        sim = self.sim
        store = sim.stores[caravan.destination]
        if caravan.edge and caravan.heading:
            endpoint = sim.fleet.navigation.crossing_endpoint(caravan)
            crossing = sim.fleet.navigation.path(caravan, caravan.heading, required_edge=caravan.edge)
            if crossing is not None:
                return Order('move', 'продолжить начатый переход', caravan.heading, crossing.edges)
            crossing = sim.fleet.navigation.path(caravan, endpoint, required_edge=caravan.edge)
            if crossing is not None:
                return Order('move', 'закончить текущее ребро и пересмотреть путь', endpoint, crossing.edges)
            return Order('stop', 'начатый переход больше нельзя безопасно завершить')
        if key in sim.reservations:
            return self.plan_reserved(caravan, store, sim.reservations[key])
        if (sim.version == 2 and caravan.reserve < caravan.capacity
                and any(sim.fleet.supply.depot_stock(key, known=True) >= 2 and 2 * price <= sim.trade.available_funds(caravan.owner)
                        for price, key in sim.fleet.supply.available_depots(caravan, known=True))):
            return Order('refill', 'пополнить резерв из доступного склада')
        if caravan.cargo:
            if caravan.node == store.node:
                if caravan.reserve or caravan.node in caravan.supply_nodes:
                    return Order('unload', 'сдать доставленную партию на склад')
                return sim.fleet.supply.seek_safety(caravan)
            delivery = sim.fleet.navigation.path(
                caravan, store.node, terminal_cost=int(store.node not in caravan.supply_nodes),
            )
            if delivery is not None:
                return Order('move', 'продолжить поставку по доступному маршруту', store.node, delivery.edges)
            return sim.fleet.navigation.plan_permit(caravan, store.node)
        order = self.plan_purchase(caravan, store)
        if order is not None:
            return order
        if caravan.node not in caravan.supply_nodes:
            return sim.fleet.supply.seek_safety(caravan)
        probe = sim.fleet.navigation.plan_probe(caravan)
        return probe or Order('wait', 'нет необходимости в рейсе или выполнимой поставки')

    def expected_deliveries(self, caravan: Caravan, store: Store) -> dict[int, int]:
        sim = self.sim
        deliveries: dict[int, int] = {}
        for key, other in sim.caravans.items():
            if other is caravan or other.destination != caravan.destination:
                continue
            if key in sim.reservations:
                booking = sim.reservations[key]
                delivery_turn = max(booking.arrival, sim.turn + 1)
                deliveries[delivery_turn] = deliveries.get(delivery_turn, 0) + sim.offers[booking.offer].amount
            if not other.cargo:
                continue
            route = sim.fleet.navigation.path(other, store.node, required_edge=other.edge,
                              terminal_cost=int(store.node not in other.supply_nodes))
            if route is not None:
                delivery_turn = sim.turn + sim.fleet.navigation.travel_turns(other, route)
                deliveries[delivery_turn] = deliveries.get(delivery_turn, 0) + other.cargo
        return deliveries

    def needs_delivery(self, destination: str, arrival: int, shipments: dict[int, int]) -> bool:
        sim = self.sim
        store = sim.stores[destination]
        grain = store.grain
        demand = store.issue_per_turn + sim.depot_supply.requested(destination)
        next_issue = sim.turn
        for turn, cargo in sorted(shipments.items()):
            if turn > arrival:
                break
            grain = max(0, grain - demand * (turn - next_issue)) + cargo
            next_issue = turn
        return grain - demand * (arrival - next_issue + 1) < store.minimum

    def deferred_pass(
        self, caravan: Caravan, source: Store, store: Store, turn: int, reserve: int, funds: int,
    ) -> Iterator[tuple[int, int]]:
        sim = self.sim
        for permit, delay, _ in sim.fleet.navigation.permit_options(caravan):
            toll = sim.routes[permit].toll
            if toll > funds:
                continue
            accepted = turn + delay
            wait = (delay + 1) if source.node not in caravan.supply_nodes else 0
            remaining = reserve - wait
            if remaining < 0:
                continue
            returning = next(sim.fleet.navigation.paths(
                caravan, source.node, store.node, turn=accepted + 2, reserve=remaining,
                proposed=sim.fleet.navigation.proposed_permit(permit, accepted),
            ), None)
            if returning is not None:
                yield accepted + 2 + sim.fleet.navigation.travel_turns(caravan, returning), toll

    def plan_purchase(self, caravan: Caravan, store: Store) -> Order | None:
        sim = self.sim
        shipments = self.expected_deliveries(caravan, store)
        options = [(None, 0, 'load'), *sim.fleet.navigation.permit_options(caravan)]
        choices = []
        for permit, delay, action in options:
            departure = sim.turn + delay
            toll = sim.routes[permit].toll if permit is not None else 0
            proposed = sim.fleet.navigation.proposed_permit(permit, departure)
            waiting = delay if caravan.node not in caravan.supply_nodes else 0
            for key, offer in sim.offers.items():
                source = sim.stores[offer.source]
                if (source.resource != store.resource or source.owner == caravan.owner or not offer.permits(caravan.owner)
                        or not sim.trade.can_buy(caravan.owner, offer, toll=toll, offer_key=key)
                        or not sim.market.get(key, False)):
                    continue
                load = int(source.node not in caravan.supply_nodes)
                unload = int(store.node not in caravan.supply_nodes)
                for outward in sim.fleet.navigation.paths(
                    caravan, caravan.node, source.node, turn=departure,
                    reserve=caravan.reserve - waiting, proposed=proposed,
                ):
                    travel_turns = sim.fleet.navigation.travel_turns(caravan, outward)
                    if permit is not None and not outward.edges:
                        travel_turns = 1  # Accept the pass before committing to loading.
                    load_turn = departure + travel_turns
                    reserve = caravan.reserve - waiting - outward.reserve - load
                    if permit is not None and not outward.edges:
                        reserve -= load
                    if reserve < unload:
                        continue
                    returning = next(sim.fleet.navigation.paths(
                        caravan, source.node, store.node, turn=load_turn + 1,
                        reserve=reserve - unload, proposed=proposed,
                    ), None)
                    if returning is not None:
                        arrival = load_turn + 1 + sim.fleet.navigation.travel_turns(caravan, returning)
                        choices.append((arrival, sim.trade.price_of(key) + toll, -offer.amount, bool(permit),
                                        key, permit or '', action, outward.edges, load_turn, False))
                    elif permit is None and outward.edges:
                        funds = sim.trade.available_funds(caravan.owner) - (0 if offer.payment_delay else sim.trade.price_of(key))
                        for arrival, relay_toll in self.deferred_pass(
                            caravan, source, store, load_turn, reserve - unload, funds,
                        ):
                            choices.append((arrival, sim.trade.price_of(key) + relay_toll, -offer.amount, True,
                                            key, '', action, outward.edges, load_turn, True))
        if not choices:
            return None
        arrival, _, _, _, key, permit, action, itinerary, load_turn, deferred = min(choices)
        for turn, amount in sim.production.arrivals(caravan.destination, sim.turn + 1, arrival):
            shipments[turn] = shipments.get(turn, 0) + amount
        if not self.needs_delivery(caravan.destination, arrival, shipments):
            return None
        source = sim.stores[sim.offers[key].source]
        if permit:
            return sim.fleet.navigation.permit_order(action, permit, source.node, itinerary)
        if itinerary:
            if sim.version == 2 and not deferred:
                return Order('book', 'согласовать и зарезервировать партию перед поездкой',
                             key, itinerary, source.node, load_turn, arrival)
            return Order('move', 'ехать к объявленному поставщику', source.node, itinerary)
        return Order('load', 'прогноз выдачи ниже минимума, есть доступная партия и пропуск', key)

    def plan_reserved(self, caravan: Caravan, store: Store, booking: Reservation) -> Order:
        sim = self.sim
        source = sim.stores[sim.offers[booking.offer].source]
        for outward in sim.fleet.navigation.paths(caravan, caravan.node, source.node, turn=sim.turn, reserve=caravan.reserve):
            load_turn = sim.turn + sim.fleet.navigation.travel_turns(caravan, outward)
            reserve = caravan.reserve - outward.reserve - 1
            if load_turn > booking.expires or reserve < 1:
                continue
            returning = next(sim.fleet.navigation.paths(caravan, source.node, store.node, turn=load_turn + 1,
                                        reserve=reserve - 1), None)
            if returning is None:
                continue
            if outward.edges:
                return Order('move', 'продолжить поездку за зарезервированной партией', source.node, outward.edges)
            return Order('load', 'принять зарезервированную партию', booking.offer)
        return Order('cancel_booking', 'маршрут или резерв больше не позволяют принять и доставить партию')

    def plan_caravans(self) -> dict[str, Order]:
        sim = self.sim
        aboard = {ride.passenger for ride in sim.evacuations.values()}
        orders = {}
        for key, caravan in sorted(sim.caravans.items()):
            if key in sim.evacuations:
                orders[key] = sim.fleet.aid.plan_evacuation(key)
            elif key in aboard:
                orders[key] = Order('ride', 'следовать с перевозчиком')
            else:
                orders[key] = self.plan(key, caravan)
        sim.fleet.aid.dispatch_aid(orders)
        return orders

    def caravan_queue(self, orders: dict[str, Order]) -> list[PlannedOrder[Order]]:
        sim = self.sim
        new_actions = {'load', 'book', 'request', 'buy_permit'}
        drafts = [
            PlannedOrder(order_id(sim.turn, 'caravan', key), sim.caravans[key].owner, key, order,
                         order.action in new_actions and key not in sim.reservations)
            for key, order in orders.items()
        ]

        def rank(draft: PlannedOrder[Order]) -> tuple:
            caravan, order = sim.caravans[draft.subject], draft.payload
            store = sim.stores[caravan.destination]
            seller_priority = (sim.offers[order.target].buyer_priority.get(caravan.owner, 0)
                               if order.action in ('load', 'book') else 0)
            demand = store.issue_per_turn + sim.depot_supply.requested(caravan.destination)
            shortage = max(0, store.minimum + demand - store.grain)
            return (not draft.new_business, -seller_priority, -caravan.priority, -shortage, draft.subject)

        return sorted(drafts, key=rank)
