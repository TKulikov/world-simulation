from dataclasses import replace
from typing import TYPE_CHECKING

from world_simulation.core.model import (
    COMBAT_SCALE, combat_points, combat_rating, combat_value, integer, require,
)
from world_simulation.forces.battles import Assault
from world_simulation.forces.records import (
    FORT_ORDERS, PARK_ORDERS, SETTLEMENT_ORDERS, LocalMarch, UnitOrder,
)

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
                                         'attack', 'defend', 'besiege', 'prepare_siege', 'surrender', 'surrender_unit',
                                         'pursue', *FORT_ORDERS, *SETTLEMENT_ORDERS, 'reinforce', 'cancel_reinforcement',
                                         'resupply', 'hold', 'cancel_group', 'escort', 'demobilize', 'cadre',
                                         *PARK_ORDERS),
                    'Некорректный приказ формирования или нет полномочий')
            occurrence.add(key)
            if order.action in ('move', 'march', 'retreat', 'attack', 'defend', 'besiege', 'prepare_siege',
                                'surrender', 'surrender_unit', 'pursue', 'cadre',
                                *FORT_ORDERS, *SETTLEMENT_ORDERS, *PARK_ORDERS):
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
            if order.action == 'escort':
                require('convoys' in roster.simulation.scenario and isinstance(order.target, str)
                        and order.target in roster.simulation.caravans and order.opponent is None
                        and order.share is None and order.when is None and order.via is None,
                        'Для escort нужен обоз из caravans в target и раздел convoys')
            if order.action == 'cancel_group':
                require(order.target in roster.coordination.initial
                        and order.unit in roster.coordination.initial[order.target].units
                        and order.share is None and order.when is None,
                        'Для cancel_group нужны отряд из группы и её id в target')
            if order.action == 'cancel_reinforcement':
                require(order.target is None and order.share is None,
                        'Для отмены подвоза пополнения не нужна цель или доля')
            if order.action == 'hold':
                require(order.target is None and order.share is None, 'Для удержания позиции не нужна цель')
            if order.action == 'demobilize':
                require(order.target is None and order.share is None
                        and 'service' in roster.simulation.scenario,
                        'Для demobilize нужен блок service и отсутствие цели')
            if order.action == 'cadre':
                require(order.share is None and 'service' in roster.simulation.scenario,
                        'Для cadre нужен блок service и узел сборного пункта в target')
            require(order.action == 'split' or order.share is None, 'Доля share задаётся только при делении')
            require(order.control is None or order.action == 'attack'
                    and isinstance(order.control, str) and order.control in actors
                    and order.control != order.opponent, 'Получатель контроля control задаётся у attack')
            require(type(order.committed) is bool and (not order.committed or order.action == 'attack')
                    and (isinstance(order.opponent, str) and order.opponent in actors
                         and order.opponent != owners[order.unit]
                         if order.action in ('attack', 'besiege', 'surrender', 'surrender_unit', 'pursue')
                         else order.opponent is None), 'Некорректно указана противостоящая сторона')
            if order.action == 'surrender_unit':
                war = roster.simulation.wars.between(order.authority, order.opponent)
                require(war in roster.retreats.rules, 'Для surrender_unit нужна пара из wars с правилом retreat')
            require(order.when is None or isinstance(order.when, dict) and (
                order.action in ('attack', 'besiege')
                and order.when.keys() == {'opponent_arrived'} and order.when['opponent_arrived'] is True
                or order.action in ('hold', 'retreat', 'surrender_unit') and roster.retreats.rules
                and order.when.keys() == {'encircled'} and order.when['encircled'] is True
                or order.action in ('hold', 'retreat', 'surrender')
                and (order.when.keys() == {'supply_crisis'} and order.when['supply_crisis'] is True
                     or order.when.keys() == {'morale_crisis'} and order.when['morale_crisis'] is True
                     and roster.simulation.settlements.sites
                     and (order.action != 'surrender' or order.target in roster.simulation.settlements.sites))
            ), 'when: для атаки и осады нужен opponent_arrived, для удержания, отхода и сдачи нужен '
               'supply_crisis, morale_crisis в поселении или encircled при правилах retreat')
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

    def issue(self, key, order, note, *, continuing=False, from_schedule=False, bypass_delay=False):
        roster = self.roster
        cmd = getattr(roster.simulation, 'command', None)
        if (not bypass_delay and cmd is not None
                and cmd.should_delay(key, order, continuing=continuing, from_schedule=from_schedule)):
            delay = cmd.staff_delay(key, order.authority)
            if delay > 0:
                roster.command_serial += 1
                token = roster.command_serial
                due = roster.simulation.turn + delay
                record = order.record()
                roster.command_pending.append({'token': token, 'due': due, 'order': record})
                note('unit_order_delayed', key, 'Приказ задержан при передаче от штаба', unit=key,
                     due=due, delay=delay, token=token, order=record)
                return True
        applied = self.apply_order(key, order, note, continuing=continuing)
        if applied and order.action not in ('besiege', 'prepare_siege', 'cancel_reinforcement',
                                            'surrender_unit', *PARK_ORDERS):
            roster.sieges.cancel(key, note)
        if (applied and roster.field_battle is not None and order.action != 'defend'
                and order.action in roster.field_battle.loss_actions):
            roster.field_battle.clear_defend(key)
        if applied and order.action == 'stop' and roster.simulation.siege_parks is not None:
            roster.simulation.siege_parks.cancel(key, note)
        if (applied and not continuing and roster.simulation.wars.enabled
                and order.action in ('attack', 'besiege', 'pursue')):
            roster.simulation.allegiances.accords.hostility(roster.forms[key].owner, order.opponent)
        irregular = getattr(roster.simulation, 'irregular', None)
        if applied and irregular is not None and order.action in ('attack', 'pursue'):
            irregular.expose(key, order.opponent, note, reason='attack')
        return applied

    def apply_order(self, key, order, note, *, continuing=False):
        roster = self.roster
        if key not in roster.units:
            return False
        form, unit = roster.forms[key], roster.units[key]
        commander = roster.simulation.allegiances.commander(key, form.owner)
        cmd = getattr(roster.simulation, 'command', None)
        if cmd is not None:
            if not cmd.order_permitted(key, commander, order.authority, order.action):
                return False
        elif order.authority != commander or commander != form.owner and order.action in (
                'split', 'merge', 'surrender', 'surrender_unit'):
            return False
        inst = getattr(roster.simulation, 'institutions', None)
        if inst is not None and not continuing and inst.unit_refuses_order(key, order, note):
            return False
        if (roster.simulation.convoys is not None and key in roster.simulation.convoys.escorts
                and order.action != 'escort'):
            reason = 'order' if order.action != 'retreat' else 'retreat'
            roster.simulation.convoys.end_escort(key, note, reason)
        if order.action == 'escort':
            return roster.simulation.convoys.start_escort(key, order.target, note) if (
                roster.simulation.convoys is not None and order.opponent is None
                and order.authority == commander) else False
        if key in roster.retreats.active:
            if order.action == 'retreat':
                if order.via is not None or order.target not in roster.retreats.exits(key, live=False):
                    return False
            elif order.action != 'surrender_unit':
                return False
        if order.action == 'cancel_group':
            return roster.coordination.cancel(order.authority, order.target, note)
        if order.action == 'cancel_reinforcement':
            return roster.reinforcements.cancel(key, note, 'order')
        service = roster.simulation.service
        if service is not None and order.action in ('move', 'march', 'attack', 'besiege') and key in service.cadre:
            note('unit_blocked', key, 'Отряд занят обучением кадров при сборном пункте',
                 reason='cadre', node=service.cadre[key])
            return False
        if order.action == 'stop':
            if unit.mobility == 'flight' and unit.target is not None:
                return False
            if service is not None:
                service.stop_cadre(key, note)
            roster.movement.stop(unit)
            roster.marches.pop(key, None)
            roster.battles.cancel(key)
            return True
        if order.action == 'demobilize':
            return service.demobilize(key, note) if service is not None else False
        if order.action == 'cadre':
            return service.start_cadre(key, order.target, note) if service is not None else False
        if not form.troops and order.action not in ('reinforce', 'merge'):
            return False
        if order.action == 'hold':
            supply = roster.supply_crises.active(unit)
            pocket = roster.retreats.pocket_opponents(key)
            if unit.target is not None or not (supply or pocket or roster.simulation.settlements.crisis_for(key)):
                return False
            roster.marches.pop(key, None)
            roster.battles.cancel(key)
            kind = 'unit_supply_hold' if supply else 'unit_pocket_hold' if pocket else 'unit_morale_hold'
            note(kind, key, 'Командир приказал оставаться на позиции',
                 node=form.node, streak=unit.missed_streak)
            return True
        if key in roster.battles.assaults and not continuing:
            return False
        if order.action == 'pursue':
            if roster.fatigue is None or unit.target is not None or key in roster.battles.assaults:
                return False
            enemy_node = roster.fatigue.pursuit_node(key, order.opponent, order.target)
            if enemy_node is None:
                return False
            if enemy_node != form.node and not any(
                    set(record.nodes) == {form.node, enemy_node}
                    and roster.movement.allowed(unit, edge, form.owner)
                    for edge, record in roster.simulation.edges.items()):
                frontier = [(form.node, form.node)]
                seen = {form.node}
                step_node = None
                while frontier:
                    current, first = frontier.pop(0)
                    if current == enemy_node:
                        step_node = first
                        break
                    for edge, record in sorted(roster.simulation.edges.items()):
                        if not roster.movement.allowed(unit, edge, form.owner):
                            continue
                        left, right = record.nodes
                        neighbor = right if left == current else left if right == current else None
                        if neighbor is None or neighbor in seen or roster.node_holder(neighbor) not in (None, form.owner, order.opponent):
                            continue
                        seen.add(neighbor)
                        frontier.append((neighbor, neighbor if current == form.node else first))
                enemy_node = step_node
                if enemy_node is None:
                    return False
            return self.apply_order(
                key, UnitOrder(order.turn, order.authority, key, 'attack', enemy_node,
                               opponent=order.opponent, committed=False), note, continuing=continuing)
        if order.action in ('attack', 'besiege'):
            if reason := roster.conflict_limit(key, order.target, order.opponent):
                note('unit_blocked', key, reason, target=order.target, opponent=order.opponent)
                return False
        if (order.action == 'attack' and roster.simulation.morale is not None
                and not roster.simulation.morale.can_assault(key)):
            note('unit_blocked', key, 'Боевой дух не позволяет назначить отряд в штурм',
                 target=order.target, opponent=order.opponent, reason='morale',
                 morale=roster.simulation.morale.value(key))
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
        if order.action == 'surrender_unit':
            # Сначала собираются решения всего района, затем одновременно выбывают люди.
            return (order.opponent is not None and form.node == order.target
                    and roster.retreats.surrender_to(key, verify=True) == order.opponent)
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
            if roster.field_battle is not None:
                roster.field_battle.record_defend(key, form.node)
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
                assault = Assault(order.authority, target, order.opponent, order.committed,
                                  control=order.control)
                if target == form.node and unit.target is None:
                    roster.marches.pop(key, None)
                    roster.battles.assaults[key] = assault
                    return True
            if order.via is not None:
                if not roster.mobility.can_march(key) or not roster.movement.local_path([form.node, *order.via, target]):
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
                message = ('Мирный вход в узел противника закрыт' if roster.simulation.wars.enabled
                           and roster.simulation.wars.hostile(form.owner, roster.node_holder(target))
                           else 'Узел закрыт чужим военным контролем или укреплением')
                note('unit_blocked', key, message, target=target)
                return False
            candidates = [edge for edge, record in sorted(roster.simulation.edges.items())
                          if set(record.nodes) == {form.node, target}]
            if key in roster.retreats.active:
                candidates.sort(key=lambda name: roster.simulation.edges[name].cost)
            if emergency and roster.simulation.scales.is_tactical(target):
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
            if order.action == 'retreat' and roster.fatigue is not None:
                roster.fatigue.record_retreat(key)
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
            if roster.fatigue is not None:
                roster.fatigue.recover(key, note)
            if roster.simulation.morale is not None:
                roster.simulation.morale.recover(key, note)
            return True
        if key in roster.contacts.holders.values() or key in roster.marches:
            return False
        if order.action == 'split':
            profile, owner = unit.profile, form.owner
            applied = roster.organization.split(key, order.target, order.share)
            if applied and getattr(roster.simulation, 'campaign_rules', None) is not None:
                note('formation_split', key, 'Формирование разделено', target=order.target,
                     profile=profile, owner=owner)
            if applied and roster.fatigue is not None:
                roster.fatigue.on_split(key, order.target, note)
            if applied and roster.simulation.morale is not None:
                roster.simulation.morale.on_split(key, order.target, note)
            if applied and roster.simulation.service is not None:
                roster.simulation.service.on_split(key, order.target, note)
            return applied
        other = order.target
        owner = form.owner
        applied = roster.organization.merge(key, other)
        if applied and getattr(roster.simulation, 'campaign_rules', None) is not None:
            note('formation_merged', key, 'Формирования объединены', target=other, owner=owner)
        if applied and roster.fatigue is not None:
            roster.fatigue.on_merge(key, other, note)
        return applied

    def resolve_order(self, order, note, *, condition_met=True, rested=()):
        roster = self.roster
        if order.when is not None and 'supply_crisis' in order.when:
            unit = roster.units.get(order.unit)
            condition_met = unit is not None and roster.supply_crises.active(unit)
        if order.when is not None and 'morale_crisis' in order.when:
            condition_met = roster.simulation.settlements.crisis_for(order.unit)
        if order.when is not None and 'encircled' in order.when:
            condition_met = roster.retreats.encircled(order.unit)
        # При отдыхе содержание уже выдано. После слияния его списали бы второй раз.
        already_fed = order.action == 'merge' and order.target in rested
        applied = condition_met and not already_fed and self.issue(order.unit, order, note, from_schedule=True)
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
