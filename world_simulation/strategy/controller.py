"""Предложения акторов и исполнение стратегических планов через общий диспетчер."""

from copy import deepcopy
from dataclasses import asdict, dataclass, replace
import json
from typing import Protocol

from world_simulation.actors.choices import Action, Choice, Station, alternatives, unavailable
from world_simulation.politics.accords import ACCORD_ACTIONS
from world_simulation.politics.allegiances import POLITICAL_ACTIONS
from world_simulation.politics.devastation import DEVASTATION_ACTIONS
from world_simulation.core.dispatcher import PlannedOrder, order_id, record_id
from world_simulation.forces.formations import UnitOrder
from world_simulation.core.model import integer, require
from world_simulation.core.persistence import fingerprint


SCHEMA = 1
CONTEXT = 2
MAX_HORIZON = 30
MAX_STAGES = 8
MAX_TEXT = 1000
MAX_STAGE_ID = 48
MAX_EVIDENCE = 16
MAX_HYPOTHESES = 6
MAX_WATCH = 8
MAX_CONTEXT_BYTES = 7800
HYPOTHESIS_FIELDS = ('claim', 'confidence', 'evidence')
WATCH_FIELDS = ('resource', 'below')
FORECAST_FIELDS = ('resource', 'at_least', 'by_turn')
INTENT_FIELDS = ('effect', 'participants', 'means', 'constraints')
STAGE_FIELDS = ('id', 'op', 'args', 'after', 'earliest')
OPERATIONS = {
    'action': ('action',), 'offer': ('action', 'amount'),
    'move': ('unit', 'node'), 'retreat': ('unit', 'node'),
    'stop': ('unit',), 'rest': ('unit',), 'survey': ('unit', 'link'),
    'grant': ('request',), 'decline': ('request',), 'wait': (),
}
SUPPLY_CRISIS_OPERATIONS = {'hold': ('unit',), 'surrender': ('unit', 'opponent')}
def decision_template(actor, turn, snapshot):
    return {
        'schema': SCHEMA, 'actor': actor, 'snapshot': snapshot,
        'reason': 'Краткое основание решения', 'objective': 'Наблюдаемый промежуточный результат',
        'evidence': [], 'hypotheses': [], 'review_turn': turn + 1,
        'watch': [], 'forecast': None, 'steps': [], 'intent': None,
    }


PLAN_FIELDS = tuple(decision_template('', 0, ''))


class PlanError(ValueError):
    def __init__(self, code, path, condition):
        super().__init__(f'{path}: {condition}')
        self.diagnostic = {'code': code, 'path': path, 'condition': condition}


class Paused(Exception):
    """Фаза выбора сохранена. Исполнение можно продолжить с неё."""

    def __init__(self, message, category=None):
        super().__init__(message)
        self.category = category


class ProviderError(Exception):
    def __init__(self, message, metadata=None, superseded=None):
        super().__init__(message)
        self.metadata = metadata or {}
        self.superseded = superseded


class ProviderInterrupted(ProviderError):
    pass


class InvalidProposal(ProviderError):
    pass


@dataclass(frozen=True)
class Context:
    actor: str
    turn: int
    snapshot: str
    json: str


@dataclass(frozen=True)
class Reply:
    proposal: dict
    metadata: dict
    superseded: dict | None = None
    invalid: str | None = None


class StrategicAgent(Protocol):
    def decide(self, context: Context) -> Reply: ...


class RuleBasedAgent:
    def decide(self, view):
        choices = alternatives(view)
        return next(choice for choice in choices if choice.kind != 'reject'), choices


@dataclass(frozen=True)
class Stage:
    id: str
    op: str
    args: dict
    after: tuple[str, ...]
    earliest: int


@dataclass(frozen=True)
class Plan:
    review_turn: int
    steps: tuple[Stage, ...]


@dataclass(frozen=True)
class ActorReport:
    turn: int
    actor: str
    id: str
    source: str
    observed: int
    statement: str
    confidence: int
    status: str = 'reported'
    fact: str | None = None

    def record(self):
        record = asdict(self)
        if self.fact is None:
            del record['fact']
        return record


def validate_reports(reports, actors, facts_for):
    ids = set()
    for report in reports:
        require(report.actor in actors and integer(report.observed, 1)
                and integer(report.turn, report.observed)
                and all(bounded_text(value) for value in (report.id, report.source, report.statement))
                and integer(report.confidence) and report.confidence <= 100
                and report.status in ('reported', 'observed', 'disputed', 'refuted'),
                'Некорректное донесение актору')
        require(report.fact is None or isinstance(report.fact, str)
                and report.fact in facts_for(report.actor), 'Неизвестный измеримый факт для голосования')
        key = (report.actor, report.id)
        require(key not in ids, 'Повторяющийся ID донесения')
        ids.add(key)


def bounded_text(value):
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= MAX_TEXT


def check(condition, code, path, requirement):
    if not condition:
        raise PlanError(code, path, requirement)


def fields(value, expected, path):
    check(type(value) is dict, 'type', path, 'ожидается объект JSON')
    for key in expected:
        check(key in value, 'missing_field', f'{path}.{key}' if path != '$' else key, 'обязательное поле')
    check(len(value) == len(expected), 'extra_field', path, f'разрешены только ключи {", ".join(expected)}')


