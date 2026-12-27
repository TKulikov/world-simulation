"""Сценарные последствия длительного дефицита у формирований."""

from dataclasses import dataclass, field

from world_simulation.core.model import (
    combat_points, combat_rating, integer, named_records, require,
)
from world_simulation.forces.battles import OCCUPATION


@dataclass(frozen=True)
class SupplyCrisisRule:
    decision_after: int
    desertion_after: int | None = None
    desertion_interval: int = 1
    desertion_combat: int | float = 0
    withdraw_to: list[str] = field(default_factory=list)
    recovery_turns: int = 0


class SupplyCrises:
    def __init__(self, units, data):
        self.units = units
        self.rules = (named_records(data, 'supply_crises', SupplyCrisisRule)
                      if 'supply_crises' in data else {})
        profiles = {unit.profile for unit in units.units.values()}
        for profile, rule in self.rules.items():
            require(profile in profiles and integer(rule.decision_after, 1)
                    and integer(rule.recovery_turns)
                    and integer(rule.desertion_interval, 1) and combat_rating(rule.desertion_combat)
                    and (rule.desertion_after is None and rule.desertion_combat == 0
                         and rule.desertion_interval == 1
                         or integer(rule.desertion_after, 1) and rule.desertion_combat > 0)
                    and isinstance(rule.withdraw_to, list)
                    and all(node in units.simulation.nodes for node in rule.withdraw_to)
                    and len(rule.withdraw_to) == len(set(rule.withdraw_to)),
                    f'{profile}: некорректное правило supply_crises')

    def active(self, unit):
        rule = self.rules.get(unit.profile)
        return rule is not None and unit.missed_streak >= rule.decision_after

    def recovery_turns(self, unit):
        rule = self.rules.get(unit.profile)
        return rule.recovery_turns if rule is not None else 0

    def withdrawal_targets(self, key):
        unit = self.units.units[key]
        if not self.units.simulation.mobility.ground_capable(key) or not self.active(unit):
            return []
        node = self.units.forms[key].node
        roads = self.units.simulation.edges.values()
        speed = self.units.movement.speed(key)
        return [target for target in self.rules[unit.profile].withdraw_to if target != node
                and any(node in edge.nodes and target in edge.nodes and edge.cost <= speed
                        for edge in roads)]

    def allows_withdrawal(self, key, target):
        if target not in self.withdrawal_targets(key):
            return False
        form = self.units.forms[key]
        regions = self.units.simulation.map
        owner = regions['places'][target].get('owner') if regions is not None else None
        holder = self.units.contacts.claims.get(target, {}).get(OCCUPATION, owner)
        return holder in (None, form.owner)

    def shortage(self, key, note):
        unit = self.units.units[key]
        rule = self.rules.get(unit.profile)
        if rule is None:
            return
        unit.recovery_remaining = rule.recovery_turns
        form = self.units.forms[key]
        streak = unit.missed_streak
        if rule.desertion_after is not None and streak >= rule.desertion_after \
                and (streak - rule.desertion_after) % rule.desertion_interval == 0:
            remaining = combat_points(form.combat)
            lost = min(remaining, combat_points(rule.desertion_combat))
            if lost:
                number = self.units.troops.engaged(form, lost)
                people, change = self.units.contacts.lose_people(key, number, desertion=True)
                form = self.units.forms[key]
                note('unit_desertion', key, 'Дезертирство из-за длительной нехватки снабжения',
                     node=form.node, owner=form.owner, streak=streak, lost=change, troop_losses=people,
                     branch_losses=self.units.troops.by_branch(people), headcount=sum(form.troops.values()),
                     combat=form.combat, readiness=unit.readiness)
        if streak == rule.decision_after:
            commander = self.units.simulation.allegiances.commander(key, form.owner)
            note('unit_supply_crisis', commander, 'Требуется решение о дальнейших действиях формирования',
                 unit=key, node=form.node, streak=streak, combat=form.combat, readiness=unit.readiness)

    def supplied(self, key, note):
        unit = self.units.units[key]
        if unit.recovery_remaining:
            unit.recovery_remaining -= 1
            note('unit_recovery', key, 'Засчитан ход снабжения для восстановления',
                 node=self.units.forms[key].node, remaining=unit.recovery_remaining)
