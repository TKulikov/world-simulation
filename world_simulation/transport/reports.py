from __future__ import annotations

from typing import TYPE_CHECKING

from world_simulation.transport.records import Caravan, PermitEvent

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class RoadReports:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def apply_permit_event(self, event: PermitEvent) -> None:
        sim = self.sim
        pair = (event.caravan, event.route)
        if event.active:
            sim.revoked.discard(pair)
        else:
            sim.revoked.add(pair)
            sim.last_revocation[pair] = event.turn

    def observe_permit(self, key: str, route: str, active: bool, observed: int) -> None:
        sim = self.sim
        caravan = sim.caravans[key]
        if observed < caravan.observed_permits.get(route, 0):
            sim.note('report', key, f'Устаревшее сообщение о пропуске {route}', observed=observed)
            return
        caravan.observed_permits[route] = observed
        if route in caravan.suspended_routes:
            caravan.suspended_routes.remove(route)
        if not active:
            caravan.suspended_routes.append(route)
            caravan.permits.pop(route, None)
            caravan.permit_issued.pop(route, None)
        if caravan.offer_issued.get(route, 0) <= observed and route in caravan.offered_passes:
            caravan.offered_passes.remove(route)
            caravan.offer_issued.pop(route, None)
        if caravan.pending == route:
            caravan.pending = None
        if route in caravan.denied_passes:
            caravan.denied_passes.remove(route)
        if not active:
            caravan.denied_passes.append(route)
        sim.note('report', key, f'{route}: ' + ('можно запросить пропуск' if active else 'пропуск отозван'),
                  observed=observed)

    def schedule(self, turn: int, kind: str, recipient: str, target: str, value: bool) -> None:
        sim = self.sim
        sim.messages.put(turn, kind, recipient, target, value, sim.turn)

    def deliver(self) -> None:
        sim = self.sim
        for event in sim.destination_events:
            if event.turn != sim.turn:
                continue
            caravan = sim.caravans[event.caravan]
            if caravan.destination != event.destination:
                caravan.destination = event.destination
                if caravan.edge is not None:
                    caravan.heading = sim.fleet.navigation.crossing_endpoint(caravan)
                if event.caravan in sim.reservations:
                    sim.trade.cancel_booking(event.caravan, 'Владелец изменил склад назначения')
                sim.note('destination', event.caravan, 'Владелец изменил склад назначения',
                          destination=event.destination)
        for event in sim.events:
            if event.turn != sim.turn:
                continue
            if event.open:
                sim.closed.discard(event.edge)
            else:
                sim.closed.add(event.edge)
            status = 'открыта' if event.open else 'закрыта'
            sim.note('world', event.edge, f'Дорога {status}')
            for key, delay in sorted(event.notify.items()):
                self.schedule(sim.turn + delay, 'road', key, event.edge, event.open)
        for event in sim.permit_events:
            if event.turn == sim.turn:
                self.apply_permit_event(event)
                sim.note('permit_policy', event.authority, 'Изменён допуск на маршрут',
                          route=event.route, caravan=event.caravan, granted=event.active)
                self.schedule(sim.turn + event.notify_delay, 'permit_policy',
                              event.caravan, event.route, event.active)
        for _, _, kind, key, target, value, observed in sim.messages.ready(sim.turn):
            caravan = sim.caravans[key]
            if kind == 'road':
                self.observe_road(key, caravan, target, value, observed)
            elif kind == 'permit_policy':
                self.observe_permit(key, target, value, observed)
            elif kind == 'permit_request' and caravan.pending == target:
                route = sim.routes[target]
                sim.note('permit_request', route.authority, f'Получен запрос на {target}', caravan=key)
                if route.reply_delay is None:
                    self.schedule(sim.turn + 1, 'permit_timeout', key, target, False)
                    continue
                approved = (key, target) not in sim.revoked and (
                    route.authorized is None or caravan.owner in route.authorized)
                sim.note('permit_decision', route.authority, 'Запрос рассмотрен',
                          approved=approved, caravan=key, route=target)
                self.schedule(sim.turn + route.reply_delay, 'permit', key, target, approved)
            elif (kind in ('permit', 'permit_timeout') and caravan.pending == target
                  and observed >= caravan.observed_permits.get(target, 0)):
                self.receive_permit_reply(key, caravan, target, kind, value, observed)

    def receive_permit_reply(
        self, key: str, caravan: Caravan, target: str, kind: str, approved: bool, observed: int,
    ) -> None:
        sim = self.sim
        caravan.pending = None
        if approved:
            sim.note('report', key, f'Доставлено предложение на пропуск {target}')
            caravan.offered_passes.append(target)
            caravan.offer_issued[target] = observed
        else:
            text = 'Ответ на запрос не получен' if kind == 'permit_timeout' else 'В разрешении отказано'
            sim.note('report', key, f'{text}: {target}')
            caravan.denied_passes.append(target)

    def observe_road(
        self, key: str, caravan: Caravan, edge: str, open_now: bool, observed: int, *, direct: bool = False,
    ) -> None:
        sim = self.sim
        previous = caravan.observed_roads.get(edge, 0)
        if observed < previous:
            sim.note('report', key, f'Устаревшее сообщение о дороге {edge}', observed=observed)
            return
        if not direct and observed == previous and open_now == (edge in caravan.blocked):
            sim.note('report', key, f'Противоречивое сообщение о дороге {edge}', observed=observed)
            return
        caravan.observed_roads[edge] = observed
        if open_now and edge in caravan.blocked:
            caravan.blocked.remove(edge)
        elif not open_now and edge not in caravan.blocked:
            caravan.blocked.append(edge)
        status = 'открыта' if open_now else 'закрыта'
        sim.note('report', key, f'Дорога {edge} {status}', observed=observed)
