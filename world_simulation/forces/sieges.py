"""Осада узлов через удержание подходов обычными формированиями."""

from dataclasses import asdict, dataclass, field, replace

from world_simulation.core.model import combat_points, combat_value, integer, named_records, require
from world_simulation.forces.battles import OCCUPATION


def check_surrender_depots(sim, data):
    if sim.splits or sim.politics.splits or sim.allegiances.services.owners:
        return
    initial = sim.scenario.get('depots', {})
    expected = {name: (row['owner'], list(row.get('authorized', []))) for name, row in initial.items()}
    for turn in data['journal']:
        for entry in turn['entries']:
            if entry['kind'] == 'wd_depot_terms' and entry.get('depot') in expected:
                expected[entry['depot']] = (entry['owner'], list(entry['authorized']))
                continue
            if entry['kind'] != 'siege_surrender' or entry.get('supplies') not in ('transfer', 'shared'):
                continue
            for name, depot in sim.depots.items():
                if depot.node != entry['subject']:
                    continue
                owner, authorized = expected[name]
                if entry['recipient'] not in authorized:
                    authorized = [*authorized, entry['recipient']]
                if entry['supplies'] == 'shared' and entry['defender'] not in authorized:
                    authorized = [*authorized, entry['defender']]
                expected[name] = (entry['recipient'], authorized)
    require(all((sim.depots[name].owner, sim.depots[name].authorized) == value
                for name, value in expected.items()), 'Доступ к складам после капитуляции расходится с журналом')


@dataclass(frozen=True)
class Siege:
    authority: str
    owner: str
    target: str
    opponent: str
    edge: str
    prepared_turn: int | None = field(default=None, compare=False)

    def record(self):
        return {name: value for name, value in asdict(self).items() if value is not None}


