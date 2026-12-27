from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.economy.records import Debt, Offer, Reservation
from world_simulation.transport.records import Caravan, Order

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class Trade:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def announce_market(self) -> None:
        sim = self.sim
        listings = {
            key: sim.stores[offer.source].grain - sim.stores[offer.source].minimum
            - self.reserved_stock(offer.source) >= offer.amount
            for key, offer in sim.offers.items()
        }
        depots = {key: depot.stock for key, depot in sim.depots.items()}
        sim.market_bulletins.put(sim.turn + sim.market_delay, listings, depots)
        for _, _, bulletin, levels in sim.market_bulletins.ready(sim.turn):
            sim.market = bulletin
            sim.reported_depots = levels

    def available_funds(self, owner: str, except_key: str | None = None) -> int:
        sim = self.sim
        held = sum(sim.offers[booking.offer].price for key, booking in sim.reservations.items()
                   if key != except_key and sim.caravans[key].owner == owner
                   and not sim.offers[booking.offer].payment_delay)
        fares = sum(ride.price for ride in sim.evacuations.values()
                    if sim.caravans[ride.passenger].owner == owner)
        return sim.wallets[owner] - held - fares

    def available_credit(self, owner: str, except_key: str | None = None) -> int:
        sim = self.sim
        committed = sum(sim.offers[booking.offer].price for key, booking in sim.reservations.items()
                        if key != except_key and sim.caravans[key].owner == owner
                        and sim.offers[booking.offer].payment_delay)
        outstanding = sum(debt.principal for debt in sim.debts.values() if debt.debtor == owner)
        return sim.credit_limits.get(owner, 0) - outstanding - committed

    def can_buy(self, owner: str, offer: Offer, *, toll: int = 0, except_key: str | None = None) -> bool:
        sim = self.sim
        dem = getattr(sim, 'demography', None)
        if dem is not None and dem.trade_blocked(offer.source):
            return False
        cash = self.available_funds(owner, except_key)
        if offer.payment_delay:
            return cash >= toll and self.available_credit(owner, except_key) >= offer.price
        return cash >= toll + offer.price

    def settle(self) -> None:
        self.service_debts()
        for key, booking in sorted(self.sim.reservations.items()):
            if self.sim.turn > booking.expires:
                self.cancel_booking(key, 'Истёк срок приёмки партии')

    def service_debts(self) -> None:
        sim = self.sim
        for key, debt in sorted(sim.debts.items(), key=lambda entry: (entry[1].due, entry[0])):
            if debt.due > sim.turn:
                continue
            if self.available_funds(debt.debtor) < debt.principal:
                if debt.due == sim.turn:
                    sim.note('debt_overdue', debt.debtor, 'К сроку оплаты не хватает свободных средств',
                              debt=key, creditor=debt.creditor, amount=debt.principal)
                continue
            sim.wallets[debt.debtor] -= debt.principal
            sim.wallets[debt.creditor] += debt.principal
            del sim.debts[key]
            sim.note('debt_paid', debt.debtor, 'Долг погашен',
                      debt=key, creditor=debt.creditor, amount=debt.principal)

    def reserved_stock(self, store: str, except_key: str | None = None) -> int:
        sim = self.sim
        return sum(sim.offers[booking.offer].amount for key, booking in sim.reservations.items()
                   if key != except_key and sim.offers[booking.offer].source == store)

    def book_trade(self, key: str, caravan: Caravan, order: Order) -> bool:
        sim = self.sim
        offer = sim.offers[order.target]
        source = sim.stores[offer.source]
        if (source.resource != sim.stores[caravan.destination].resource
                or key in sim.reservations or caravan.cargo or caravan.edge is not None
                or source.owner == caravan.owner or not offer.permits(caravan.owner)
                or source.grain - source.minimum - self.reserved_stock(offer.source) < offer.amount
                or not self.can_buy(caravan.owner, offer)):
            sim.note('blocked', key, 'Зарезервировать партию или оплату уже нельзя')
            return False
        sim.reservations[key] = Reservation(order.target, order.load_turn + 1, order.arrival, sim.turn)
        sim.note('booking', key, 'Товар и сумма оплаты зарезервированы',
                  offer=order.target, amount=offer.amount, price=offer.price, expires=order.load_turn + 1)
        sim.fleet.execution.travel(key, caravan, order.itinerary, order.movement_target)
        return True

    def cancel_booking(self, key: str, reason: str) -> None:
        sim = self.sim
        booking = sim.reservations.pop(key)
        sim.note('booking_cancelled', key, reason, offer=booking.offer)

    def purchase(self, key: str, caravan: Caravan, offer_key: str) -> bool:
        sim = self.sim
        offer = sim.offers[offer_key]
        source = sim.stores[offer.source]
        booking = sim.reservations.get(key)
        keep = source.minimum if booking is None else 0
        if (source.resource != sim.stores[caravan.destination].resource
                or caravan.node != source.node or caravan.edge is not None or caravan.cargo
                or source.owner == caravan.owner or not offer.permits(caravan.owner)
                or booking is not None and (booking.offer != offer_key or sim.turn > booking.expires)
                or source.grain - keep - self.reserved_stock(offer.source, key) < offer.amount
                or not self.can_buy(caravan.owner, offer, except_key=key)):
            sim.note('blocked', key, 'Партия, средства или право покупки недоступны')
            return False
        sim.reservations.pop(key, None)
        source.grain -= offer.amount
        caravan.cargo = offer.amount
        caravan.origin_store = offer.source
        label = 'зерно' if source.resource == 'grain' else source.resource
        details = {'resource': source.resource} if source.resource != 'grain' else {}
        if offer.payment_delay and offer.price:
            debt = Debt(caravan.owner, source.owner, offer.price, sim.turn + offer.payment_delay)
            debt_id = f'{sim.turn}:{key}'
            sim.debts[debt_id] = debt
            sim.note('debt_created', caravan.owner, 'Открыт долг за принятую партию',
                      debt=debt_id, **asdict(debt))
            sim.note('load', key, f'Принято {label}: {offer.amount}, срок оплаты: {debt.due}',
                      amount=offer.amount, price=offer.price, debt=debt_id, **details)
        else:
            sim.wallets[caravan.owner] -= offer.price
            sim.wallets[source.owner] += offer.price
            sim.note('load', key, f'Принято {label}: {offer.amount}, уплачено: {offer.price}',
                      amount=offer.amount, price=offer.price, **details)
        return True
