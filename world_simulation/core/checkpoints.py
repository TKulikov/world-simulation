from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.core.persistence import checkpoint

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class SimulationCheckpoint:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def snapshot(self) -> dict:
        sim = self.sim
        return {
            'wallets': dict(sim.wallets),
            'stores': {key: {name: value for name, value in asdict(store).items()
                             if name != 'resource' or value != 'grain'} for key, store in sim.stores.items()},
            'caravans': {
                key: {name: value for name, value in asdict(caravan).items()
                      if (sim.version == 2 or name not in ('capacity', 'profile'))
                      and (name not in ('denied_passes', 'priority', 'aid_recipients', 'help_since', 'observed_permits', 'permit_issued', 'offer_issued', 'suspended_routes') or value)
                      and (name != 'origin_store' or sim.convoys is not None and value)
                      and (name != 'evacuation_price' or value is not None)}
                for key, caravan in sim.caravans.items()
            },
            'closed_edges': sorted(sim.closed),
            **({'store_losses': dict(sim.inventory.extra_destroyed)} if sim.inventory.extra_destroyed else {}),
            **({'effects': sim.effects.snapshot()} if sim.effects is not None else {}),
            **({'covert': sim.covert.snapshot()} if sim.covert is not None else {}),
            **({'infrastructure': sim.infrastructure.snapshot()} if sim.infrastructure is not None else {}),
            **({'climate': sim.climate.snapshot()} if sim.climate is not None else {}),
            **({'demography': sim.demography.snapshot()} if sim.demography is not None else {}),
            **({'labor': sim.labor.snapshot()} if sim.labor is not None else {}),
            **({'recipes': sim.recipes.snapshot()} if sim.recipes is not None else {}),
            **({'market_pricing': sim.market_pricing.snapshot()} if sim.market_pricing is not None else {}),
            **({'fiscal': sim.fiscal.snapshot()} if sim.fiscal is not None else {}),
            **({'finance': sim.finance.snapshot()} if sim.finance is not None else {}),
            **({'institutions': sim.institutions.snapshot()} if sim.institutions is not None else {}),
            **({'society': sim.society.snapshot()} if sim.society is not None else {}),
            **({'knowledge': sim.knowledge.snapshot()} if sim.knowledge is not None else {}),
            **({'diplomacy': sim.diplomacy.snapshot()} if sim.diplomacy is not None else {}),
            **({'unions': sim.unions.snapshot()} if sim.unions is not None else {}),
            **({'war_dynamics': sim.war_dynamics.snapshot()} if sim.war_dynamics is not None else {}),
            **({'warfare': sim.warfare.snapshot()} if sim.warfare is not None else {}),
            **({'money_external': sim.money_external} if getattr(sim, 'money_external', 0) else {}),
            **({'surveys': sim.surveys.snapshot()} if sim.surveys is not None and (sim.surveys.requests or sim.surveys.findings) else {}),
            **({'recon': sim.recon.snapshot()} if sim.recon is not None else {}),
            **({'units': sim.units.snapshot()} if sim.units is not None else {}),
            **({'gear': sim.gear.snapshot()} if sim.gear is not None else {}),
            **({'convoys': sim.convoys.snapshot()} if sim.convoys is not None else {}),
            **({'care': sim.care.snapshot()} if sim.care is not None else {}),
            **({'disabled_pool': sim.disabled_pool.snapshot()} if sim.disabled_pool is not None else {}),
            **({'disease': sim.disease.snapshot()} if sim.disease is not None else {}),
            **({'mobilization': sim.mobilization.snapshot()} if sim.mobilization is not None else {}),
            **({'morale': sim.morale.snapshot()} if sim.morale is not None else {}),
            **({'service': sim.service.snapshot()} if sim.service is not None else {}),
            **({'occupation_policy': sim.occupation_policy.snapshot()}
               if sim.occupation_policy is not None else {}),
            **({'obligations': sim.obligations.snapshot()} if sim.obligations is not None else {}),
            **({'irregular': sim.irregular.snapshot()} if sim.irregular is not None else {}),
            **({'wars': sim.wars.snapshot()} if sim.wars.enabled else {}),
            **({'war_goals': sim.war_goals.snapshot()} if sim.war_goals is not None else {}),
            **({'war_support': sim.war_support.snapshot()} if sim.war_support is not None else {}),
            **({'war_cost': sim.war_cost.snapshot()}
               if sim.war_cost is not None and sim.war_cost.mode == 'incremental' else {}),
            **({'generations': sim.generations.snapshot()} if getattr(sim, 'generations', None) is not None else {}),
            **({'pockets': sim.pockets.snapshot()} if sim.pockets is not None else {}),
            **({'settlements': sim.settlements.snapshot()} if sim.settlements.sites else {}),
            **({'fortifications': sim.fortifications.snapshot()} if sim.fortifications is not None else {}),
            **({'siege_parks': sim.siege_parks.snapshot()} if sim.siege_parks is not None else {}),
            **({'scales': dict(sim.scales.focus)} if sim.scales.focus else {}),
            **({'resources': sim.resources.snapshot()} if sim.resources is not None else {}),
            **({'production': dict(sim.production.produced)} if sim.production.sites else {}),
            **({'depot_replenishment': dict(sim.depot_supply.batches)} if sim.depot_supply.rules else {}),
            **({'world': sim.world.snapshot()} if sim.world is not None else {}),
            **({'market': {'listings': dict(sim.market), 'depots': dict(sim.reported_depots), 'queue': [list(row) for row in sorted(sim.market_bulletins.entries)],
                           'serial': sim.market_bulletins.serial}} if sim.market_delay else {}),
            **({'debts': {key: asdict(value) for key, value in sim.debts.items()}} if sim.debts else {}),
            **({'evacuations': {key: asdict(value) for key, value in sim.evacuations.items()}}
               if sim.evacuations else {}),
            **({'contacts': sim.contacts.snapshot()} if sim.contacts is not None else {}),
            **({'reservations': {key: asdict(value) for key, value in sim.reservations.items()}}
               if sim.reservations else {}),
            **({'council': sim.council.snapshot()} if sim.council is not None else {}),
            **({'political_splits': [asdict(split) for split in sim.politics.splits]}
               if sim.politics.splits else {}),
            **({'allegiances': sim.allegiances.snapshot()} if sim.allegiances.enabled else {}),
            **sim.politics.snapshot(),
            **({'depots': {key: depot.record() for key, depot in sim.depots.items()},
                'consumed_supply': dict(sim.consumed_supply)} if sim.version == 2 else {}),
        }

    def save(self) -> dict:
        sim = self.sim
        doc = checkpoint({
            'scenario': deepcopy(sim.scenario), 'turn': sim.turn, 'state': self.snapshot(),
            'queue': [list(entry) for entry in sorted(sim.queue)], 'serial': sim.messages.serial,
            'journal': deepcopy(sim.journal),
            **({'legacy_contacts_through': min(len(sim.journal), sim.contacts.legacy_through)}
               if sim.journal and sim.contacts is not None and sim.contacts.legacy_through else {}),
            **({'strategy': deepcopy(sim.strategy.snapshot())} if sim.strategy.enabled else {}),
            **({'planning': deepcopy(sim.current)} if sim.strategy.paused else {}),
            **({'pending_days': sim.pending_days} if sim.pending_days else {}),
        })
        if getattr(sim, 'archive_rules', None) is not None:
            from world_simulation.core.archive import build_archive_save
            return build_archive_save(doc, sim.archive_rules)
        return doc