class Sieges:
    def __init__(self, units):
        self.units = units
        self.active: dict[str, Siege] = {}
        self.established: dict[str, Siege] = {}
        self.approaches: dict[str, list[tuple[str, str]]] = {}

    def defended_by(self, target, opponent):
        units = self.units
        if target in units.simulation.settlements.sites:
            return units.node_holder(target) == opponent
        holder = units.contacts.claims.get(target, {}).get(OCCUPATION)
        if holder is None:
            holder = units.fort_holder(target)
        if holder is not None:
            return holder == opponent
        regional_map = units.simulation.map
        if regional_map is not None and regional_map['places'][target].get('owner') == opponent:
            return True
        return any(form.owner == opponent and units.contacts.present(key, target)
                   for key, form in units.forms.items())

    def start(self, key, order, note):
        units = self.units
        unit, form = units.units[key], units.forms[key]
        if (unit.target is not None or not units.battles.ready(key)
                or key in units.contacts.holders.values()
                or order.opponent == form.owner
                or not self.defended_by(order.target, order.opponent)
                or (unit.reserve < unit.upkeep and units.depot(form, unit) is None)):
            return False
        edge = next((name for name, road in sorted(units.simulation.edges.items())
                     if set(road.nodes) == {form.node, order.target}
                     and units.allowed(unit, name, form.owner)), None)
        if edge is None:
            return False
        siege = Siege(order.authority, form.owner, order.target, order.opponent, edge)
        if self.active.get(key) != siege:
            self.cancel(key, note)
            self.active[key] = siege
            note('siege_started', key, 'Назначена блокада подхода', **siege.record())
        units.marches.pop(key, None)
        return True

    def works_value(self, target):
        regional_map = self.units.simulation.map
        if regional_map is None:
            return 0
        return combat_points(regional_map['places'][target].get('siege_reduction', 0))

    def prepare_works(self, key, order, note):
        siege = self.active.get(key)
        if (siege is None or siege.target != order.target or siege.prepared_turn is not None
                or self.established.get(key) != siege):
            return False
        reduction = self.works_value(siege.target)
        units = self.units
        forts = units.simulation.fortifications
        if forts is not None and siege.target in forts.sites and not forts.remaining(siege.target):
            return False
        unit = units.units[key]
        if (not reduction or not units.allowed(unit, siege.edge, siege.owner)
                or (unit.reserve < unit.upkeep and units.depot(units.forms[key], unit) is None)):
            return False
        self.active[key] = replace(siege, prepared_turn=order.turn)
        note('siege_prepared', key, 'Подход подготовлен к штурму', target=siege.target,
             edge=siege.edge, reduction=combat_value(reduction))
        return True

    def reduction(self, key, order, edge):
        siege = self.active.get(key)
        if (siege is None or siege.prepared_turn is None or siege.prepared_turn >= order.turn
                or (siege.target, siege.opponent, siege.edge) != (order.target, order.opponent, edge)):
            return 0
        return self.works_value(siege.target)

    def cancel(self, key, note):
        siege = self.active.pop(key, None)
        if siege is not None:
            note('siege_ended', key, 'Блокада подхода снята', **siege.record())

    def opposing(self, node, defender, *, established=False):
        return {key: siege for key, siege in self.active.items()
                if siege.target == node and siege.opponent == defender
                and (not established or self.established.get(key) == siege)
                and self.can_hold(key, siege)}

    def isolated(self, node, defender, sieges):
        sim = self.units.simulation
        blocked = {siege.edge for siege in sieges if sim.wars.hostile(siege.owner, defender)}
        wf = getattr(sim, 'warfare', None)
        if wf is not None:
            blocked |= wf.blockade_edges_against(node, defender)
        return all(edge in sim.closed or sim.road_hazard(edge) is not None or edge in blocked
                   for edge, road in sim.edges.items() if node in road.nodes)

    def exit_target(self, key, node, defender):
        units = self.units
        unit = units.units[key]
        choices = {}
        for edge, road in units.simulation.edges.items():
            if node not in road.nodes or not units.movement.allowed(unit, edge, defender):
                continue
            target = road.nodes[1 - road.nodes.index(node)]
            if (units.entry_restricted(target, defender)
                    or not units.simulation.politics.allows_move(defender, target, unit)
                    or units.simulation.scales.is_tactical(target)
                    or any(units.simulation.wars.hostile(defender, other.owner)
                           and units.contacts.present(other_key, target)
                           for other_key, other in units.forms.items())):
                continue
            choices[target] = min(choices.get(target, road.cost), road.cost)
        ranked = sorted(choices, key=lambda place: (units.node_holder(place) != defender, choices[place], place))
        return ranked[0] if ranked else None

    def disarm_unit(self, key, node, defender, note):
        units = self.units
        form = units.forms[key]
        troops = dict(form.troops)
        units.set_composition(key, units.troops.with_counts(form, {}))
        units.contacts.clear_losses(key)
        reserves = {}
        for kind, count in sorted(troops.items()):
            resource = units.troops.return_to_reserve(units.simulation.council, defender, kind, count)
            if resource:
                reserves[resource] = reserves.get(resource, 0) + count
        note('unit_disarmed', key, 'Гарнизон разоружён при капитуляции', owner=defender,
             node=node, troops=troops, people=sum(troops.values()), reserves=reserves)

    def apply_surrender_rule(self, rule, war, target, defender, recipient, note):
        units = self.units
        sim = units.simulation
        if rule.supplies != 'keep':
            for name, depot in sorted(sim.depots.items()):
                if depot.node != target:
                    continue
                authorized = list(depot.authorized)
                if recipient not in authorized:
                    authorized.append(recipient)
                owner = depot.owner
                if rule.supplies == 'transfer':
                    owner = recipient
                elif rule.supplies == 'shared':
                    owner = recipient
                    if defender not in authorized:
                        authorized.append(defender)
                sim.depots[name] = replace(depot, owner=owner, authorized=authorized)
        garrison = sorted(
            group for group, form in units.forms.items()
            if group in units.units and form.owner == defender and form.node == target
            and units.simulation.mobility.ground_capable(group) and group not in units.retreats.active
            and units.contacts.present(group, target))
        for group in garrison:
            mode = rule.garrison
            if mode == 'stay':
                continue
            units.battles.cancel(group)
            self.cancel(group, note)
            units.marches.pop(group, None)
            if sim.siege_parks is not None:
                sim.siege_parks.cancel(group, note)
            if group in units.reinforcement_transfers:
                units.reinforcements.cancel(group, note, 'surrender')
            if mode == 'exit':
                destination = self.exit_target(group, target, defender)
                if destination is None:
                    mode = rule.fallback
                else:
                    units.stop(units.units[group])
                    units.forms[group] = replace(units.forms[group], node=destination)
                    units.contacts.clear_losses(group)
                    units.contacts.vacate(group, note)
                    note('unit_move', group, 'Гарнизон выведен по условиям капитуляции',
                         node=destination, reason='surrender_exit')
                    continue
            if mode == 'capture':
                units.retreats.capture(group, recipient, 'siege_surrender', note)
            elif mode == 'disarm':
                units.stop(units.units[group])
                units.contacts.vacate(group, note)
                self.disarm_unit(group, target, defender, note)

    def surrender(self, key, order, note):
        units = self.units
        target = order.target
        defender = units.forms[key].owner
        recipient = order.opponent
        if units.forms[key].node != target or units.units[key].target is not None:
            return False
        if units.simulation.scales.is_tactical(target):
            return False
        if units.node_holder(target) != defender:
            return False
        if target in units.simulation.settlements.sites and not units.simulation.mobility.ground_capable(key):
            return False
        opposing_sieges = self.opposing(target, defender)
        if ({siege.owner for siege in opposing_sieges.values()} != {recipient}
                or not any(self.established.get(group) == siege for group, siege in opposing_sieges.items())):
            return False
        assaults = {group: assault for group, assault in units.battles.assaults.items()
                    if assault.target == target}
        if any(units.forms[group].owner not in (defender, recipient) for group in assaults):
            return False
        war = units.simulation.wars.between(defender, recipient)
        rule = units.simulation.wars.rules[war].surrender if war in units.simulation.wars.rules else None
        if rule is not None and (rule.garrison != 'stay' or rule.supplies != 'keep'):
            sim = units.simulation
            local_depots = [name for name, depot in sim.depots.items() if depot.node == target]
            if (any(depot.price != 0 for depot in sim.depots.values() if depot.node == target)
                    or any(name in sim.allegiances.services.owners for name in local_depots)):
                return False
        units.contacts.claims.setdefault(target, {})[OCCUPATION] = recipient
        units.marches.pop(key, None)
        for group, assault in assaults.items():
            if units.forms[group].owner == recipient and assault.opponent == defender:
                units.stop(units.units[group])
                units.battles.cancel(group)
        extra = ({'garrison': rule.garrison, 'supplies': rule.supplies}
                 if rule is not None and (rule.garrison != 'stay' or rule.supplies != 'keep') else {})
        note('siege_surrender', target, 'Военный контроль передан при капитуляции', defender=defender,
             recipient=recipient, unit=key, **extra)
        if rule is not None:
            self.apply_surrender_rule(rule, war, target, defender, recipient, note)
        for actor in (defender, recipient):
            note('siege_report', actor, 'Получено донесение о капитуляции',
                 node=target, defender=defender, recipient=recipient)
        return True

    def can_hold(self, key, siege):
        units = self.units
        if key not in units.units or siege.edge not in units.simulation.edges:
            return False
        form, unit = units.forms[key], units.units[key]
        return (units.battles.ready(key) and unit.target is None and unit.missed_streak == 0
                and form.owner == siege.owner and siege.opponent != siege.owner
                and not units.conflict_limit(key, siege.target, siege.opponent)
                and key not in units.contacts.holders.values()
                and siege.authority == units.simulation.allegiances.commander(key, form.owner)
                and set(units.simulation.edges[siege.edge].nodes) == {form.node, siege.target}
                and self.defended_by(siege.target, siege.opponent))

    def prune(self, note):
        for key, siege in sorted(self.active.items()):
            if not self.can_hold(key, siege):
                self.cancel(key, note)

    def prepare(self, note):
        self.prune(note)
        self.established = self.active.copy()
        self.approaches.clear()
        for key, siege in sorted(self.established.items()):
            self.approaches.setdefault(siege.edge, []).append((key, siege.owner))

    def blockade(self, edge, owner, *, live=False):
        if live:
            # После боёв и перед сдачей учитываем снятые и начатые в этом ходу блокады.
            return next((key for key, siege in sorted(self.active.items()) if siege.edge == edge
                         and self.units.simulation.wars.hostile(siege.owner, owner)
                         and self.can_hold(key, siege)), None)
        return next((key for key, side in self.approaches.get(edge, ())
                     if self.units.simulation.wars.hostile(side, owner)), None)

    def snapshot(self):
        return {key: siege.record() for key, siege in self.active.items()}

    def summary(self):
        return {key: {**siege.record(),
                      'isolated': self.isolated(siege.target, siege.opponent, self.active.values())}
                for key, siege in self.active.items()}

    def restore(self, state):
        sieges = named_records(state, 'sieges', Siege)
        require(all(all(isinstance(value, str) and value for value in
                        (siege.authority, siege.owner, siege.target, siege.opponent, siege.edge))
                    and key not in self.units.battles.assaults and key not in self.units.marches
                    and self.can_hold(key, siege)
                    and (siege.prepared_turn is None or integer(siege.prepared_turn, 1)
                         and siege.prepared_turn <= self.units.simulation.turn
                         and self.works_value(siege.target))
                    for key, siege in sieges.items()),
                'Некорректное состояние осады')
        self.active = sieges
