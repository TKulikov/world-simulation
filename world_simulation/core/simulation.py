"""Общий календарь и разрешение ходов симуляции."""

from __future__ import annotations

from collections.abc import Iterator
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date, timedelta
from typing import Any

from world_simulation.actors.choices import Split, Successor
from world_simulation.politics.allegiances import Allegiances
from world_simulation.actors.council import Council
from world_simulation.economy.depot_supply import DepotSupply
from world_simulation.core.dispatcher import Commitment, MessageQueue, OrderBudget, PlannedOrder, order_id, record_id
from world_simulation.transport.paths import known_paths
from world_simulation.forces.records import UnitOrder
from world_simulation.forces.formations import Units
from world_simulation.forces.fortifications import Fortifications
from world_simulation.economy.harvests import GrainHarvests
from world_simulation.world.records import Intervention, KitOrder
from world_simulation.world.geography import ScaleEvent, Scales, regional_map
from world_simulation.world.surveys import SurveyResult, Surveys
from world_simulation.world.crises import World
from world_simulation.economy.resources import Resources
from world_simulation.transport.records import (
    Caravan, DestinationEvent, Edge, Evacuation, Journey, Order, PermitEvent, RoadEvent, Route,
)
from world_simulation.economy.records import Debt, Depot, Offer, Reservation, Store
from world_simulation.core.model import integer, named_records, require
from world_simulation.core.persistence import checkpoint, read_checkpoint
from world_simulation.politics.governance import PoliticalEvent, Politics
from world_simulation.forces.pockets import Pockets
from world_simulation.economy.production import Production
from world_simulation.forces.siege_parks import SiegeParks
from world_simulation.forces.encounters import Contacts, SceneResolution
from world_simulation.strategy.plans import ActorReport, Paused, StrategicOrder, validate_reports
from world_simulation.strategy.replay import ReplayMismatch
from world_simulation.strategy.controller import Strategy


def parse_split(**record) -> Split:
    return Split(**{**record, 'successors': [Successor(**item) for item in record['successors']]})


