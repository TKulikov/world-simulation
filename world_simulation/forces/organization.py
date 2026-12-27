from collections import Counter
from dataclasses import replace
from typing import TYPE_CHECKING

from world_simulation.core.model import combat_points, combat_value
from world_simulation.forces.troops import STANDARD

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class UnitOrganization:
    def __init__(self, roster: "Units"):
        self.roster = roster

    def split(self, key, child, share):
        roster = self.roster
        form, unit = roster.forms[key], roster.units[key]
        by_people = unit.profile in roster.supply.rations_per_supply
        available = {'control': form.control, 'combat': form.combat, 'capacity': unit.capacity,
                     'reserve': unit.reserve, 'readiness': unit.readiness}
        if (child in roster.forms or any(share.get(name, 0) > value for name, value in available.items())
                or (not by_people and not 1 <= share['upkeep'] < unit.upkeep)
                or share['reserve'] > share['capacity']
                or unit.reserve - share['reserve'] > unit.capacity - share['capacity']):
            return False
        moved = share.get('troops')
        if moved is None:
            number = roster.troops.standard_count(combat_points(share['combat']))
            moved = {STANDARD: number} if number else {}
        if any(count > form.troops.get(kind, 0) for kind, count in moved.items()):
            return False
        if by_people and 'upkeep' in share and share['upkeep'] != roster.supply.upkeep(unit.profile, moved):
            return False
        limits = roster.troops.by_branch(moved)
        detached = roster.troops.with_counts(form, moved, branch_limits=limits,
                                             card=None, control=share['control'])
        parent = roster.troops.with_counts(form, Counter(form.troops) - Counter(moved),
                                          branch_limits=dict(Counter(form.branch_limits) - Counter(limits)),
                                          control=form.control - share['control'])
        remaining_readiness = combat_points(unit.readiness) - combat_points(share['readiness'])
        if (share.get('combat', detached.combat) != detached.combat or share['readiness'] > detached.combat
                or remaining_readiness > combat_points(parent.combat)):
            return False
        roster.declared_profiles[child] = unit.profile
        roster.origin.setdefault(child, form.owner)
        roster.units[child] = replace(unit, reserve=share['reserve'], capacity=share['capacity'],
                                      readiness=share['readiness'])
        unit.reserve -= share['reserve']
        unit.capacity -= share['capacity']
        unit.readiness = combat_value(remaining_readiness)
        if not by_people:
            roster.units[child].upkeep = share['upkeep']
            unit.upkeep -= share['upkeep']
        care = getattr(roster.simulation, 'care', None)
        if care is not None:
            care.on_split(key, child, moved)
        roster.set_composition(child, detached)
        roster.set_composition(key, parent)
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
                or other in roster.sieges.active or other in roster.retreats.active
                or (form.node, form.owner) != (joined.node, joined.owner)
                or roster.simulation.allegiances.commander(other, joined.owner) != joined.owner
                or (unit.role, unit.profile, unit.speed, unit.routes, unit.review_after, unit.mobility)
                != (added.role, added.profile, added.speed, added.routes, added.review_after, added.mobility)):
            return False
        combined = roster.troops.with_counts(
            form, Counter(form.troops) + Counter(joined.troops), control=form.control + joined.control,
            branch_limits=dict(Counter(form.branch_limits) + Counter(joined.branch_limits)))
        unit.capacity += added.capacity
        unit.reserve += added.reserve
        unit.readiness = combat_value(combat_points(unit.readiness) + combat_points(added.readiness))
        if unit.profile not in roster.supply.rations_per_supply:
            unit.upkeep += added.upkeep
        if roster.simulation.service is not None:
            roster.simulation.service.on_merge(
                key, other, roster.simulation.note,
                sum((form.troops or {}).values()), sum((joined.troops or {}).values()))
        care = getattr(roster.simulation, 'care', None)
        if care is not None:
            care.on_merge(key, other)
        disease = getattr(roster.simulation, 'disease', None)
        if disease is not None:
            disease.on_merge(key, other)
        roster.set_composition(key, combined)
        if roster.simulation.mobilization is not None:
            roster.simulation.mobilization.on_merge(key, other)
        if roster.simulation.morale is not None:
            roster.simulation.morale.on_merge(
                key, other, roster.simulation.note,
                sum((form.troops or {}).values()), sum((joined.troops or {}).values()))
        unit.missed_streak = max(unit.missed_streak, added.missed_streak)
        unit.recovery_remaining = max(unit.recovery_remaining, added.recovery_remaining)
        roster.contacts.merge_losses(key, other)
        del roster.units[other]
        del roster.forms[other]
        return True
