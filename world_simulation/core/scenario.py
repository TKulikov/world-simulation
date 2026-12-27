"""Сборка зависимых подсистем в порядке проверки сценария."""

from __future__ import annotations

from copy import deepcopy
from datetime import date
from typing import TYPE_CHECKING

from world_simulation.actors.council import Council
from world_simulation.core.command import CommandPolicy
from world_simulation.core.compat import has_resource_blocks, legacy_sources_field
from world_simulation.core.dispatcher import MessageQueue
from world_simulation.core.model import integer, named_records, require
from world_simulation.economy.depot_supply import DepotSupply
from world_simulation.economy.harvests import GrainHarvests
from world_simulation.economy.production import Production
from world_simulation.economy.records import Debt, Depot, Offer, Store
from world_simulation.economy.resources import Resources
from world_simulation.forces.encounters import Contacts
from world_simulation.forces.formations import Units
from world_simulation.forces.mobility import MobilityProfiles
from world_simulation.forces.fortifications import Fortifications
from world_simulation.forces.pockets import Pockets
from world_simulation.forces.capacity import RoadCapacity
from world_simulation.forces.mobilization import Mobilization
from world_simulation.forces.morale import Morale
from world_simulation.forces.service import Service
from world_simulation.forces.seasons import Seasons
from world_simulation.forces.naval import Naval
from world_simulation.forces.irregular import Irregular
from world_simulation.politics.occupation import OccupationPolicy
from world_simulation.politics.war_cost import WarCost
from world_simulation.core.archive import validate_archive_rules
from world_simulation.politics.generations import Generations
from world_simulation.politics.war_support import WarSupport
from world_simulation.politics.obligations import Obligations
from world_simulation.forces.gear import Gear
from world_simulation.forces.convoy import Convoys
from world_simulation.forces.care import WoundedCare
from world_simulation.forces.disabled import DisabledPool
from world_simulation.forces.disease import Disease
from world_simulation.forces.recon import Recon
from world_simulation.forces.siege_parks import SiegeParks
from world_simulation.politics.allegiances import Allegiances
from world_simulation.politics.governance import Politics
from world_simulation.politics.splits import parse_split
from world_simulation.politics.wars import Wars
from world_simulation.politics.war_goals import WarGoals
from world_simulation.strategy.controller import Strategy
from world_simulation.strategy.plans import ActorReport, validate_reports
from world_simulation.transport.records import (
    Caravan, DestinationEvent, Edge, PermitEvent, RoadEvent, Route,
)
from world_simulation.world.crises import World
from world_simulation.world.covert import Covert
from world_simulation.world.effects import Effects
from world_simulation.world.climate import Climate
from world_simulation.world.demography import Demography
from world_simulation.economy.labor import Labor
from world_simulation.economy.recipes import Recipes
from world_simulation.economy.pricing import MarketPricing
from world_simulation.economy.fiscal import Fiscal
from world_simulation.economy.finance import Finance
from world_simulation.politics.institutions import Institutions
from world_simulation.world.society import Society
from world_simulation.world.knowledge import Knowledge
from world_simulation.politics.diplomacy import Diplomacy
from world_simulation.politics.unions import Unions
from world_simulation.politics.war_dynamics import WarDynamics
from world_simulation.forces.warfare import Warfare
from world_simulation.strategy.campaign import validate_campaign_rules
from world_simulation.world.infrastructure import Infrastructure
from world_simulation.world.spaces import SpaceHierarchy, parse_space_layers
from world_simulation.world.geography import Scales, regional_map
from world_simulation.world.settlements import Settlements
from world_simulation.world.surveys import Surveys

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class ScenarioLoader:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def load(self, scenario: dict) -> None:
        self._validate_header(scenario)
        self._space_layers_data = None
        if 'space_layers' in scenario:
            require(isinstance(scenario['space_layers'], dict), 'space_layers: ожидается объект')
            ordered, layer_of, levels, root = parse_space_layers(scenario['space_layers'], list(scenario['nodes']))
            scenario = {**scenario, 'nodes': ordered}
            self._space_layers_data = (scenario['space_layers'], (levels, layer_of))
        self._actors(scenario)
        self._economy(scenario)
        owners = set(self.sim.wallets)
        if self.sim.council is not None:
            owners.update(self.sim.council.resources)
        self._map_and_units(scenario, owners)
        self._government(scenario)
        self._resources_and_crises(scenario, owners)

    def _validate_header(self, scenario: dict) -> None:
        sim = self.sim
        required = {'start', 'nodes', 'wallets', 'edges', 'routes', 'stores', 'offers', 'caravans'}
        optional = {'version', 'days_per_turn', 'depots', 'events', 'permit_events', 'destination_events', 'actors',
                    'political_regions', 'political_jurisdictions', 'political_coalitions', 'political_services',
                    'political_garrisons', 'service_terms', 'diplomatic_accords', 'food_reserves', 'grain_harvests',
                    'formations', 'contacts', 'posts', 'seed', 'credit_limits', 'market_delay', 'crises',
                    'crisis_orders', 'map', 'scene_resolutions', 'mines', legacy_sources_field(), 'scale_events',
                    'personalities', 'elite_kits', 'units', 'unit_orders', 'kit_orders', 'survey_results',
                    'actor_reports', 'splits', 'politics', 'political_events', 'government_profiles',
                    'council_mandate', 'house_governance', 'ground_supply_anchors',
                    'siege_parks', 'fortifications', 'fortification_repairs', 'reinforcement_sites', 'production_sites',
                    'depot_replenishment', 'supply_crises', 'troop_types', 'troop_scale',
                    'rations_per_supply', 'settlements', 'wars', 'war_events', 'reconnaissance',
                    'group_orders', 'field_battle', 'fatigue', 'road_capacity', 'gear', 'convoys',
                    'wounded', 'mobilization', 'occupation_policy', 'war_cost',
                    'seasons', 'naval', 'irregular', 'morale', 'disease', 'service', 'war_support',
                    'tactical_profile', 'allowed_scales', 'resource_sources', 'extractable_resources',
                    'losable_resources', 'movement_domains', 'effects', 'effect_events', 'allegiance_contracts',
                    'command', 'group_order_templates', 'covert', 'space_layers', 'climate', 'infrastructure',
                    'demography', 'labor', 'recipes', 'market_pricing', 'fiscal', 'finance', 'institutions',
                    'society', 'knowledge', 'diplomacy', 'diplomatic_templates', 'unions',
                    'war_dynamics', 'warfare', 'campaign', 'archive', 'generations'}
        require(isinstance(scenario, dict), 'Сценарий должен быть объектом JSON')
        require(required <= scenario.keys(), f'В сценарии отсутствуют поля: {sorted(required - scenario.keys())}')
        require(scenario.keys() <= required | optional,
                f'Неизвестные поля сценария: {sorted(scenario.keys() - required - optional)}')
        require('house_governance' not in scenario
                and (scenario.get('politics') is not True or 'government_profiles' in scenario),
                'Для старого сценария нужны явные government_profiles и правила власти')
        require('command' not in scenario or isinstance(scenario['command'], dict),
                'command: ожидается объект')
        require('group_order_templates' not in scenario or isinstance(scenario['group_order_templates'], dict),
                'group_order_templates: ожидается объект')
        require(isinstance(scenario['wallets'], dict)
                and all(isinstance(key, str) and key for key in scenario['wallets']),
                'wallets: требуется объект с идентификаторами владельцев')
        for field in (
            'events', 'permit_events', 'destination_events', 'contacts', 'crisis_orders',
            'scene_resolutions', 'scale_events', 'unit_orders', 'kit_orders', 'survey_results',
            'actor_reports', 'splits', 'political_events', 'war_events', 'group_orders', 'effect_events',
        ):
            require(isinstance(scenario.get(field, []), list), f'{field}: ожидается массив событий')
        sim.version = scenario.get('version', 1)
        require(type(sim.version) is int and sim.version in (1, 2), 'Неизвестная версия сценария')
        require(sim.version == 2 or 'actors' not in scenario, 'Акторы требуют версии 2')

    def _actors(self, scenario: dict) -> None:
        sim = self.sim
        sim.council = Council(scenario['actors'], require, integer) if 'actors' in scenario else None
        if sim.council is not None and 'map' in scenario:
            sim.council.attach_territory(scenario['map'].get('places', {}), require)
        sim.actor_reports = [ActorReport(**row) for row in scenario.get('actor_reports', [])]
        sim.strategy = Strategy(sim)

    def _economy(self, scenario: dict) -> None:
        sim = self.sim
        sim.market_delay = scenario.get('market_delay', 0)
        require(integer(sim.market_delay) and (sim.version == 2 or not sim.market_delay),
                'market_delay: требуется неотрицательная задержка, ненулевая только в версии 2')
        sim.market: dict[str, bool] = {}
        sim.reported_depots: dict[str, int] = {}
        sim.market_bulletins = MessageQueue()
        sim.scenario = deepcopy(scenario)
        sim.start = date.fromisoformat(scenario['start'])
        sim.days_per_turn = scenario.get('days_per_turn', 3)
        require(integer(sim.days_per_turn, 1), 'days_per_turn: требуется положительное целое число')
        sim.nodes = scenario['nodes']
        sim.wallets = dict(scenario['wallets'])
        sim.credit_limits = scenario.get('credit_limits', {})
        sim.debts: dict[str, Debt] = {}
        sim.edges = named_records(scenario, 'edges', Edge)
        sim.routes = named_records(scenario, 'routes', Route)
        sim.stores = named_records(scenario, 'stores', Store)
        sim.harvests = GrainHarvests(
            sim.start, sim.days_per_turn, sim.stores, scenario.get('grain_harvests', {}),
        )
        sim.offers = named_records(scenario, 'offers', Offer)
        sim.caravans = named_records(scenario, 'caravans', Caravan)
        require(sim.version == 2 or 'depots' not in scenario, 'Склады обеспечения требуют версии 2')
        sim.depots = named_records(scenario, 'depots', Depot) if sim.version == 2 and 'depots' in scenario else {}
        sim.events = [RoadEvent(**entry) for entry in scenario.get('events', [])]
        sim.permit_events = [PermitEvent(**entry) for entry in scenario.get('permit_events', [])]
        sim.destination_events = [DestinationEvent(**entry) for entry in scenario.get('destination_events', [])]
        sim.revoked: set[tuple[str, str]] = set()
        sim.last_revocation: dict[tuple[str, str], int] = {}
        sim.validation.validate()
        sim.depot_supply = DepotSupply(sim, scenario)
        if sim.council is not None:
            for actions in sim.council.actions.values():
                for action in actions:
                    require(all(route in sim.routes and sim.routes[route].authority == action.target
                                for route in action.transit_routes),
                            f'{action.id}: право прохода может предоставить только владелец маршрута')

    def _map_and_units(self, scenario: dict, owners: set[str]) -> None:
        sim = self.sim
        contact_fields = {'formations', 'contacts', 'posts', 'seed', 'scene_resolutions',
                          'units', 'unit_orders', 'troop_types', 'troop_scale'} & scenario.keys()
        require(not contact_fields or (sim.version == 2 and {'formations', 'seed'} <= contact_fields),
                'Столкновения требуют версии 2, formations и seed')
        scales_data = scenario
        space_layers_data = self._space_layers_data
        if space_layers_data is not None:
            levels = space_layers_data[1][0]
            scales_data = {**scenario, 'allowed_scales': sorted(set(scenario.get('allowed_scales', [])) | set(levels))}
        sim.scales = Scales(scales_data, sim.nodes)
        sites = scenario.get('fortifications', {})
        require(isinstance(sites, dict), 'fortifications: ожидается объект')
        sim.map = (regional_map(deepcopy(scenario['map']), sim.nodes, sim.edges, owners, sites,
                                space_info=space_layers_data[1] if space_layers_data is not None else None)
                   if 'map' in scenario else None)
        sim.space = (SpaceHierarchy(sim, space_layers_data[0], scenario['nodes'])
                     if space_layers_data is not None else None)
        if sim.space is not None and sim.map is not None:
            require(sim.map['scale'] in space_layers_data[1][0], 'space_layers: неверный масштаб корневой карты')
        sim.settlements = Settlements(sim, scenario)
        if sim.council is not None and sim.map is not None:
            sim.council.territory = sim.map['places']
        sim.wars = Wars(scenario, owners)
        sim.contacts = (Contacts(scenario, owners, sim.nodes, named_records, require, integer, sim.council,
                                 wars=sim.wars, places=sim.map['places'] if sim.map else {})
                        if contact_fields else None)
        sim.surveys = (Surveys(sim.map, sim.council.resources, scenario.get('survey_results', []))
                        if sim.map is not None and sim.council is not None else None)
        require(sim.surveys is not None or not scenario.get('survey_results'), 'Нет объявленных связей для разведки')
        sim.units = Units(scenario, sim) if 'units' in scenario else None
        sim.mobility = MobilityProfiles(sim, scenario.get('movement_domains', {}))
        if sim.units is not None:
            sim.units.mobility = sim.mobility
        sim.command = CommandPolicy(sim, scenario['command']) if 'command' in scenario else None
        require(sim.command is not None or not scenario.get('group_order_templates'),
                'group_order_templates требуют блока command')
        if sim.units is not None:
            templates = sim.units.coordination.templates
            for actor, actions in (sim.council.actions.items() if sim.council is not None else ()):
                for action in actions:
                    if action.kind == 'group_order':
                        require(action.resource in templates, f'{action.id}: неизвестный шаблон группового приказа')
        if sim.council is not None and sim.units is not None:
            sim.council.handlers['group_order'] = (
                lambda actor, action: sim.units.coordination.issue_template(actor, action.resource, sim.note))
            sim.council.handlers['group_order_cancel'] = (
                lambda actor, action: sim.units.coordination.cancel(actor, action.resource, sim.note))
        sim.gear = (Gear(sim, scenario['gear']) if 'gear' in scenario else None)
        sim.convoys = (Convoys(sim, scenario['convoys']) if 'convoys' in scenario else None)
        care_outcomes = ('wounded' in scenario and isinstance(scenario['wounded'], dict)
                         and 'outcomes' in scenario['wounded'])
        need_disabled = care_outcomes or 'disease' in scenario
        require(not need_disabled or sim.council is not None,
                'wounded.outcomes и disease требуют акторов council для ресурса набора')
        work_factor = 0.5
        if care_outcomes and 'disabled_work_factor' in scenario['wounded']['outcomes']:
            work_factor = scenario['wounded']['outcomes']['disabled_work_factor']
        elif 'disease' in scenario and 'disabled_work_factor' in scenario['disease']:
            work_factor = scenario['disease']['disabled_work_factor']
        sim.disabled_pool = DisabledPool(sim, work_factor) if need_disabled else None
        sim.care = (WoundedCare(sim, scenario['wounded']) if 'wounded' in scenario else None)
        sim.capacity = (RoadCapacity(sim, scenario['road_capacity'])
                        if 'road_capacity' in scenario else None)
        sim.war_goals = WarGoals(sim) if any(war.goals for war in sim.wars.rules.values()) else None
        sim.wars.goal_tracker = sim.war_goals
        require(sim.units is not None or not scenario.get('unit_orders'), 'Нет объявленных формирований')
        require(sim.units is not None or 'reinforcement_sites' not in scenario,
                'Пункты пополнения требуют формирований')
        require(sim.units is not None or 'supply_crises' not in scenario,
                'supply_crises требует формирований')
        require(sim.units is not None or 'rations_per_supply' not in scenario,
                'rations_per_supply требует формирований')
        sim.allegiances = Allegiances(sim, scenario)
        sim.morale = Morale(sim, scenario['morale']) if 'morale' in scenario else None
        sim.service = Service(sim, scenario['service']) if 'service' in scenario else None
        sim.mobilization = (Mobilization(sim, scenario['mobilization'])
                            if 'mobilization' in scenario else None)
        sim.occupation_policy = (OccupationPolicy(sim, scenario['occupation_policy'])
                                 if 'occupation_policy' in scenario else None)
        sim.war_cost = WarCost(sim, scenario['war_cost']) if 'war_cost' in scenario else None
        sim.war_support = (WarSupport(sim, scenario['war_support'])
                           if 'war_support' in scenario else None)
        has_obligations = any(getattr(term, field) for term in sim.allegiances.accords.terms.values()
                              for field in ('withdraw', 'control', 'exchange', 'payments'))
        sim.obligations = Obligations(sim) if has_obligations else None
        sim.seasons = Seasons(sim, scenario['seasons']) if 'seasons' in scenario else None
        sim.disease = (Disease(sim, scenario['disease']) if 'disease' in scenario else None)
        sim.naval = Naval(sim, scenario['naval']) if 'naval' in scenario else None
        if sim.units is not None:
            require(sim.naval is not None or all(u.mobility != 'naval' for u in sim.units.units.values()),
                    'Подвижность naval требует раздела naval')
        sim.irregular = Irregular(sim, scenario['irregular']) if 'irregular' in scenario else None
        sim.recon = (Recon(sim, scenario['reconnaissance']) if 'reconnaissance' in scenario else None)
        sim.pockets = (Pockets(sim, scenario['ground_supply_anchors'], owners)
                        if 'ground_supply_anchors' in scenario else None)
        sim.fortifications = (Fortifications(sim, scenario.get('fortification_repairs', {}))
                               if {'fortifications', 'fortification_repairs', 'siege_parks'} & scenario.keys() else None)
        sim.siege_parks = (SiegeParks(sim, scenario['siege_parks'])
                            if 'siege_parks' in scenario else None)

    def _government(self, scenario: dict) -> None:
        sim = self.sim
        if sim.council is not None:
            sim.council.attach_allegiances(sim.allegiances)
            sim.council.attach_posts(sim.contacts, require)
            sim.council.attach_units(sim.units, require)
            sim.council.attach_survey(sim.surveys, require)
        sim.splits = [parse_split(**record) for record in scenario.get('splits', [])]
        sim.succession.validate_splits(sim.splits)
        sim.politics = Politics(sim, scenario)
        validate_reports(sim.actor_reports, sim.council.resources if sim.council is not None else {},
                         sim.politics.report_facts)

    def _resources_and_crises(self, scenario: dict, owners: set[str]) -> None:
        sim = self.sim
        sim.resources = (Resources(scenario, sim.stores, sim.nodes, owners)
                          if has_resource_blocks(scenario) else None)
        if sim.recon is not None:
            for cid, cfg in sim.recon.channels.items():
                sc = cfg['source_cost']
                require(not sc or sim.resources is not None and set(sc) <= set(sim.resources.sources),
                        f'{cid}: source_cost канала ссылается на неизвестный источник')
        sim.production = Production(sim, scenario)
        if sim.council is not None:
            sim.council.energy = sim.resources
            for actor, actions in sim.council.actions.items():
                for action in actions:
                    require(not action.mana or sim.resources is not None
                            and action.mana.keys() <= sim.resources.accessible_sources(actor).keys(),
                            f'{action.id}: нет полномочий на источник ресурса')
        sim.world = (World(scenario, sim.council, sim.nodes, sim.resources, sim.stores)
                      if {'crises', 'personalities', 'elite_kits'} & scenario.keys() else None)
        require(sim.world is not None or not (scenario.get('crisis_orders') or scenario.get('kit_orders')), 'Нет объявленных кризисов или комплектов')
        if sim.council is not None:
            for actor, actions in sim.council.actions.items():
                for action in actions:
                    personal = sim.world.personalities.get(actor) if sim.world is not None else None
                    require(action.ability is None or personal is not None and action.ability in personal.capabilities,
                            f'{action.id}: способность недоступна')
                    require(action.incident is None or sim.world is not None and action.incident in sim.world.crises,
                            f'{action.id}: неизвестный сигнал')
        require('effects' in scenario or 'effect_events' not in scenario, 'effect_events требует раздела effects')
        sim.effects = Effects(sim, scenario) if 'effects' in scenario else None
        if sim.effects is not None and sim.council is not None:
            sim.council.attach_effects(sim.effects)
        sim.climate = Climate(sim, scenario['climate']) if 'climate' in scenario else None
        if sim.climate is not None:
            sim.harvests.factor_fn = sim.climate.harvest_factor
        sim.demography = (Demography(sim, scenario['demography'])
                          if 'demography' in scenario else None)
        sim.infrastructure = (Infrastructure(sim, scenario['infrastructure'])
                              if 'infrastructure' in scenario else None)
        if sim.infrastructure is not None and sim.council is not None:
            sim.council.attach_infrastructure(sim.infrastructure)
        sim.labor = Labor(sim, scenario['labor']) if 'labor' in scenario else None
        sim.recipes = Recipes(sim, scenario['recipes']) if 'recipes' in scenario else None
        sim.market_pricing = MarketPricing(sim, scenario['market_pricing']) if 'market_pricing' in scenario else None
        sim.fiscal = Fiscal(sim, scenario['fiscal']) if 'fiscal' in scenario else None
        sim.finance = Finance(sim, scenario['finance']) if 'finance' in scenario else None
        sim.institutions = Institutions(sim, scenario['institutions']) if 'institutions' in scenario else None
        sim.society = Society(sim, scenario['society']) if 'society' in scenario else None
        sim.covert = Covert(sim, scenario['covert']) if 'covert' in scenario else None
        if sim.covert is not None and sim.council is not None:
            sim.council.attach_covert(sim.covert)
        sim.knowledge = Knowledge(sim, scenario['knowledge']) if 'knowledge' in scenario else None
        sim.diplomacy = (Diplomacy(sim, scenario['diplomacy'], scenario.get('diplomatic_templates'))
                         if ('diplomacy' in scenario or 'diplomatic_templates' in scenario) else None)
        if sim.diplomacy is not None and sim.council is not None:
            sim.council.handlers['diplomacy'] = sim.diplomacy.apply_action
        sim.unions = Unions(sim, scenario['unions']) if 'unions' in scenario else None
        if sim.unions is not None and sim.council is not None:
            sim.council.handlers['union'] = sim.unions.apply_action
        sim.war_dynamics = (WarDynamics(sim, scenario['war_dynamics'])
                            if 'war_dynamics' in scenario else None)
        if sim.war_dynamics is not None and sim.council is not None:
            sim.council.handlers['war_dynamics'] = sim.war_dynamics.apply_action
        sim.warfare = Warfare(sim, scenario['warfare']) if 'warfare' in scenario else None
        if sim.warfare is not None and sim.council is not None:
            sim.council.handlers['warfare'] = sim.warfare.apply_action
        sim.campaign_rules = (validate_campaign_rules(scenario['campaign'], scenario)
                              if 'campaign' in scenario else None)
        sim.archive_rules = validate_archive_rules(scenario['archive']) if 'archive' in scenario else None
        sim.generations = Generations(sim, scenario['generations']) if 'generations' in scenario else None
