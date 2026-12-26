from __future__ import annotations

from typing import TYPE_CHECKING

from world_simulation.core.dispatcher import PlannedOrder
from world_simulation.transport.records import Caravan, Order

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class CaravanExecution:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def stop_crossing(self, caravan: Caravan) -> None:
        caravan.edge, caravan.heading, caravan.progress = None, None, 0

    def road_blockade(self, edge: str, owner: str) -> str | None:
        sim = self.sim
        return sim.units.sieges.blockade(edge, owner) if sim.units is not None else None

    def travel(self, key: str, caravan: Caravan, itinerary: tuple[str, ...], destination: str) -> None:
        sim = self.sim
        points = caravan.speed
        for planned_edge in itinerary:
            if not points or not caravan.reserve:
                break
            if caravan.edge is None:
                caravan.edge = planned_edge
                caravan.heading = destination
            edge_id = caravan.edge
            hazard = sim.road_hazard(edge_id)
            blockade = self.road_blockade(edge_id, caravan.owner)
            if edge_id in sim.closed or hazard is not None or blockade is not None:
                sim.fleet.reports.observe_road(key, caravan, edge_id, False, sim.turn, direct=True)
                self.stop_crossing(caravan)
                sim.note('blocked', key, f'На месте обнаружено закрытие ребра {edge_id}',
                          **({'crisis': hazard} if hazard is not None else {}),
                          **({'siege': blockade} if blockade is not None else {}))
                return
            edge = sim.edges[edge_id]
            other = edge.nodes[1 - edge.nodes.index(caravan.node)]
            if sim.scales.focus.get(other) == 'pf2e':
                sim.note('scale_pending', other, 'Переход ждёт разрешения детальной сцены', caravan=key)
                if caravan.progress == 0:
                    self.stop_crossing(caravan)
                return
            used = min(points, edge.cost - caravan.progress)
            last_turn = sim.turn + (caravan.speed - points + edge.cost - caravan.progress - 1) // caravan.speed
            passes = {route for route in sim.fleet.navigation.valid_permits(caravan, last_turn)
                      if edge_id in sim.routes[route].edges}
            personal_access = any(
                caravan.permit_issued.get(route, 0) > sim.last_revocation.get((key, route), -1)
                for route in passes
            )
            treaty_access = any(
                expiry >= last_turn and edge_id in sim.routes[route].edges and (key, route) not in sim.revoked
                for route, expiry in sim.fleet.navigation.treaty_permits(caravan, known=False).items()
            )
            if not personal_access and not treaty_access:
                for route in sim.fleet.navigation.treaty_permits(caravan, known=True):
                    if edge_id in sim.routes[route].edges and (key, route) in sim.revoked:
                        sim.fleet.reports.observe_permit(key, route, False, sim.last_revocation[(key, route)])
                for route in sorted(passes):
                    revoked_at = sim.last_revocation.get((key, route))
                    if revoked_at is not None:
                        sim.fleet.reports.observe_permit(key, route, False, revoked_at)
                        caravan.permits.pop(route, None)
                        caravan.permit_issued.pop(route, None)
                self.stop_crossing(caravan)
                sim.note('blocked', key, f'На {edge_id} нет действующего пропуска до конца перехода')
                return
            cap = getattr(sim, 'capacity', None)
            if cap is not None and not cap.take('caravan', key, edge_id):
                had_progress = caravan.progress > 0
                if not had_progress:
                    self.stop_crossing(caravan)
                sim.note('capacity_queue', key, 'Обоз ждёт очередь на проход по ребру',
                         edge=edge_id, progress=caravan.progress, cargo=caravan.cargo)
                return
            caravan.progress += used
            points -= used
            if caravan.progress == edge.cost:
                caravan.node = edge.nodes[1 - edge.nodes.index(caravan.node)]
                self.stop_crossing(caravan)
                sim.note('move', key, f'Прибыл в узел {caravan.node}', node=caravan.node)
            else:
                sim.note('progress', key, f'Переход {edge_id}: {caravan.progress}/{edge.cost}',
                          edge=edge_id, progress=caravan.progress)

    def execute(self, key: str, order: Order) -> bool:
        sim = self.sim
        caravan = sim.caravans[key]
        if order.action == 'stop':
            self.stop_crossing(caravan)
            sim.note('blocked', key, 'Начатый переход отменён, его прогресс утрачен')
        sim.note('order', key, order.detail, action=order.action, target=order.target)
        if order.action == 'load':
            return sim.trade.purchase(key, caravan, order.target)
        elif order.action == 'book':
            return sim.trade.book_trade(key, caravan, order)
        elif order.action == 'cancel_booking':
            sim.trade.cancel_booking(key, order.detail)
        elif order.action == 'board':
            return sim.fleet.aid.board(key, order)
        elif order.action == 'carry':
            self.travel(key, caravan, order.itinerary, order.target)
        elif order.action == 'abort_ride':
            self.stop_crossing(caravan)
            sim.fleet.aid.close_evacuation(key, arrived=False)
        elif order.action == 'unload':
            store = sim.stores[caravan.destination]
            store.grain += caravan.cargo
            label = 'зерно' if store.resource == 'grain' else store.resource
            details = {'resource': store.resource} if store.resource != 'grain' else {}
            sim.note('unload', key, f'Сдано {label}: {caravan.cargo}', amount=caravan.cargo, **details)
            caravan.cargo = 0
        elif order.action == 'request':
            route = sim.routes[order.target]
            caravan.pending = order.target
            sim.fleet.reports.schedule(sim.turn + route.grant_delay, 'permit_request', key, order.target, True)
        elif order.action == 'buy_permit':
            route = sim.routes[order.target]
            revoked_at = sim.last_revocation.get((key, order.target), -1)
            if caravan.offer_issued.get(order.target, 0) <= revoked_at:
                sim.fleet.reports.observe_permit(key, order.target, False, revoked_at)
                if order.target in caravan.offered_passes:
                    caravan.offered_passes.remove(order.target)
                    caravan.offer_issued.pop(order.target, None)
                sim.note('blocked', key, 'Владелец отозвал предложение пропуска до оплаты')
                return False
            if order.target not in caravan.offered_passes or sim.trade.available_funds(caravan.owner) < route.toll:
                sim.note('blocked', key, 'Предложение или средства на пропуск недоступны')
                return False
            caravan.offered_passes.remove(order.target)
            caravan.offer_issued.pop(order.target, None)
            caravan.permit_issued[order.target] = sim.turn
            sim.wallets[caravan.owner] -= route.toll
            sim.wallets[route.authority] += route.toll
            caravan.permits[order.target] = None if route.duration is None else sim.turn + route.duration - 1
            sim.note('permit', key, f'Пропуск {order.target} оплачен: {route.toll}', toll=route.toll)
            self.travel(key, caravan, order.itinerary, order.movement_target)
        elif order.action in ('move', 'retreat'):
            self.travel(key, caravan, order.itinerary, order.target)
        elif order.action == 'probe':
            sim.fleet.reports.observe_road(key, caravan, order.target, order.target not in sim.closed
                              and sim.road_hazard(order.target) is None
                              and self.road_blockade(order.target, caravan.owner) is None,
                              sim.turn, direct=True)
        elif order.action == 'help':
            if sim.version == 2 and caravan.help_since is None:
                caravan.help_since = sim.turn
            sim.note('help', key, order.detail, node=caravan.node, cargo=caravan.cargo)
        return True

    def apply_caravan_order(self, draft: PlannedOrder[Order]) -> bool:
        sim = self.sim
        sim.executing_order = draft.id
        try:
            if draft.payload.action != 'help':
                sim.caravans[draft.subject].help_since = None
            return self.execute(draft.subject, draft.payload)
        finally:
            sim.executing_order = None

    def defer_caravan_order(self, draft: PlannedOrder[Order]) -> None:
        postponed = Order('wait', 'новое дело перенесено: владелец уже выбрал другое')
        self.apply_caravan_order(PlannedOrder(draft.id, draft.owner, draft.subject, postponed, False))
