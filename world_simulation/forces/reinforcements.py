from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from world_simulation.core.graph import distance_graph, shortest_distances
from world_simulation.core.model import (
    combat_points, combat_rating, combat_value, integer, named_records, require,
)
from world_simulation.forces.battles import OCCUPATION
from world_simulation.forces.records import Recruitment, ReinforcementSite, ReinforcementTransfer

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class Reinforcements:
    def __init__(self, roster: "Units", data: dict):
        self.roster = roster
        simulation = roster.simulation
        self.sites = (
            named_records(data, 'reinforcement_sites', ReinforcementSite) if 'reinforcement_sites' in data else {}
        )
        pools = simulation.council.resources if simulation.council is not None else {}
        for node, site in self.sites.items():
            require(node in simulation.nodes and isinstance(site.store, str) and site.store in simulation.stores
                    and simulation.stores[site.store].node == node
                    and integer(site.cost, 1) and combat_rating(site.amount) and combat_rating(site.max_combat)
                    and 0 < site.amount <= site.max_combat,
                    f'{node}: для пополнения нужны местный склад, стоимость, размер и предел боевой силы')
            if site.recruitment is None:
                continue
            terms = named_records({'recruitment': {node: site.recruitment}}, 'recruitment', Recruitment)[node]
            require(isinstance(terms.actor, str) and terms.actor in pools
                    and isinstance(terms.resource, str) and terms.resource in pools[terms.actor]
                    and integer(terms.cost, 1) and isinstance(terms.authorized, list)
                    and all(isinstance(actor, str) and actor != terms.actor
                            and (actor in pools or actor in simulation.wallets) for actor in terms.authorized)
                    and len(set(terms.authorized)) == len(terms.authorized),
                    f'{node}: для набора нужны ресурс местного актора, стоимость и допустимые стороны')
            require((terms.origin is None or isinstance(terms.origin, str) and terms.origin in simulation.nodes)
                    and integer(terms.speed, 1) and (terms.origin is not None or terms.speed == 1),
                    f'{node}: для подвоза нужны известный узел резерва и положительная целая скорость')
            self.sites[node] = replace(site, recruitment=terms)
        self.transfers: dict[str, ReinforcementTransfer] = {}

    def node_holder(self, node):
        roster = self.roster
        sim = roster.simulation
        owner = sim.map['places'][node].get('owner') if sim.map is not None else None
        return roster.contacts.claims.get(node, {}).get(OCCUPATION, owner)

    def reinforcement_delay(self, unit, owner, origin, node, speed):
        roster = self.roster
        sim = roster.simulation
        if origin == node:
            return 0
        graph = distance_graph(
            (edge.nodes, edge.cost) for key, edge in sim.edges.items()
            if roster.movement.allowed(unit, key, owner)
            and all(self.node_holder(end) in (None, owner) and sim.scales.focus.get(end) != 'pf2e'
                    for end in edge.nodes)
        )
        distance = shortest_distances(graph, origin, node).get(node)
        return None if distance is None else (distance + speed - 1) // speed

    def reinforce(self, key, node, note, *, arriving=False):
        roster = self.roster
        sim = roster.simulation
        form, unit = roster.forms[key], roster.units[key]
        site = self.sites.get(node)
        if (site is None or form.node != node or unit.target is not None or key in roster.marches
                or unit.missed_streak or sim.scales.focus.get(node) == 'pf2e'
                or key in self.transfers and not arriving):
            return False
        holder = self.node_holder(node)
        store = sim.stores[site.store]
        current = combat_points(form.combat)
        gain = min(combat_points(site.amount), combat_points(site.max_combat) - current)
        if store.owner != form.owner or holder not in (None, form.owner) or gain <= 0:
            return False
        terms = site.recruitment
        if terms is not None:
            council = sim.council
            pool = council.resources[terms.actor]
            retained = council.retained[terms.actor].get(terms.resource, 0)
            if (form.owner != terms.actor and (holder != form.owner or form.owner not in terms.authorized)
                    or pool[terms.resource] - retained < terms.cost):
                return False
            if not arriving:
                already_requested = sum(
                    other.cost for transfer in self.transfers.values()
                    if (other := self.sites[transfer.node].recruitment).actor == terms.actor
                    and other.resource == terms.resource
                )
                if pool[terms.resource] - retained - already_requested < terms.cost:
                    return False
                if terms.origin is not None and terms.origin != node:
                    delay = self.reinforcement_delay(unit, form.owner, terms.origin, node, terms.speed)
                    if delay is None:
                        return False
                    due = sim.turn + delay
                    self.transfers[key] = ReinforcementTransfer(node, form.owner, sim.turn, due)
                    note('unit_reinforcement_dispatched', key, 'Назначен подвоз пополнения',
                         origin=terms.origin, node=node, due=due, people=terms.cost)
                    return True
        if not sim.issue_inventory(site.store, site.cost):
            return False
        recruitment = {}
        if terms is not None:
            pool[terms.resource] -= terms.cost
            net = council.net_production
            net[terms.resource] = net.get(terms.resource, 0) - terms.cost
            recruitment = {'recruitment': {'actor': terms.actor, 'resource': terms.resource, 'spent': terms.cost}}
        roster.forms[key] = replace(form, combat=combat_value(current + gain))
        note('unit_reinforced', key, 'Формирование получило пополнение', node=node,
             store=site.store, resource=store.resource, spent=site.cost, gained=combat_value(gain),
             combat=roster.forms[key].combat, readiness=unit.readiness, **recruitment)
        return True

    def advance_reinforcements(self, turn, note):
        roster = self.roster
        transfers = self.transfers
        for key, transfer in sorted(transfers.items(), key=lambda item: (item[1].due, item[0])):
            terms = self.sites[transfer.node].recruitment
            unit, form = roster.units.get(key), roster.forms.get(key)
            delay = None
            if (unit is not None and form.owner == transfer.owner and form.node == transfer.node
                    and unit.target is None and key not in roster.marches and key not in roster.battles.assaults):
                delay = self.reinforcement_delay(unit, form.owner, terms.origin, transfer.node, terms.speed)
            if delay is not None:
                due = max(transfer.due, transfer.started + delay)
                if due > turn:
                    if due != transfer.due:
                        transfers[key] = replace(transfer, due=due)
                        note('unit_reinforcement_delayed', key, 'Срок подвоза увеличен',
                             node=transfer.node, due=due)
                    continue
                if self.reinforce(key, transfer.node, note, arriving=True):
                    del transfers[key]
                    continue
            del transfers[key]
            note('unit_reinforcement_cancelled', key, 'Подвоз пополнения отменён', node=transfer.node)

    def snapshot(self):
        if not self.transfers:
            return {}
        return {'reinforcement_transfers': {key: asdict(value) for key, value in self.transfers.items()}}

    def restore(self, state):
        transfers = (named_records(state, 'reinforcement_transfers', ReinforcementTransfer)
                     if 'reinforcement_transfers' in state else {})
        for key, transfer in transfers.items():
            require(isinstance(transfer.node, str) and transfer.node in self.sites
                    and key in self.roster.units and isinstance(transfer.owner, str)
                    and integer(transfer.started, 1) and integer(transfer.due, transfer.started + 1)
                    and transfer.started <= self.roster.simulation.turn and transfer.due >= self.roster.simulation.turn,
                    'Некорректная запись о подвозе пополнения')
            terms = self.sites[transfer.node].recruitment
            require(terms is not None and terms.origin is not None and terms.origin != transfer.node,
                    'Для подвоза пополнения нужен удалённый резерв')
        self.transfers = transfers
