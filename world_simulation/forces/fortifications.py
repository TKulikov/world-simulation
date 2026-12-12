"""Состояние укреплений узлов и ремонт из учтённых складских запасов."""

from dataclasses import dataclass

from world_simulation.core.model import (
    combat_points, combat_rating, combat_value, integer, named_records, require,
)
from world_simulation.forces.battles import OCCUPATION


@dataclass(frozen=True)
class Repair:
    store: str
    cost: int
    amount: int | float


class Fortifications:
    def __init__(self, simulation, repairs):
        self.sim = simulation
        require(simulation.map is not None and simulation.units is not None,
                'Укрепления требуют региональной карты и формирований')
        self.repairs = named_records({'fortification_repairs': repairs}, 'fortification_repairs', Repair)
        self.damage_taken: dict[str, int] = {}
        for node, repair in self.repairs.items():
            require(node in simulation.nodes and self.capacity(node) > 0
                    and isinstance(repair.store, str) and repair.store in simulation.stores
                    and simulation.stores[repair.store].node == node
                    and integer(repair.cost, 1) and combat_rating(repair.amount) and repair.amount > 0,
                    f'{node}: для ремонта нужны укрепления, местный склад, стоимость и сила ремонта')

    def capacity(self, node):
        return combat_points(self.sim.map['places'][node].get('defense_bonus', 0))

    def remaining(self, node):
        return self.capacity(node) - self.damage_taken.get(node, 0)

    def damage(self, node, amount, note):
        applied = min(self.remaining(node), combat_points(amount))
        if applied <= 0:
            return 0
        self.damage_taken[node] = self.damage_taken.get(node, 0) + applied
        note('fortification_damage', node, 'Укрепления повреждены',
             damage=combat_value(applied), defense=combat_value(self.remaining(node)))
        return combat_value(applied)

    def repair(self, key, order, note):
        sim = self.sim
        units = sim.units
        form, unit = units.forms[key], units.units[key]
        node = order.target
        repair = self.repairs.get(node)
        if (repair is None or node != form.node or unit.target is not None or not units.battles.ready(key)
                or unit.missed_streak or sim.scales.focus.get(node) == 'pf2e'):
            return False
        holder = units.contacts.claims.get(node, {}).get(OCCUPATION, sim.map['places'][node].get('owner'))
        damage = self.damage_taken.get(node, 0)
        store = sim.stores[repair.store]
        if (holder != form.owner or store.owner != form.owner or not damage
                or not sim.issue_inventory(repair.store, repair.cost)):
            return False
        restored = min(damage, combat_points(repair.amount))
        if damage == restored:
            del self.damage_taken[node]
        else:
            self.damage_taken[node] = damage - restored
        note('fortification_repaired', node, 'Укрепления отремонтированы',
             unit=key, store=repair.store, spent=repair.cost, repaired=combat_value(restored),
             defense=combat_value(self.remaining(node)))
        return True

    def snapshot(self):
        return dict(self.damage_taken)

    def summary(self):
        return {node: {'damage': combat_value(damage), 'defense': combat_value(self.remaining(node))}
                for node, damage in sorted(self.damage_taken.items())}

    def restore(self, state):
        require(isinstance(state, dict)
                and all(node in self.sim.nodes and integer(damage, 1) and damage <= self.capacity(node)
                        for node, damage in state.items()), 'Некорректное состояние укреплений')
        self.damage_taken = dict(state)
