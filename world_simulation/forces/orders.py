from dataclasses import replace
from typing import TYPE_CHECKING

from world_simulation.core.model import (
    COMBAT_SCALE, combat_points, combat_rating, combat_value, integer, require,
)
from world_simulation.forces.battles import Assault
from world_simulation.forces.records import FORT_ORDERS, PARK_ORDERS, SETTLEMENT_ORDERS, LocalMarch

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class UnitCommands:
    def __init__(self, roster: "Units"):
        self.roster = roster

    def validate_orders(self, orders) -> dict[str, str]:
        """Проверяем приказы и определяем профили в том числе для будущих отделений."""
        roster = self.roster
        owners = dict(roster.origin)
        profiles = {key: row['profile'] for key, row in roster.simulation.scenario['units'].items()}
        actors = set(roster.simulation.wallets)
        if roster.simulation.council is not None:
            actors.update(roster.simulation.council.resources)
        parks = roster.simulation.scenario.get('siege_parks', {})
        occurrence = set()
        for order in sorted(orders, key=lambda item: item.turn):
            key = (order.turn, order.unit)
            require(integer(order.turn, 1) and key not in occurrence and order.unit in owners
                    and owners[order.unit] == order.authority
                    and order.action in ('move', 'march', 'retreat', 'rest', 'stop', 'split', 'merge',
                                         'attack', 'defend', 'besiege', 'prepare_siege', 'surrender',
                                         *FORT_ORDERS, *SETTLEMENT_ORDERS, 'reinforce', 'cancel_reinforcement',
                                         'resupply', 'hold', *PARK_ORDERS),
                    'Некорректный приказ формирования или нет полномочий')
            occurrence.add(key)
            if order.action in ('move', 'march', 'retreat', 'attack', 'defend', 'besiege', 'prepare_siege',
                                'surrender', *FORT_ORDERS, *SETTLEMENT_ORDERS, *PARK_ORDERS):
                require(order.target in roster.simulation.nodes, 'Неизвестный узел назначения формирования')
            if order.action == 'build_fort':
                require(order.target in roster.simulation.scenario.get('fortifications', {}),
                        'Для build_fort нужна площадка из fortifications')
            if order.action in PARK_ORDERS:
                require(isinstance(parks, dict) and order.unit in parks,
                        'Приказу нужен осадный парк этого формирования')
            if order.action == 'resupply':
                require(isinstance(order.target, str) and order.target in roster.simulation.depots
                        and roster.simulation.depots[order.target].field_issue_per_turn,
                        'Для resupply нужен склад с полевой выдачей field_issue_per_turn')
            if order.action == 'reinforce':
                require(isinstance(order.target, str) and order.target in roster.reinforcement_sites
                        and order.share is None, 'Приказу на пополнение нужен объявленный пункт пополнения')
                require((order.troop is None or isinstance(order.troop, str))
                        and order.troop in roster.reinforcement_sites[order.target],
                        'Для пополнения нужен тип бойцов troop, доступный в этом пункте')
            else:
                require(order.troop is None, 'Поле troop предназначено для пополнения')
            if order.action == 'cancel_reinforcement':
                require(order.target is None and order.share is None,
                        'Для отмены подвоза пополнения не нужна цель или доля')
            if order.action == 'hold':
                require(order.target is None and order.share is None, 'Для удержания позиции не нужна цель')
            require(order.action == 'split' or order.share is None, 'Доля share задаётся только при делении')
            require(type(order.committed) is bool and (not order.committed or order.action == 'attack')
                    and (isinstance(order.opponent, str) and order.opponent in actors
                         and order.opponent != owners[order.unit] if order.action in ('attack', 'besiege', 'surrender')
                         else order.opponent is None), 'Некорректно указана противостоящая сторона')
            require(order.when is None or isinstance(order.when, dict) and (
                order.action in ('attack', 'besiege')
                and order.when.keys() == {'opponent_arrived'} and order.when['opponent_arrived'] is True
                or order.action in ('hold', 'retreat', 'surrender')
                and (order.when.keys() == {'supply_crisis'} and order.when['supply_crisis'] is True
                     or order.when.keys() == {'morale_crisis'} and order.when['morale_crisis'] is True
                     and roster.simulation.settlements.sites
                     and (order.action != 'surrender' or order.target in roster.simulation.settlements.sites))
            ), 'when: для атаки и осады нужен opponent_arrived, для удержания, отхода и сдачи нужен '
               'supply_crisis или morale_crisis в поселении')
            if order.via is not None:
                require(order.action in ('move', 'retreat') and isinstance(order.via, list) and order.via
                        and roster.movement.local_path([*order.via, order.target]),
                        'Промежуточные позиции требуют смежных узлов одного региона')
            if order.action == 'split':
                profile = profiles[order.unit]
                require(isinstance(order.target, str) and order.target and order.target not in owners
                        and isinstance(order.share, dict)
                        and set(order.share) - {'combat', 'troops', 'upkeep'} ==
                        {'control', 'reserve', 'capacity', 'readiness'}
                        and ('upkeep' in order.share or profile in roster.supply.rations_per_supply)
                        and ('combat' in order.share or 'troops' in order.share)
                        and all((roster.troops.valid_counts(value) if name == 'troops' else
                                 combat_rating(value) if name in ('combat', 'readiness') else integer(value))
                                for name, value in order.share.items()),
                        'Некорректное деление формирования')
                owners[order.target] = order.authority
                profiles[order.target] = profile
            if order.action == 'merge':
                require(order.target in owners and owners[order.target] == order.authority and order.target != order.unit,
                        'Объединение требует совместимых полномочий')
        return profiles

    def issue(self, key, order, note, *, continuing=False):
        roster = self.roster
        applied = self.apply_order(key, order, note, continuing=continuing)
        if applied and order.action not in ('besiege', 'prepare_siege', 'cancel_reinforcement', *PARK_ORDERS):
            roster.sieges.cancel(key, note)
        if applied and order.action == 'stop' and roster.simulation.siege_parks is not None:
            roster.simulation.siege_parks.cancel(key, note)
        return applied

    def apply_order(self, key, order, note, *, continuing=False):
        roster = self.roster
        if key not in roster.units:
            return False
        form, unit = roster.forms[key], roster.units[key]
        commander = roster.simulation.allegiances.commander(key, form.owner)
        if order.authority != commander or commander != form.owner and order.action in ('split', 'merge', 'surrender'):
            return False
        if order.action == 'cancel_reinforcement':
            transfer = roster.reinforcement_transfers.pop(key, None)
            if transfer is None:
                return False
            note('unit_reinforcement_cancelled', key, 'Подвоз пополнения отменён приказом',
                 node=transfer.node, reason='order',
                 **({'troop': transfer.troop, 'people': transfer.people} if transfer.troop else {}))
            return True
        if order.action == 'stop':
            if unit.mobility == 'flight' and unit.target is not None:
                return False
            roster.movement.stop(unit)
            roster.marches.pop(key, None)
            roster.battles.cancel(key)
            return True
        if not form.troops and order.action not in ('reinforce', 'merge'):
            return False
        if order.action == 'hold':
            supply = roster.supply_crises.active(unit)
            if unit.target is not None or not (supply or roster.simulation.settlements.crisis_for(key)):
                return False
            roster.marches.pop(key, None)
            roster.battles.cancel(key)
            note('unit_supply_hold' if supply else 'unit_morale_hold', key, 'Командир приказал оставаться на позиции',
                 node=form.node, streak=unit.missed_streak)
            return True
        if key in roster.battles.assaults and not continuing:
            return False
        if order.action == 'besiege':
            return roster.sieges.start(key, order, note)
        if order.action == 'prepare_siege':
            return roster.sieges.prepare_works(key, order, note)
        if order.action == 'deploy_park':
            parks = roster.simulation.siege_parks
            return parks is not None and parks.deploy(key, order, note)
        if order.action == 'use_park':
            parks = roster.simulation.siege_parks
            return parks is not None and parks.use(key, order, note)
        if order.action == 'surrender':
            return roster.sieges.surrender(key, order, note)
        if order.action in FORT_ORDERS:
            fortifications = roster.simulation.fortifications
            if fortifications is None:
                return False
            if order.action == 'build_fort':
                return fortifications.build(key, order, note)
            return fortifications.repair(key, order, note)
        if order.action in SETTLEMENT_ORDERS:
            return roster.simulation.settlements.restore_work(key, order, note)
        if order.action == 'reinforce':
            return roster.reinforcements.reinforce(key, order.target, note, order.troop)
        if order.action == 'resupply':
            return roster.supply.resupply(key, order.target, note)
        if order.action == 'defend':
            if order.target != form.node or unit.target is not None or not unit.readiness:
                return False
            roster.marches.pop(key, None)
            return True
        if order.action == 'march':
            return roster.movement.start_march(key, order, note)
        if order.action in ('move', 'retreat', 'attack'):
            speed = roster.movement.speed(key)
            target = order.target
            assault = None
            if order.action == 'attack':
                if (not roster.battles.ready(key) or order.opponent == form.owner
                        or key in roster.contacts.holders.values() or unit.reserve < unit.upkeep):
                    return False
                assault = Assault(order.authority, target, order.opponent, order.committed)
                if target == form.node and unit.target is None:
                    roster.marches.pop(key, None)
                    roster.battles.assaults[key] = assault
                    return True
            if order.via is not None:
                if unit.mobility != 'ground' or not roster.movement.local_path([form.node, *order.via, target]):
                    return False
                target = order.via[0]
            emergency = (order.action == 'retreat' and order.via is None and unit.reserve < unit.upkeep
                         and roster.supply_crises.allows_withdrawal(key, target))
            if (not speed or unit.reserve < unit.upkeep and not emergency
                    or key in roster.contacts.holders.values()):
                return False
            if not roster.simulation.politics.allows_move(form.owner, target, unit):
                return False
            if unit.mobility == 'flight':
                cost = roster.movement.air_distances(form.node).get(order.target)
                if (unit.target is not None or not cost
                        or unit.reserve < -(-cost // speed) * unit.upkeep):
                    return False
                unit.target = order.target
                unit.retreating = order.action == 'retreat'
                return True
            if assault is None and roster.entry_restricted(target, form.owner):
                note('unit_blocked', key, 'Узел закрыт чужим военным контролем или укреплением', target=target)
                return False
            candidates = [edge for edge, record in sorted(roster.simulation.edges.items())
                          if set(record.nodes) == {form.node, target}]
            if emergency and roster.simulation.scales.focus.get(target) == 'pf2e':
                return False
            edge = next((edge for edge in candidates if roster.movement.allowed(unit, edge, form.owner)
                         and (not emergency or roster.simulation.edges[edge].cost <= speed)), None)
            if edge is None:
                if blocked := next((edge for edge in candidates if roster.simulation.road_hazard(edge)), None):
                    note('unit_blocked', key, 'Район на маршруте перекрыт кризисом',
                         edge=blocked, crisis=roster.simulation.road_hazard(blocked))
                elif blockade := next((group for edge in candidates
                                       if (group := roster.sieges.blockade(edge, form.owner)) is not None), None):
                    note('unit_blocked', key, 'Подход перекрыт осадой', siege=blockade)
                return False
            if unit.edge != edge:
                roster.movement.stop(unit)
                unit.edge, unit.target = edge, target
            unit.retreating = order.action == 'retreat'
            if emergency:
                note('unit_emergency_retreat', key, 'Начат отход без полевого запаса',
                     node=form.node, target=target, streak=unit.missed_streak)
            roster.marches.pop(key, None)
            if order.via is not None:
                roster.marches[key] = LocalMarch(order.authority, order.action, [*order.via[1:], order.target])
            if assault is not None:
                roster.battles.assaults[key] = replace(
                    assault, position_reduction=roster.sieges.reduction(key, order, edge))
            return True
        if unit.target is not None:
            return False
        if order.action == 'rest':
            if unit.recovery_remaining:
                note('unit_rest_blocked', key, 'Для отдыха нужны последовательные ходы со снабжением',
                     node=form.node, remaining=unit.recovery_remaining)
                return False
            if not roster.supply.issue(key, note, rest=True):
                return False
            unit.readiness = combat_value(min(combat_points(form.combat),
                                              combat_points(unit.readiness) + COMBAT_SCALE))
            roster.contacts.clear_losses(key)
            return True
        if key in roster.contacts.holders.values() or key in roster.marches:
            return False
        if order.action == 'split':
            return roster.organization.split(key, order.target, order.share)
        return roster.organization.merge(key, order.target)

    def resolve_order(self, order, note, *, condition_met=True, rested=()):
        roster = self.roster
        if order.when is not None and 'supply_crisis' in order.when:
            unit = roster.units.get(order.unit)
            condition_met = unit is not None and roster.supply_crises.active(unit)
        if order.when is not None and 'morale_crisis' in order.when:
            condition_met = roster.simulation.settlements.crisis_for(order.unit)
        # При отдыхе содержание уже выдано. После слияния его списали бы второй раз.
        already_fed = order.action == 'merge' and order.target in rested
        applied = condition_met and not already_fed and self.issue(order.unit, order, note)
        if already_fed:
            message = 'Присоединяемый отряд уже получил снабжение на отдыхе'
        elif not condition_met:
            message = 'Условие приказа не выполнено'
        else:
            message = 'Приказ формирования принят' if applied else 'Приказ формирования отклонён'
        note('unit_order', order.unit, message, action=order.action, applied=applied, target=order.target,
             **({'share': order.record()['share']} if order.action == 'split'
                and order.turn > roster.contacts.legacy_through else {}),
             **({'troop': order.troop} if order.troop is not None else {}),
             **({'via': order.via} if order.via is not None else {}),
             **({'opponent': order.opponent} if order.opponent is not None else {}),
             **({'committed': order.committed} if order.action == 'attack' else {}),
             **({'when': order.when, 'condition_met': condition_met} if order.when is not None else {}))
        return applied