class Simulation:
    def __init__(self, scenario: dict):
        required = {'start', 'nodes', 'wallets', 'edges', 'routes', 'stores', 'offers', 'caravans'}
        optional = {'version', 'days_per_turn', 'depots', 'events', 'permit_events', 'destination_events', 'actors',
                    'political_regions', 'political_jurisdictions', 'political_coalitions', 'political_services',
                    'political_garrisons', 'service_terms', 'diplomatic_accords', 'food_reserves', 'grain_harvests',
                    'formations', 'contacts', 'posts', 'seed', 'credit_limits', 'market_delay', 'crises',
                    'crisis_orders', 'map', 'scene_resolutions', 'mines', 'mana_sources', 'scale_events',
                    'personalities', 'elite_kits', 'units', 'unit_orders', 'kit_orders', 'survey_results',
                    'actor_reports', 'splits', 'politics', 'political_events', 'government_profiles',
                    'council_mandate', 'house_governance', 'ground_supply_anchors',
                    'siege_parks', 'fortification_repairs', 'reinforcement_sites', 'production_sites',
                    'depot_replenishment', 'supply_crises'}
        require(isinstance(scenario, dict), 'Сценарий должен быть объектом JSON')
        require(required <= scenario.keys(), f'В сценарии отсутствуют поля: {sorted(required - scenario.keys())}')
        require(scenario.keys() <= required | optional,
                f'Неизвестные поля сценария: {sorted(scenario.keys() - required - optional)}')
        require('house_governance' not in scenario
                and (scenario.get('politics') is not True or 'government_profiles' in scenario),
                'Для старого сценария нужны явные government_profiles и правила власти')
        require(isinstance(scenario['wallets'], dict)
                and all(isinstance(key, str) and key for key in scenario['wallets']),
                'wallets: требуется объект с идентификаторами владельцев')
        for field in ('events', 'permit_events', 'destination_events', 'contacts', 'crisis_orders', 'scene_resolutions', 'scale_events', 'unit_orders', 'kit_orders', 'survey_results', 'actor_reports', 'splits', 'political_events'):
            require(isinstance(scenario.get(field, []), list), f'{field}: ожидается массив событий')
        self.version = scenario.get('version', 1)
        require(type(self.version) is int and self.version in (1, 2), 'Неизвестная версия сценария')
        require(self.version == 2 or 'actors' not in scenario, 'Акторы требуют версии 2')
        self.council = Council(scenario['actors'], require, integer) if 'actors' in scenario else None
        if self.council is not None and 'map' in scenario:
            self.council.attach_territory(scenario['map'].get('places', {}), require)
        self.actor_reports = [ActorReport(**row) for row in scenario.get('actor_reports', [])]
        self.strategy = Strategy(self)
        self.pending_days = 0
        self.market_delay = scenario.get('market_delay', 0)
        require(integer(self.market_delay) and (self.version == 2 or not self.market_delay),
                'market_delay: требуется неотрицательная задержка, ненулевая только в версии 2')
        self.market: dict[str, bool] = {}
        self.reported_depots: dict[str, int] = {}
        self.market_bulletins = MessageQueue()
        self.scenario = deepcopy(scenario)
        self.start = date.fromisoformat(scenario['start'])
        self.days_per_turn = scenario.get('days_per_turn', 3)
        require(integer(self.days_per_turn, 1), 'days_per_turn: требуется положительное целое число')
        self.nodes = scenario['nodes']
        self.wallets = dict(scenario['wallets'])
        self.credit_limits = scenario.get('credit_limits', {})
        self.debts: dict[str, Debt] = {}
        self.edges = named_records(scenario, 'edges', Edge)
        self.routes = named_records(scenario, 'routes', Route)
        self.stores = named_records(scenario, 'stores', Store)
        self.harvests = GrainHarvests(
            self.start, self.days_per_turn, self.stores, scenario.get('grain_harvests', {}),
        )
        self.offers = named_records(scenario, 'offers', Offer)
        self.caravans = named_records(scenario, 'caravans', Caravan)
        require(self.version == 2 or 'depots' not in scenario, 'Склады обеспечения требуют версии 2')
        self.depots = named_records(scenario, 'depots', Depot) if self.version == 2 else {}
        self.events = [RoadEvent(**entry) for entry in scenario.get('events', [])]
        self.permit_events = [PermitEvent(**entry) for entry in scenario.get('permit_events', [])]
        self.destination_events = [DestinationEvent(**entry) for entry in scenario.get('destination_events', [])]
        self.revoked: set[tuple[str, str]] = set()
        self.last_revocation: dict[tuple[str, str], int] = {}
        self.validate()
        self.depot_supply = DepotSupply(self, scenario)
        if self.council is not None:
            for actions in self.council.actions.values():
                for action in actions:
                    require(all(route in self.routes and self.routes[route].authority == action.target
                                for route in action.transit_routes),
                            f'{action.id}: право прохода может предоставить только владелец маршрута')
        contact_fields = {'formations', 'contacts', 'posts', 'seed', 'scene_resolutions', 'units', 'unit_orders'} & scenario.keys()
        require(not contact_fields or (self.version == 2 and {'formations', 'seed'} <= contact_fields),
                'Столкновения требуют версии 2, formations и seed')
        owners = self.wallets.keys() | (self.council.resources.keys() if self.council is not None else set())
        self.scales = Scales(scenario, self.nodes)
        self.map = regional_map(deepcopy(scenario['map']), self.nodes, self.edges, owners) if 'map' in scenario else None
        if self.council is not None and self.map is not None:
            self.council.territory = self.map['places']
        self.contacts = Contacts(scenario, owners, self.nodes, named_records, require, integer, self.council) if contact_fields else None
        self.surveys = (Surveys(self.map, self.council.resources, scenario.get('survey_results', []))
                        if self.map is not None and self.council is not None else None)
        require(self.surveys is not None or not scenario.get('survey_results'), 'Нет объявленных связей для разведки')
        self.units = Units(scenario, self) if 'units' in scenario else None
        require(self.units is not None or not scenario.get('unit_orders'), 'Нет объявленных формирований')
        require(self.units is not None or 'reinforcement_sites' not in scenario,
                'Пункты пополнения требуют формирований')
        require(self.units is not None or 'supply_crises' not in scenario,
                'supply_crises требует формирований')
        self.allegiances = Allegiances(self, scenario)
        self.pockets = (Pockets(self, scenario['ground_supply_anchors'], owners)
                        if 'ground_supply_anchors' in scenario else None)
        self.fortifications = (Fortifications(self, scenario.get('fortification_repairs', {}))
                               if {'fortification_repairs', 'siege_parks'} & scenario.keys() else None)
        self.siege_parks = (SiegeParks(self, scenario['siege_parks'])
                            if 'siege_parks' in scenario else None)
        if self.council is not None:
            self.council.attach_allegiances(self.allegiances)
            self.council.attach_posts(self.contacts, require)
            self.council.attach_units(self.units, require)
            self.council.attach_survey(self.surveys, require)
        self.splits = [parse_split(**record) for record in scenario.get('splits', [])]
        self.validate_splits(self.splits)
        self.politics = Politics(self, scenario)
        validate_reports(self.actor_reports, self.council.resources if self.council is not None else {},
                         self.politics.report_facts)
        self.resources = (Resources(scenario, self.stores, self.nodes, owners)
                          if 'mines' in scenario or 'mana_sources' in scenario else None)
        self.production = Production(self, scenario)
        if self.council is not None:
            self.council.energy = self.resources
            for actor, actions in self.council.actions.items():
                for action in actions:
                    require(not action.mana or self.resources is not None
                            and action.mana.keys() <= self.resources.known_mana(actor).keys(),
                            f'{action.id}: нет полномочий на источник маны')
        self.world = (World(scenario, self.council, self.nodes, self.resources, self.stores)
                      if {'crises', 'personalities', 'elite_kits'} & scenario.keys() else None)
        require(self.world is not None or not (scenario.get('crisis_orders') or scenario.get('kit_orders')), 'Нет объявленных кризисов или комплектов')
        if self.council is not None:
            for actor, actions in self.council.actions.items():
                for action in actions:
                    personal = self.world.personalities.get(actor) if self.world is not None else None
                    require(action.ability is None or personal is not None and action.ability in personal.capabilities,
                            f'{action.id}: способность недоступна')
                    require(action.incident is None or self.world is not None and action.incident in self.world.crises,
                            f'{action.id}: неизвестный сигнал')
        self.turn = 0
        self.closed: set[str] = set()
        self.messages = MessageQueue()
        self.current: list[dict] = []
        self.executing_order: str | None = None
        self.journal: list[dict] = []
        self.reservations: dict[str, Reservation] = {}
        self.evacuations: dict[str, Evacuation] = {}
        self.initial_money = sum(self.wallets.values())
        self.consumed_supply: dict[str, int] = {}
        self.initial_supply = self.supply_totals()
        self.initial_inventory = self.inventory_totals()

    def validate(self) -> None:
        require(isinstance(self.nodes, list) and all(isinstance(node, str) and node for node in self.nodes)
                and len(self.nodes) == len(set(self.nodes)), 'nodes: ожидается список уникальных узлов')
        for owner, funds in self.wallets.items():
            require(integer(funds), f'{owner}: нужен неотрицательный целый остаток казны')
        require(isinstance(self.credit_limits, dict) and (self.version == 2 or not self.credit_limits)
                and all(owner in self.wallets and integer(limit) for owner, limit in self.credit_limits.items()),
                'credit_limits: требуются известные владельцы и неотрицательные лимиты для версии 2')
        for key, edge in self.edges.items():
            require(isinstance(edge.nodes, list) and len(edge.nodes) == 2
                    and all(node in self.nodes for node in edge.nodes)
                    and edge.nodes[0] != edge.nodes[1] and integer(edge.cost, 1),
                    f'{key}: нужны два разных узла и положительная стоимость ребра')
        for key, route in self.routes.items():
            require(isinstance(route.edges, list) and bool(route.edges)
                    and all(edge in self.edges for edge in route.edges)
                    and route.authority in self.wallets and integer(route.toll)
                    and (route.grant_delay is None or integer(route.grant_delay, 1))
                    and (route.duration is None or integer(route.duration, 1))
                    and (route.reply_delay is None or integer(route.reply_delay))
                    and (route.authorized is None or isinstance(route.authorized, list)
                         and all(owner in self.wallets for owner in route.authorized)),
                    f'{key}: проверьте рёбра, власть, цену и сроки пропуска')
        for key, store in self.stores.items():
            require(store.node in self.nodes and store.owner in self.wallets
                    and isinstance(store.resource, str) and store.resource.strip()
                    and all(integer(number) for number in (store.grain, store.minimum, store.issue_per_turn))
                    and store.issued == store.missed == 0, f'{key}: проверьте исходный склад')
        for key, offer in self.offers.items():
            require(offer.source in self.stores and integer(offer.amount, 1)
                    and integer(offer.price) and integer(offer.payment_delay)
                    and (self.version == 2 or offer.payment_delay == 0)
                    and (offer.authorized is None or isinstance(offer.authorized, list)
                         and all(owner in self.wallets for owner in offer.authorized))
                    and isinstance(offer.buyer_priority, dict)
                    and all(owner in self.wallets and integer(priority)
                            for owner, priority in offer.buyer_priority.items()),
                    f'{key}: проверьте склад, цену и покупателей партии')
        for key, caravan in self.caravans.items():
            store = self.stores.get(caravan.destination)
            require(caravan.node in self.nodes and caravan.owner in self.wallets
                    and store is not None and caravan.owner == store.owner
                    and isinstance(caravan.supply_nodes, list)
                    and all(node in self.nodes for node in caravan.supply_nodes)
                    and isinstance(caravan.allowed_routes, list)
                    and all(route in self.routes for route in caravan.allowed_routes)
                    and isinstance(caravan.permits, dict)
                    and set(caravan.permits) <= set(caravan.allowed_routes)
                    and all(value is None or integer(value, 1) for value in caravan.permits.values())
                    and integer(caravan.reserve) and integer(caravan.speed)
                    and integer(caravan.priority) and integer(caravan.toll_limit) and not any(
                        (caravan.edge, caravan.heading, caravan.progress, caravan.cargo, caravan.blocked, caravan.pending,
                         caravan.offered_passes, caravan.observed_roads, caravan.denied_passes, caravan.suspended_routes,
                         caravan.help_since is not None, caravan.observed_permits, caravan.permit_issued, caravan.offer_issued)
                    ), f'{key}: проверьте владельца, склад, узел, разрешения и исходный резерв')
        for key, depot in self.depots.items():
            require(depot.owner in self.wallets and depot.node in self.nodes
                    and isinstance(depot.profile, str) and depot.profile
                    and isinstance(depot.authorized, list)
                    and all(isinstance(owner, str) and owner in self.wallets for owner in depot.authorized)
                    and integer(depot.stock) and integer(depot.price), f'{key}: проверьте склад обеспечения')
        for key, caravan in self.caravans.items():
            require(isinstance(caravan.aid_recipients, list)
                    and all(isinstance(owner, str) and owner in self.wallets for owner in caravan.aid_recipients)
                    and (caravan.evacuation_price is None or
                         self.version == 2 and integer(caravan.evacuation_price) and bool(caravan.aid_recipients))
                    and (self.version == 2 or not caravan.aid_recipients),
                    f'{key}: проверьте полномочия перевозчика помощи')
            if self.version == 2:
                require(not caravan.supply_nodes and integer(caravan.capacity, caravan.reserve)
                        and isinstance(caravan.profile, str) and caravan.profile,
                        f'{key}: в версии 2 укажите ёмкость, профиль и пустой supply_nodes')
        self.validate_events(self.events)
        self.validate_permit_events(self.permit_events)
        self.validate_destination_events(self.destination_events)

    def validate_events(self, events: list[RoadEvent]) -> None:
        scheduled = set()
        for event in events:
            require(integer(event.turn, 1) and event.edge in self.edges
                    and type(event.open) is bool and isinstance(event.notify, dict)
                    and all(key in self.caravans and integer(delay)
                            for key, delay in event.notify.items()),
                    f'Событие дороги на ходе {event.turn}: проверьте ребро и адресатов')
            occurrence = (event.turn, event.edge)
            require(occurrence not in scheduled, f'Повторное событие для ребра {event.edge} на ходе {event.turn}')
            scheduled.add(occurrence)

    def validate_permit_events(self, events: list[PermitEvent]) -> None:
        scheduled = set()
        for event in events:
            route = self.routes.get(event.route)
            caravan = self.caravans.get(event.caravan)
            occurrence = (event.turn, event.route, event.caravan)
            require(integer(event.turn, 1) and integer(event.notify_delay)
                    and type(event.active) is bool and route is not None and caravan is not None
                    and event.authority == route.authority and event.route in caravan.allowed_routes
                    and occurrence not in scheduled, 'Некорректное или повторное событие пропуска')
            scheduled.add(occurrence)

    def validate_destination_events(self, events: list[DestinationEvent]) -> None:
        scheduled = set()
        for event in events:
            caravan = self.caravans.get(event.caravan)
            store = self.stores.get(event.destination)
            occurrence = (event.turn, event.caravan)
            require(integer(event.turn, 1) and caravan is not None and store is not None
                    and event.authority == caravan.owner == store.owner
                    and store.resource == self.stores[caravan.destination].resource and occurrence not in scheduled,
                    'Некорректный или повторный приказ о складе назначения')
            scheduled.add(occurrence)

    def validate_splits(self, records: list[Split], saved_formations=()) -> None:
        require(not records or self.council is not None, 'Раскол требует акторов версии 2')
        actors = self.scenario.get('actors', {})
        seen_turns = set()
        successors = set()
        for split in records:
            require(integer(split.turn, 1) and isinstance(split.actor, str) and split.actor
                    and isinstance(split.person, str) and split.person
                    and isinstance(split.reason, str) and split.reason
                    and isinstance(split.successors, list) and bool(split.successors)
                    and (split.turn, split.actor) not in seen_turns,
                    'Некорректный раскол актора')
            seen_turns.add((split.turn, split.actor))
            for successor in split.successors:
                require(isinstance(successor.id, str) and successor.id
                        and successor.id not in actors and successor.id not in successors
                        and successor.id != split.actor
                        and successor.provenance in ('canon', 'hypothesis', 'example')
                        and all(isinstance(value, str) and value
                                for value in (successor.source, successor.motive))
                        and isinstance(successor.resources, dict)
                        and all(isinstance(key, str) and key and integer(amount)
                                for key, amount in successor.resources.items())
                        and isinstance(successor.goals, list) and isinstance(successor.actions, list)
                        and isinstance(successor.retain, dict) and isinstance(successor.dossier, dict)
                        and isinstance(successor.public_resources, list)
                        and (successor.relations is None or isinstance(successor.relations, dict))
                        and all(isinstance(key, str) for key in (*successor.units, *successor.posts)),
                        f'{successor.id}: некорректная запись преемника')
                successors.add(successor.id)
        parents = [split.actor for split in records]
        require(len(set(parents)) == len(parents) and not set(parents) & successors,
                'Раскол преемника другого раскола не поддерживается')
        units = {key for split in records for successor in split.successors for key in successor.units}
        posts = {key for split in records for successor in split.successors for key in successor.posts}
        formations = set(self.contacts.formations) if self.contacts is not None else set()
        require(units <= formations | set(saved_formations),
                'Раскол ссылается на неизвестное формирование')
        require(posts <= (set(self.contacts.posts) if self.contacts is not None else set()),
                'Раскол ссылается на неизвестный пост')

    def apply_split(self, split: Split, structural: bool = False) -> None:
        council = self.council
        require(split.actor in council.resources, f'{split.actor}: неизвестный актор раскола')
        formations = self.contacts.formations if self.contacts is not None else {}
        posts = self.contacts.posts if self.contacts is not None else {}
        if not structural:
            owned_units = [key for key, form in formations.items() if form.owner == split.actor]
            listed_units = [key for successor in split.successors for key in successor.units]
            require(sorted(listed_units) == sorted(owned_units),
                    f'{split.actor}: формирования распределены между преемниками не полностью')
            owned_posts = [key for key, post in posts.items() if post.owner == split.actor]
            listed_posts = [key for successor in split.successors for key in successor.posts]
            require(sorted(listed_posts) == sorted(owned_posts),
                    f'{split.actor}: посты распределены между преемниками не полностью')
        for successor in split.successors:
            require(all(key not in formations and structural and self.units is not None
                        or key in formations and formations[key].owner == split.actor
                        for key in successor.units),
                    f'{successor.id}: формирование вне полномочий раскола')
            require(structural or all(set(posts[key].roster) <= set(successor.units)
                                      for key in successor.posts),
                    f'{successor.id}: пост передаётся вместе со всеми его сменами')
        council.split(split.actor, split.successors, structural=structural)
        for successor in split.successors:
            for key in successor.units:
                if key not in formations:
                    continue
                formations[key] = replace(formations[key], owner=successor.id)
                if self.units is not None and key in self.units.origin:
                    self.units.origin[key] = successor.id
            for key in successor.posts:
                posts[key] = replace(posts[key], owner=successor.id)
        if self.world is not None:
            self.world.succeed(split.actor, [successor.id for successor in split.successors])
            if not structural:
                for successor in split.successors:
                    council.incidents[successor.id] = dict(council.incidents[split.actor])
        if structural:
            return
        council.cancel_projects(split.actor, self.note)
        if self.strategy.enabled:
            self.strategy.split_actor(split.actor, [successor.id for successor in split.successors])
        self.note('actor_split', split.actor, 'Актор разделён после утраты стратегической персоны',
                  person=split.person, reason=split.reason,
                  successors=[successor.id for successor in split.successors])
        for successor in split.successors:
            self.note('actor_split', successor.id, 'Актор образован расколом',
                      parent=split.actor, person=split.person)

    def add_events(self, document: dict) -> None:
        sources = {
            'events': (RoadEvent, self.events, self.validate_events),
            'permit_events': (PermitEvent, self.permit_events, self.validate_permit_events),
            'destination_events': (DestinationEvent, self.destination_events, self.validate_destination_events),
            'scale_events': (ScaleEvent, self.scales.events, self.scales.validate),
        }
        if self.council is not None:
            sources['actor_reports'] = (
                ActorReport, self.actor_reports,
                lambda rows: validate_reports(rows, self.council.resources, self.politics.report_facts),
            )
            sources['splits'] = (parse_split, self.splits,
                                 lambda rows: self.validate_splits(rows + self.politics.splits))
            sources['political_events'] = (PoliticalEvent, self.politics.events, self.politics.validate)
        if self.surveys is not None:
            sources['survey_results'] = (SurveyResult, self.surveys.results, self.surveys.validate)
        if self.units is not None:
            sources['unit_orders'] = (UnitOrder, self.units.orders, self.units.validate_orders)
        if self.contacts is not None:
            def validate_scenes(records):
                self.contacts.validate_resolutions(records, require, integer)
            sources['scene_resolutions'] = (SceneResolution, self.contacts.resolutions, validate_scenes)
        if self.world is not None:
            sources['crisis_orders'] = (Intervention, self.world.orders, self.world.validate_orders)
            sources['kit_orders'] = (KitOrder, self.world.kit_orders, self.world.validate_kits)
        require(bool(document) and set(document) <= sources.keys()
                and all(isinstance(value, list) for value in document.values()),
                f'Ожидаются массивы событий из списка: {sorted(sources)}')
        additions = {}
        for key, entries in document.items():
            model, current, validate = sources[key]
            new_events = [model(**entry) for entry in entries]
            require(all(integer(event.turn, self.turn + 1) for event in new_events),
                    'Новые события должны быть позже последнего сыгранного хода')
            validate(current + new_events)
            additions[key] = new_events
        for key, events in additions.items():
            current = sources[key][1]
            current.extend(events)
            serialize = {'political_events': PoliticalEvent.record, 'actor_reports': ActorReport.record,
                         'unit_orders': UnitOrder.record}.get(key, asdict)
            self.scenario[key] = [serialize(event) for event in current]

    def apply_permit_event(self, event: PermitEvent) -> None:
        pair = (event.caravan, event.route)
        if event.active:
            self.revoked.discard(pair)
        else:
            self.revoked.add(pair)
            self.last_revocation[pair] = event.turn

    def observe_permit(self, key: str, route: str, active: bool, observed: int) -> None:
        caravan = self.caravans[key]
        if observed < caravan.observed_permits.get(route, 0):
            self.note('report', key, f'Устаревшее сообщение о пропуске {route}', observed=observed)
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
        self.note('report', key, f'{route}: ' + ('можно запросить пропуск' if active else 'пропуск отозван'),
                  observed=observed)

    def note(self, kind: str, subject: str, text: str, **data: Any) -> None:
        if self.version == 2 and self.executing_order is not None:
            data.setdefault('order_id', self.executing_order)
        self.current.append({'kind': kind, 'subject': subject, 'text': text, **data})

    @property
    def queue(self) -> list[tuple]:
        return self.messages.entries

    def schedule(self, turn: int, kind: str, recipient: str, target: str, value: bool) -> None:
        self.messages.put(turn, kind, recipient, target, value, self.turn)

    def crossing_endpoint(self, caravan: Caravan) -> str:
        endpoints = self.edges[caravan.edge].nodes
        return endpoints[1 - endpoints.index(caravan.node)]

    def deliver(self) -> None:
        for event in self.destination_events:
            if event.turn != self.turn:
                continue
            caravan = self.caravans[event.caravan]
            if caravan.destination != event.destination:
                caravan.destination = event.destination
                if caravan.edge is not None:
                    caravan.heading = self.crossing_endpoint(caravan)
                if event.caravan in self.reservations:
                    self.cancel_booking(event.caravan, 'Владелец изменил склад назначения')
                self.note('destination', event.caravan, 'Владелец изменил склад назначения',
                          destination=event.destination)
        for event in self.events:
            if event.turn != self.turn:
                continue
            if event.open:
                self.closed.discard(event.edge)
            else:
                self.closed.add(event.edge)
            status = 'открыта' if event.open else 'закрыта'
            self.note('world', event.edge, f'Дорога {status}')
            for key, delay in sorted(event.notify.items()):
                self.schedule(self.turn + delay, 'road', key, event.edge, event.open)
        for event in self.permit_events:
            if event.turn == self.turn:
                self.apply_permit_event(event)
                self.note('permit_policy', event.authority, 'Изменён допуск на маршрут',
                          route=event.route, caravan=event.caravan, granted=event.active)
                self.schedule(self.turn + event.notify_delay, 'permit_policy',
                              event.caravan, event.route, event.active)
        for _, _, kind, key, target, value, observed in self.messages.ready(self.turn):
            caravan = self.caravans[key]
            if kind == 'road':
                self.observe_road(key, caravan, target, value, observed)
            elif kind == 'permit_policy':
                self.observe_permit(key, target, value, observed)
            elif kind == 'permit_request' and caravan.pending == target:
                route = self.routes[target]
                self.note('permit_request', route.authority, f'Получен запрос на {target}', caravan=key)
                if route.reply_delay is None:
                    self.schedule(self.turn + 1, 'permit_timeout', key, target, False)
                    continue
                approved = (key, target) not in self.revoked and (
                    route.authorized is None or caravan.owner in route.authorized)
                self.note('permit_decision', route.authority, 'Запрос рассмотрен',
                          approved=approved, caravan=key, route=target)
                self.schedule(self.turn + route.reply_delay, 'permit', key, target, approved)
            elif (kind in ('permit', 'permit_timeout') and caravan.pending == target
                  and observed >= caravan.observed_permits.get(target, 0)):
                self.receive_permit_reply(key, caravan, target, kind, value, observed)

    def receive_permit_reply(
        self, key: str, caravan: Caravan, target: str, kind: str, approved: bool, observed: int,
    ) -> None:
        caravan.pending = None
        if approved:
            self.note('report', key, f'Доставлено предложение на пропуск {target}')
            caravan.offered_passes.append(target)
            caravan.offer_issued[target] = observed
        else:
            text = 'Ответ на запрос не получен' if kind == 'permit_timeout' else 'В разрешении отказано'
            self.note('report', key, f'{text}: {target}')
            caravan.denied_passes.append(target)

    def observe_road(
        self, key: str, caravan: Caravan, edge: str, open_now: bool, observed: int, *, direct: bool = False,
    ) -> None:
        previous = caravan.observed_roads.get(edge, 0)
        if observed < previous:
            self.note('report', key, f'Устаревшее сообщение о дороге {edge}', observed=observed)
            return
        if not direct and observed == previous and open_now == (edge in caravan.blocked):
            self.note('report', key, f'Противоречивое сообщение о дороге {edge}', observed=observed)
            return
        caravan.observed_roads[edge] = observed
        if open_now and edge in caravan.blocked:
            caravan.blocked.remove(edge)
        elif not open_now and edge not in caravan.blocked:
            caravan.blocked.append(edge)
        status = 'открыта' if open_now else 'закрыта'
        self.note('report', key, f'Дорога {edge} {status}', observed=observed)

    def valid_permits(self, caravan: Caravan, turn: int) -> set[str]:
        return {key for key, until in caravan.permits.items() if until is None or until >= turn}

    def treaty_permits(self, caravan: Caravan, *, known: bool) -> dict[str, int]:
        if self.council is None:
            return {}
        return {route: expires for route, expires in self.council.transit_until(caravan.owner, known=known).items()
                if route in caravan.allowed_routes and (not known or route not in caravan.suspended_routes)}

    def supply_totals(self) -> dict[str, int]:
        totals = dict(self.consumed_supply)
        for depot in self.depots.values():
            totals[depot.profile] = totals.get(depot.profile, 0) + depot.stock
        if self.version == 2:
            for caravan in self.caravans.values():
                totals[caravan.profile] = totals.get(caravan.profile, 0) + caravan.reserve
        if self.units is not None:
            for unit in self.units.units.values():
                totals[unit.profile] = totals.get(unit.profile, 0) + unit.reserve
        return totals

    def depot_stock(self, key: str, *, known: bool) -> int:
        return self.reported_depots.get(key, 0) if known and self.market_delay else self.depots[key].stock

    def supply_price(self, caravan: Caravan, key: str, *, known: bool) -> int | None:
        depot = self.depots[key]
        if self.depot_stock(key, known=known) == 0 or depot.profile != caravan.profile:
            return None
        if depot.owner == caravan.owner:
            return 0
        if caravan.owner in depot.authorized and depot.price <= self.available_funds(caravan.owner):
            return depot.price
        return None

    def available_depots(self, caravan: Caravan, *, known: bool = False) -> list[tuple[int, str]]:
        if caravan.edge is not None:
            return []
        available = []
        for key, depot in self.depots.items():
            price = self.supply_price(caravan, key, known=known)
            if depot.node == caravan.node and price is not None:
                available.append((price, key))
        return sorted(available)

    def issue_supply(self, key: str, caravan: Caravan, *, refill: bool) -> bool:
        for price, depot_id in self.available_depots(caravan):
            depot = self.depots[depot_id]
            if refill and (depot.stock < 2 or caravan.reserve == caravan.capacity):
                continue
            amount = 2 if refill else 1
            if price * amount > self.available_funds(caravan.owner):
                continue
            depot.stock -= amount
            if price:
                self.wallets[caravan.owner] -= price * amount
                self.wallets[depot.owner] += price * amount
            if refill:
                caravan.reserve += 1
            self.consumed_supply[caravan.profile] = self.consumed_supply.get(caravan.profile, 0) + 1
            self.note('supply', key, 'Получено обеспечение', amount=amount, refill=refill)
            return True
        return False

    def paths(
        self, caravan: Caravan, start: str, destination: str, *, turn: int,
        reserve: int, proposed: tuple[str, int | None] | None = None, required_edge: str | None = None,
        upkeep_cost: int = 1,
    ) -> Iterator[Journey]:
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
            for edge in self.routes[key].edges:
                if edge not in caravan.blocked:
                    allowed.setdefault(edge, []).append(until)

        yield from known_paths(caravan, self.edges, allowed, start, destination, turn,
                               reserve, required_edge, upkeep_cost)

    def path(
        self, caravan: Caravan, destination: str, *, delay: int = 0,
        proposed: str | None = None, required_edge: str | None = None,
        terminal_cost: int = 0,
    ) -> Journey | None:
        waiting = delay if caravan.node not in caravan.supply_nodes else 0
        if waiting + terminal_cost > caravan.reserve:
            return None
        return next(self.paths(
            caravan, caravan.node, destination, turn=self.turn + delay,
            reserve=caravan.reserve - waiting - terminal_cost,
            proposed=self.proposed_permit(proposed, self.turn + delay), required_edge=required_edge,
        ), None)

    def plan(self, key: str, caravan: Caravan) -> Order:
        store = self.stores[caravan.destination]
        if caravan.edge and caravan.heading:
            endpoint = self.crossing_endpoint(caravan)
            crossing = self.path(caravan, caravan.heading, required_edge=caravan.edge)
            if crossing is not None:
                return Order('move', 'продолжить начатый переход', caravan.heading, crossing.edges)
            crossing = self.path(caravan, endpoint, required_edge=caravan.edge)
            if crossing is not None:
                return Order('move', 'закончить текущее ребро и пересмотреть путь', endpoint, crossing.edges)
            return Order('stop', 'начатый переход больше нельзя безопасно завершить')
        if key in self.reservations:
            return self.plan_reserved(caravan, store, self.reservations[key])
        if (self.version == 2 and caravan.reserve < caravan.capacity
                and any(self.depot_stock(key, known=True) >= 2 and 2 * price <= self.available_funds(caravan.owner)
                        for price, key in self.available_depots(caravan, known=True))):
            return Order('refill', 'пополнить резерв из доступного склада')
        if caravan.cargo:
            if caravan.node == store.node:
                if caravan.reserve or caravan.node in caravan.supply_nodes:
                    return Order('unload', 'сдать доставленную партию на склад')
                return self.seek_safety(caravan)
            delivery = self.path(
                caravan, store.node, terminal_cost=int(store.node not in caravan.supply_nodes),
            )
            if delivery is not None:
                return Order('move', 'продолжить поставку по доступному маршруту', store.node, delivery.edges)
            return self.plan_permit(caravan, store.node)
        order = self.plan_purchase(caravan, store)
        if order is not None:
            return order
        if caravan.node not in caravan.supply_nodes:
            return self.seek_safety(caravan)
        probe = self.plan_probe(caravan)
        return probe or Order('wait', 'нет необходимости в рейсе или выполнимой поставки')

    def travel_turns(self, caravan: Caravan, journey: Journey) -> int:
        return (journey.cost + caravan.speed - 1) // caravan.speed if journey.cost else 0

    def proposed_permit(self, key: str | None, turn: int) -> tuple[str, int | None] | None:
        if key is None:
            return None
        duration = self.routes[key].duration
        return key, None if duration is None else turn + duration - 1

    def permit_options(self, caravan: Caravan) -> Iterator[tuple[str, int, str]]:
        for key in sorted(set(caravan.allowed_routes) - self.valid_permits(caravan, self.turn)):
            route = self.routes[key]
            if route.toll > min(caravan.toll_limit, self.available_funds(caravan.owner)):
                continue
            if key in caravan.offered_passes:
                yield key, 0, 'buy_permit'
            elif (caravan.pending is None and key not in caravan.denied_passes
                  and route.grant_delay is not None):
                yield key, route.grant_delay + (route.reply_delay or 0), 'request'

    def expected_deliveries(self, caravan: Caravan, store: Store) -> dict[int, int]:
        deliveries: dict[int, int] = {}
        for key, other in self.caravans.items():
            if other is caravan or other.destination != caravan.destination:
                continue
            if key in self.reservations:
                booking = self.reservations[key]
                delivery_turn = max(booking.arrival, self.turn + 1)
                deliveries[delivery_turn] = deliveries.get(delivery_turn, 0) + self.offers[booking.offer].amount
            if not other.cargo:
                continue
            route = self.path(other, store.node, required_edge=other.edge,
                              terminal_cost=int(store.node not in other.supply_nodes))
            if route is not None:
                delivery_turn = self.turn + self.travel_turns(other, route)
                deliveries[delivery_turn] = deliveries.get(delivery_turn, 0) + other.cargo
        return deliveries

    def needs_delivery(self, destination: str, arrival: int, shipments: dict[int, int]) -> bool:
        store = self.stores[destination]
        grain = store.grain
        demand = store.issue_per_turn + self.depot_supply.requested(destination)
        next_issue = self.turn
        for turn, cargo in sorted(shipments.items()):
            if turn > arrival:
                break
            grain = max(0, grain - demand * (turn - next_issue)) + cargo
            next_issue = turn
        return grain - demand * (arrival - next_issue + 1) < store.minimum

    def deferred_pass(
        self, caravan: Caravan, source: Store, store: Store, turn: int, reserve: int, funds: int,
    ) -> Iterator[tuple[int, int]]:
        for permit, delay, _ in self.permit_options(caravan):
            toll = self.routes[permit].toll
            if toll > funds:
                continue
            accepted = turn + delay
            wait = (delay + 1) if source.node not in caravan.supply_nodes else 0
            remaining = reserve - wait
            if remaining < 0:
                continue
            returning = next(self.paths(
                caravan, source.node, store.node, turn=accepted + 2, reserve=remaining,
                proposed=self.proposed_permit(permit, accepted),
            ), None)
            if returning is not None:
                yield accepted + 2 + self.travel_turns(caravan, returning), toll

    def announce_market(self) -> None:
        listings = {
            key: self.stores[offer.source].grain - self.stores[offer.source].minimum
            - self.reserved_stock(offer.source) >= offer.amount
            for key, offer in self.offers.items()
        }
        depots = {key: depot.stock for key, depot in self.depots.items()}
        self.market_bulletins.put(self.turn + self.market_delay, listings, depots)
        for _, _, bulletin, levels in self.market_bulletins.ready(self.turn):
            self.market = bulletin
            self.reported_depots = levels

    def plan_purchase(self, caravan: Caravan, store: Store) -> Order | None:
        shipments = self.expected_deliveries(caravan, store)
        options = [(None, 0, 'load'), *self.permit_options(caravan)]
        choices = []
        for permit, delay, action in options:
            departure = self.turn + delay
            toll = self.routes[permit].toll if permit is not None else 0
            proposed = self.proposed_permit(permit, departure)
            waiting = delay if caravan.node not in caravan.supply_nodes else 0
            for key, offer in self.offers.items():
                source = self.stores[offer.source]
                if (source.resource != store.resource or source.owner == caravan.owner or not offer.permits(caravan.owner)
                        or not self.can_buy(caravan.owner, offer, toll=toll)
                        or not self.market.get(key, False)):
                    continue
                load = int(source.node not in caravan.supply_nodes)
                unload = int(store.node not in caravan.supply_nodes)
                for outward in self.paths(
                    caravan, caravan.node, source.node, turn=departure,
                    reserve=caravan.reserve - waiting, proposed=proposed,
                ):
                    travel_turns = self.travel_turns(caravan, outward)
                    if permit is not None and not outward.edges:
                        travel_turns = 1  # Accept the pass before committing to loading.
                    load_turn = departure + travel_turns
                    reserve = caravan.reserve - waiting - outward.reserve - load
                    if permit is not None and not outward.edges:
                        reserve -= load
                    if reserve < unload:
                        continue
                    returning = next(self.paths(
                        caravan, source.node, store.node, turn=load_turn + 1,
                        reserve=reserve - unload, proposed=proposed,
                    ), None)
                    if returning is not None:
                        arrival = load_turn + 1 + self.travel_turns(caravan, returning)
                        choices.append((arrival, offer.price + toll, -offer.amount, bool(permit),
                                        key, permit or '', action, outward.edges, load_turn, False))
                    elif permit is None and outward.edges:
                        funds = self.available_funds(caravan.owner) - (0 if offer.payment_delay else offer.price)
                        for arrival, relay_toll in self.deferred_pass(
                            caravan, source, store, load_turn, reserve - unload, funds,
                        ):
                            choices.append((arrival, offer.price + relay_toll, -offer.amount, True,
                                            key, '', action, outward.edges, load_turn, True))
        if not choices:
            return None
        arrival, _, _, _, key, permit, action, itinerary, load_turn, deferred = min(choices)
        for turn, amount in self.production.arrivals(caravan.destination, self.turn + 1, arrival):
            shipments[turn] = shipments.get(turn, 0) + amount
        if not self.needs_delivery(caravan.destination, arrival, shipments):
            return None
        source = self.stores[self.offers[key].source]
        if permit:
            return self.permit_order(action, permit, source.node, itinerary)
        if itinerary:
            if self.version == 2 and not deferred:
                return Order('book', 'согласовать и зарезервировать партию перед поездкой',
                             key, itinerary, source.node, load_turn, arrival)
            return Order('move', 'ехать к объявленному поставщику', source.node, itinerary)
        return Order('load', 'прогноз выдачи ниже минимума, есть доступная партия и пропуск', key)

    def available_funds(self, owner: str, except_key: str | None = None) -> int:
        held = sum(self.offers[booking.offer].price for key, booking in self.reservations.items()
                   if key != except_key and self.caravans[key].owner == owner
                   and not self.offers[booking.offer].payment_delay)
        fares = sum(ride.price for ride in self.evacuations.values()
                    if self.caravans[ride.passenger].owner == owner)
        return self.wallets[owner] - held - fares

    def available_credit(self, owner: str, except_key: str | None = None) -> int:
        committed = sum(self.offers[booking.offer].price for key, booking in self.reservations.items()
                        if key != except_key and self.caravans[key].owner == owner
                        and self.offers[booking.offer].payment_delay)
        outstanding = sum(debt.principal for debt in self.debts.values() if debt.debtor == owner)
        return self.credit_limits.get(owner, 0) - outstanding - committed

    def can_buy(self, owner: str, offer: Offer, *, toll: int = 0, except_key: str | None = None) -> bool:
        cash = self.available_funds(owner, except_key)
        if offer.payment_delay:
            return cash >= toll and self.available_credit(owner, except_key) >= offer.price
        return cash >= toll + offer.price

    def service_debts(self) -> None:
        for key, debt in sorted(self.debts.items(), key=lambda entry: (entry[1].due, entry[0])):
            if debt.due > self.turn:
                continue
            if self.available_funds(debt.debtor) < debt.principal:
                if debt.due == self.turn:
                    self.note('debt_overdue', debt.debtor, 'К сроку оплаты не хватает свободных средств',
                              debt=key, creditor=debt.creditor, amount=debt.principal)
                continue
            self.wallets[debt.debtor] -= debt.principal
            self.wallets[debt.creditor] += debt.principal
            del self.debts[key]
            self.note('debt_paid', debt.debtor, 'Долг погашен',
                      debt=key, creditor=debt.creditor, amount=debt.principal)

    def reserved_stock(self, store: str, except_key: str | None = None) -> int:
        return sum(self.offers[booking.offer].amount for key, booking in self.reservations.items()
                   if key != except_key and self.offers[booking.offer].source == store)

    def plan_reserved(self, caravan: Caravan, store: Store, booking: Reservation) -> Order:
        source = self.stores[self.offers[booking.offer].source]
        for outward in self.paths(caravan, caravan.node, source.node, turn=self.turn, reserve=caravan.reserve):
            load_turn = self.turn + self.travel_turns(caravan, outward)
            reserve = caravan.reserve - outward.reserve - 1
            if load_turn > booking.expires or reserve < 1:
                continue
            returning = next(self.paths(caravan, source.node, store.node, turn=load_turn + 1,
                                        reserve=reserve - 1), None)
            if returning is None:
                continue
            if outward.edges:
                return Order('move', 'продолжить поездку за зарезервированной партией', source.node, outward.edges)
            return Order('load', 'принять зарезервированную партию', booking.offer)
        return Order('cancel_booking', 'маршрут или резерв больше не позволяют принять и доставить партию')

    def book_trade(self, key: str, caravan: Caravan, order: Order) -> bool:
        offer = self.offers[order.target]
        source = self.stores[offer.source]
        if (source.resource != self.stores[caravan.destination].resource
                or key in self.reservations or caravan.cargo or caravan.edge is not None
                or source.owner == caravan.owner or not offer.permits(caravan.owner)
                or source.grain - source.minimum - self.reserved_stock(offer.source) < offer.amount
                or not self.can_buy(caravan.owner, offer)):
            self.note('blocked', key, 'Зарезервировать партию или оплату уже нельзя')
            return False
        self.reservations[key] = Reservation(order.target, order.load_turn + 1, order.arrival, self.turn)
        self.note('booking', key, 'Товар и сумма оплаты зарезервированы',
                  offer=order.target, amount=offer.amount, price=offer.price, expires=order.load_turn + 1)
        self.travel(key, caravan, order.itinerary, order.movement_target)
        return True

    def cancel_booking(self, key: str, reason: str) -> None:
        booking = self.reservations.pop(key)
        self.note('booking_cancelled', key, reason, offer=booking.offer)

    def permit_order(self, action: str, key: str, destination: str, itinerary: tuple[str, ...]) -> Order:
        reason = 'подтвердить пропуск' if action == 'buy_permit' else 'запросить разрешение'
        return Order(action, f'{reason}: {key}', key, itinerary, destination)

    def plan_permit(self, caravan: Caravan, destination: str) -> Order:
        choices = []
        for key, delay, action in self.permit_options(caravan):
            journey = self.path(
                caravan, destination, delay=delay, proposed=key,
                terminal_cost=int(destination not in caravan.supply_nodes),
            )
            if journey is not None:
                choices.append((journey.cost + delay * caravan.speed, self.routes[key].toll,
                                action, key, journey.edges))
        if choices:
            _, _, action, key, itinerary = min(choices)
            return self.permit_order(action, key, destination, itinerary)
        return self.seek_safety(caravan)

    def plan_probe(self, caravan: Caravan) -> Order | None:
        candidates = [
            edge for edge in caravan.blocked
            if caravan.node in self.edges[edge].nodes
            and self.turn - caravan.observed_roads[edge] >= 2
        ]
        if candidates:
            edge = min(candidates, key=lambda key: (caravan.observed_roads[key], key))
            return Order('probe', 'перепроверить ближайшую закрытую дорогу', edge)
        return None

    def supply_points(self, caravan: Caravan, *, known: bool = True) -> set[str]:
        return set(caravan.supply_nodes) | {
            depot.node for key, depot in self.depots.items()
            if self.supply_price(caravan, key, known=known) is not None
        }

    def reserve_to_supply(self, caravan: Caravan, node: str, turn: int, reserve: int, *, known: bool = True) -> int | None:
        return min(
            (journey.reserve for destination in self.supply_points(caravan, known=known)
             for journey in self.paths(caravan, node, destination, turn=turn, reserve=reserve)),
            default=None,
        )

    def evacuation_destination(
        self, donor: Caravan, recipient: Caravan, turn: int, reserve: int, *, known: bool = True,
    ) -> str | None:
        price = donor.evacuation_price
        if (price is None or donor.owner == recipient.owner or recipient.speed == 0
                or price > self.available_funds(recipient.owner) or reserve < 2):
            return None
        routes = []
        safe = self.supply_points(donor, known=known) & self.supply_points(recipient, known=known)
        for node in safe - {recipient.node}:
            trip = next(self.paths(donor, recipient.node, node, turn=turn, reserve=reserve - 2,
                                   upkeep_cost=2), None)
            if trip is not None:
                routes.append((trip.cost, trip.reserve, node))
        return min(routes)[-1] if routes else None

    def close_evacuation(self, key: str, *, arrived: bool) -> None:
        ride = self.evacuations.pop(key)
        donor, recipient = self.caravans[key], self.caravans[ride.passenger]
        if arrived:
            self.wallets[recipient.owner] -= ride.price
            self.wallets[donor.owner] += ride.price
        self.note('evacuation', key, 'Перевозка завершена' if arrived else 'Перевозка прервана, плата освобождена',
                  passenger=ride.passenger, node=donor.node, paid=ride.price if arrived else 0)

    def plan_evacuation(self, key: str) -> Order:
        donor = self.caravans[key]
        ride = self.evacuations[key]
        trip = next(self.paths(donor, donor.node, ride.haven, turn=self.turn, reserve=donor.reserve,
                               required_edge=donor.edge, upkeep_cost=2), None)
        if trip is None:
            return Order('abort_ride', 'прервать перевозку: путь больше не обеспечен')
        return Order('carry', 'везти пассажира к снабжению', ride.haven, trip.edges)

    def board(self, key: str, order: Order) -> bool:
        donor, recipient = self.caravans[key], self.caravans[order.target]
        haven = self.evacuation_destination(donor, recipient, self.turn + 1, donor.reserve, known=False)
        if (haven is None or donor.node != recipient.node or donor.edge is not None or recipient.edge is not None
                or order.target in self.reservations):
            self.note('blocked', key, 'Посадка или оплата недоступна')
            return False
        self.evacuations[key] = Evacuation(order.target, haven, donor.evacuation_price)
        recipient.help_since = None
        self.note('evacuation', key, 'Пассажир принят, плата зарезервирована',
                  passenger=order.target, haven=haven, reserve=donor.evacuation_price)
        return True

    def sync_evacuation(self) -> None:
        for key, ride in list(self.evacuations.items()):
            donor, recipient = self.caravans[key], self.caravans[ride.passenger]
            recipient.node = donor.node
            if donor.edge is None and donor.node == ride.haven:
                supplied = donor.node in (self.supply_points(donor, known=False)
                                         & self.supply_points(recipient, known=False))
                self.close_evacuation(key, arrived=supplied)

    def dispatch_aid(self, orders: dict[str, Order]) -> None:
        requests = sorted(
            (caravan.help_since, -caravan.priority, key)
            for key, caravan in self.caravans.items()
            if caravan.help_since is not None and orders[key].action == 'help'
        )
        assigned: set[str] = set()
        for donor_id in sorted(orders, key=lambda key: (-self.caravans[key].priority, key)):
            donor = self.caravans[donor_id]
            if not donor.aid_recipients or donor.edge is not None or donor.cargo:
                continue
            if orders[donor_id].action not in ('wait', 'probe', 'refill', 'retreat'):
                continue
            for _, _, recipient_id in requests:
                recipient = self.caravans[recipient_id]
                if (recipient_id in assigned or recipient_id == donor_id
                        or recipient.owner not in donor.aid_recipients or recipient.profile != donor.profile):
                    continue
                route = self.path(donor, recipient.node, terminal_cost=2)
                if route is None:
                    continue
                arrival = self.turn + self.travel_turns(donor, route)
                # The carrier must cover a delivery turn at the site, then return under its own power.
                spare = donor.reserve - route.reserve - 1
                retreat = self.reserve_to_supply(donor, recipient.node, arrival + 1, spare - 1)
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
        for donor_id, order in orders.items():
            if order.action != 'aid':
                continue
            donor, recipient = self.caravans[donor_id], self.caravans[order.target]
            if donor.node != recipient.node or donor.edge is not None or recipient.edge is not None:
                continue
            retreat = self.reserve_to_supply(donor, donor.node, self.turn + 1, donor.reserve - 1, known=False)
            if retreat is None:
                self.note('blocked', donor_id, 'Передача отложена: нет резерва для возврата')
                continue
            amount = min(recipient.capacity - recipient.reserve, donor.reserve - retreat)
            if amount <= 0:
                continue
            donor.reserve -= amount
            recipient.reserve += amount
            recipient.help_since = None
            self.note('aid', donor_id, 'Передано профильное обеспечение',
                      recipient=order.target, amount=amount, node=donor.node)

    def seek_safety(self, caravan: Caravan) -> Order:
        probe = self.plan_probe(caravan)
        if caravan.node in caravan.supply_nodes:
            return probe or Order('wait', 'на снабжающем узле: нет выполнимого пути поставки')
        routes = []
        safe_nodes = self.supply_points(caravan)
        if caravan.node in safe_nodes:
            return probe or Order('wait', 'местный склад доступен, рейс отложен')
        for node in safe_nodes:
            journey = self.path(caravan, node)
            if journey is not None:
                routes.append((journey.cost, journey.reserve, node, journey.edges))
        if routes:
            _, _, node, itinerary = min(routes)
            return Order('retreat', 'отойти к доступному снабжению', node, itinerary)
        return Order('help', 'нет достижимого снабжения: требуется помощь или перевозка')

    def purchase(self, key: str, caravan: Caravan, offer_key: str) -> bool:
        offer = self.offers[offer_key]
        source = self.stores[offer.source]
        booking = self.reservations.get(key)
        keep = source.minimum if booking is None else 0
        if (source.resource != self.stores[caravan.destination].resource
                or caravan.node != source.node or caravan.edge is not None or caravan.cargo
                or source.owner == caravan.owner or not offer.permits(caravan.owner)
                or booking is not None and (booking.offer != offer_key or self.turn > booking.expires)
                or source.grain - keep - self.reserved_stock(offer.source, key) < offer.amount
                or not self.can_buy(caravan.owner, offer, except_key=key)):
            self.note('blocked', key, 'Партия, средства или право покупки недоступны')
            return False
        self.reservations.pop(key, None)
        source.grain -= offer.amount
        caravan.cargo = offer.amount
        label = 'зерно' if source.resource == 'grain' else source.resource
        details = {'resource': source.resource} if source.resource != 'grain' else {}
        if offer.payment_delay and offer.price:
            debt = Debt(caravan.owner, source.owner, offer.price, self.turn + offer.payment_delay)
            debt_id = f'{self.turn}:{key}'
            self.debts[debt_id] = debt
            self.note('debt_created', caravan.owner, 'Открыт долг за принятую партию',
                      debt=debt_id, **asdict(debt))
            self.note('load', key, f'Принято {label}: {offer.amount}, срок оплаты: {debt.due}',
                      amount=offer.amount, price=offer.price, debt=debt_id, **details)
        else:
            self.wallets[caravan.owner] -= offer.price
            self.wallets[source.owner] += offer.price
            self.note('load', key, f'Принято {label}: {offer.amount}, уплачено: {offer.price}',
                      amount=offer.amount, price=offer.price, **details)
        return True

    def stop_crossing(self, caravan: Caravan) -> None:
        caravan.edge, caravan.heading, caravan.progress = None, None, 0

    def road_hazard(self, edge: str) -> str | None:
        return self.world.road_hazard(edge) if self.world is not None else None

    def road_blockade(self, edge: str, owner: str) -> str | None:
        return self.units.sieges.blockade(edge, owner) if self.units is not None else None

    def travel(self, key: str, caravan: Caravan, itinerary: tuple[str, ...], destination: str) -> None:
        points = caravan.speed
        for planned_edge in itinerary:
            if not points or not caravan.reserve:
                break
            if caravan.edge is None:
                caravan.edge = planned_edge
                caravan.heading = destination
            edge_id = caravan.edge
            hazard = self.road_hazard(edge_id)
            blockade = self.road_blockade(edge_id, caravan.owner)
            if edge_id in self.closed or hazard is not None or blockade is not None:
                self.observe_road(key, caravan, edge_id, False, self.turn, direct=True)
                self.stop_crossing(caravan)
                self.note('blocked', key, f'На месте обнаружено закрытие ребра {edge_id}',
                          **({'crisis': hazard} if hazard is not None else {}),
                          **({'siege': blockade} if blockade is not None else {}))
                return
            edge = self.edges[edge_id]
            other = edge.nodes[1 - edge.nodes.index(caravan.node)]
            if self.scales.focus.get(other) == 'pf2e':
                self.note('scale_pending', other, 'Переход ждёт разрешения детальной сцены', caravan=key)
                if caravan.progress == 0:
                    self.stop_crossing(caravan)
                return
            used = min(points, edge.cost - caravan.progress)
            last_turn = self.turn + (caravan.speed - points + edge.cost - caravan.progress - 1) // caravan.speed
            passes = {route for route in self.valid_permits(caravan, last_turn)
                      if edge_id in self.routes[route].edges}
            personal_access = any(
                caravan.permit_issued.get(route, 0) > self.last_revocation.get((key, route), -1)
                for route in passes
            )
            treaty_access = any(
                expiry >= last_turn and edge_id in self.routes[route].edges and (key, route) not in self.revoked
                for route, expiry in self.treaty_permits(caravan, known=False).items()
            )
            if not personal_access and not treaty_access:
                for route in self.treaty_permits(caravan, known=True):
                    if edge_id in self.routes[route].edges and (key, route) in self.revoked:
                        self.observe_permit(key, route, False, self.last_revocation[(key, route)])
                for route in sorted(passes):
                    revoked_at = self.last_revocation.get((key, route))
                    if revoked_at is not None:
                        self.observe_permit(key, route, False, revoked_at)
                        caravan.permits.pop(route, None)
                        caravan.permit_issued.pop(route, None)
                self.stop_crossing(caravan)
                self.note('blocked', key, f'На {edge_id} нет действующего пропуска до конца перехода')
                return
            caravan.progress += used
            points -= used
            if caravan.progress == edge.cost:
                caravan.node = edge.nodes[1 - edge.nodes.index(caravan.node)]
                self.stop_crossing(caravan)
                self.note('move', key, f'Прибыл в узел {caravan.node}', node=caravan.node)
            else:
                self.note('progress', key, f'Переход {edge_id}: {caravan.progress}/{edge.cost}',
                          edge=edge_id, progress=caravan.progress)

    def execute(self, key: str, order: Order) -> bool:
        caravan = self.caravans[key]
        if order.action == 'stop':
            self.stop_crossing(caravan)
            self.note('blocked', key, 'Начатый переход отменён, его прогресс утрачен')
        self.note('order', key, order.detail, action=order.action, target=order.target)
        if order.action == 'load':
            return self.purchase(key, caravan, order.target)
        elif order.action == 'book':
            return self.book_trade(key, caravan, order)
        elif order.action == 'cancel_booking':
            self.cancel_booking(key, order.detail)
        elif order.action == 'board':
            return self.board(key, order)
        elif order.action == 'carry':
            self.travel(key, caravan, order.itinerary, order.target)
        elif order.action == 'abort_ride':
            self.stop_crossing(caravan)
            self.close_evacuation(key, arrived=False)
        elif order.action == 'unload':
            store = self.stores[caravan.destination]
            store.grain += caravan.cargo
            label = 'зерно' if store.resource == 'grain' else store.resource
            details = {'resource': store.resource} if store.resource != 'grain' else {}
            self.note('unload', key, f'Сдано {label}: {caravan.cargo}', amount=caravan.cargo, **details)
            caravan.cargo = 0
        elif order.action == 'request':
            route = self.routes[order.target]
            caravan.pending = order.target
            self.schedule(self.turn + route.grant_delay, 'permit_request', key, order.target, True)
        elif order.action == 'buy_permit':
            route = self.routes[order.target]
            revoked_at = self.last_revocation.get((key, order.target), -1)
            if caravan.offer_issued.get(order.target, 0) <= revoked_at:
                self.observe_permit(key, order.target, False, revoked_at)
                if order.target in caravan.offered_passes:
                    caravan.offered_passes.remove(order.target)
                    caravan.offer_issued.pop(order.target, None)
                self.note('blocked', key, 'Владелец отозвал предложение пропуска до оплаты')
                return False
            if order.target not in caravan.offered_passes or self.available_funds(caravan.owner) < route.toll:
                self.note('blocked', key, 'Предложение или средства на пропуск недоступны')
                return False
            caravan.offered_passes.remove(order.target)
            caravan.offer_issued.pop(order.target, None)
            caravan.permit_issued[order.target] = self.turn
            self.wallets[caravan.owner] -= route.toll
            self.wallets[route.authority] += route.toll
            caravan.permits[order.target] = None if route.duration is None else self.turn + route.duration - 1
            self.note('permit', key, f'Пропуск {order.target} оплачен: {route.toll}', toll=route.toll)
            self.travel(key, caravan, order.itinerary, order.movement_target)
        elif order.action in ('move', 'retreat'):
            self.travel(key, caravan, order.itinerary, order.target)
        elif order.action == 'probe':
            self.observe_road(key, caravan, order.target, order.target not in self.closed
                              and self.road_hazard(order.target) is None
                              and self.road_blockade(order.target, caravan.owner) is None,
                              self.turn, direct=True)
        elif order.action == 'help':
            if self.version == 2 and caravan.help_since is None:
                caravan.help_since = self.turn
            self.note('help', key, order.detail, node=caravan.node, cargo=caravan.cargo)
        return True

    def upkeep(self, orders: dict[str, Order]) -> None:
        aboard = {ride.passenger for ride in self.evacuations.values()}
        for key, caravan in sorted(self.caravans.items()):
            if key in aboard:
                continue
            if self.version == 2:
                refill = orders[key].action == 'refill'
                if self.issue_supply(key, caravan, refill=refill) or (
                        refill and self.issue_supply(key, caravan, refill=False)):
                    continue
            if caravan.reserve and (caravan.node not in caravan.supply_nodes or caravan.edge is not None):
                caravan.reserve -= 1
                if self.version == 2:
                    self.consumed_supply[caravan.profile] = self.consumed_supply.get(caravan.profile, 0) + 1
                self.note('reserve', key, f'Полевой резерв: {caravan.reserve}', reserve=caravan.reserve)
            elif not caravan.reserve and caravan.node not in caravan.supply_nodes:
                self.note('shortage', key, 'Пропущено полевое содержание', node=caravan.node)
        for key, ride in self.evacuations.items():
            carrier = self.caravans[key]
            if carrier.reserve < 1:
                raise RuntimeError('Перевозка начата без выделенного обеспечения')
            carrier.reserve -= 1
            self.consumed_supply[carrier.profile] = self.consumed_supply.get(carrier.profile, 0) + 1
            self.note('supply', ride.passenger, 'Содержание выделено перевозчиком', carrier=key, amount=1)
        for key, store in sorted(self.stores.items()):
            if not store.issue_per_turn:
                continue
            issued = min(store.grain - self.reserved_stock(key), store.issue_per_turn)
            missed = store.issue_per_turn - issued
            store.grain -= issued
            store.issued += issued
            store.missed += missed
            self.note('issue', key, f'Выдано: {issued}, недостача: {missed}', issued=issued, missed=missed)

    def snapshot(self) -> dict:
        return {
            'wallets': dict(self.wallets),
            'stores': {key: {name: value for name, value in asdict(store).items()
                             if name != 'resource' or value != 'grain'} for key, store in self.stores.items()},
            'caravans': {
                key: {name: value for name, value in asdict(caravan).items()
                      if (self.version == 2 or name not in ('capacity', 'profile'))
                      and (name not in ('denied_passes', 'priority', 'aid_recipients', 'help_since', 'observed_permits', 'permit_issued', 'offer_issued', 'suspended_routes') or value)
                      and (name != 'evacuation_price' or value is not None)}
                for key, caravan in self.caravans.items()
            },
            'closed_edges': sorted(self.closed),
            **({'surveys': self.surveys.snapshot()} if self.surveys is not None and (self.surveys.requests or self.surveys.findings) else {}),
            **({'units': self.units.snapshot()} if self.units is not None else {}),
            **({'pockets': self.pockets.snapshot()} if self.pockets is not None else {}),
            **({'fortifications': self.fortifications.snapshot()} if self.fortifications is not None else {}),
            **({'siege_parks': self.siege_parks.snapshot()} if self.siege_parks is not None else {}),
            **({'scales': dict(self.scales.focus)} if self.scales.focus else {}),
            **({'resources': self.resources.snapshot()} if self.resources is not None else {}),
            **({'production': dict(self.production.produced)} if self.production.sites else {}),
            **({'depot_replenishment': dict(self.depot_supply.batches)} if self.depot_supply.rules else {}),
            **({'world': self.world.snapshot()} if self.world is not None else {}),
            **({'market': {'listings': dict(self.market), 'depots': dict(self.reported_depots), 'queue': [list(row) for row in sorted(self.market_bulletins.entries)],
                           'serial': self.market_bulletins.serial}} if self.market_delay else {}),
            **({'debts': {key: asdict(value) for key, value in self.debts.items()}} if self.debts else {}),
            **({'evacuations': {key: asdict(value) for key, value in self.evacuations.items()}}
               if self.evacuations else {}),
            **({'contacts': self.contacts.snapshot()} if self.contacts is not None else {}),
            **({'reservations': {key: asdict(value) for key, value in self.reservations.items()}}
               if self.reservations else {}),
            **({'council': self.council.snapshot()} if self.council is not None else {}),
            **({'political_splits': [asdict(split) for split in self.politics.splits]}
               if self.politics.splits else {}),
            **({'allegiances': self.allegiances.snapshot()} if self.allegiances.enabled else {}),
            **self.politics.snapshot(),
            **({'depots': {key: asdict(depot) for key, depot in self.depots.items()},
                'consumed_supply': dict(self.consumed_supply)} if self.version == 2 else {}),
        }

    def plan_caravans(self) -> dict[str, Order]:
        aboard = {ride.passenger for ride in self.evacuations.values()}
        orders = {}
        for key, caravan in sorted(self.caravans.items()):
            if key in self.evacuations:
                orders[key] = self.plan_evacuation(key)
            elif key in aboard:
                orders[key] = Order('ride', 'следовать с перевозчиком')
            else:
                orders[key] = self.plan(key, caravan)
        self.dispatch_aid(orders)
        return orders

    def caravan_queue(self, orders: dict[str, Order]) -> list[PlannedOrder[Order]]:
        new_actions = {'load', 'book', 'request', 'buy_permit'}
        drafts = [
            PlannedOrder(order_id(self.turn, 'caravan', key), self.caravans[key].owner, key, order,
                         order.action in new_actions and key not in self.reservations)
            for key, order in orders.items()
        ]

        def rank(draft: PlannedOrder[Order]) -> tuple:
            caravan, order = self.caravans[draft.subject], draft.payload
            store = self.stores[caravan.destination]
            seller_priority = (self.offers[order.target].buyer_priority.get(caravan.owner, 0)
                               if order.action in ('load', 'book') else 0)
            demand = store.issue_per_turn + self.depot_supply.requested(caravan.destination)
            shortage = max(0, store.minimum + demand - store.grain)
            return (not draft.new_business, -seller_priority, -caravan.priority, -shortage, draft.subject)

        return sorted(drafts, key=rank)

    def apply_actor_order(self, draft) -> bool:
        self.executing_order = draft.id
        try:
            if isinstance(draft.payload, StrategicOrder):
                return self.strategy.execute(draft.payload)
            return self.council.execute(draft.subject, draft.payload)
        finally:
            self.executing_order = None

    def defer_actor_order(self, draft) -> None:
        self.note('actor_blocked', draft.subject, 'Новое дело уже занято', order_id=draft.id)

    def apply_caravan_order(self, draft: PlannedOrder[Order]) -> bool:
        self.executing_order = draft.id
        try:
            if draft.payload.action != 'help':
                self.caravans[draft.subject].help_since = None
            return self.execute(draft.subject, draft.payload)
        finally:
            self.executing_order = None

    def defer_caravan_order(self, draft: PlannedOrder[Order]) -> None:
        postponed = Order('wait', 'новое дело перенесено: владелец уже выбрал другое')
        self.apply_caravan_order(PlannedOrder(draft.id, draft.owner, draft.subject, postponed, False))

    def begin_turn(self) -> None:
        self.turn += 1
        self.current = []
        self.production.advance(self.turn)
        self.scales.step(self.turn, self.note)
        if self.surveys is not None:
            self.surveys.step(self.turn, self.note)
        self.deliver()
        self.service_debts()
        for key, booking in sorted(self.reservations.items()):
            if self.turn > booking.expires:
                self.cancel_booking(key, 'Истёк срок приёмки партии')
        if self.world is not None:
            self.world.step(self.turn, self.note, self.lose_inventory)
            self.world.issue_kits(self.turn, self.stores, self.reserved_stock, self.note)
        if self.resources is not None:
            blocked_mines = self.world.blocked_mines() if self.world is not None else set()
            self.resources.advance(self.turn, self.stores, self.note, blocked_mines,
                                   allows_output=self.production.allows_output)
        if self.council is not None:
            for split in self.splits:
                if split.turn == self.turn:
                    self.apply_split(split)
            self.politics.advance()
            self.council.advance(self.turn, self.note)
        if self.units is not None:
            self.units.sieges.prune(self.note)
        if self.siege_parks is not None:
            self.siege_parks.prune(self.note)
        if self.strategy.enabled:
            self.strategy.finish()
        for report in self.actor_reports:
            if report.turn == self.turn:
                self.note('actor_evidence', report.actor, 'Доставлено донесение ведущего',
                          report=report.record())

    def step(self) -> None:
        if not self.strategy.paused:
            self.begin_turn()
        first_day = self.start + timedelta(days=self.days_per_turn * (self.turn - 1))
        last_day = first_day + timedelta(days=self.days_per_turn - 1)
        actor_orders = []
        if self.council is not None:
            self.council.note = self.note
            if self.strategy.select_turn_controls():
                try:
                    actor_orders = self.strategy.orders()
                except (Paused, ReplayMismatch) as error:
                    self.strategy.paused = True
                    if self.strategy.context_version >= 2:
                        self.strategy.pause_reason = {
                            'message': str(error), 'category': getattr(error, 'category', None)}
                    raise
                self.strategy.paused = False
            else:
                actor_orders = self.council.plan_orders()
        if self.units is not None:
            self.units.sieges.prepare(self.note)
        self.announce_market()
        orders = self.plan_caravans()
        caravan_orders = self.caravan_queue(orders)

        budget = OrderBudget()
        for draft in actor_orders:
            budget.dispatch(draft, self.apply_actor_order, self.defer_actor_order)
        for draft in caravan_orders:
            budget.dispatch(draft, self.apply_caravan_order, self.defer_caravan_order)
        self.upkeep(orders)
        self.depot_supply.advance()
        self.sync_evacuation()
        self.transfer_aid(orders)
        occupied = (self.units.step(self.turn, self.note, self.strategy.rested)
                    if self.units is not None else None)
        self.allegiances.devastation.advance()
        if self.contacts is not None:
            self.contacts.step(self.turn, self.note,
                               {node for node, scale in self.scales.focus.items() if scale == 'pf2e'},
                               occupied)
        if self.units is not None:
            self.units.sieges.prune(self.note)
        if self.siege_parks is not None:
            self.siege_parks.prune(self.note)
        if self.strategy.enabled:
            self.strategy.finish()
        if self.pockets is not None:
            self.pockets.advance(self.note)
        if self.council is not None and not self.council.balance_ok():
            raise RuntimeError('Нарушен баланс ресурсов акторов')
        if not self.balance_ok():
            raise RuntimeError('Нарушился баланс запасов или платежей')
        self.journal.append({
            'turn': self.turn,
            'start': first_day.isoformat(),
            'end': last_day.isoformat(),
            'entries': self.current,
            'state': self.snapshot(),
        })

    def issue_inventory(self, key: str, amount: int) -> bool:
        require(integer(amount, 1), 'Для выдачи со склада нужно положительное целое количество')
        store = self.stores[key]
        if amount > store.grain - self.reserved_stock(key):
            return False
        store.grain -= amount
        store.issued += amount
        return True

    def lose_inventory(self, key: str, amount: int) -> int:
        store = self.stores[key]
        lost = min(store.grain, amount)
        store.grain -= lost
        self.resources.destroyed[store.resource] = self.resources.destroyed.get(store.resource, 0) + lost
        for caravan, booking in sorted(self.reservations.items(), key=lambda entry: (-entry[1].created, entry[0])):
            if store.grain >= self.reserved_stock(key):
                break
            if self.offers[booking.offer].source == key:
                self.cancel_booking(caravan, 'Зарезервированный товар утрачен')
        return lost

    def inventory_totals(self) -> dict[str, int]:
        totals: dict[str, int] = {}
        for store in self.stores.values():
            totals[store.resource] = totals.get(store.resource, 0) + store.grain + store.issued
        for caravan in self.caravans.values():
            totals[self.stores[caravan.destination].resource] += caravan.cargo
        if self.world is not None:
            for order in self.world.allocations.values():
                totals[self.world.kits[order.kit].resource] += 1
        if self.resources is not None:
            for resource, lost in self.resources.destroyed.items():
                totals[resource] += lost
            for mine in self.resources.mines.values():
                totals[self.stores[mine.store].resource] += mine.remaining
        return totals

    def balance_ok(self) -> bool:
        expected = dict(self.initial_inventory)
        for resource, amount in self.production.totals(self.turn).items():
            expected[resource] += amount
        expected_supply = dict(self.initial_supply)
        for profile, amount in self.depot_supply.totals().items():
            expected_supply[profile] += amount
        return (self.inventory_totals() == expected
                and (self.resources is None or self.resources.balance_ok())
                and sum(self.wallets.values()) == self.initial_money
                and self.supply_totals() == expected_supply
                and all(self.reserved_stock(key) <= store.grain for key, store in self.stores.items())
                and all(self.available_funds(owner) >= 0 and self.available_credit(owner) >= 0
                        for owner in self.wallets))

    def save(self) -> dict:
        return checkpoint({
            'scenario': deepcopy(self.scenario), 'turn': self.turn, 'state': self.snapshot(),
            'queue': [list(entry) for entry in sorted(self.queue)], 'serial': self.messages.serial,
            'journal': deepcopy(self.journal),
            **({'strategy': deepcopy(self.strategy.snapshot())} if self.strategy.enabled else {}),
            **({'planning': deepcopy(self.current)} if self.strategy.paused else {}),
            **({'pending_days': self.pending_days} if self.pending_days else {}),
        })

    @classmethod
    def restore(cls, document: dict) -> Simulation:
        if type(document.get('version')) is int and document['version'] == 1:
            turn = document['turn']
            require(integer(turn), 'Неверный номер хода в сохранении версии 1')
            simulation = cls(document['scenario'])
            simulation.run(turn)
            require(document['state'] == simulation.snapshot() and document['journal'] == simulation.journal,
                    'Сохранение версии 1 создано с несовместимыми правилами')
            return simulation

        data = deepcopy(read_checkpoint(document))
        simulation = cls(data['scenario'])
        simulation.turn = data['turn']
        state = data['state']
        planning = 'planning' in data
        require(integer(simulation.turn)
                and (not planning or 'strategy' in data and isinstance(data['planning'], list)),
                'Некорректный ход или стратегическая фаза')
        completed = simulation.turn - int(planning)
        require(integer(completed) and isinstance(data['journal'], list)
                and len(data['journal']) == completed, 'Некорректный ход или журнал')
        require(not data['journal'] or (data['journal'][-1]['turn'] == completed
                and (planning or data['journal'][-1]['state'] == state)), 'Журнал и состояние расходятся')
        simulation.pending_days = data.get('pending_days', 0)
        require(integer(simulation.pending_days) and simulation.pending_days < simulation.days_per_turn,
                'Некорректный остаток игровых дней')
        optional_state = {'reservations', 'evacuations', 'debts', 'scales', 'surveys', 'political_splits'}
        require(set(state) - optional_state - simulation.politics.state_fields == set(simulation.snapshot()),
                'Неизвестный состав сохранённого состояния')
        simulation.politics.restore(state)
        if simulation.pockets is not None:
            previous = data['journal'][-1]['state'] if completed else {}
            simulation.pockets.restore(state['pockets'], previous, completed)
        if 'reservations' in state:
            simulation.reservations = named_records(state, 'reservations', Reservation)
            require(simulation.version == 2 and all(
                key in simulation.caravans and record.offer in simulation.offers
                and integer(record.expires, simulation.turn) and integer(record.arrival, record.expires)
                for key, record in simulation.reservations.items()), 'Некорректное резервирование партии')
        if 'debts' in state:
            simulation.debts = named_records(state, 'debts', Debt)
            require(simulation.version == 2 and all(
                debt.debtor in simulation.credit_limits and debt.creditor in simulation.wallets
                and debt.debtor != debt.creditor and integer(debt.principal, 1) and integer(debt.due, 2)
                for debt in simulation.debts.values()), 'Некорректная запись о долге')
        if 'evacuations' in state:
            simulation.evacuations = named_records(state, 'evacuations', Evacuation)
            passengers = {ride.passenger for ride in simulation.evacuations.values()}
            require(simulation.version == 2 and len(passengers) == len(simulation.evacuations)
                    and not passengers & simulation.evacuations.keys()
                    and all(key in simulation.caravans and ride.passenger in simulation.caravans
                            and ride.haven in simulation.nodes and integer(ride.price)
                            for key, ride in simulation.evacuations.items()),
                    'Некорректная запись об оплаченной перевозке')
        require(set(state['wallets']) == set(simulation.wallets)
                and all(integer(amount) for amount in state['wallets'].values()), 'Неверные остатки казны')
        simulation.wallets = dict(state['wallets'])
        store_resources = {key: store.resource for key, store in simulation.stores.items()}
        caravan_resources = {key: store_resources[caravan.destination] for key, caravan in simulation.caravans.items()}
        for key, model in (('stores', Store), ('caravans', Caravan), ('depots', Depot)):
            if key not in state:
                continue
            records = named_records(state, key, model)
            require(set(records) == set(getattr(simulation, key)), f'Изменился состав записей {key}')
            setattr(simulation, key, records)
        for key, store in simulation.stores.items():
            require(store.resource == store_resources[key]
                    and all(integer(amount) for amount in (store.grain, store.issued, store.missed)),
                    'Неверный ресурс, остаток или выдача склада')
        for key, caravan in simulation.caravans.items():
            require(caravan.node in simulation.nodes and caravan.destination in store_resources
                    and store_resources[caravan.destination] == caravan_resources[key]
                    and integer(caravan.cargo) and integer(caravan.reserve)
                    and (caravan.help_since is None or simulation.version == 2
                         and integer(caravan.help_since, 1) and caravan.help_since <= simulation.turn)
                    and (caravan.edge is None and caravan.heading is None and caravan.progress == 0
                         or caravan.edge in simulation.edges and caravan.heading in simulation.nodes
                         and integer(caravan.progress, 1) and caravan.progress < simulation.edges[caravan.edge].cost
                         and caravan.node in simulation.edges[caravan.edge].nodes),
                    'Некорректное положение, груз или резерв обоза')
        require(all(integer(depot.stock) for depot in simulation.depots.values()),
                'Неверный остаток профильного склада')
        require(all(integer(amount) for amount in state.get('consumed_supply', {}).values()),
                'Неверный расход профильного обеспечения')
        simulation.closed = set(state['closed_edges'])
        require(simulation.closed <= simulation.edges.keys(), 'Неизвестное закрытое ребро')
        for event in sorted(simulation.permit_events, key=lambda event: event.turn):
            if event.turn <= simulation.turn:
                simulation.apply_permit_event(event)
        entries = [tuple(entry) for entry in data['queue']]
        for _, _, kind, recipient, target, value, observed in entries:
            require(recipient in simulation.caravans and type(value) is bool
                    and integer(observed, 1) and observed <= simulation.turn
                    and (kind == 'road' and target in simulation.edges
                         or kind in ('permit', 'permit_request', 'permit_timeout', 'permit_policy')
                         and target in simulation.routes),
                    'Неверное сообщение в очереди')
        simulation.messages.restore(entries, data['serial'], simulation.turn)
        if simulation.market_delay:
            market = state['market']
            bulletins = [tuple(row) if len(row) == 4 else (*row, {}) for row in market['queue']]
            require(all(key in simulation.offers and type(available) is bool
                        for listing in [market['listings'], *(row[2] for row in bulletins)]
                        for key, available in listing.items()), 'Некорректное сведение о рынке')
            levels = market.get('depots', {})
            require(all(key in simulation.depots and integer(amount)
                        for listing in [levels, *(row[3] for row in bulletins)]
                        for key, amount in listing.items()), 'Некорректное сведение о мобильном снабжении')
            simulation.market = market['listings']
            simulation.reported_depots = levels
            # Market bulletins are delivered after strategic planning.
            simulation.market_bulletins.restore(bulletins, market['serial'], completed)
        simulation.consumed_supply = state.get('consumed_supply', {})
        if simulation.council is not None:
            simulation.politics.splits = [parse_split(**record) for record in state.get('political_splits', [])]
            require(all(split.turn <= simulation.turn and split.actor in simulation.politics.profiles
                        for split in simulation.politics.splits), 'Некорректный итог кризиса власти')
            splits = simulation.splits + simulation.politics.splits
            simulation.validate_splits(splits, state.get('units', {}).get('formations', {}))
            for split in sorted(splits, key=lambda item: item.turn):
                if split.turn <= simulation.turn:
                    simulation.apply_split(split, structural=True)
            for split in simulation.politics.splits:
                simulation.politics.partition.transfer_control(split)
            simulation.council.restore(state['council'], simulation.turn, require)
        if 'surveys' in state:
            require(simulation.surveys is not None and simulation.units is not None, 'Неизвестный реестр разведки')
            survey_owners = {**simulation.units.origin,
                             **{order.target: order.authority for order in simulation.units.orders
                                if order.action == 'split' and order.turn <= simulation.turn}}
            simulation.surveys.restore(state['surveys'], simulation.turn, survey_owners)
        simulation.scales.restore(state.get('scales', {}))
        if simulation.resources is not None:
            simulation.resources.restore(state['resources'])
        if simulation.production.sites:
            simulation.production.restore(state['production'], simulation.turn)
        if simulation.depot_supply.rules:
            simulation.depot_supply.restore(state['depot_replenishment'], completed)
        if simulation.world is not None:
            simulation.world.restore(state['world'], simulation.turn)
        if simulation.units is not None:
            simulation.units.restore(state['units'])
        if simulation.contacts is not None:
            simulation.contacts.restore(state['contacts'], require)
            if 'pending' not in state['contacts']:
                for record in data['journal']:
                    for event in record['entries']:
                        key = (event['subject'], event.get('objective'))
                        if event['kind'] == 'contact_pending':
                            template = next((item for item in simulation.contacts.events
                                             if (item.node, item.objective) == key), None)
                            if template is not None:
                                simulation.contacts.pending[key] = sorted(template.sides)
                        elif event['kind'] == 'contact':
                            simulation.contacts.pending.pop(key, None)
        if simulation.allegiances.enabled:
            simulation.allegiances.restore(state['allegiances'])
        if simulation.units is not None and 'sieges' in state['units']:
            simulation.units.sieges.restore(state['units'])
        if simulation.fortifications is not None:
            simulation.fortifications.restore(state['fortifications'])
        if simulation.siege_parks is not None:
            simulation.siege_parks.restore(state['siege_parks'])
        require(simulation.balance_ok(), 'Контрольная точка нарушает баланс ресурсов')
        simulation.journal = data['journal']
        if 'strategy' in data:
            simulation.strategy.restore(data['strategy'])
        require(planning == (simulation.strategy.waiting is not None),
                'Ожидающий выбор не соответствует стратегической фазе')
        if planning:
            simulation.strategy.paused = True
            simulation.current = data['planning']
        return simulation

    def commitments(self, actor: str | None = None) -> list[dict]:
        records = list(self.council.commitments(actor)) if self.council is not None else []
        for key, booking in self.reservations.items():
            offer = self.offers[booking.offer]
            records.append(Commitment(record_id('booking', booking.created, key), 'booking',
                                      self.caravans[key].owner, booking.expires, booking.offer,
                                      self.stores[offer.source].owner))
        for key, debt in self.debts.items():
            records.append(Commitment(record_id('debt', key), 'debt', debt.debtor, debt.due, key, debt.creditor))
        for key, ride in self.evacuations.items():
            records.append(Commitment(record_id('evacuation', key, ride.passenger), 'evacuation',
                                      self.caravans[key].owner, None, ride.haven,
                                      self.caravans[ride.passenger].owner))
        visible = [record for record in records if actor is None or actor in (record.owner, record.beneficiary)]
        return [asdict(record) for record in sorted(
            visible, key=lambda record: (record.due is None, record.due or 0, record.id),
        )]

    def summary(self) -> dict:
        recent = self.journal[-1] if self.journal else None
        changes = {'darkness_event', 'mobile_threat', 'front', 'crisis_effect', 'crisis_transfer', 'contact', 'battle', 'battle_pending', 'booking_cancelled', 'debt_overdue', 'political_vote',
                   'actor_treaty', 'actor_split', 'political_crisis', 'political_support',
                   'political_independence', 'political_recognition', 'shortage',
                   'political_service', 'political_local_service', 'political_control', 'political_coalition',
                   'political_title', 'diplomatic_accord', 'diplomatic_guarantee', 'devastation',
                   'grain_harvest', 'production', 'production_blocked', 'depot_replenished',
                   'unit_supply_crisis', 'unit_desertion', 'unit_supply_hold', 'unit_emergency_retreat',
                   'unit_recovery', 'unit_rest_blocked',
                   'permit_policy', 'evacuation', 'front_blocked', 'front_confirmation',
                   'siege_started', 'siege_ended', 'siege_prepared', 'siege_surrender',
                   'pocket_started', 'pocket_ended', 'fortification_damage', 'fortification_repaired',
                   'park_deployed', 'park_used', 'park_folded', 'unit_reinforced',
                   'unit_reinforcement_dispatched', 'unit_reinforcement_delayed', 'unit_reinforcement_cancelled'}
        pending = {}
        for turn in self.journal:
            for entry in turn['entries']:
                key = (entry['subject'], entry.get('objective'))
                if entry['kind'] == 'contact_pending':
                    pending[key] = entry
                elif entry['kind'] == 'contact':
                    pending.pop(key, None)
        return {
            'turn': self.turn,
            'date': recent['end'] if recent else self.start.isoformat(),
            **({'completed_turns': len(self.journal)} if self.strategy.paused else {}),
            **({'domain': self.world.domain.snapshot()} if self.world and self.world.domain else {}),
            **({'mobile_threats': roaming} if self.world and (roaming := {
                key: domain.snapshot() for key, domain in self.world.domains.items()
                if domain.kind == 'roaming' and self.world.fronts[key].status == 'active'
            }) else {}),
            **({'political_weight': self.allegiances.weight()} if self.allegiances.regions else {}),
            **({'sieges': self.units.sieges.summary()} if self.units and self.units.sieges.active else {}),
            **({'pockets': self.pockets.snapshot()} if self.pockets is not None else {}),
            **({'fortifications': self.fortifications.summary()} if self.fortifications is not None else {}),
            **({'siege_parks': self.siege_parks.snapshot()} if self.siege_parks is not None else {}),
            'fronts': ({key: vars(front).copy() for key, front in self.world.fronts.items()
                        if front.status == 'active'} if self.world is not None else {}),
            'changes': ([entry for entry in recent['entries'] if entry['kind'] in changes] if recent else []),
            'conflicts': ([entry for entry in recent['entries']
                           if entry['kind'] == 'report' and 'Противоречивое' in entry['text']]
                          if recent else []),
            'gm_requests': list(pending.values()) + [
                {'node': node, 'scale': 'pf2e', 'text': 'Требуется исход детальной сцены'}
                for node, scale in self.scales.focus.items() if scale == 'pf2e'
            ] + ([{'crisis': key, 'node': self.world.fronts[key].location or front.node, 'scene': front.scene,
                   'toward': front.toward, 'author_intent': front.author_intent}
                  for key, front in self.world.crises.items() if front.scene is not None
                  and self.world.fronts[key].status == 'active'] if self.world is not None else []),
            'open_requests': (
                [{'kind': 'permit', 'subject': key, 'route': caravan.pending}
                 for key, caravan in self.caravans.items() if caravan.pending is not None]
                + [{'kind': 'field_help', 'subject': key, 'since': caravan.help_since}
                   for key, caravan in self.caravans.items() if caravan.help_since is not None]
                + ([{'kind': 'diplomacy', **asdict(request)}
                    for requests in self.council.inboxes.values() for request in requests]
                   if self.council is not None else [])
            ),
            'survey_requests': self.surveys.open_requests() if self.surveys is not None else [],
            'next_deadlines': self.commitments()[:10],
            **({'strategy': self.strategy.summary()} if self.strategy.enabled else {}),
            **({'pending_days': self.pending_days} if self.pending_days else {}),
        }

    def inspect(self, actor: str | None, with_journal: bool) -> dict:
        if actor is None:
            result = {'turn': self.turn, 'state': self.snapshot(), 'commitments': self.commitments()}
            if self.allegiances.regions:
                result['political_weight'] = self.allegiances.weight()
            if self.map is not None:
                result['map'] = self.map
            if self.world is not None:
                result['personalities'] = {key: asdict(value) for key, value in self.world.personalities.items()}
                result['elite_kits'] = {key: asdict(value) for key, value in self.world.kits.items()}
            if with_journal:
                result['journal'] = self.journal
            return result
        require(self.council is not None and actor in self.council.resources,
                f'Неизвестный актор: {actor}')
        view = self.council.actor_view(actor)
        offices = self.politics.offices(actor)
        evidence = self.strategy.evidence(actor)
        result = {
            'turn': self.turn, 'actor': actor, 'resources': view.resources,
            'profile': dict(self.council.profiles[actor]),
            **({'offices': offices} if offices else {}),
            'survey_requests': ([row for row in self.surveys.open_requests() if row['actor'] == actor]
                                if self.surveys is not None else []),
            'survey_findings': ([row for row in self.surveys.snapshot()['findings'] if row['actor'] == actor]
                                if self.surveys is not None else []),
            'personality': (asdict(self.world.personalities[actor]) if self.world is not None
                            and actor in self.world.personalities else None),
            'goal_status': {
                goal.id: {'value': view.resources[goal.resource],
                          'status': ('scheduled' if self.turn < goal.starts else
                                     'fulfilled' if view.resources[goal.resource] >= goal.minimum else
                                     'expired' if self.turn > goal.deadline else 'open')}
                for goal in view.goals
            },
            'goals': [asdict(goal) for goal in view.goals],
            'projects': [asdict(project) for project in view.projects],
            'mana': view.mana,
            'posts': ({key: holder for key, holder in self.contacts.holders.items()
                       if self.contacts.posts[key].owner == actor} if self.contacts is not None else {}),
            'relations': view.relations,
            **({'political_support': support} if (support := self.allegiances.visible(actor)) else {}),
            **({'independence_claims': claims} if (claims := self.allegiances.visible_claims(actor)) else {}),
            **({'service_terms': terms} if (terms := self.allegiances.feudal.visible(actor)) else {}),
            **({'coalitions': groups} if (groups := self.allegiances.feudal.visible_coalitions(actor)) else {}),
            **({'titles': titles} if (titles := self.allegiances.succession.visible(actor)) else {}),
            **({'local_services': services} if (services := self.allegiances.services.visible(actor)) else {}),
            **({'diplomatic_accords': accords} if (accords := self.allegiances.accords.visible(actor)) else {}),
            **({'local_control': control} if (control := self.allegiances.feudal.known_nodes(actor)) else {}),
            'transit': self.council.transit_until(actor, known=True),
            'commitments': self.commitments(actor),
            'observations': [asdict(request) for _, request in sorted(view.observations.items())],
            'reports': self.council.reports[actor],
            'incidents': self.world.reports[actor] if self.world is not None else [],
            **({'strategic': self.strategy.actor_summary(actor)} if self.strategy.enabled else {}),
            **({'evidence': evidence} if self.actor_reports or self.allegiances.enabled
               or any(row.get('kind') in ('battle_report', 'unit_supply_crisis') for row in evidence) else {}),
        }
        if with_journal:
            result['journal'] = [
                {'turn': entry['turn'], 'entries': [
                    item for item in entry['entries']
                    if item['subject'] == actor and item['kind'].startswith('actor_')
                ]}
                for entry in self.journal
            ]
        return result

    def run(self, turns: int) -> None:
        for _ in range(turns):
            self.step()
