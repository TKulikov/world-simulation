from __future__ import annotations

from typing import TYPE_CHECKING

from world_simulation.core.model import integer, require
from world_simulation.transport.records import DestinationEvent, PermitEvent, RoadEvent

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class ScenarioValidator:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def validate(self) -> None:
        sim = self.sim
        require(isinstance(sim.nodes, list) and all(isinstance(node, str) and node for node in sim.nodes)
                and len(sim.nodes) == len(set(sim.nodes)), 'nodes: ожидается список уникальных узлов')
        for owner, funds in sim.wallets.items():
            require(integer(funds), f'{owner}: нужен неотрицательный целый остаток казны')
        require(isinstance(sim.credit_limits, dict) and (sim.version == 2 or not sim.credit_limits)
                and all(owner in sim.wallets and integer(limit) for owner, limit in sim.credit_limits.items()),
                'credit_limits: требуются известные владельцы и неотрицательные лимиты для версии 2')
        for key, edge in sim.edges.items():
            require(isinstance(edge.nodes, list) and len(edge.nodes) == 2
                    and all(node in sim.nodes for node in edge.nodes)
                    and edge.nodes[0] != edge.nodes[1] and integer(edge.cost, 1),
                    f'{key}: нужны два разных узла и положительная стоимость ребра')
        for key, route in sim.routes.items():
            require(isinstance(route.edges, list) and bool(route.edges)
                    and all(edge in sim.edges for edge in route.edges)
                    and route.authority in sim.wallets and integer(route.toll)
                    and (route.grant_delay is None or integer(route.grant_delay, 1))
                    and (route.duration is None or integer(route.duration, 1))
                    and (route.reply_delay is None or integer(route.reply_delay))
                    and (route.authorized is None or isinstance(route.authorized, list)
                         and all(owner in sim.wallets for owner in route.authorized)),
                    f'{key}: проверьте рёбра, власть, цену и сроки пропуска')
        for key, store in sim.stores.items():
            require(store.node in sim.nodes and store.owner in sim.wallets
                    and isinstance(store.resource, str) and store.resource.strip()
                    and all(integer(number) for number in (store.grain, store.minimum, store.issue_per_turn))
                    and store.issued == store.missed == 0, f'{key}: проверьте исходный склад')
        for key, offer in sim.offers.items():
            require(offer.source in sim.stores and integer(offer.amount, 1)
                    and integer(offer.price) and integer(offer.payment_delay)
                    and (sim.version == 2 or offer.payment_delay == 0)
                    and (offer.authorized is None or isinstance(offer.authorized, list)
                         and all(owner in sim.wallets for owner in offer.authorized))
                    and isinstance(offer.buyer_priority, dict)
                    and all(owner in sim.wallets and integer(priority)
                            for owner, priority in offer.buyer_priority.items()),
                    f'{key}: проверьте склад, цену и покупателей партии')
        for key, caravan in sim.caravans.items():
            store = sim.stores.get(caravan.destination)
            require(caravan.node in sim.nodes and caravan.owner in sim.wallets
                    and store is not None and caravan.owner == store.owner
                    and isinstance(caravan.supply_nodes, list)
                    and all(node in sim.nodes for node in caravan.supply_nodes)
                    and isinstance(caravan.allowed_routes, list)
                    and all(route in sim.routes for route in caravan.allowed_routes)
                    and isinstance(caravan.permits, dict)
                    and set(caravan.permits) <= set(caravan.allowed_routes)
                    and all(value is None or integer(value, 1) for value in caravan.permits.values())
                    and integer(caravan.reserve) and integer(caravan.speed)
                    and integer(caravan.priority) and integer(caravan.toll_limit) and not any(
                        (caravan.edge, caravan.heading, caravan.progress, caravan.cargo, caravan.blocked, caravan.pending,
                         caravan.offered_passes, caravan.observed_roads, caravan.denied_passes, caravan.suspended_routes,
                         caravan.help_since is not None, caravan.observed_permits, caravan.permit_issued, caravan.offer_issued)
                    ), f'{key}: проверьте владельца, склад, узел, разрешения и исходный резерв')
        for key, depot in sim.depots.items():
            require(integer(depot.field_issue_per_turn),
                    f'{key}: field_issue_per_turn требует неотрицательное целое число')
            require(depot.owner in sim.wallets and depot.node in sim.nodes
                    and isinstance(depot.profile, str) and depot.profile
                    and isinstance(depot.authorized, list)
                    and all(isinstance(owner, str) and owner in sim.wallets for owner in depot.authorized)
                    and integer(depot.stock) and integer(depot.price), f'{key}: проверьте склад обеспечения')
        for key, caravan in sim.caravans.items():
            require(isinstance(caravan.aid_recipients, list)
                    and all(isinstance(owner, str) and owner in sim.wallets for owner in caravan.aid_recipients)
                    and (caravan.evacuation_price is None or
                         sim.version == 2 and integer(caravan.evacuation_price) and bool(caravan.aid_recipients))
                    and (sim.version == 2 or not caravan.aid_recipients),
                    f'{key}: проверьте полномочия перевозчика помощи')
            if sim.version == 2:
                require(not caravan.supply_nodes and integer(caravan.capacity, caravan.reserve)
                        and isinstance(caravan.profile, str) and caravan.profile,
                        f'{key}: в версии 2 укажите ёмкость, профиль и пустой supply_nodes')
        self.validate_events(sim.events)
        self.validate_permit_events(sim.permit_events)
        self.validate_destination_events(sim.destination_events)

    def validate_events(self, events: list[RoadEvent]) -> None:
        sim = self.sim
        scheduled = set()
        for event in events:
            require(integer(event.turn, 1) and event.edge in sim.edges
                    and type(event.open) is bool and isinstance(event.notify, dict)
                    and all(key in sim.caravans and integer(delay)
                            for key, delay in event.notify.items()),
                    f'Событие дороги на ходе {event.turn}: проверьте ребро и адресатов')
            occurrence = (event.turn, event.edge)
            require(occurrence not in scheduled, f'Повторное событие для ребра {event.edge} на ходе {event.turn}')
            scheduled.add(occurrence)

    def validate_permit_events(self, events: list[PermitEvent]) -> None:
        sim = self.sim
        scheduled = set()
        for event in events:
            route = sim.routes.get(event.route)
            caravan = sim.caravans.get(event.caravan)
            occurrence = (event.turn, event.route, event.caravan)
            require(integer(event.turn, 1) and integer(event.notify_delay)
                    and type(event.active) is bool and route is not None and caravan is not None
                    and event.authority == route.authority and event.route in caravan.allowed_routes
                    and occurrence not in scheduled, 'Некорректное или повторное событие пропуска')
            scheduled.add(occurrence)

    def validate_destination_events(self, events: list[DestinationEvent]) -> None:
        sim = self.sim
        scheduled = set()
        for event in events:
            caravan = sim.caravans.get(event.caravan)
            store = sim.stores.get(event.destination)
            occurrence = (event.turn, event.caravan)
            require(integer(event.turn, 1) and caravan is not None and store is not None
                    and event.authority == caravan.owner == store.owner
                    and store.resource == sim.stores[caravan.destination].resource and occurrence not in scheduled,
                    'Некорректный или повторный приказ о складе назначения')
            scheduled.add(occurrence)