def array(value, limit, path):
    check(type(value) is list, 'type', path, 'ожидается массив')
    check(len(value) <= limit, 'length', path, f'не более {limit} элементов')


def text(value, path, limit=MAX_TEXT):
    check(bounded_text(value) and len(value) <= limit, 'text', path,
          f'ожидается непустая строка длиной до {limit} символов')


def number(value, path, minimum, maximum=None):
    check(type(value) is int, 'type', path, 'ожидается целое число JSON')
    condition = f'допустимое целое от {minimum} до {maximum}' if maximum is not None else f'допустимое целое >= {minimum}'
    check(integer(value, minimum) and (maximum is None or value <= maximum), 'range', path, condition)


def identifier(value, allowed, path, requirement, code='reference'):
    check(type(value) is str, 'type', path, 'ожидается строковый ID')
    check(value in allowed, code, path, requirement)


def references(values, allowed, path, requirement, limit=MAX_EVIDENCE):
    array(values, limit, path)
    seen = set()
    for i, value in enumerate(values):
        item = f'{path}[{i}]'
        identifier(value, allowed, item, requirement)
        check(value not in seen, 'duplicate', item, 'ID уже указан в этом массиве')
        seen.add(value)


def parse_plan(proposal, context):
    data = json.loads(context.json)
    fields(proposal, PLAN_FIELDS, '$')
    number(proposal['schema'], 'schema', SCHEMA, SCHEMA)
    for key in ('actor', 'snapshot'):
        identifier(proposal[key], (getattr(context, key),), key, f'скопируй {key} из текущего шаблона')
    for key in ('reason', 'objective'):
        text(proposal[key], key)
    evidence = {row['id'] for row in data['evidence']}
    evidence_rule = 'нужен ID из view.evidence'
    references(proposal['evidence'], evidence, 'evidence', evidence_rule)
    hypotheses = proposal['hypotheses']
    array(hypotheses, MAX_HYPOTHESES, 'hypotheses')
    for i, hypothesis in enumerate(hypotheses):
        path = f'hypotheses[{i}]'
        fields(hypothesis, HYPOTHESIS_FIELDS, path)
        text(hypothesis['claim'], path + '.claim')
        number(hypothesis['confidence'], path + '.confidence', 0, 100)
        references(hypothesis['evidence'], evidence, path + '.evidence', evidence_rule)
    review = proposal['review_turn']
    number(review, 'review_turn', context.turn + 1, context.turn + MAX_HORIZON)
    watch = proposal['watch']
    array(watch, MAX_WATCH, 'watch')
    resource_rule = 'нужен существующий ключ view.resources'
    for i, condition in enumerate(watch):
        path = f'watch[{i}]'
        fields(condition, WATCH_FIELDS, path)
        identifier(condition['resource'], data['resources'], path + '.resource',
                   resource_rule + ', при пустом view.resources укажи watch=[]')
        number(condition['below'], path + '.below', 1)

    forecast = proposal['forecast']
    if forecast is not None:
        fields(forecast, FORECAST_FIELDS, 'forecast')
        identifier(forecast['resource'], data['resources'], 'forecast.resource',
                   resource_rule + ', при отсутствии обоснованного прогноза укажи null')
        number(forecast['at_least'], 'forecast.at_least', 1)
        number(forecast['by_turn'], 'forecast.by_turn', context.turn + 1, review)

    intent = proposal['intent']
    if intent is not None:
        fields(intent, INTENT_FIELDS, 'intent')
        for key in INTENT_FIELDS:
            text(intent[key], 'intent.' + key)

    steps = proposal['steps']
    array(steps, MAX_STAGES, 'steps')
    seen = set()
    for i, step in enumerate(steps):
        path = f'steps[{i}]'
        fields(step, STAGE_FIELDS, path)
        key, op, args = step['id'], step['op'], step['args']
        text(key, path + '.id', MAX_STAGE_ID)
        check(key not in seen, 'duplicate', path + '.id', 'ID этапа уже указан в плане')
        operations = data['operations']
        identifier(op, operations, path + '.op', 'нужен ключ из view.operations')
        arg = path + '.args'
        fields(args, operations[op], arg)
        for name in operations[op]:
            if name != 'amount':
                text(args[name], f'{arg}.{name}')
        references(step['after'], seen, path + '.after', 'нужен ID предшествующего этапа из steps', MAX_STAGES)
        number(step['earliest'], path + '.earliest', context.turn, review - 1)
        immediate = not step['after'] and step['earliest'] == context.turn
        if 'unit' in args:
            identifier(args['unit'], data['units'], arg + '.unit',
                       'нужен ID своего формирования из view.units', 'mandate')
        if op in SUPPLY_CRISIS_OPERATIONS:
            unit = data['units'][args['unit']]
            check(unit.get('supply_crisis') is True,
                  'unavailable_now', arg + '.unit', 'формирование должно испытывать кризис снабжения')
            if op == 'surrender' and immediate:
                identifier(args['opponent'], unit['besiegers'], arg + '.opponent',
                           'нужно указать сторону, осаждающую узел')
        if 'node' in args:
            unit = data['units'][args['unit']]
            check(args['node'] in unit.get('flight_destinations', {})
                  or any(args['node'] in edge for edge in unit['edges']),
                  'mandate', arg + '.node', 'узел должен входить в известные edges или flight_destinations')
        if 'link' in args:
            identifier(args['link'], data['links'], arg + '.link',
                       'нужен ID из view.links, доступных для разведки', 'mandate')
        if 'action' in args:
            identifier(args['action'], data['actions'], arg + '.action',
                       'нужен ID действия из view.actions', 'mandate')
            if immediate:
                check(data['action_limits_now'][args['action']] is None, 'unavailable_now',
                      arg + '.action', 'для немедленного действия в view.action_limits_now требуется null')
        if op == 'offer':
            terms = data['actions'][args['action']]
            check(terms['kind'] in ('request', 'treaty', 'ultimatum'), 'mandate', arg + '.action',
                  'для offer требуется действие с kind request, treaty или ultimatum')
            number(args['amount'], arg + '.amount', 1, terms['amount'])
        if 'request' in args:
            identifier(args['request'], data['requests'], arg + '.request', 'нужен ID из view.requests')
        if immediate:
            if op == 'grant' and data['version'] >= 2:
                request = data['requests'][args['request']]
                resource = request['resource']
                check(request['amount'] <= data['resources'].get(resource, 0) - data['retain'].get(resource, 0),
                      'unavailable_now', arg + '.request',
                      'для поставки требуется свободный остаток view.resources за вычетом view.retain')
            if op in ('move', 'retreat'):
                unit = data['units'][args['unit']]
                emergency = op == 'retreat' and args['node'] in unit.get('emergency_retreat', ())
                check(unit['target'] is None and not unit['posted'] and unit['speed'] > 0
                      and (unit['reserve'] >= unit['upkeep'] or emergency), 'unavailable_now', arg + '.unit',
                      'для немедленного перехода нужны target=null, posted=false, speed>0 и reserve>=upkeep')
                if 'flight_destinations' in unit:
                    turns = unit['flight_destinations'].get(args['node'])
                    check(turns is not None and unit['reserve'] >= turns * unit['upkeep'],
                          'unavailable_now', arg + '.node', 'для перелёта нужен запас на весь путь')
                else:
                    check(any(set(edge) == {unit['node'], args['node']} and unit['node'] != args['node']
                              for edge in unit['edges']), 'unavailable_now', arg + '.node',
                          'немедленное назначение должно быть соседним узлом на известном ребре')
            if op == 'survey':
                unit = data['units'][args['unit']]
                check(unit['target'] is None, 'unavailable_now', arg + '.unit',
                      'для немедленной разведки требуется target=null')
                check(unit['node'] in data['links'][args['link']], 'unavailable_now', arg + '.link',
                      'формирование должно быть у известного конца связи')
            if op == 'rest':
                check(not data['units'][args['unit']].get('recovery_remaining'),
                      'unavailable_now', arg + '.unit', 'ещё не завершён период восстановления снабжения')
        seen.add(key)
    return Plan(review, tuple(Stage(**{**step, 'after': tuple(step['after'])}) for step in steps))


