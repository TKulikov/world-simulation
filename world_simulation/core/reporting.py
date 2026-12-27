from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.core.compat import legacy_source_view_key
from world_simulation.core.dispatcher import Commitment, record_id
from world_simulation.core.model import require
from world_simulation.forces.battles import DISPUTE_OBJECTIVE
from world_simulation.politics.war_history import war_summary

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class SimulationReports:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def formations(self, actor=None):
        sim = self.sim
        result = {}
        if sim.contacts is None:
            return result
        for key, form in sorted(sim.contacts.formations.items()):
            if (form.scale != 'ordinary'
                    or actor is not None and sim.allegiances.commander(key, form.owner) != actor):
                continue
            row = sim.contacts.troops.describe(form)
            row.update(owner=form.owner, node=form.node)
            if sim.units is not None and key in sim.units.units:
                unit = sim.units.units[key]
                row.update(readiness=unit.readiness, speed=sim.units.movement.speed(key), reserve=unit.reserve)
                row.update(sim.units.retreats.describe(key))
                if sim.units.fatigue is not None:
                    row.update(sim.units.fatigue.describe(key))
                if sim.morale is not None:
                    row.update(sim.morale.describe(key))
                if sim.care is not None:
                    row.update(sim.care.describe_unit(key))
                if sim.disease is not None:
                    row.update(sim.disease.describe_unit(key))
                if sim.service is not None:
                    row.update(sim.service.describe(key))
                    s_orders = sim.service.service_orders(key, actor or form.owner)
                    if s_orders:
                        row['service_orders'] = s_orders
                if sim.gear is not None:
                    row.update(sim.gear.describe(key))
                if sim.convoys is not None and key in sim.convoys.escorts:
                    row['escort'] = sim.convoys.escorts[key]
                if sim.irregular is not None and key in sim.irregular.states:
                    row['irregular'] = sim.irregular.describe(key)
                if sim.settlements.crisis_for(key):
                    row['morale_crisis'] = True
                row.update(sim.units.supply.describe(key))
                if sim.fortifications is not None:
                    commander = sim.allegiances.commander(key, form.owner)
                    if options := sim.fortifications.options(key, commander):
                        row['fort_orders'] = options
                if unit.target is not None:
                    row.update(target=unit.target, progress=unit.progress)
                if key in sim.units.marches:
                    row['march'] = list(sim.units.marches[key].path)
                if key in sim.units.reinforcement_transfers:
                    row['reinforcement'] = asdict(sim.units.reinforcement_transfers[key])
                elif options := sim.units.reinforcements.options(key, actor or form.owner):
                    row['recruitment'] = options
            result[key] = row
        return result

    def commitments(self, actor: str | None = None) -> list[dict]:
        sim = self.sim
        records = list(sim.council.commitments(actor)) if sim.council is not None else []
        for key, booking in sim.reservations.items():
            offer = sim.offers[booking.offer]
            records.append(Commitment(record_id('booking', booking.created, key), 'booking',
                                      sim.caravans[key].owner, booking.expires, booking.offer,
                                      sim.stores[offer.source].owner))
        for key, debt in sim.debts.items():
            records.append(Commitment(record_id('debt', key), 'debt', debt.debtor, debt.due, key, debt.creditor))
        for key, ride in sim.evacuations.items():
            records.append(Commitment(record_id('evacuation', key, ride.passenger), 'evacuation',
                                      sim.caravans[key].owner, None, ride.haven,
                                      sim.caravans[ride.passenger].owner))
        visible = [record for record in records if actor is None or actor in (record.owner, record.beneficiary)]
        return [asdict(record) for record in sorted(
            visible, key=lambda record: (record.due is None, record.due or 0, record.id),
        )]

    def summary(self) -> dict:
        sim = self.sim
        recent = sim.journal[-1] if sim.journal else None
        changes = {'darkness_event', 'mobile_threat', 'front', 'crisis_effect', 'crisis_transfer', 'contact', 'battle', 'battle_pending', 'booking_cancelled', 'debt_overdue', 'political_vote', 'effect_applied',
                   'actor_treaty', 'actor_split', 'political_crisis', 'political_support',
                   'political_independence', 'political_recognition', 'shortage',
                   'political_service', 'political_local_service', 'political_control', 'political_coalition',
                   'political_title', 'diplomatic_accord', 'diplomatic_guarantee', 'devastation',
                   'war_status', 'war_declared', 'contact_blocked', 'contact_cancelled',
                   'crossing_standoff', 'assault_delayed',
                   'unit_routed', 'unit_retreat', 'withdrawal_ended', 'unit_encircled', 'withdrawal_open',
                   'unit_pocket_hold', 'unit_captured', 'prisoners_released', 'post_vacated',
                   'grain_harvest', 'production', 'production_blocked', 'depot_replenished',
                   'unit_supply_crisis', 'unit_desertion', 'unit_supply_hold', 'unit_emergency_retreat',
                   'unit_recovery', 'unit_rest_blocked', 'unit_march', 'unit_move', 'unit_progress',
                   'unit_blocked', 'unit_recruitment_blocked', 'unit_shortage',
                   'unit_resupplied', 'unit_resupply_blocked',
                   'permit_policy', 'evacuation', 'front_blocked', 'front_confirmation',
                   'siege_started', 'siege_ended', 'siege_prepared', 'siege_surrender',
                   'morale_crisis', 'unit_morale_hold', 'settlement_control', 'settlement_return',
                   'pocket_started', 'pocket_ended', 'fortification_damage', 'fortification_repaired',
                   'fortification_upkeep', 'fortification_wear', 'fortification_work',
                   'fortification_work_blocked', 'fortification_built',
                   'park_deployed', 'park_used', 'park_folded', 'unit_reinforced',
                   'assault_dispute', 'assault_dispute_updated', 'assault_dispute_closed',
                   'assault_decided', 'war_goal_achieved', 'group_order_issued',
                   'group_order_fallback', 'group_order_cancelled',
                   'unit_fatigue', 'assault_review', 'capacity_queue', 'battle_factors', 'gear_check',
                   'gear_used', 'gear_repair', 'gear_supply',
                   'convoy_intercepted', 'convoy_defended', 'escort_started', 'escort_ended',
                   'care_healed', 'care_evacuated', 'care_captured', 'care_released',
                   'unit_reinforcement_dispatched', 'unit_reinforcement_delayed', 'unit_reinforcement_cancelled',
                   'mobilization_discharged', 'occupation_civil', 'occupation_control', 'occupation_resistance',
                   'obligation_once', 'obligation_payment', 'obligation_default', 'prisoners_exchanged',
                   'season_changed', 'naval_landing', 'naval_intercepted', 'naval_defended',
                   'irregular_detected', 'irregular_hidden', 'unit_morale',
                   'unit_morale_refusal', 'unit_morale_retreat',
                   'unit_sick', 'unit_sick_return', 'unit_disease_death', 'unit_sick_invalid',
                   'disease_epidemic', 'care_outcome', 'disabled_labor',
                   'service_demobilized', 'service_cadre', 'war_support'}
        pending = {}
        for turn in sim.journal:
            for entry in turn['entries']:
                key = (entry['subject'], entry.get('objective'))
                if entry['kind'] == 'contact_pending':
                    pending[key] = entry
                elif entry['kind'] in ('contact', 'contact_cancelled'):
                    pending.pop(key, None)
        if sim.wars.enabled and sim.contacts is not None:
            pending = {key: entry for key, entry in pending.items() if key in sim.contacts.pending}
        dispute_requests = ([
            {'kind': 'assault_dispute', 'node': node, 'objective': DISPUTE_OBJECTIVE,
             'sides': dict(row.sides), 'outcomes': list(row.outcomes), 'since': row.since,
             'text': 'Спорные штурмы ожидают решения ведущего'}
            for node, row in sorted(sim.units.battles.disputes.items())
        ] if sim.units is not None else [])
        return {
            'turn': sim.turn,
            'date': recent['end'] if recent else sim.start.isoformat(),
            **({'completed_turns': len(sim.journal)} if sim.strategy.paused else {}),
            **({'domain': sim.world.domain.snapshot()} if sim.world and sim.world.domain else {}),
            **({'mobile_threats': roaming} if sim.world and (roaming := {
                key: domain.snapshot() for key, domain in sim.world.domains.items()
                if not domain.primary and sim.world.fronts[key].status == 'active'
            }) else {}),
            **({'political_weight': sim.allegiances.weight()} if sim.allegiances.regions else {}),
            **({'wars': war_summary(sim.wars, sim.journal)} if sim.wars.enabled else {}),
            **({'formations': self.formations(), 'personnel': sim.contacts.balance.summary()}
                if sim.contacts is not None else {}),
            **({'sieges': sim.units.sieges.summary()} if sim.units and sim.units.sieges.active else {}),
            **({'pockets': sim.pockets.snapshot()} if sim.pockets is not None else {}),
            **({'prisoners': sim.units.retreats.prisoners.snapshot()}
               if sim.units is not None and (sim.units.retreats.rules or any(
                   war.surrender is not None for war in sim.wars.rules.values())) else {}),
            **({'fortifications': sim.fortifications.summary()} if sim.fortifications is not None else {}),
            **({'settlements': sim.settlements.summary()} if sim.settlements.sites else {}),
            **({'wounded_care': {owner: sim.care.totals(owner)
                                 for owner in sim.wallets} if sim.care is not None else {}}),
            **({'convoy_losses': {'lost': dict(sim.convoys.lost), 'held': dict(sim.convoys.held)}}
               if sim.convoys is not None else {}),
            **({'gear_spent': dict(sim.gear.consumed)} if sim.gear is not None else {}),
            **({'mobilization': sim.mobilization.summary()} if sim.mobilization is not None else {}),
            **({'occupation_policy': sim.occupation_policy.summary()} if sim.occupation_policy is not None else {}),
            **({'war_cost': sim.war_cost.summary()} if sim.war_cost is not None else {}),
            **({'war_support': sim.war_support.summary()} if sim.war_support is not None else {}),
            **({'obligations': sim.obligations.summary()} if sim.obligations is not None else {}),
            **({'irregular': sim.irregular.summary()} if sim.irregular is not None else {}),
            **({'morale': sim.morale.summary()} if sim.morale is not None else {}),
            **({'disease': sim.disease.summary()} if sim.disease is not None else {}),
            **({'disabled_labor': sim.disabled_pool.summary()}
               if sim.disabled_pool is not None else {}),
            **({'service': sim.service.summary()} if sim.service is not None else {}),
            **({'siege_parks': sim.siege_parks.snapshot()} if sim.siege_parks is not None else {}),
            'fronts': ({key: vars(front).copy() for key, front in sim.world.fronts.items()
                        if front.status == 'active'} if sim.world is not None else {}),
            'changes': ([entry for entry in recent['entries'] if entry['kind'] in changes] if recent else []),
            'conflicts': ([entry for entry in recent['entries']
                           if entry['kind'] == 'report' and 'Противоречивое' in entry['text']]
                          if recent else []),
            'gm_requests': list(pending.values()) + dispute_requests + [
                {'node': node, 'scale': scale, 'text': 'Требуется исход детальной сцены'}
                for node, scale in sim.scales.focus.items() if sim.scales.is_tactical(node)
            ] + ([{'crisis': key, 'node': sim.world.fronts[key].location or front.node, 'scene': front.scene,
                   'toward': front.toward, 'author_intent': front.author_intent}
                  for key, front in sim.world.crises.items() if front.scene is not None
                  and sim.world.fronts[key].status == 'active'] if sim.world is not None else []),
            'open_requests': (
                [{'kind': 'permit', 'subject': key, 'route': caravan.pending}
                 for key, caravan in sim.caravans.items() if caravan.pending is not None]
                + [{'kind': 'field_help', 'subject': key, 'since': caravan.help_since}
                   for key, caravan in sim.caravans.items() if caravan.help_since is not None]
                + ([{'kind': 'diplomacy', **asdict(request)}
                    for requests in sim.council.inboxes.values() for request in requests]
                   if sim.council is not None else [])
            ),
            'survey_requests': sim.surveys.open_requests() if sim.surveys is not None else [],
            'next_deadlines': self.commitments()[:10],
            **({'strategy': sim.strategy.summary()} if sim.strategy.enabled else {}),
            **({'pending_days': sim.pending_days} if sim.pending_days else {}),
        }

    def inspect(self, actor: str | None, with_journal: bool) -> dict:
        sim = self.sim
        if actor is None:
            result = {'turn': sim.turn, 'state': sim.checkpoints.snapshot(), 'commitments': self.commitments()}
            if sim.allegiances.regions:
                result['political_weight'] = sim.allegiances.weight()
            if sim.map is not None:
                result['map'] = sim.map
            if sim.world is not None:
                result['personalities'] = {key: asdict(value) for key, value in sim.world.personalities.items()}
                result['elite_kits'] = {key: asdict(value) for key, value in sim.world.kits.items()}
            if with_journal:
                result['journal'] = sim.journal
            return result
        require(sim.council is not None and actor in sim.council.resources,
                f'Неизвестный актор: {actor}')
        view = sim.council.actor_view(actor)
        offices = sim.politics.offices(actor)
        evidence = sim.strategy.evidence(actor)
        result = {
            'turn': sim.turn, 'actor': actor, 'resources': view.resources,
            'profile': dict(sim.council.profiles[actor]),
            **({'formations': self.formations(actor)} if sim.contacts is not None else {}),
            **({'fortifications': forts} if sim.fortifications is not None
               and (forts := sim.fortifications.summary(actor)) else {}),
            **({'settlements': sites} if (sites := sim.settlements.summary(actor)) else {}),
            **({'wounded_care': sim.care.totals(actor)} if sim.care is not None else {}),
            **({'disease': sim.disease.summary(actor)} if sim.disease is not None else {}),
            **({'mobilization': sim.mobilization.summary(actor)} if sim.mobilization is not None else {}),
            **({'occupation_policy': sim.occupation_policy.summary(actor)}
               if sim.occupation_policy is not None else {}),
            **({'war_cost': sim.war_cost.visible(actor)} if sim.war_cost is not None else {}),
            **({'war_support': sim.war_support.visible(actor)} if sim.war_support is not None else {}),
            **({'service': sim.service.summary(actor)} if sim.service is not None else {}),
            **({'obligations': sim.obligations.summary(actor)} if sim.obligations is not None else {}),
            **({'offices': offices} if offices else {}),
            'survey_requests': ([row for row in sim.surveys.open_requests() if row['actor'] == actor]
                                if sim.surveys is not None else []),
            'survey_findings': ([row for row in sim.surveys.snapshot()['findings'] if row['actor'] == actor]
                                if sim.surveys is not None else []),
            'personality': (asdict(sim.world.personalities[actor]) if sim.world is not None
                            and actor in sim.world.personalities else None),
            'goal_status': {
                goal.id: {'value': view.resources[goal.resource],
                          'status': ('scheduled' if sim.turn < goal.starts else
                                     'fulfilled' if view.resources[goal.resource] >= goal.minimum else
                                     'expired' if sim.turn > goal.deadline else 'open')}
                for goal in view.goals
            },
            'goals': [asdict(goal) for goal in view.goals],
            'projects': [asdict(project) for project in view.projects],
            legacy_source_view_key(): view.mana,
            'posts': ({key: holder for key, holder in sim.contacts.holders.items()
                       if sim.contacts.posts[key].owner == actor} if sim.contacts is not None else {}),
            'relations': view.relations,
            **({'wars': wars} if (wars := sim.wars.visible(actor)) else {}),
            **({'prisoners': prisoners} if sim.units is not None
               and (sim.units.retreats.rules or any(war.surrender is not None for war in sim.wars.rules.values()))
               and (prisoners := sim.units.retreats.prisoners.visible(actor)) else {}),
            **({'political_support': support} if (support := sim.allegiances.visible(actor)) else {}),
            **({'independence_claims': claims} if (claims := sim.allegiances.visible_claims(actor)) else {}),
            **({'service_terms': terms} if (terms := sim.allegiances.feudal.visible(actor)) else {}),
            **({'coalitions': groups} if (groups := sim.allegiances.feudal.visible_coalitions(actor)) else {}),
            **({'titles': titles} if (titles := sim.allegiances.succession.visible(actor)) else {}),
            **({'local_services': services} if (services := sim.allegiances.services.visible(actor)) else {}),
            **({'diplomatic_accords': accords} if (accords := sim.allegiances.accords.visible(actor)) else {}),
            **({'reconnaissance': sim.recon.visible(actor)} if sim.recon is not None else {}),
            **({'covert': sim.covert.visible(actor)} if sim.covert is not None else {}),
            **({'infrastructure': sim.infrastructure.visible(actor)} if sim.infrastructure is not None else {}),
            **({'demography': sim.demography.visible(actor)} if sim.demography is not None else {}),
            **({'labor': sim.labor.visible(actor)} if sim.labor is not None else {}),
            **({'recipes': sim.recipes.visible(actor)} if sim.recipes is not None else {}),
            **({'market_pricing': sim.market_pricing.visible(actor)} if sim.market_pricing is not None else {}),
            **({'fiscal': sim.fiscal.visible(actor)} if sim.fiscal is not None else {}),
            **({'finance': sim.finance.visible(actor)} if sim.finance is not None else {}),
            **({'institutions': sim.institutions.visible(actor)} if sim.institutions is not None else {}),
            **({'society': sim.society.visible(actor)} if sim.society is not None else {}),
            **({'knowledge': sim.knowledge.visible(actor)} if sim.knowledge is not None else {}),
            **({'diplomacy': sim.diplomacy.visible(actor)} if sim.diplomacy is not None else {}),
            **({'unions': sim.unions.visible(actor)} if sim.unions is not None else {}),
            **({'war_dynamics': sim.war_dynamics.visible(actor)} if sim.war_dynamics is not None else {}),
            **({'warfare': sim.warfare.visible(actor)} if sim.warfare is not None else {}),
            **({'local_control': control} if (control := sim.allegiances.feudal.known_nodes(actor)) else {}),
            'transit': sim.council.transit_until(actor, known=True),
            'commitments': self.commitments(actor),
            'observations': [asdict(request) for _, request in sorted(view.observations.items())],
            'reports': sim.council.reports[actor],
            'incidents': sim.world.reports[actor] if sim.world is not None else [],
            **({'strategic': sim.strategy.actor_summary(actor)} if sim.strategy.enabled else {}),
            **({'evidence': evidence} if sim.actor_reports or sim.allegiances.enabled or sim.wars.enabled
               or any(row.get('kind') in ('battle_report', 'contact_report', 'unit_supply_crisis',
                                          'fortification_report', 'morale_crisis', 'settlement_report')
                      for row in evidence) else {}),
        }
        if with_journal:
            result['journal'] = [
                {'turn': entry['turn'], 'entries': [
                    item for item in entry['entries']
                    if item['subject'] == actor and item['kind'].startswith('actor_')
                ]}
                for entry in sim.journal
            ]
        return result
