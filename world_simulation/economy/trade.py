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

    def price_of(self, offer_key: str) -> int:
        mp = getattr(self.sim, 'market_pricing', None)
        return mp.price_for(offer_key) if mp is not None else self.sim.offers[offer_key].price

    def reservation_price(self, booking_key: str) -> int:
        sim = self.sim
        mp = getattr(sim, 'market_pricing', None)
        if mp is not None:
            locked = mp.locked_price(booking_key)
            if locked is not None:
                return locked
        return self.price_of(sim.reservations[booking_key].offer)

    def available_funds(self, owner: str, except_key: str | None = None) -> int:
        sim = self.sim
        held = sum(self.reservation_price(key) for key, booking in sim.reservations.items()
                   if key != except_key and sim.caravans[key].owner == owner
                   and not sim.offers[booking.offer].payment_delay)
        fares = sum(ride.price for ride in sim.evacuations.values()
                    if sim.caravans[ride.passenger].owner == owner)
        return sim.wallets[owner] - held - fares

    def available_credit(self, owner: str, except_key: str | None = None) -> int:
        sim = self.sim
        fin = getattr(sim, 'finance', None)
        if fin is not None and fin.credit_banned(owner):
            return 0
        dip = getattr(sim, 'diplomacy', None)
        if dip is not None and dip.credit_frozen(owner):
            return 0
        committed = sum(self.reservation_price(key) for key, booking in sim.reservations.items()
                        if key != except_key and sim.caravans[key].owner == owner
                        and sim.offers[booking.offer].payment_delay)
        outstanding = sum(debt.principal + (fin.interest_of(key) if fin is not None else 0)
                          for key, debt in sim.debts.items() if debt.debtor == owner)
        base_limit = sim.credit_limits.get(owner, 0)
        if dip is not None:
            base_limit = int(round(base_limit * dip.credit_limit_factor(owner)))
        return base_limit - outstanding - committed

    def can_buy(self, owner: str, offer: Offer, *, toll: int = 0, except_key: str | None = None,
                offer_key: str | None = None) -> bool:
        sim = self.sim
        dem = getattr(sim, 'demography', None)
        if dem is not None and dem.trade_blocked(offer.source):
            return False
        if offer_key is None:
            offer_key = next((k for k, o in sim.offers.items() if o is offer), None)
        dip = getattr(sim, 'diplomacy', None)
        if dip is not None and offer_key is not None and not dip.can_trade(owner, offer_key, offer):
            return False
        price = self.price_of(offer_key) if offer_key is not None else offer.price
        duty = sim.fiscal.duty_for(offer_key) if sim.fiscal is not None and offer_key is not None else 0
        extra = dip.trade_extra_cost(offer_key, owner, price) if dip is not None and offer_key is not None else 0
        cash = self.available_funds(owner, except_key)
        if offer.payment_delay:
            return cash >= toll + duty + extra and self.available_credit(owner, except_key) >= price
        return cash >= toll + duty + extra + price

    def settle(self) -> None:
        self.service_debts()
        for key, booking in sorted(self.sim.reservations.items()):
            if self.sim.turn > booking.expires:
                self.cancel_booking(key, 'Истёк срок приёмки партии')

    def service_debts(self) -> None:
        sim = self.sim
        fin = getattr(sim, 'finance', None)
        for key, debt in sorted(sim.debts.items(), key=lambda entry: (entry[1].due, entry[0])):
            if debt.due > sim.turn:
                continue
            amount = fin.total_due(key, debt) if fin is not None else debt.principal
            if self.available_funds(debt.debtor) < amount:
                if debt.due == sim.turn:
                    sim.note('debt_overdue', debt.debtor, 'К сроку оплаты не хватает свободных средств',
                              debt=key, creditor=debt.creditor, amount=amount)
                continue
            sim.wallets[debt.debtor] -= amount
            sim.wallets[debt.creditor] += amount
            del sim.debts[key]
            if fin is not None:
                fin.on_debt_paid(key, debt, amount)
                sim.note('debt_paid', debt.debtor, 'Долг погашен',
                         debt=key, creditor=debt.creditor, amount=amount,
                         principal=debt.principal, interest=amount - debt.principal)
            else:
                sim.note('debt_paid', debt.debtor, 'Долг погашен',
                         debt=key, creditor=debt.creditor, amount=amount)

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
                or not self.can_buy(caravan.owner, offer, offer_key=order.target)):
            sim.note('blocked', key, 'Зарезервировать партию или оплату уже нельзя')
            return False
        price = self.price_of(order.target)
        mp = getattr(sim, 'market_pricing', None)
        if mp is not None:
            mp.lock_price(key, price)
            mp.note_demand(order.target, offer.amount)
        sim.reservations[key] = Reservation(order.target, order.load_turn + 1, order.arrival, sim.turn)
        sim.note('booking', key, 'Товар и сумма оплаты зарезервированы',
                  offer=order.target, amount=offer.amount, price=price, expires=order.load_turn + 1)
        sim.fleet.execution.travel(key, caravan, order.itinerary, order.movement_target)
        return True

    def cancel_booking(self, key: str, reason: str) -> None:
        sim = self.sim
        booking = sim.reservations.pop(key)
        mp = getattr(sim, 'market_pricing', None)
        if mp is not None:
            mp.unlock_price(key)
        sim.note('booking_cancelled', key, reason, offer=booking.offer)

    def purchase(self, key: str, caravan: Caravan, offer_key: str) -> bool:
        sim = self.sim
        dip = getattr(sim, 'diplomacy', None)
        if dip is not None and dip.smuggling_intercepted(key, offer_key, caravan.owner):
            sim.note('sanction_intercept', key, 'Контрабандная партия перехвачена правоприменением эмбарго',
                     offer=offer_key, offer_kind='goods', reason='sanctions')
            return False
        offer = sim.offers[offer_key]
        source = sim.stores[offer.source]
        booking = sim.reservations.get(key)
        keep = source.minimum if booking is None else 0
        if (source.resource != sim.stores[caravan.destination].resource
                or caravan.node != source.node or caravan.edge is not None or caravan.cargo
                or source.owner == caravan.owner or not offer.permits(caravan.owner)
                or booking is not None and (booking.offer != offer_key or sim.turn > booking.expires)
                or source.grain - keep - self.reserved_stock(offer.source, key) < offer.amount
                or not self.can_buy(caravan.owner, offer, except_key=key, offer_key=offer_key)):
            sim.note('blocked', key, 'Партия, средства или право покупки недоступны')
            return False
        price = self.reservation_price(key) if booking is not None else self.price_of(offer_key)
        sim.reservations.pop(key, None)
        mp = getattr(sim, 'market_pricing', None)
        if mp is not None:
            mp.unlock_price(key)
            mp.note_sale(offer_key, offer.amount)
        source.grain -= offer.amount
        caravan.cargo = offer.amount
        caravan.origin_store = offer.source
        label = 'зерно' if source.resource == 'grain' else source.resource
        details = {'resource': source.resource} if source.resource != 'grain' else {}
        if offer.payment_delay and price:
            debt = Debt(caravan.owner, source.owner, price, sim.turn + offer.payment_delay)
            debt_id = f'{sim.turn}:{key}'
            sim.debts[debt_id] = debt
            if getattr(sim, 'finance', None) is not None:
                sim.finance.on_debt_created(debt_id, debt)
            sim.note('debt_created', caravan.owner, 'Открыт долг за принятую партию',
                      debt=debt_id, **asdict(debt))
            sim.note('load', key, f'Принято {label}: {offer.amount}, срок оплаты: {debt.due}',
                      amount=offer.amount, price=price, debt=debt_id, **details)
        else:
            sim.wallets[caravan.owner] -= price
            sim.wallets[source.owner] += price
            sim.note('load', key, f'Принято {label}: {offer.amount}, уплачено: {price}',
                      amount=offer.amount, price=price, **details)
        if getattr(sim, 'fiscal', None) is not None:
            sim.fiscal.collect_trade_duty(offer_key, caravan.owner)
        if dip is not None:
            extra = dip.trade_extra_cost(offer_key, caravan.owner, price)
            dip.settle_trade_extra(offer_key, caravan.owner, extra)
        return True
