"""Снабжение формирований и последствия пропущенной выдачи."""

from typing import TYPE_CHECKING

from world_simulation.core.model import COMBAT_SCALE, combat_points, combat_value, integer, require

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class UnitSupply:
    def __init__(self, roster: "Units", data):
        self.roster = roster
        sizes = data.get('rations_per_supply', {})
        require(all(isinstance(unit.profile, str) and unit.profile for unit in roster.units.values()),
                'Для снабжения нужен непустой профиль формирования')
        profiles = {unit.profile for unit in roster.units.values()}
        require(isinstance(sizes, dict) and sizes.keys() <= profiles
                and all(integer(size, 1) for size in sizes.values()),
                'rations_per_supply: нужны известные профили формирований и положительные целые нормы')
        self.rations_per_supply = dict(sizes)
        self.field_depots = tuple(key for key, depot in roster.simulation.depots.items()
                                  if depot.field_issue_per_turn)
        self._field_issued: dict[str, int] = {}

    def rations(self, counts):
        types = self.roster.troops.types
        return sum(types[kind].rations * number for kind, number in counts.items())

    def upkeep(self, profile, counts):
        """Округляем общую потребность. Пустой отряд получает выдачу только при наборе."""
        size = self.rations_per_supply[profile]
        return max(1, (self.rations(counts) + size - 1) // size)

    def _upkeep_cost(self, unit):
        seasons = getattr(self.roster.simulation, 'seasons', None)
        return seasons.upkeep_points(unit.upkeep) if seasons is not None else unit.upkeep

    def requirements(self, key):
        unit = self.roster.units[key]
        if unit.profile not in self.rations_per_supply:
            return {}
        need = self._upkeep_cost(unit)
        row = dict(rations=self.rations(self.roster.forms[key].troops),
                   rations_per_supply=self.rations_per_supply[unit.profile], upkeep=unit.upkeep,
                   reserve_turns=unit.reserve // need)
        if need != unit.upkeep:
            row['effective_upkeep'] = need
        return row

    def describe(self, key):
        unit = self.roster.units[key]
        row = self.requirements(key)
        if depots := self.field_options(key):
            row['field_issue_per_turn'] = depots
            if unit.profile not in self.rations_per_supply:
                row.update(upkeep=unit.upkeep, reserve_turns=unit.reserve // unit.upkeep)
        if row:
            row['capacity'] = unit.capacity
        return row

    def accessible(self, depot, form, unit):
        accords = self.roster.simulation.allegiances.accords
        shared = depot.price == 0 and 'supply' in accords.cooperation_between(form.owner, depot.owner)
        return (depot.node == form.node and depot.profile == unit.profile
                and (depot.owner == form.owner or form.owner in depot.authorized and depot.price == 0
                     or shared))

    def depot(self, form, unit):
        need = self._upkeep_cost(unit)
        for key, depot in sorted(self.roster.simulation.depots.items()):
            if depot.stock >= need and self.accessible(depot, form, unit):
                return key, depot
        return None

    def field_options(self, key):
        """Лимиты местных складов без остатков чужих запасов и прогноза поставок."""
        roster = self.roster
        sim = roster.simulation
        form, unit = roster.forms[key], roster.units[key]
        if (not self.field_depots or not form.troops or unit.target is not None or key in roster.marches
                or key in roster.retreats.active
                or key in roster.battles.assaults or sim.scales.is_tactical(form.node)):
            return {}
        holder = roster.node_holder(form.node)
        accords = sim.allegiances.accords
        options = {}
        for name in self.field_depots:
            depot = sim.depots[name]
            allied_holder = holder is not None and 'supply' in accords.cooperation_between(form.owner, holder)
            if (self.accessible(depot, form, unit)
                    and (holder in (None, form.owner, depot.owner) or allied_holder)):
                options[name] = depot.field_issue_per_turn
        return options

    def distribute(self, orders, note):
        self._field_issued.clear()
        for order in sorted(orders, key=lambda order: (order.target, order.unit)):
            self.roster.commands.resolve_order(order, note)

    def resupply(self, key, target, note):
        unit = self.roster.units[key]
        limit = self.field_options(key).get(target)
        if limit is None or unit.missed_streak:
            return False
        depot = self.roster.simulation.depots[target]
        issued = self._field_issued.get(target, 0)
        amount = min(unit.capacity - unit.reserve, depot.stock, limit - issued)
        if not amount:
            reason = 'full' if unit.reserve == unit.capacity else 'limit' if issued == limit else 'stock'
            messages = {'full': 'Полевой запас уже полон', 'limit': 'Лимит полевой выдачи исчерпан',
                        'stock': 'На складе нет припасов для полевой выдачи'}
            note('unit_resupply_blocked', key, messages[reason], depot=target, reason=reason)
            return False
        self._field_issued[target] = issued + amount
        depot.stock -= amount
        unit.reserve += amount
        note('unit_resupplied', key, 'Пополнен полевой запас', node=depot.node, depot=target,
             amount=amount, reserve=unit.reserve, upkeep=unit.upkeep, reserve_turns=unit.reserve // unit.upkeep)
        return True

    def issue(self, key, note, *, in_field=False, rest=False):
        roster = self.roster
        form, unit = roster.forms[key], roster.units[key]
        need = self._upkeep_cost(unit)
        issued = None if in_field else self.depot(form, unit)
        if issued:
            depot_id, depot = issued
            depot.stock -= need
        elif not rest and unit.reserve >= need:
            unit.reserve -= need
        else:
            return False
        unit.missed_streak = 0
        consumed = roster.simulation.consumed_supply
        consumed[unit.profile] = consumed.get(unit.profile, 0) + need
        if unit.profile in self.rations_per_supply:
            note('unit_supply', key, 'Формирование получило снабжение',
                 source='depot' if issued else 'reserve', **({'depot': depot_id} if issued else {}),
                 node=form.node, reserve=unit.reserve, **self.requirements(key))
        roster.supply_crises.supplied(key, note)
        return True

    def consume(self, key, unit, assault_arrival, arrivals, note):
        wf = getattr(self.roster.simulation, 'warfare', None)
        if wf is not None and wf.food_override(key):
            wf.consume_food(key, unit, note)
            return
        roster = self.roster
        if self.issue(key, note, in_field=unit.target is not None or assault_arrival):
            return
        unit.missed_streak += 1
        note('unit_shortage', key, 'Формирование пропустило снабжение', streak=unit.missed_streak,
             **self.requirements(key))
        if (unit.review_after is not None and unit.missed_streak % unit.review_after == 0
                and unit.readiness > 0):
            unit.readiness = combat_value(max(0, combat_points(unit.readiness) - COMBAT_SCALE))
            note('unit_readiness', key, 'Готовность снижена после пересмотра снабжения',
                 readiness=unit.readiness, streak=unit.missed_streak)
        roster.supply_crises.shortage(key, note)
        if unit.profile in roster.supply_crises.rules and not unit.readiness:
            roster.battles.cancel(key)
            arrivals.discard(key)