class ReplayMismatch(ValueError):
    pass


class ReplayAgent:
    def __init__(self, records):
        self.records = {row['id']: row for row in records}

    def decide(self, context):
        key = record_id(context.turn, 'strategy', context.actor, context.snapshot)
        if key not in self.records:
            raise ReplayMismatch(f'В журнале нет решения для снимка {context.snapshot}')
        row = self.records[key]
        if 'error' in row:
            raise ProviderError(row['error'], row['metadata'], row.get('superseded'))
        if 'invalid' in row and 'proposal' not in row:
            raise InvalidProposal(row['invalid'], row['metadata'], row.get('superseded'))
        return Reply(row['proposal'], row['metadata'], row.get('superseded'), row.get('invalid'))


@dataclass(frozen=True)
class StrategicOrder:
    actor: str
    stage: Stage


def decision_outcome(record):
    if 'invalid' in record:
        return 'invalid'
    if 'error' in record:
        return 'error'
    return 'accepted'


def recovered_after_retry(record):
    attempts = record['metadata'].get('attempts', [])
    return (decision_outcome(record) == 'accepted' and len(attempts) > 1
            and attempts[-1].get('outcome') == 'accepted'
            and attempts[0].get('outcome') not in (None, 'accepted'))


def compact_order(event):
    row = {key: value for key, value in event.items() if key not in ('choice', 'terms')}
    if 'choice' in event:
        choice = event['choice']
        row['choice'] = {'kind': choice['kind'], 'goal': choice.get('goal'),
                         'action': (choice.get('action') or {}).get('id')}
        if choice.get('request') is not None:
            row['choice']['request'] = {key: choice['request'][key]
                                        for key in ('sender', 'resource', 'amount')}
    if 'terms' in event:
        row['terms'] = {key: event['terms'][key] for key in ('sender', 'recipient', 'resource', 'amount')}
    return row


ACTION_ALWAYS = ('kind', 'resource', 'amount', 'target')
ACTION_DEFAULTS = {'duration': 1, 'risk': 0, 'period': 0, 'starts': 1, 'deliveries': 1,
                   'interval': 1, 'transit_turns': 0, 'cost': {}, 'mana': {}, 'transit_routes': [],
                   'evidence': None, 'incident': None, 'ability': None, 'station': None}


def sparse_fields(record, always, defaults):
    return {key: value for key, value in record.items()
            if key in always or key not in defaults or value != defaults[key]}


