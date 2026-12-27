"""Предложения акторов и исполнение стратегических планов через общий диспетчер."""

import json

from world_simulation.core.command import stage_category
from world_simulation.core.dispatcher import PlannedOrder, order_id, record_id
from world_simulation.core.model import integer, require
from world_simulation.core.persistence import fingerprint
from world_simulation.strategy.context import ContextBuilder
from world_simulation.strategy.decisions import Decisions
from world_simulation.strategy.execution import PlanExecution
from world_simulation.strategy.plans import (
    CONTEXT, Paused, Context, Reply, Stage, parse_plan, StrategicOrder,
)
from world_simulation.strategy.replay import ReplayMismatch
from world_simulation.strategy.reporting import StrategyReports


class Strategy:
    def __init__(self, simulation):
        self.briefing = ContextBuilder(self)
        self.decisions = Decisions(self)
        self.execution = PlanExecution(self)
        self.reporting = StrategyReports(self)
        self.simulation = simulation
        self.agents = {}
        self.fallback = 'rule'
        self.paused = False
        self.waiting = None
        self.pause_reason = None
        self.context_version = CONTEXT
        self.context_v2_through = 0
        self.retry_local = False
        self.manual = {}
        self.should_stop = lambda: False
        self.rested = set()
        self.enabled = False
        self.actors = set()
        self.plans = {}
        self.records = {}
        self.reviews = {}
        self.controls = {}
        self.replay_controls = None

    def split_actor(self, parent, successors):
        agent = self.agents.pop(parent, None)
        was_strategic = parent in self.actors
        self.actors.discard(parent)
        self.plans.pop(parent, None)
        self.reviews.pop(parent, None)
        if not was_strategic:
            return
        for successor in successors:
            self.actors.add(successor)
            if agent is not None:
                self.agents[successor] = agent

    def configure(self, agents, fallback='rule'):
        require(fallback in ('rule', 'wait', 'pause', 'human', 'campaign'), 'Неизвестный резервный режим')
        require(self.simulation.council is not None
                and agents.keys() <= self.simulation.council.resources.keys(),
                'Стратегический контроллер требует известных акторов')
        require(not self.paused or agents.keys() == self.actors,
                'Во время паузы сохраните состав акторов. Для продолжения доступен --fallback')
        self.enabled = True
        self.agents = dict(agents)
        self.actors = set(agents)
        self.fallback = fallback

    def snapshot(self):
        return {'actors': sorted(self.actors), 'plans': self.plans, 'records': self.records,
                'reviews': self.reviews, 'fallback': self.fallback,
                **({'context_version': self.context_version, 'controls': self.controls}
                   if self.context_version != 1 else {}),
                **({'context_v2_through': min(self.simulation.turn, self.context_v2_through)}
                   if self.context_v2_through and self.simulation.turn else {}),
                **({'waiting': self.waiting} if self.waiting is not None else {}),
                **({'pause_reason': self.pause_reason} if self.pause_reason is not None else {})}

    def restore(self, state):
        require(self.simulation.council is not None, 'Неизвестный реестр стратегии')
        self.enabled = True
        self.context_version = state.get('context_version', 1)
        self.context_v2_through = state.get('context_v2_through', 0)
        require(integer(self.context_version) and self.context_version in (1, 2, CONTEXT)
                and integer(self.context_v2_through) and self.context_v2_through <= self.simulation.turn
                and (not self.context_v2_through or self.context_version == CONTEXT),
                'Неизвестная версия стратегического снимка')
        self.actors = set(state['actors'])
        require(self.actors <= self.simulation.council.resources.keys(), 'Неизвестный стратегический актор')
        self.plans, self.records, self.reviews = state['plans'], state['records'], state['reviews']
        self.fallback = state['fallback']
        self.controls = state.get('controls', {})
        self.waiting = state.get('waiting')
        self.pause_reason = state.get('pause_reason')
        require(self.fallback in ('rule', 'wait', 'pause', 'human', 'campaign'), 'Неизвестный резервный режим')
        for turn, control in self.controls.items():
            require(turn.isdecimal() and 1 <= int(turn) <= self.simulation.turn
                    and control['fallback'] in ('rule', 'wait', 'pause', 'human', 'campaign')
                    and set(control['actors']) <= self.simulation.council.resources.keys(),
                    'Некорректная запись о профиле хода')
        if self.waiting is not None:
            actor, turn, digest, body = self.waiting
            require(actor in self.actors and turn == self.simulation.turn
                    and fingerprint(json.loads(body)) == digest, 'Повреждён ожидающий снимок актора')
        for owner, row in self.plans.items():
            require(owner in self.simulation.council.resources, 'Неизвестный владелец плана')
            record = self.records[row['record']]
            actor, turn, digest, body = record['context']
            require(actor == owner and fingerprint(json.loads(body)) == digest, 'Повреждён снимок актора')
            if row['accepted']:
                plan = parse_plan(record['proposal'], Context(actor, turn, digest, body))
                require(set(row['status']) == {stage.id for stage in plan.steps}
                        and all(status in ('ready', 'done', 'moving', 'assaulting', 'project', 'survey', 'recruiting', 'failed', 'delayed')
                                for status in row['status'].values()), 'Некорректное состояние этапов')
                for stage in plan.steps:
                    if row['status'][stage.id] == 'assaulting':
                        roster = self.simulation.units
                        assault = (roster.battles.assaults.get(stage.args['unit'])
                                   if stage.op == 'attack' and roster is not None else None)
                        require(assault is not None and assault.authority == owner
                                and assault.target == stage.args['node'] and assault.opponent == stage.args['opponent'],
                                'Нет действующего штурма для этапа плана')
                    if row['status'][stage.id] == 'recruiting':
                        roster = self.simulation.units
                        require(stage.op == 'reinforce' and roster is not None
                                and stage.args['unit'] in roster.reinforcement_transfers
                                and roster.reinforcement_transfers[stage.args['unit']].troop == stage.args['troop'],
                                'Нет ожидаемого пополнения для этапа плана')

    def submit(self, proposal):
        require(self.paused and self.waiting is not None, 'Нет ожидающего выбора для ручного ответа')
        actor, turn, digest, body = self.waiting
        require(actor in self.actors, 'Ожидающий актор отсутствует в профиле')
        context = Context(actor, turn, digest, body)
        parse_plan(proposal, context)
        self.manual[actor] = Reply(proposal, {'provider': 'human'})

    def select_turn_controls(self):
        if self.replay_controls is None:
            return self.enabled
        history, replay, fallback_override = self.replay_controls
        turn = max((int(key) for key in history if int(key) <= self.simulation.turn), default=0)
        if not turn:
            return False
        control = history[str(turn)]
        self.actors = set(control['actors'])
        self.agents = dict.fromkeys(self.actors, replay)
        self.fallback = fallback_override or control['fallback']
        return True

    def remember_controls(self):
        current = {'actors': sorted(self.actors), 'fallback': self.fallback}
        latest = max(self.controls, key=int, default='')
        if current != self.controls.get(latest):
            self.controls[str(self.simulation.turn)] = current

    def plan_turn(self):
        if not self.select_turn_controls():
            return self.simulation.council.plan_orders()
        try:
            orders = self.orders()
        except (Paused, ReplayMismatch) as error:
            self.paused = True
            if self.context_version >= 2:
                self.pause_reason = {'message': str(error), 'category': getattr(error, 'category', None)}
            raise
        self.paused = False
        return orders

    def orders(self):
        sim = self.simulation
        decisions = {}
        for actor in sorted(self.actors):
            evidence = self.briefing.evidence(actor)
            cause = self.decisions.needs_review(actor, evidence)
            if cause:
                decisions[actor] = (self.decisions.decision(actor, evidence, cause), evidence)
        if self.context_version >= 2:
            self.remember_controls()
        self.waiting = None
        self.pause_reason = None
        self.rested.clear()
        orders = []
        for actor in sorted(sim.council.resources):
            rejected_now = False
            if actor in decisions:
                record, evidence = decisions[actor]
                accepted = 'error' not in record and 'invalid' not in record
                rejected_now = not accepted and self.context_version >= 2
                old = self.plans.get(actor)
                if accepted or old is None or old['review'] <= sim.turn or any(
                        status == 'failed' for status in old['status'].values()):
                    proposal = record['proposal'] if accepted else {}
                    self.plans[actor] = {
                        'record': record['id'], 'accepted': accepted, 'turn': sim.turn,
                        'review': proposal.get('review_turn', sim.turn + 3),
                        'evidence': [row['id'] for row in evidence],
                        'resources': dict(sim.council.resources[actor]),
                        'status': {step['id']: 'ready' for step in proposal.get('steps', [])},
                    }
                else:
                    old['evidence'] = [row['id'] for row in evidence]
                    old['turn'] = sim.turn
                sim.note('actor_strategy', actor, record['cause'], decision=record['id'],
                         accepted=accepted, error=record.get('error', record.get('invalid')),
                         **({'fallback': self.fallback} if rejected_now else {}))
            active = self.plans.get(actor)
            if active is not None:
                active['resources'] = dict(sim.council.resources[actor])
            if actor not in self.actors or (self.fallback == 'rule'
                                            and (rejected_now or active is not None and not active['accepted'])):
                choice = sim.council.choose(actor)
                orders.append(PlannedOrder(order_id(sim.turn, 'actor', actor), actor, actor,
                                           choice, choice.kind != 'wait'))
                continue
            if rejected_now or active is None or not active['accepted']:
                continue
            proposal = self.records[active['record']]['proposal']
            cmd = getattr(sim, 'command', None)
            if cmd is not None and cmd.parallel:
                used_units = set()
                unit_ids = set(sim.units.units) if sim.units is not None else set()
                for row in proposal['steps']:
                    if not (active['status'][row['id']] == 'ready' and sim.turn >= row['earliest']
                            and all(active['status'][key] == 'done' for key in row['after'])):
                        continue
                    unit_args = {row['args'].get('unit')} - {None}
                    target_arg = row['args'].get('target')
                    if target_arg in unit_ids:
                        unit_args.add(target_arg)
                    if unit_args & used_units:
                        continue
                    used_units.update(unit_args)
                    stage = Stage(**row)
                    orders.append(PlannedOrder(
                        record_id(sim.turn, 'actor', actor, row['id']), actor, actor,
                        StrategicOrder(actor, stage), stage.op != 'wait',
                        category=stage_category(sim, actor, stage)))
                continue
            for row in proposal['steps']:
                if (active['status'][row['id']] == 'ready' and sim.turn >= row['earliest']
                        and all(active['status'][key] == 'done' for key in row['after'])):
                    stage = Stage(**row)
                    orders.append(PlannedOrder(order_id(sim.turn, 'actor', actor), actor, actor,
                                               StrategicOrder(actor, stage), stage.op != 'wait'))
                    break
        return orders

    def evidence(self, actor):
        return self.briefing.evidence(actor)

    def context(self, actor, evidence, previous, cause):
        return self.briefing.context(actor, evidence, previous, cause)

    def execute(self, order):
        return self.execution.execute(order)

    def finish(self):
        return self.execution.finish()

    def actor_summary(self, actor):
        return self.reporting.actor_summary(actor)

    def summary(self):
        return self.reporting.summary()
