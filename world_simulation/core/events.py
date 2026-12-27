from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.core.model import integer, require
from world_simulation.forces.encounters import SceneResolution
from world_simulation.forces.records import UnitOrder
from world_simulation.politics.governance import PoliticalEvent
from world_simulation.politics.splits import parse_split
from world_simulation.politics.wars import WarEvent, parse_war_event
from world_simulation.strategy.plans import ActorReport, validate_reports
from world_simulation.transport.records import DestinationEvent, PermitEvent, RoadEvent
from world_simulation.world.geography import ScaleEvent
from world_simulation.world.records import Intervention, KitOrder
from world_simulation.world.effects import EffectEvent, effect_event_record
from world_simulation.world.surveys import SurveyResult

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class ScenarioEvents:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def add_events(self, document: dict) -> None:
        sim = self.sim
        sources = {
            'events': (RoadEvent, sim.events, sim.validation.validate_events),
            'permit_events': (PermitEvent, sim.permit_events, sim.validation.validate_permit_events),
            'destination_events': (DestinationEvent, sim.destination_events, sim.validation.validate_destination_events),
            'scale_events': (ScaleEvent, sim.scales.events, sim.scales.validate),
        }
        if sim.council is not None:
            sources['actor_reports'] = (
                ActorReport, sim.actor_reports,
                lambda rows: validate_reports(rows, sim.council.resources, sim.politics.report_facts),
            )
            sources['splits'] = (parse_split, sim.splits,
                                 lambda rows: sim.succession.validate_splits(rows + sim.politics.splits))
            sources['political_events'] = (PoliticalEvent, sim.politics.events, sim.politics.validate)
        if sim.surveys is not None:
            sources['survey_results'] = (SurveyResult, sim.surveys.results, sim.surveys.validate)
        if sim.wars.enabled:
            sources['war_events'] = (parse_war_event, sim.wars.events, sim.wars.validate)
        if sim.units is not None:
            sources['unit_orders'] = (UnitOrder, sim.units.orders, sim.units.validate_orders)
        if sim.contacts is not None:
            def validate_scenes(records):
                sim.contacts.validate_resolutions(records, require, integer)
            sources['scene_resolutions'] = (SceneResolution, sim.contacts.resolutions, validate_scenes)
        if sim.world is not None:
            sources['crisis_orders'] = (Intervention, sim.world.orders, sim.world.validate_orders)
            sources['kit_orders'] = (KitOrder, sim.world.kit_orders, sim.world.validate_kits)
        if sim.effects is not None:
            sources['effect_events'] = (EffectEvent, sim.effects.events, sim.effects.validate_events)
        require(bool(document) and set(document) <= sources.keys()
                and all(isinstance(value, list) and all(isinstance(row, dict) for row in value)
                        for value in document.values()),
                f'Ожидаются массивы событий из списка: {sorted(sources)}')
        additions = {}
        for key, entries in document.items():
            model, current, validate = sources[key]
            new_events = [model(**entry) for entry in entries]
            require(all(integer(event.turn, sim.turn + 1) for event in new_events),
                    'Новые события должны быть позже последнего сыгранного хода')
            validate(current + new_events)
            additions[key] = new_events
        for key, events in additions.items():
            current = sources[key][1]
            current.extend(events)
            serialize = {'political_events': PoliticalEvent.record, 'war_events': WarEvent.record,
                         'actor_reports': ActorReport.record, 'effect_events': effect_event_record,
                         'unit_orders': UnitOrder.record}.get(key, asdict)
            sim.scenario[key] = [serialize(event) for event in current]
