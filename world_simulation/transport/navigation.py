from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from world_simulation.transport.paths import known_paths
from world_simulation.transport.records import Caravan, Journey, Order

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class Navigation:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def crossing_endpoint(self, caravan: Caravan) -> str:
        sim = self.sim
        endpoints = sim.edges[caravan.edge].nodes
        return endpoints[1 - endpoints.index(caravan.node)]

    def valid_permits(self, caravan: Caravan, turn: int) -> set[str]:
        return {key for key, until in caravan.permits.items() if until is None or until >= turn}

    def treaty_permits(self, caravan: Caravan, *, known: bool) -> dict[str, int]:
        sim = self.sim
        if sim.council is None:
            return {}
        return {route: expires for route, expires in sim.council.transit_until(caravan.owner, known=known).items()
                if route in caravan.allowed_routes and (not known or route not in caravan.suspended_routes)}

    def paths(
        self, caravan: Caravan, start: str, destination: str, *, turn: int,
        reserve: int, proposed: tuple[str, int | None] | None = None, required_edge: str | None = None,
        upkeep_cost: int = 1,
    ) -> Iterator[Journey]:
        sim = self.sim
        if start == destination and required_edge is None:
            yield Journey(0, (), 0)
            return
        if not caravan.speed or reserve <= 0:
            return

        expirations = {key: caravan.permits[key] for key in self.valid_permits(caravan, turn)}
        for route, expiry in self.treaty_permits(caravan, known=True).items():
            if expiry >= turn and (route not in expirations or expirations[route] is not None
                                   and expiry > expirations[route]):
                expirations[route] = expiry
        if proposed is not None:
            key, expires = proposed
            if expires is None or expires >= turn:
                if key not in expirations or expires is None or (
                        expirations[key] is not None and expires > expirations[key]):
                    expirations[key] = expires
        allowed: dict[str, list[int | None]] = {}
        for key, until in expirations.items():
            for edge in sim.routes[key].edges:
                if edge not in caravan.blocked:
                    allowed.setdefault(edge, []).append(until)

        yield from known_paths(caravan, sim.edges, allowed, start, destination, turn,
                               reserve, required_edge, upkeep_cost)

    def path(
        self, caravan: Caravan, destination: str, *, delay: int = 0,
        proposed: str | None = None, required_edge: str | None = None,
        terminal_cost: int = 0,
    ) -> Journey | None:
        sim = self.sim
        waiting = delay if caravan.node not in caravan.supply_nodes else 0
        if waiting + terminal_cost > caravan.reserve:
            return None
        return next(self.paths(
            caravan, caravan.node, destination, turn=sim.turn + delay,
            reserve=caravan.reserve - waiting - terminal_cost,
            proposed=self.proposed_permit(proposed, sim.turn + delay), required_edge=required_edge,
        ), None)

    def travel_turns(self, caravan: Caravan, journey: Journey) -> int:
        return (journey.cost + caravan.speed - 1) // caravan.speed if journey.cost else 0

    def proposed_permit(self, key: str | None, turn: int) -> tuple[str, int | None] | None:
        sim = self.sim
        if key is None:
            return None
        duration = sim.routes[key].duration
        return key, None if duration is None else turn + duration - 1

    def permit_options(self, caravan: Caravan) -> Iterator[tuple[str, int, str]]:
        sim = self.sim
        for key in sorted(set(caravan.allowed_routes) - self.valid_permits(caravan, sim.turn)):
            route = sim.routes[key]
            if route.toll > min(caravan.toll_limit, sim.trade.available_funds(caravan.owner)):
                continue
            if key in caravan.offered_passes:
                yield key, 0, 'buy_permit'
            elif (caravan.pending is None and key not in caravan.denied_passes
                  and route.grant_delay is not None):
                yield key, route.grant_delay + (route.reply_delay or 0), 'request'

    def permit_order(self, action: str, key: str, destination: str, itinerary: tuple[str, ...]) -> Order:
        reason = 'подтвердить пропуск' if action == 'buy_permit' else 'запросить разрешение'
        return Order(action, f'{reason}: {key}', key, itinerary, destination)

    def plan_permit(self, caravan: Caravan, destination: str) -> Order:
        sim = self.sim
        choices = []
        for key, delay, action in self.permit_options(caravan):
            journey = self.path(
                caravan, destination, delay=delay, proposed=key,
                terminal_cost=int(destination not in caravan.supply_nodes),
            )
            if journey is not None:
                choices.append((journey.cost + delay * caravan.speed, sim.routes[key].toll,
                                action, key, journey.edges))
        if choices:
            _, _, action, key, itinerary = min(choices)
            return self.permit_order(action, key, destination, itinerary)
        return sim.fleet.supply.seek_safety(caravan)

    def plan_probe(self, caravan: Caravan) -> Order | None:
        sim = self.sim
        candidates = [
            edge for edge in caravan.blocked
            if caravan.node in sim.edges[edge].nodes
            and sim.turn - caravan.observed_roads[edge] >= 2
        ]
        if candidates:
            edge = min(candidates, key=lambda key: (caravan.observed_roads[key], key))
            return Order('probe', 'перепроверить ближайшую закрытую дорогу', edge)
        return None
