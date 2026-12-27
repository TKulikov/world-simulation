"""Схема и проверка стратегических планов."""

from dataclasses import asdict, dataclass
import json
from typing import Protocol

from world_simulation.core.model import integer, require
from world_simulation.forces.records import FORT_ORDERS, SETTLEMENT_ORDERS


SCHEMA = 1
CONTEXT = 3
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
CRISIS_OPERATIONS = {'hold': ('unit',), 'surrender': ('unit', 'opponent')}
CONFLICT_OPERATIONS = {
    'attack': ('unit', 'node', 'opponent'),
    'besiege': ('unit', 'node', 'opponent'),
    'prepare_siege': ('unit', 'node'),
}
GROUP_OPERATIONS = {
    'defend': ('unit', 'node'),
    'split': ('unit', 'target', 'share'),
    'merge': ('unit', 'target'),
    'deploy_park': ('unit', 'node'),
    'use_park': ('unit', 'node'),
}
SERVICE_OPERATIONS = {
    'demobilize': ('unit',),
    'cadre': ('unit', 'node'),
}
SHARE_REQUIRED = {'control', 'reserve', 'capacity', 'readiness', 'upkeep'}
SHARE_ALLOWED = SHARE_REQUIRED | {'combat', 'troops'}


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
class StrategicOrder:
    actor: str
    stage: Stage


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
            if name not in ('amount', 'share'):
                text(args[name], f'{arg}.{name}')
        references(step['after'], seen, path + '.after', 'нужен ID предшествующего этапа из steps', MAX_STAGES)
        number(step['earliest'], path + '.earliest', context.turn, review - 1)
        immediate = not step['after'] and step['earliest'] == context.turn
        if 'unit' in args:
            identifier(args['unit'], data['units'], arg + '.unit',
                       'нужен ID своего формирования из view.units', 'mandate')
            unit = data['units'][args['unit']]
            if 'withdrawal' in unit and immediate:
                check(op in ('retreat', 'surrender_unit'), 'unavailable_now', arg + '.unit',
                      'отряду на отходе доступны только retreat и surrender_unit')
                if op == 'retreat':
                    identifier(args['node'], unit['withdrawal']['exits'], arg + '.node',
                               'нужен доступный путь из withdrawal.exits', 'unavailable_now')
        if op == 'surrender_unit':
            check(args['opponent'] == unit.get('surrender_to'), 'mandate', arg + '.opponent',
                  'сдать отряд можно только стороне из surrender_to')
        if op == 'reinforce':
            unit = data['units'][args['unit']]
            identifier(args['troop'], unit.get('recruitment', {}), arg + '.troop',
                       'нужен доступный вариант набора из recruitment', 'mandate')
        if op in SERVICE_OPERATIONS:
            unit = data['units'][args['unit']]
            check(op in unit.get('service_orders', ()), 'unavailable_now', arg,
                  'операция службы недоступна отряду сейчас')
            if op == 'cadre':
                check(args['node'] == unit['node'], 'mandate', arg + '.node',
                      'кадром можно назначить только у текущего сборного пункта')
        if op == 'resupply':
            unit = data['units'][args['unit']]
            identifier(args['depot'], unit.get('field_issue_per_turn', {}), arg + '.depot',
                       'нужен доступный склад из field_issue_per_turn', 'mandate')
        if op == 'cancel_reinforcement':
            check('reinforcement' in data['units'][args['unit']], 'unavailable_now',
                  arg + '.unit', 'у формирования нет заявки на пополнение')
        if op == 'march':
            check('flight_destinations' not in data['units'][args['unit']], 'mandate',
                  arg + '.unit', 'для марша нужно наземное формирование')
        if op in CRISIS_OPERATIONS:
            unit = data['units'][args['unit']]
            check(unit.get('supply_crisis') is True or unit.get('morale_crisis') is True
                  or op == 'hold' and 'pocket' in unit,
                  'unavailable_now', arg + '.unit', 'нужен кризис снабжения или морали гарнизона')
            if op == 'surrender' and immediate:
                identifier(args['opponent'], unit['besiegers'], arg + '.opponent',
                           'нужно указать сторону, осаждающую узел')
                if unit['node'] in data.get('settlements', {}):
                    check(len(unit['besiegers']) == 1, 'unavailable_now', arg + '.opponent',
                          'при нескольких осаждающих сторонах капитуляция недоступна')
        if op == 'pursue':
            unit = data['units'][args['unit']]
            purs = unit.get('pursuit_targets', {})
            check(isinstance(purs, dict) and args['node'] in purs and isinstance(args['opponent'], str)
                  and args['opponent'] in purs[args['node']],
                  'mandate', arg + '.node', 'нужна цель преследования из pursuit_targets')
        elif op == 'escort':
            unit = data['units'][args['unit']]
            check(isinstance(args['node'], str) and args['node'] in unit.get('escort_targets', ()),
                  'mandate', arg + '.node', 'нужен обоз из escort_targets')
        elif op in FORT_ORDERS:
            unit = data['units'][args['unit']]
            check(op in unit.get('fort_orders', ()), 'mandate', arg + '.unit',
                  'нужен отряд с таким приказом в fort_orders')
            check(args['node'] == unit['node'] and args['node'] in data.get('fortifications', {}),
                  'mandate', arg + '.node', 'работы доступны только в текущем подконтрольном узле')
        elif op in SETTLEMENT_ORDERS:
            unit = data['units'][args['unit']]
            check(op in unit.get('settlement_orders', ()), 'mandate', arg + '.unit',
                  'нужен отряд с приказом restore_settlement в settlement_orders')
            check(args['node'] == unit['node'] and args['node'] in data.get('settlements', {}),
                  'mandate', arg + '.node', 'восстановление доступно только в текущем поселении')
        elif op in CONFLICT_OPERATIONS:
            unit = data['units'][args['unit']]
            targets = unit.get('conflict_targets', {})
            if op == 'prepare_siege':
                check(op in unit.get('siege_orders', ()), 'mandate', arg + '.unit',
                      'нужен закреплённый подход осады с неподготовленными работами')
                check(args['node'] == unit.get('siege_target'), 'mandate', arg + '.node',
                      'подготовка доступна только для текущей цели осады')
            else:
                check(args['node'] in targets, 'mandate', arg + '.node',
                      'узел должен быть текущим или соседним на известном маршруте с известным противником')
                identifier(args['opponent'], targets[args['node']], arg + '.opponent',
                           'нужна известная сторона, удерживающая или защищающая узел', 'mandate')
        elif op in GROUP_OPERATIONS:
            unit = data['units'][args['unit']]
            if op == 'defend':
                check(args['node'] == unit['node'], 'mandate', arg + '.node',
                      'defend доступен только в текущем узле формирования')
            elif op == 'split':
                check(args['target'] not in data['units'], 'mandate', arg + '.target',
                      'target при split задаёт ID нового отделения')
                share = args['share']
                check(type(share) is dict and SHARE_REQUIRED <= set(share) <= SHARE_ALLOWED
                      and ('combat' in share or 'troops' in share),
                      'share', arg + '.share',
                      'нужны control, reserve, capacity, readiness, upkeep и combat или troops')
                valid_values = all(type(value) in (int, float) and value >= 0
                                   and (isinstance(value, int) or round(value, 1) == value)
                                   for name, value in share.items() if name != 'troops')
                troops_ok = ('troops' not in share or type(share['troops']) is dict and all(
                    isinstance(kind, str) and type(count) is int and count > 0
                    for kind, count in share['troops'].items()))
                check(valid_values and troops_ok, 'share', arg + '.share',
                      'значения share — неотрицательные числа до десятых, troops — целые положительные')
            elif op == 'merge':
                identifier(args['target'], data['units'], arg + '.target',
                           'нужен ID присоединяемого отряда из view.units', 'mandate')
                check(args['target'] != args['unit'], 'mandate', arg + '.target',
                      'нельзя объединить отряд с самим собой')
            else:
                check(op in unit.get('park_orders', ())
                      and args['node'] in unit.get('park_targets', {}).get(op, ()),
                      'mandate', arg + '.node', 'нужна доступная цель осадного парка из park_targets')
        elif 'node' in args:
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
            allow_dip = terms['kind'] == 'diplomacy' and 'campaign' in data
            check(terms['kind'] in ('request', 'treaty', 'ultimatum') or allow_dip, 'mandate', arg + '.action',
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
            if op in ('move', 'retreat', 'march'):
                unit = data['units'][args['unit']]
                check(args['node'] not in unit.get('restricted_entry', ()), 'unavailable_now',
                      arg + '.node', 'мирный вход в этот узел закрыт')
                emergency = op == 'retreat' and args['node'] in unit.get('emergency_retreat', ())
                check(unit['target'] is None and not unit['posted'] and unit['speed'] > 0
                      and (unit['reserve'] >= unit['upkeep'] or emergency), 'unavailable_now', arg + '.unit',
                      'для немедленного перехода нужны target=null, posted=false, speed>0 и reserve>=upkeep')
                if op == 'march':
                    check(unit['node'] != args['node'], 'unavailable_now', arg + '.node',
                          'марш требует другого узла')
                elif 'flight_destinations' in unit:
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
