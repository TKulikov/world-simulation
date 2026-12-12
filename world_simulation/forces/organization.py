from dataclasses import replace
from typing import TYPE_CHECKING

from world_simulation.core.model import combat_points, combat_value

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class UnitOrganization:
    def __init__(self, roster: "Units"):
        self.roster = roster

    def split(self, key, child, share):
        roster = self.roster
        form, unit = roster.forms[key], roster.units[key]
        available = {'control': form.control, 'combat': form.combat, 'capacity': unit.capacity,
                     'reserve': unit.reserve, 'readiness': unit.readiness, 'upkeep': unit.upkeep}
        if (child in roster.forms or any(share[name] > value for name, value in available.items())
                or not 1 <= share['upkeep'] < unit.upkeep or share['readiness'] > share['combat']
                or share['reserve'] > share['capacity']
                or unit.reserve - share['reserve'] > unit.capacity - share['capacity']):
            return False
        remaining_combat = combat_points(form.combat) - combat_points(share['combat'])
        remaining_readiness = combat_points(unit.readiness) - combat_points(share['readiness'])
        if remaining_readiness > remaining_combat:
            return False
        roster.forms[child] = replace(form, card=None, control=share['control'], combat=share['combat'])
        roster.forms[key] = replace(form, control=form.control-share['control'], combat=combat_value(remaining_combat))
        roster.units[child] = replace(unit, reserve=share['reserve'], capacity=share['capacity'],
                                    readiness=share['readiness'], upkeep=share['upkeep'])
        unit.reserve -= share['reserve']
        unit.capacity -= share['capacity']
        unit.readiness = combat_value(remaining_readiness)
        unit.upkeep -= share['upkeep']
        return True

    def merge(self, key, other):
        roster = self.roster
        if other not in roster.units or key == other or other in roster.contacts.holders.values():
            return False
        parks = roster.simulation.siege_parks
        if parks is not None and other in parks.definitions:
            return False
        form, joined = roster.forms[key], roster.forms[other]
        unit, added = roster.units[key], roster.units[other]
        if (added.target is not None or other in roster.marches or other in roster.battles.assaults
                or other in roster.sieges.active
                or (form.node, form.owner) != (joined.node, joined.owner)
                or roster.simulation.allegiances.commander(other, joined.owner) != joined.owner
                or (unit.role, unit.profile, unit.speed, unit.routes, unit.review_after, unit.mobility)
                != (added.role, added.profile, added.speed, added.routes, added.review_after, added.mobility)):
            return False
        combat = combat_value(combat_points(form.combat) + combat_points(joined.combat))
        roster.forms[key] = replace(form, control=form.control+joined.control, combat=combat)
        unit.capacity += added.capacity
        unit.reserve += added.reserve
        unit.readiness = combat_value(combat_points(unit.readiness) + combat_points(added.readiness))
        unit.upkeep += added.upkeep
        unit.missed_streak = max(unit.missed_streak, added.missed_streak)
        unit.recovery_remaining = max(unit.recovery_remaining, added.recovery_remaining)
        roster.contacts.merge_losses(key, other)
        del roster.units[other]
        del roster.forms[other]
        return True
