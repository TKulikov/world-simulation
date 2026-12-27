from dataclasses import asdict, replace
import json
from typing import TYPE_CHECKING

from world_simulation.actors.choices import Action, Choice, Station
from world_simulation.forces.records import FORT_ORDERS, SETTLEMENT_ORDERS, UnitOrder
from world_simulation.strategy.plans import (
    CONFLICT_OPERATIONS, CRISIS_OPERATIONS, GROUP_OPERATIONS, SERVICE_OPERATIONS,
)

if TYPE_CHECKING:
    from world_simulation.strategy.controller import Strategy


class PlanExecution:
    def __init__(self, strategy: "Strategy"):
        self.strategy = strategy

    def execute(self, order):
        strategy = self.strategy
        actor, stage = order.actor, order.stage
        sim = strategy.simulation
        council = sim.council
        view = council.actor_view(actor)
        args, op = stage.args, stage.op
        status = 'done'
        if op in ('action', 'offer'):
            action = next((a for a in view.actions if a.id == args['action']), None)
            if action is not None and op == 'offer':
                action = replace(action, amount=args['amount'])
            if action is None or not council.execute(actor, Choice(action.kind, 'этап стратегического плана', action=action)):
                status = 'failed'
            elif ((actor, action.id) in council.projects
                  or action.kind == 'domain' and council.domains[actor].pending is not None):
                status = 'project'
            elif action.kind == 'deploy':
                status = 'moving'
            elif action.kind == 'survey':
                status = 'survey'
        elif op in ('grant', 'decline'):
            record = strategy.records[strategy.plans[actor]['record']]
            request = json.loads(record['context'][3])['requests'][args['request']]
            current = next((item for item in view.requests if asdict(item) == request), None)
            if current is None or (op == 'grant' and current.amount >
                    view.resources[current.resource] - view.retained.get(current.resource, 0)):
                status = 'failed'
            elif not council.execute(actor, Choice(op, 'ответ по плану', request=current)):
                status = 'failed'
        elif op == 'survey':
            station = next((item for item in view.stationed if item.unit == args['unit']), None)
            if (station is None or args['link'] not in sim.surveys.available(actor)
                    or station.node not in sim.surveys.links[args['link']]):
                status = 'failed'
            else:
                action = Action(stage.id, 'survey', args['link'], 1, {}, station=Station(station.unit, station.node))
                applied = council.execute(actor, Choice('survey', 'этап стратегического плана', action=action))
                status = 'survey' if applied else 'failed'
        elif op in SERVICE_OPERATIONS:
            unit = args['unit']
            commanded = strategy.briefing.commanded_units(actor).get(unit)
            if (commanded is None or sim.service is None
                    or op not in sim.service.service_orders(unit, actor)):
                status = 'failed'
            else:
                destination = args.get('node') if op == 'cadre' else None
                if not sim.units.issue(unit, UnitOrder(sim.turn, actor, unit, op, destination), sim.note):
                    status = 'failed'
        elif op != 'wait':
            unit = args['unit']
            destination = args.get('node')
            commanded = strategy.briefing.commanded_units(actor).get(unit)
            conflict = self._conflict_known(actor, unit, op, destination, args.get('opponent'))
            known = commanded is not None and (
                op in ('stop', 'rest', 'march', 'reinforce', 'cancel_reinforcement', 'resupply',
                       *FORT_ORDERS, *SETTLEMENT_ORDERS)
                or (unit, destination) in view.deployable
                or op in CRISIS_OPERATIONS and (sim.units.supply_crises.active(commanded)
                                                or sim.settlements.crisis_for(unit))
                or op == 'hold' and bool(sim.units.retreats.pocket_opponents(unit))
                or op == 'surrender_unit' and sim.units.retreats.surrender_to(unit) == args['opponent']
                or op == 'retreat' and (unit in sim.units.retreats.active
                                        or sim.units.supply_crises.allows_withdrawal(unit, destination))
                or op in GROUP_OPERATIONS or op in ('pursue', 'escort')
                or conflict)
            target = sim.units.forms[unit].node if known and op in ('surrender', 'surrender_unit') else destination
            if not known or any(row.turn == sim.turn and row.unit == unit for row in sim.units.orders):
                status = 'failed'
            elif op == 'pursue':
                order = UnitOrder(sim.turn, actor, unit, 'pursue', destination, opponent=args.get('opponent'))
                if not sim.units.issue(unit, order, sim.note):
                    status = 'failed'
            elif op == 'escort':
                order = UnitOrder(sim.turn, actor, unit, 'escort', destination)
                if not sim.units.issue(unit, order, sim.note):
                    status = 'failed'
            elif op in CONFLICT_OPERATIONS:
                order = UnitOrder(sim.turn, actor, unit, op, destination, opponent=args.get('opponent'))
                if not conflict or not sim.units.issue(unit, order, sim.note):
                    status = 'failed'
                elif op == 'attack':
                    status = 'assaulting'
            elif op == 'surrender_unit':
                sim.units.planned_orders.append(UnitOrder(sim.turn, actor, unit, op, target,
                                                         opponent=args['opponent']))
                status = 'surrendering'
            elif op == 'surrender' and target in sim.settlements.sites:
                # К моменту решения боя осада или кризис могут закончиться.
                condition = 'morale_crisis' if sim.settlements.crisis_for(unit) else 'supply_crisis'
                sim.units.planned_orders.append(UnitOrder(sim.turn, actor, unit, op, target,
                                                         opponent=args['opponent'], when={condition: True}))
                status = 'surrendering'
            elif op in GROUP_OPERATIONS:
                target = args['node'] if 'node' in args else args['target']
                if op in ('defend',) and target != sim.units.forms[unit].node:
                    status = 'failed'
                elif not sim.units.issue(
                        unit, UnitOrder(sim.turn, actor, unit, op, target, share=args.get('share')),
                        sim.note):
                    status = 'failed'
            elif op in FORT_ORDERS:
                sim.units.planned_orders.append(UnitOrder(sim.turn, actor, unit, op, destination))
                status = 'fortifying'
            elif op in SETTLEMENT_ORDERS:
                sim.units.planned_orders.append(UnitOrder(sim.turn, actor, unit, op, destination))
                status = 'restoring'
            elif op == 'reinforce':
                if (unit in sim.units.reinforcement_transfers
                        or args['troop'] not in sim.units.reinforcements.options(unit, actor)):
                    status = 'failed'
                else:
                    # Заявка конкурирует со сценарными приказами после боёв за узлы.
                    target = sim.units.forms[unit].node
                    sim.units.planned_orders.append(
                        UnitOrder(sim.turn, actor, unit, op, target, troop=args['troop']))
                    status = 'recruiting'
            elif op == 'resupply':
                sim.units.planned_orders.append(UnitOrder(sim.turn, actor, unit, op, args['depot']))
                status = 'resupplying'
            elif not sim.units.issue(unit, UnitOrder(sim.turn, actor, unit, op, target,
                                                     opponent=args.get('opponent')), sim.note):
                status = 'failed'
            elif sim.units.has_pending_delayed(unit, destination):
                status = 'delayed'
            elif destination is not None:
                status = 'moving'
            elif op == 'rest':
                strategy.rested.add(unit)
        strategy.plans[actor]['status'][stage.id] = status
        sim.note('actor_stage', actor, 'Этап плана', stage=stage.id, operation=op, status=status,
                 **({'decision': strategy.plans[actor]['record']} if strategy.context_version >= 2 else {}))
        return status != 'failed'

    def _conflict_known(self, actor, unit, op, destination, opponent):
        if (op not in CONFLICT_OPERATIONS or self.strategy.simulation.units is None
                or unit not in self.strategy.simulation.units.units):
            return False
        targets, prepare = self.strategy.simulation.units.conflict_options(unit, actor)
        if op == 'prepare_siege':
            return destination == prepare
        return opponent in targets.get(destination, ())

    def finish(self):
        strategy = self.strategy
        sim = strategy.simulation
        for actor, plan in strategy.plans.items():
            if not plan['accepted']:
                continue
            proposal = strategy.records[plan['record']]['proposal']
            for stage in proposal['steps']:
                status = plan['status'][stage['id']]
                args = stage['args']
                if status == 'project' and (actor, args['action']) not in sim.council.projects:
                    domain = sim.council.domains.get(actor)
                    if (domain and domain.pending
                            and domain.pending['action'] == args['action']):
                        continue
                    self.finish_stage(actor, plan, stage, 'done')
                if status == 'survey':
                    link = args.get('link')
                    if link is None:
                        link = next(action.resource for action in sim.council.actions[actor]
                                    if action.id == args['action'])
                    if (actor, link) in sim.surveys.findings:
                        self.finish_stage(actor, plan, stage, 'done')
                if status == 'recruiting':
                    key = args['unit']
                    pending = sim.units.reinforcement_transfers.get(key)
                    received = any(event['kind'] == 'unit_reinforced' and event['subject'] == key
                                   and event.get('troop') == args['troop'] for event in sim.current)
                    if received or pending is None or pending.troop != args['troop']:
                        self.finish_stage(actor, plan, stage, 'done' if received else 'failed')
                if status == 'resupplying':
                    received = any(event['kind'] == 'unit_resupplied' and event['subject'] == args['unit']
                                   and event['depot'] == args['depot'] for event in sim.current)
                    self.finish_stage(actor, plan, stage, 'done' if received else 'failed')
                if status == 'surrendering':
                    if stage['op'] == 'surrender_unit':
                        applied = any(event['kind'] == 'unit_captured' and event['subject'] == args['unit']
                                      and event['captor'] == args['opponent'] and event['reason'] == 'surrender'
                                      for event in sim.current)
                    else:
                        applied = any(event['kind'] == 'siege_surrender' and event['unit'] == args['unit']
                                      and event['recipient'] == args['opponent'] for event in sim.current)
                    self.finish_stage(actor, plan, stage, 'done' if applied else 'failed')
                if status in ('fortifying', 'restoring'):
                    applied = any(event['kind'] == 'unit_order' and event['subject'] == args['unit']
                                  and event['action'] == stage['op'] and event['target'] == args['node']
                                  and event['applied'] for event in sim.current)
                    self.finish_stage(actor, plan, stage, 'done' if applied else 'failed')
                if status not in ('moving', 'assaulting', 'delayed'):
                    continue
                if stage['op'] == 'action':
                    action = next(action for action in sim.council.actions[actor] if action.id == args['action'])
                    key, destination = action.resource, action.target
                else:
                    key, destination = args['unit'], args['node']
                unit = strategy.briefing.commanded_units(actor).get(key)
                if status == 'delayed' and sim.units.has_pending_delayed(key, destination):
                    continue
                march = sim.units.marches.get(key)
                if unit is not None and march is not None and march.path[-1] == destination:
                    continue
                if unit is not None and unit.target == destination:
                    continue
                if status == 'assaulting' and key in sim.units.battles.assaults:
                    continue
                arrived = unit is not None and unit.target is None and sim.units.forms[key].node == destination
                if status == 'assaulting' and arrived:
                    arrived = any(event['kind'] == 'battle' and event['subject'] == destination
                                  and (key in event['sides'].get(event['winner'], ())
                                       or 'wars' in event and key in event['sides'].get(args['unit'], ()))
                                  for event in sim.current)
                self.finish_stage(actor, plan, stage, 'done' if arrived else 'failed')

    def finish_stage(self, actor, plan, stage, status):
        strategy = self.strategy
        plan['status'][stage['id']] = status
        if strategy.context_version >= 2:
            strategy.simulation.note('actor_stage_result', actor, 'Итог этапа плана',
                                 decision=plan['record'], stage=stage['id'], operation=stage['op'], status=status)
