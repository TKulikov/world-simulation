"""Снабжение формирований и последствия пропущенной выдачи."""

from typing import TYPE_CHECKING

from world_simulation.core.model import COMBAT_SCALE, combat_points, combat_value

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class UnitSupply:
    def __init__(self, roster: "Units"):
        self.roster = roster

    def depot(self, form, unit):
        roster = self.roster
        for key, depot in sorted(roster.simulation.depots.items()):
            if (depot.node == form.node and depot.profile == unit.profile and depot.stock >= unit.upkeep
                    and (depot.owner == form.owner or form.owner in depot.authorized and depot.price == 0)):
                return key, depot
        return None

    def consume(self, key, unit, assault_arrival, arrivals, note):
        roster = self.roster
        form = roster.forms[key]
        issued = self.depot(form, unit) if unit.target is None and not assault_arrival else None
        if issued:
            _, depot = issued
            depot.stock -= unit.upkeep
        elif unit.reserve >= unit.upkeep:
            unit.reserve -= unit.upkeep
        else:
            unit.missed_streak += 1
            note('unit_shortage', key, 'Формирование пропустило снабжение', streak=unit.missed_streak)
            if (unit.review_after is not None and unit.missed_streak % unit.review_after == 0
                    and unit.readiness > 0):
                unit.readiness = combat_value(max(0, combat_points(unit.readiness) - COMBAT_SCALE))
                note('unit_readiness', key, 'Готовность снижена после пересмотра снабжения',
                     readiness=unit.readiness, streak=unit.missed_streak)
            roster.supply_crises.shortage(key, note)
            if unit.profile in roster.supply_crises.rules and not unit.readiness:
                roster.battles.cancel(key)
                arrivals.discard(key)
            return
        unit.missed_streak = 0
        roster.supply_crises.supplied(key, note)
        consumed = roster.simulation.consumed_supply
        consumed[unit.profile] = consumed.get(unit.profile, 0) + unit.upkeep