def compact_evidence(row):
    slim = dict(row)
    if 'request' in slim:
        request = slim['request']
        slim['request'] = sparse_fields(request, ('sender', 'recipient', 'resource', 'amount', 'turn'),
                                        {'deliveries': 1, 'interval': 1, 'transit_routes': [],
                                         'transit_turns': 0, 'ultimatum': False})
    return slim


class Strategy:
    def __init__(self, simulation):
        self.simulation = simulation
        self.agents = {}
        self.fallback = 'rule'
        self.paused = False
        self.waiting = None
        self.pause_reason = None
        self.context_version = CONTEXT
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
        require(fallback in ('rule', 'wait', 'pause', 'human'), 'Неизвестный резервный режим')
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
                **({'waiting': self.waiting} if self.waiting is not None else {}),
                **({'pause_reason': self.pause_reason} if self.pause_reason is not None else {})}

    def restore(self, state):
        require(self.simulation.council is not None, 'Неизвестный реестр стратегии')
        self.enabled = True
        self.context_version = state.get('context_version', 1)
        require(self.context_version in (1, CONTEXT), 'Неизвестная версия стратегического снимка')
        self.actors = set(state['actors'])
        require(self.actors <= self.simulation.council.resources.keys(), 'Неизвестный стратегический актор')
        self.plans, self.records, self.reviews = state['plans'], state['records'], state['reviews']
        self.fallback = state['fallback']
        self.controls = state.get('controls', {})
        self.waiting = state.get('waiting')
        self.pause_reason = state.get('pause_reason')
        require(self.fallback in ('rule', 'wait', 'pause', 'human'), 'Неизвестный резервный режим')
        for turn, control in self.controls.items():
            require(turn.isdecimal() and 1 <= int(turn) <= self.simulation.turn
                    and control['fallback'] in ('rule', 'wait', 'pause', 'human')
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
                        and all(status in ('ready', 'done', 'moving', 'project', 'survey', 'failed')
                                for status in row['status'].values()), 'Некорректное состояние этапов')

    def evidence(self, actor):
        sim = self.simulation
        council = sim.council
        rows = []
        for index, row in enumerate(council.reports[actor]):
            rows.append({'id': record_id('message', index), 'source': (
                row['request']['sender'] if row['kind'] == 'request' else row['request']['recipient']),
                'observed': row['request']['turn'], **row})
        if sim.world is not None:
            rows.extend({'id': record_id('front', index), 'source': 'донесение о фронте', **row}
                        for index, row in enumerate(sim.world.reports[actor]))
        if sim.surveys is not None:
            rows.extend({'id': record_id('survey', row.link, row.turn), 'source': 'результат разведки',
                         'observed': row.turn, **asdict(row)}
                        for row in sim.surveys.findings.values() if row.actor == actor)
        for event in sim.politics.events:
            if event.actor == actor and event.person is not None and event.turn <= sim.turn:
                rows.append({'id': record_id('office_loss', actor, event.person), 'turn': event.turn,
                             'observed': event.turn, 'source': 'донесение об утрате командования',
                             'person': sim.politics.profiles[actor].offices[event.person],
                             'text': event.cause})
        if (mandate := sim.politics.mandate_for(actor)) is not None:
            for turn, entries in [(row['turn'], row['entries']) for row in sim.journal] + [(sim.turn, sim.current)]:
                for entry in entries:
                    if (entry['kind'] == 'political_vote' and entry['subject'] == actor
                            and entry['authorization_changed']):
                        vote = entry['vote']
                        rows.append({'id': record_id('war_vote', turn), 'turn': turn, 'observed': turn,
                                     'source': mandate.rules.evidence_source, 'target': vote['target'],
                                     'authorized': vote['authorized'], 'yes': vote['yes']})
        for row in sim.actor_reports:
            if row.actor == actor and row.turn <= sim.turn:
                rows.append({**row.record(), 'id': record_id('report', row.id)})
        for previous in sim.journal:
            delivered = previous['turn'] + 1
            if delivered > sim.turn:
                continue
            for index, entry in enumerate(previous['entries']):
                if entry['kind'] in ('battle_report', 'siege_report', 'unit_supply_crisis') and entry['subject'] == actor:
                    report = {'battle_report': 'battle', 'siege_report': 'siege',
                              'unit_supply_crisis': 'supply_crisis'}[entry['kind']]
                    rows.append({**entry, 'id': record_id(report, previous['turn'], index),
                                 'source': 'донесение формирования', 'turn': delivered,
                                 'observed': previous['turn']})
        rows.extend(sim.allegiances.evidence(actor))
        return sorted(rows, key=lambda row: (row['turn'], row['id']))

    def submit(self, proposal):
        require(self.paused and self.waiting is not None, 'Нет ожидающего выбора для ручного ответа')
        actor, turn, digest, body = self.waiting
        require(actor in self.actors, 'Ожидающий актор отсутствует в профиле')
        context = Context(actor, turn, digest, body)
        parse_plan(proposal, context)
        self.manual[actor] = Reply(proposal, {'provider': 'human'})

    def commanded_units(self, actor):
        sim = self.simulation
        if sim.units is None:
            return {}
        return {key: unit for key, unit in sim.units.units.items()
                if sim.allegiances.commander(key, sim.units.forms[key].owner) == actor}

    def context(self, actor, evidence, previous, cause):
        sim = self.simulation
        council = sim.council
        view = council.actor_view(actor)
        units = {}
        known_nodes = set()
        for key, unit in sorted(self.commanded_units(actor).items()):
            form = sim.units.forms[key]
            edges = sorted({edge for route in unit.routes
                            if sim.units.route_allowed(route, form.owner, known=True)
                            for edge in sim.routes[route].edges
                            if all(sim.politics.allows_move(form.owner, node, unit)
                                   for node in sim.edges[edge].nodes if node != form.node)})
            units[key] = {name: getattr(unit, name) for name in
                          ('role', 'speed', 'reserve', 'capacity', 'readiness', 'upkeep',
                           'target', 'progress', 'missed_streak')}
            units[key].update(node=form.node, edges=[sim.edges[edge].nodes for edge in edges],
                              posted=key in sim.contacts.holders.values())
            if unit.recovery_remaining:
                units[key]['recovery_remaining'] = unit.recovery_remaining
            if sim.units.supply_crises.active(unit):
                neighbors = {node for edge in edges for node in sim.edges[edge].nodes}
                units[key].update(supply_crisis=True, combat=form.combat,
                                  emergency_retreat=sorted(
                                      neighbors.intersection(sim.units.supply_crises.withdrawal_targets(key))))
                units[key]['besiegers'] = sorted({siege.owner for siege in sim.units.sieges.active.values()
                                                 if siege.target == form.node and siege.opponent == form.owner})
            if key in sim.units.marches:
                units[key]['march'] = sim.units.marches[key].path
            if key in sim.units.battles.assaults:
                assault = sim.units.battles.assaults[key]
                units[key]['assault'] = {'node': assault.target, 'committed': assault.committed}
            if form.owner != actor:
                units[key]['owner'] = form.owner
            if unit.mobility == 'flight':
                units[key]['edges'] = []
                units[key]['flight_destinations'] = {
                    target: -(-cost // unit.speed)
                    for target, cost in sim.units.air_distances(form.node).items()
                    if cost and unit.speed and sim.politics.allows_move(form.owner, target, unit)
                    and (sim.map is None or sim.map['places'][target]['provenance'] != 'unknown')
                }
                known_nodes.update(units[key]['flight_destinations'])
            known_nodes.add(form.node)
            known_nodes.update(node for edge in edges for node in sim.edges[edge].nodes)
        links = ({key: list(nodes) for key, nodes in sorted(sim.surveys.links.items())
                  if key in view.surveys and set(nodes) & known_nodes}
                 if sim.surveys is not None else {})
        accords = sim.allegiances.accords.visible(actor)
        actions = {action.id: sparse_fields(asdict(action), ACTION_ALWAYS, ACTION_DEFAULTS)
                   for action in view.actions if view.turn >= action.starts
                   and (action.kind not in ACCORD_ACTIONS or action.resource in accords)
                   and (action.kind not in DEVASTATION_ACTIONS or view.political_limits.get(action.id) is None)
                   and (action.incident is None or action.incident in view.incidents)}
        requests = {str(index): asdict(request) for index, request in enumerate(view.requests)}
        availability = {action.id: unavailable(view, action) for action in view.actions if action.id in actions}
        cited = set()
        if previous is not None and 'proposal' in previous:
            old = previous['proposal']
            cited.update(old['evidence'])
            for hypothesis in old['hypotheses']:
                cited.update(hypothesis['evidence'])
        recent_ids = {row['id'] for row in evidence[-40:]}
        visible = [compact_evidence(row) for row in evidence
                   if row['id'] in recent_ids or row['id'] in cited or row['turn'] == sim.turn]
        body = {
            'version': self.context_version, 'actor': actor, 'turn': sim.turn,
            'profile': {key: value for key, value in council.profiles[actor].items() if key != 'source'},
            'cause': cause, 'resources': view.resources, 'retain': view.retained,
            'goals': [asdict(goal) for goal in view.goals if goal.starts <= sim.turn],
            'actions': actions, 'action_limits_now': availability, 'requests': requests,
            'relations': view.relations,
            'projects': [asdict(row) for row in view.projects], 'pending': sorted(view.pending),
            'declined': sorted(view.declined), 'incidents': view.incidents, 'mana': view.mana,
            'transit': council.transit_until(actor, known=True),
            'commitments': [asdict(row) for row in council.commitments(actor)],
            'units': units, 'links': links, 'evidence': visible,
            'older_evidence': len(evidence) - len(visible),
            'previous': (dict(previous) if previous is not None else None),
            'unit_history': [
                {'turn': row['turn'], 'entries': entries}
                for row in sim.journal[-6:]
                if (entries := [event for event in row['entries']
                               if event['subject'] in units and event['kind'] in
                               ('unit_move', 'unit_blocked', 'unit_shortage', 'unit_readiness',
                                'unit_desertion', 'unit_supply_hold', 'unit_emergency_retreat',
                                'unit_recovery', 'unit_rest_blocked')])
            ],
            'operations': ({**OPERATIONS, **SUPPLY_CRISIS_OPERATIONS}
                           if any(unit.get('supply_crisis') for unit in units.values()) else OPERATIONS),
        }
        if (mandate := sim.politics.mandate_for(actor)) is not None:
            body['war_vote'] = mandate.vote
        if any(action['kind'] in POLITICAL_ACTIONS for action in actions.values()):
            body['political_orders'] = (
                'Выбирай политический приказ через action. Для поддержки resource — своё формирование, '
                'target — получатель. Для независимости resource — регион, target признания — заявитель.'
            )
        if terms := sim.allegiances.feudal.visible(actor):
            body['service_terms'] = terms
        if coalitions := sim.allegiances.feudal.visible_coalitions(actor):
            body['coalitions'] = coalitions
        if titles := sim.allegiances.succession.visible(actor):
            body['titles'] = titles
        if services := sim.allegiances.services.visible(actor):
            body['local_services'] = services
        if accords:
            body['diplomatic_accords'] = accords
        if control := sim.allegiances.feudal.known_nodes(actor):
            body['local_control'] = control
        if support := sim.allegiances.visible(actor):
            body['political_support'] = support
        if claims := sim.allegiances.visible_claims(actor):
            body['independence_claims'] = claims
        if domain := council.domains.get(actor):
            body['domain'] = domain.snapshot()
            if domain.kind == 'darkness':
                lengths = {site: duration for (start, site), duration in domain.journeys.items()
                           if start == domain.position}
            else:
                lengths = {site: domain.journey(site) for site in sorted(domain.destinations())}
            body['domain']['journey_turns'] = lengths
            body['domain']['containment_turns'] = dict(domain.containment)
            body['domain']['sites'] = {k: v['label'] for k, v in domain.sites.items()}
        if sim.world is not None and actor in sim.world.personalities:
            body['personality'] = asdict(sim.world.personalities[actor])
        if self.context_version >= 2:
            dossier = council.dossiers[actor]
            if dossier:
                body['dossier'] = dossier
            if 'personality' in body:
                body['personality'].pop('source')
            if sim.map is not None:
                body['known_places'] = {key: sim.map['places'][key]['label'] for key in known_nodes}
            body['observations'] = [asdict(row) for _, row in sorted(view.observations.items())]
            body['goal_status'] = {goal.id: (
                'fulfilled' if view.resources[goal.resource] >= goal.minimum else
                'expired' if sim.turn > goal.deadline else 'open')
                for goal in view.goals if goal.starts <= sim.turn}
            body['decision_history'] = [
                {'turn': row['turn'], 'cause': row['cause'], **{
                    key: row['proposal'][key] for key in ('objective', 'reason', 'forecast', 'hypotheses')}}
                for row in sorted(self.records.values(), key=lambda row: row['turn'])
                if row['actor'] == actor and row['turn'] < sim.turn and row.get('proposal') is not None
                and 'invalid' not in row and 'error' not in row
            ][-4:]
            visible_kinds = {'actor_action', 'actor_blocked', 'actor_stage', 'actor_stage_result',
                             'actor_project_finished', 'actor_treaty', 'actor_deploy', 'actor_post',
                             'actor_raid', 'actor_split'}
            body['order_history'] = [
                {'turn': turn, 'entries': entries}
                for turn, events in [(row['turn'], row['entries']) for row in sim.journal[-6:]]
                + [(sim.turn, sim.current)]
                if (entries := [compact_order(event) for event in events
                               if event['subject'] == actor and event['kind'] in visible_kinds])
            ]
            body['history_window'] = {'reports_recent': 40, 'own_decisions': 4, 'own_order_turns': 6}
        keep = {row['id'] for row in visible if row['id'] in cited or row['turn'] == sim.turn}
        while len(json.dumps(body, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':')).encode()) > MAX_CONTEXT_BYTES:
            if len(body['evidence']) > len(keep):
                drop = next(row['id'] for row in body['evidence'] if row['id'] not in keep)
                body['evidence'] = [row for row in body['evidence'] if row['id'] != drop]
                body['older_evidence'] += 1
            elif len(body.get('order_history', [])) > 1:
                body['order_history'] = body['order_history'][1:]
            elif len(body.get('decision_history', [])) > 1:
                body['decision_history'] = body['decision_history'][1:]
            else:
                break
        return Context(actor, sim.turn, fingerprint(body),
                       json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')))

    def needs_review(self, actor, evidence):
        sim = self.simulation
        old = self.plans.get(actor)
        if old is None:
            return 'инициализация'
        if any(old['turn'] < turn <= sim.turn for turn in self.reviews.get(actor, [])):
            return 'пересмотр ведущим'
        if any(row['turn'] >= old['turn'] and row['id'] not in old['evidence'] for row in evidence):
            return 'доставлено новое донесение'
        if any(status == 'failed' for status in old['status'].values()):
            return 'этап не исполнен'
        proposal = self.records[old['record']].get('proposal') if old['accepted'] else None
        if proposal is not None:
            pool = sim.council.resources[actor]
            forecast = proposal['forecast']
            if (forecast is not None and forecast['by_turn'] <= sim.turn
                    and pool[forecast['resource']] < forecast['at_least']):
                return 'запас не достиг прогноза'
            for watch in proposal['watch']:
                if pool[watch['resource']] < watch['below'] <= old['resources'][watch['resource']]:
                    return 'запас пересёк порог'
            if proposal['steps'] and all(status == 'done' for status in old['status'].values()):
                return 'этапы завершены'
        if old['review'] <= sim.turn:
            return 'контрольный срок'
        return None

    def decision(self, actor, evidence, cause):
        sim = self.simulation
        old = self.plans.get(actor)
        previous = None
        if old is not None:
            previous = {key: old[key] for key in ('turn', 'status', 'review')}
            if old['accepted']:
                previous['proposal'] = self.records[old['record']]['proposal']
        context = self.context(actor, evidence, previous, cause)
        if self.paused and self.waiting is not None and self.waiting[0] == actor:
            if context.snapshot != self.waiting[2]:
                raise Paused('Ожидающий снимок изменился. Продолжение требует исходного состояния')
            context = Context(*self.waiting)
        key = record_id(sim.turn, 'strategy', actor, context.snapshot)
        manual = self.manual.get(actor)
        saved = self.records.get(key)
        retrying = (self.retry_local and saved is not None and self.waiting == saved['context']
                    and saved['metadata'].get('provider') == 'local')
        if saved is not None and manual is None and not retrying:
            if self.fallback in ('pause', 'human') and ('error' in saved or 'invalid' in saved):
                self.waiting = saved['context']
                message = 'Записанное решение недопустимо. Введите ответ или выберите резервный режим'
                if saved['metadata'].get('provider') == 'local':
                    message = 'Записан сбой local. Доступны --retry-local, ручной ответ и резервный режим'
                raise Paused(message)
            return saved
        record = {'id': key, 'actor': actor, 'turn': sim.turn, 'cause': cause,
                  'context': [actor, sim.turn, context.snapshot, context.json], 'metadata': {}}
        agent = self.agents.get(actor)
        superseded = None
        try:
            if self.should_stop():
                raise Paused('Стратегическая фаза приостановлена ведущим')
            if manual is not None:
                reply = manual
                if saved is not None:
                    superseded = saved
                    reply.metadata['attempts'] = saved['metadata'].get('attempts', [])
                    reply.metadata['session'] = saved['metadata'].get('session')
            elif agent is not None:
                if retrying:
                    superseded = saved
                    reply = agent.retry(context, saved['metadata'])
                else:
                    reply = agent.decide(context)
            elif self.fallback in ('pause', 'human'):
                raise Paused('Выбор ожидает контроллер, ручной ответ или резервный режим')
            else:
                raise ProviderError('Контроллер не включён в этом запуске')
            record['metadata'] = deepcopy(reply.metadata)
            record['proposal'] = deepcopy(reply.proposal)
            superseded = reply.superseded if reply.superseded is not None else superseded
            if reply.invalid is not None:
                record['invalid'] = reply.invalid
            else:
                parse_plan(record['proposal'], context)
        except Paused:
            self.waiting = record['context']
            raise
        except ProviderInterrupted as error:
            record.update(error=str(error), metadata=error.metadata)
            self.store_decision(record, superseded)
            self.waiting = record['context']
            raise Paused(str(error), error.metadata.get('outcome', 'interrupted')) from None
        except InvalidProposal as error:
            record.update(invalid=str(error), metadata=error.metadata)
            superseded = error.superseded if error.superseded is not None else superseded
        except ProviderError as error:
            record.update(error=str(error), metadata=error.metadata)
            superseded = error.superseded if error.superseded is not None else superseded
        except ReplayMismatch:
            self.waiting = record['context']
            raise
        except PlanError as error:
            record.pop('proposal', None)
            record['invalid'] = str(error)
            record['metadata']['diagnostic'] = error.diagnostic
        except ValueError as error:
            record['invalid'] = str(error)
        self.store_decision(record, superseded)
        if ('error' in record or 'invalid' in record) and self.fallback in ('pause', 'human'):
            self.waiting = record['context']
            raise Paused('Контроллер не дал допустимого решения')
        self.manual.pop(actor, None)
        return record

    def store_decision(self, record, superseded):
        if superseded is not None:
            proposal = record.pop('proposal', None) if self.context_version == 1 else None
            record['superseded'] = deepcopy(superseded)
            if proposal is not None:
                record['proposal'] = proposal
            if self.retry_local and record['metadata'].get('provider') == 'local':
                previous = superseded['metadata'].get('attempts', [])
                record['metadata']['attempts'] = previous + record['metadata'].get('attempts', [])
                self.retry_local = False
        self.records[record['id']] = record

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

    def orders(self):
        sim = self.simulation
        decisions = {}
        for actor in sorted(self.actors):
            evidence = self.evidence(actor)
            cause = self.needs_review(actor, evidence)
            if cause:
                decisions[actor] = (self.decision(actor, evidence, cause), evidence)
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
            for row in proposal['steps']:
                if (active['status'][row['id']] == 'ready' and sim.turn >= row['earliest']
                        and all(active['status'][key] == 'done' for key in row['after'])):
                    stage = Stage(**row)
                    orders.append(PlannedOrder(order_id(sim.turn, 'actor', actor), actor, actor,
                                               StrategicOrder(actor, stage), stage.op != 'wait'))
                    break
        return orders

    def execute(self, order):
        actor, stage = order.actor, order.stage
        sim = self.simulation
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
            record = self.records[self.plans[actor]['record']]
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
        elif op != 'wait':
            unit = args['unit']
            destination = args.get('node')
            commanded = self.commanded_units(actor).get(unit)
            known = commanded is not None and (
                op in ('stop', 'rest') or (unit, destination) in view.deployable
                or op in SUPPLY_CRISIS_OPERATIONS and sim.units.supply_crises.active(commanded)
                or op == 'retreat' and sim.units.supply_crises.allows_withdrawal(unit, destination))
            target = sim.units.forms[unit].node if known and op == 'surrender' else destination
            if (not known or any(row.turn == sim.turn and row.unit == unit for row in sim.units.orders)
                    or not sim.units.issue(unit, UnitOrder(sim.turn, actor, unit, op, target,
                                                         opponent=args.get('opponent')), sim.note)):
                status = 'failed'
            elif destination is not None:
                status = 'moving'
            elif op == 'rest':
                self.rested.add(unit)
        self.plans[actor]['status'][stage.id] = status
        sim.note('actor_stage', actor, 'Этап плана', stage=stage.id, operation=op, status=status,
                 **({'decision': self.plans[actor]['record']} if self.context_version >= 2 else {}))
        return status != 'failed'

    def finish(self):
        sim = self.simulation
        for actor, plan in self.plans.items():
            if not plan['accepted']:
                continue
            proposal = self.records[plan['record']]['proposal']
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
                if status != 'moving':
                    continue
                if stage['op'] == 'action':
                    action = next(action for action in sim.council.actions[actor] if action.id == args['action'])
                    key, destination = action.resource, action.target
                else:
                    key, destination = args['unit'], args['node']
                unit = self.commanded_units(actor).get(key)
                if unit is not None and unit.target == destination:
                    continue
                arrived = unit is not None and unit.target is None and sim.units.forms[key].node == destination
                self.finish_stage(actor, plan, stage, 'done' if arrived else 'failed')

    def finish_stage(self, actor, plan, stage, status):
        plan['status'][stage['id']] = status
        if self.context_version >= 2:
            self.simulation.note('actor_stage_result', actor, 'Итог этапа плана',
                                 decision=plan['record'], stage=stage['id'], operation=stage['op'], status=status)

    def actor_summary(self, actor):
        plan = self.plans.get(actor)
        if plan is None:
            return None
        record = self.records[plan['record']]
        return {'plan': plan, 'proposal': record.get('proposal') if plan['accepted'] else None}

    def summary(self):
        decisions = list(self.records.values())
        attempts = [attempt for row in decisions for attempt in row['metadata'].get('attempts', [])]
        sizes = sorted(len(row['context'][3].encode()) for row in decisions)
        sessions = {}
        for record in decisions:
            metadata = record['metadata']
            session = metadata.get('session')
            if session is not None:
                paid = [attempt for attempt in metadata.get('attempts', []) if 'charged_usd' in attempt]
                if paid:
                    sessions.setdefault(session, []).extend(paid)
        active = {}
        recent = []
        for record in decisions:
            if record['turn'] != self.simulation.turn:
                continue
            metadata = record['metadata']
            history = metadata.get('attempts', [])
            recent.append({
                **{key: record.get(key) for key in ('actor', 'turn', 'cause', 'error', 'invalid')},
                'snapshot': record['context'][2], 'provider': metadata.get('provider'),
                'model': metadata.get('model'), 'outcome': decision_outcome(record),
                'recovered_after_retry': recovered_after_retry(record),
                'attempts': [
                    {'number': number, **{key: attempt[key] for key in
                     ('provider', 'model', 'outcome', 'diagnostic', 'error') if key in attempt},
                     'has_usage': attempt['usage'] is not None}
                    for number, attempt in enumerate(history, 1)
                ],
                **({'diagnostic': metadata['diagnostic']} if 'diagnostic' in metadata else {}),
            })
        for actor, plan in sorted(self.plans.items()):
            proposal = self.records[plan['record']].get('proposal') if plan['accepted'] else None
            active[actor] = {
                'review': plan['review'], 'objective': proposal['objective'] if proposal else None,
                'stages': dict(plan['status']),
            }
        return {
            'phase': 'planning' if self.paused else 'between_turns',
            'waiting_for': self.waiting[0] if self.waiting is not None else None,
            'pause_reason': self.pause_reason,
            'active': active,
            'context_bytes': {'min': sizes[0], 'median': sizes[len(sizes) // 2], 'max': sizes[-1]} if sizes else None,
            'recent': recent,
            'initial_request_failures': sum(
                history[0].get('outcome') not in (None, 'accepted')
                for row in decisions if (history := row['metadata'].get('attempts', []))
            ),
            'recovered_after_retry': sum(recovered_after_retry(row) for row in decisions),
            'by_actor': {actor: {
                'decisions': sum(row['actor'] == actor for row in decisions),
                'requests': sum(row['actor'] == actor for row in attempts),
                'usd_estimated_or_reserved': round(sum(row.get('charged_usd', 0) for row in attempts
                                                        if row['actor'] == actor), 8),
            } for actor in sorted({row['actor'] for row in decisions})},
            'gm_intents': [{'actor': row['actor'], 'turn': row['turn'], 'intent': row['proposal']['intent']}
                           for row in decisions if 'error' not in row and 'invalid' not in row
                           and row['proposal']['intent'] is not None],
            'sessions': {session: {
                'requests': len(rows),
                'usd_estimated_or_reserved': round(sum(row['charged_usd'] for row in rows), 8),
                'latency_ms': sum(row['latency_ms'] for row in rows),
            } for session, rows in sorted(sessions.items())},
            'decisions': len(decisions), 'requests': len(attempts),
            'usd_estimated_or_reserved': round(sum(row.get('charged_usd', 0) for row in attempts), 8),
            'unknown_usage': sum(row['usage'] is None for row in attempts),
        }
