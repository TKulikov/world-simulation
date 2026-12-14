"""Осада узлов через удержание подходов обычными формированиями."""

from dataclasses import asdict, dataclass, field, replace

from world_simulation.core.model import combat_points, combat_value, integer, named_records, require
from world_simulation.forces.battles import OCCUPATION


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
        blocked = {siege.edge for siege in sieges if siege.owner != defender}
        return all(edge in sim.closed or sim.road_hazard(edge) is not None or edge in blocked
                   for edge, road in sim.edges.items() if node in road.nodes)

    def surrender(self, key, order, note):
        units = self.units
        target = order.target
        defender = units.forms[key].owner
        recipient = order.opponent
        if units.forms[key].node != target or units.units[key].target is not None:
            return False
        if units.simulation.scales.focus.get(target) == 'pf2e':
            return False
        if units.node_holder(target) != defender:
            return False
        if target in units.simulation.settlements.sites and units.units[key].mobility != 'ground':
            return False
        opposing_sieges = self.opposing(target, defender)
        if ({siege.owner for siege in opposing_sieges.values()} != {recipient}
                or not any(self.established.get(group) == siege for group, siege in opposing_sieges.items())):
            return False
        assaults = {group: assault for group, assault in units.battles.assaults.items()
                    if assault.target == target}
        if any(units.forms[group].owner not in (defender, recipient) for group in assaults):
            return False
        units.contacts.claims.setdefault(target, {})[OCCUPATION] = recipient
        units.marches.pop(key, None)
        for group, assault in assaults.items():
            if units.forms[group].owner == recipient and assault.opponent == defender:
                units.stop(units.units[group])
                units.battles.cancel(group)
        note('siege_surrender', target, 'Военный контроль передан при капитуляции', defender=defender,
             recipient=recipient, unit=key)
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

    def blockade(self, edge, owner):
        return next((key for key, side in self.approaches.get(edge, ()) if side != owner), None)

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
