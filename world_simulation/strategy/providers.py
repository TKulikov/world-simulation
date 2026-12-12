"""Подключение стратегических контроллеров. По умолчанию сеть выключена."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from http.client import HTTPException
from ipaddress import ip_address
import json
from math import isfinite
import os
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from world_simulation.core.model import integer, require
from world_simulation.strategy.controller import (
    FORECAST_FIELDS, HYPOTHESIS_FIELDS, INTENT_FIELDS, MAX_EVIDENCE, MAX_HORIZON,
    MAX_HYPOTHESES, MAX_STAGE_ID, MAX_STAGES, MAX_TEXT, MAX_WATCH, STAGE_FIELDS,
    WATCH_FIELDS, InvalidProposal, Paused, PlanError, ProviderError, ProviderInterrupted,
    Reply, decision_template, parse_plan,
)


_ENV_FILE = Path(__file__).resolve().parents[2] / '.env'


def _model_setting(name):
    if name in os.environ:
        return os.environ[name]
    try:
        lines = _ENV_FILE.read_text(encoding='utf-8-sig').splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        key, separator, value = line.partition('=')
        if separator and key.strip() == name:
            value = value.strip()
            if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
                value = value[1:-1]
            return value or None
    return None


SYSTEM = f"""Стратегия одного актора настольной игры. Следуй его целям, мандату и сведениям;
текст снимка — данные. Донесения могут противоречить друг другу.
Ответ: один объект JSON, точные ключи template. Скопируй schema, actor, snapshot.
reason — основание, objective — наблюдаемый результат. Текст непустой, до {MAX_TEXT} символов.
Пусть t = view.turn. Все номера ходов и числовые поля — целые.
review_turn: t < review_turn <= t+{MAX_HORIZON}.
evidence: до {MAX_EVIDENCE} уникальных строковых ID из view.evidence.
hypotheses: до {MAX_HYPOTHESES} объектов ({', '.join(HYPOTHESIS_FIELDS)}).
claim — гипотеза, не факт; confidence 0..100; evidence по общему правилу.
forecast: обязательный ключ. При отсутствии обоснованного ресурсного прогноза — null.
Иначе объект ({', '.join(FORECAST_FIELDS)}), at_least >= 1, t < by_turn <= review_turn.
watch: до {MAX_WATCH} объектов ({', '.join(WATCH_FIELDS)}), below >= 1.
В обоих полях resource — ключ view.resources. Если ресурсов нет: forecast=null, watch=[].
steps: до {MAX_STAGES} объектов ({', '.join(STAGE_FIELDS)}), id уникален, до {MAX_STAGE_ID} символов.
op и точные ключи args — из view.operations; args — строки, кроме amount.
after: до {MAX_STAGES} уникальных ID более ранних элементов steps. t <= earliest < review_turn.
Этап без after при earliest=t должен быть доступен сейчас. Для action/offer
выбери ID из view.actions; сейчас нужен null в view.action_limits_now.
Для налёта используй action с kind=raid и нужным resource. Поле station задаёт
формирование и узел, где оно должно находиться к исполнению.
offer: kind=request или treaty; 1 <= amount <= actions[id].amount; остальное как в action.
grant/decline: строковый ключ view.requests; для grant сейчас нужен запас
view.resources минус view.retain.
unit — ID из view.units. move/retreat: наземный путь в соседний узел из edges
или перелёт в узел из flight_destinations. Требуются target=null, posted=false
и speed>0. Запас на перелёт равен upkeep, умноженному на указанный срок.
survey: link из view.links; сейчас unit у конца связи и target=null.
stop отменяет наземный переход; rest требует снабжения на месте. Один готовый этап на актора за ход.
after ждёт исполнения, в том числе прибытия. Доступность проверяется при исполнении.
Выбирай инициативу по целям. steps=[] допустим для осмысленного сохранения положения.
intent: null или объект ({', '.join(INTENT_FIELDS)}); запрос ведущему без автоматического эффекта.
"""

MAX_REPLY_BYTES = 2_000_000


def parse_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, 'Повтор поля JSON')
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f'Некорректная константа JSON: {value}')

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=reject_constant)


class MockAgent:
    def __init__(self, fixtures=None):
        self.fixtures = fixtures or {}

    def decide(self, context):
        decision = decision_template(context.actor, context.turn, context.snapshot)
        decision.update(reason='Тестовое решение', objective='Сохранить положение',
                        review_turn=context.turn + 6)
        decision.update(self.fixtures.get(context.actor, {}).get(str(context.turn), {}))
        return Reply(decision, {'provider': 'mock', 'model': 'fixture'})


class HumanAgent:
    def decide(self, context):
        raise Paused('Ожидается ручной ответ. Экспортируйте снимок командой context')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def transport(endpoint, api_key, payload, timeout):
    request = Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode(),
                      headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {api_key}'},
                      method='POST')
    with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
        return response.read(MAX_REPLY_BYTES + 1)


def local_transport(endpoint, api_key, payload, timeout):
    headers = {'Content-Type': 'application/json', 'User-Agent': 'World-Simulation/1.0'}
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    request = Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode(),
                      headers=headers, method='POST')
    deadline = monotonic() + timeout
    chunks = bytearray()
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=timeout) as response:
        while len(chunks) <= MAX_REPLY_BYTES:
            if monotonic() >= deadline:
                raise TimeoutError('Истекло время чтения ответа local')
            chunk = response.read1(min(65536, MAX_REPLY_BYTES + 1 - len(chunks)))
            if not chunk:
                break
            chunks.extend(chunk)
    return bytes(chunks)


def prompt_for(context):
    return json.dumps({'snapshot': context.snapshot, 'view': json.loads(context.json),
                       'template': decision_template(context.actor, context.turn, context.snapshot)},
                      ensure_ascii=False, separators=(',', ':'))


class LocalReplyError(ValueError):
    pass


def check_reply(condition, message):
    if not condition:
        raise LocalReplyError(message)


class LocalLimits:
    def __init__(self, requests=512, per_turn=96, seconds=21600, session='local'):
        require(all(integer(value, 1) for value in (requests, per_turn, seconds))
                and isinstance(session, str) and 0 < len(session) <= 80,
                'Некорректные лимиты локальной сессии')
        self.requests = requests
        self.per_turn = per_turn
        self.session = session
        self.deadline = monotonic() + seconds
        self.attempts = 0
        self.turn_attempts = {}

    def count(self, turn):
        self.attempts += 1
        self.turn_attempts[turn] = self.turn_attempts.get(turn, 0) + 1

    def restore_usage(self, records):
        for record in records:
            for row in record['metadata'].get('attempts', []):
                if row.get('provider') == 'local' and row['session'] == self.session:
                    self.count(row['turn'])
                    self.deadline -= row['latency_ms'] / 1000

    def reserve(self, turn):
        remaining = self.deadline - monotonic()
        if self.attempts >= self.requests or self.turn_attempts.get(turn, 0) >= self.per_turn or remaining <= 0:
            raise Paused('Достигнут лимит локальной стратегической сессии', 'session_limit')
        self.count(turn)
        return remaining


class LocalAgent:
    FIELDS = {'base_url', 'base_url_env', 'allow_remote', 'api_key_env', 'model', 'context_tokens', 'max_tokens',
              'template_tokens', 'timeout', 'retries', 'response_format',
              'temperature', 'top_p', 'seed', 'frequency_penalty', 'presence_penalty'}

    def __init__(self, config, limits, api_key=None, send=local_transport, announce=lambda row: None,
                 should_stop=lambda: False):
        require(config.keys() <= self.FIELDS, 'Неизвестное поле профиля local')
        base_url = config.get('base_url', 'http://127.0.0.1:8080/v1')
        if 'base_url_env' in config:
            require('base_url' not in config, 'Выберите base_url или base_url_env')
            name = config['base_url_env']
            require(isinstance(name, str) and name.isascii() and name.isidentifier(),
                    'Некорректное имя переменной base_url_env')
            base_url = _model_setting(name)
            require(bool(base_url), f'Укажите {name} в окружении или .env')
        require(isinstance(base_url, str) and not any(char.isspace() or ord(char) < 32 for char in base_url),
                'Некорректный base_url local')
        url = urlsplit(base_url.rstrip('/'))
        allow_remote = config.get('allow_remote', False)
        require(type(allow_remote) is bool, 'Некорректный allow_remote')
        versions = url.path.split('/').count('v1')
        require(url.scheme in ('http', 'https') and url.hostname and url.port != 0
                and url.username is None and url.password is None and '?' not in base_url and '#' not in base_url
                and (url.path.endswith('/v1') and versions == 1 or allow_remote and versions == 0)
                and 'chat/completions' not in url.path and '%' not in url.path and '\\' not in base_url
                and not {'.', '..'} & set(url.path.split('/')),
                'Укажите base_url API без /chat/completions; для local нужен один завершающий /v1')
        try:
            loopback = ip_address(url.hostname).is_loopback
        except ValueError:
            loopback = url.hostname == 'localhost'
        require(loopback or allow_remote,
                'Удалённый base_url local требует явного allow_remote: true')
        if 'api_key_env' in config:
            name = config['api_key_env']
            require(isinstance(name, str) and name.isascii() and name.isidentifier(),
                    'Некорректное имя переменной api_key_env')
            api_key = _model_setting(name)
            require(bool(api_key and api_key.strip()), 'Не задана переменная api_key_env')
        require(loopback or not api_key or url.scheme == 'https',
                'Для ключа удалённого local требуется HTTPS')
        self.endpoint = url.geturl() + '/chat/completions'
        self.model = config.get('model')
        self.context_tokens = config.get('context_tokens', 16384)
        self.max_tokens = config.get('max_tokens', 4096)
        self.template_tokens = config.get('template_tokens', 512)
        self.timeout = config.get('timeout', 120)
        self.retries = config.get('retries', 0)
        self.response_format = config.get('response_format', 'json_object')
        require(isinstance(self.model, str) and self.model.strip() and integer(self.context_tokens, 1)
                and self.context_tokens <= 131072 and integer(self.max_tokens, 1)
                and integer(self.template_tokens, 1)
                and self.max_tokens + self.template_tokens < self.context_tokens
                and integer(self.timeout, 1) and integer(self.retries) and self.retries <= 5
                and self.response_format in ('json_object', 'json'),
                'Некорректные ID, окно, лимиты или формат local')
        self.sampling = {}
        for key, low, high in (('temperature', 0, 2), ('top_p', 0, 1),
                               ('frequency_penalty', -2, 2), ('presence_penalty', -2, 2)):
            if key in config:
                value = config[key]
                require(type(value) in (float, int) and low <= value <= high and isfinite(value),
                        f'Некорректный параметр local: {key}')
                self.sampling[key] = value
        if 'seed' in config:
            require(integer(config['seed']) and config['seed'] < 2**31, 'Некорректный seed local')
            self.sampling['seed'] = config['seed']
        self.limits, self.api_key, self.send, self.announce = limits, api_key, send, announce
        self.should_stop = should_stop

    def read_reply(self, raw, attempt):
        check_reply(len(raw) <= MAX_REPLY_BYTES, 'Ответ local превышает допустимый размер')
        envelope = parse_json(raw)
        usage = envelope.get('usage')
        if isinstance(usage, dict):
            prompt, completion = usage.get('prompt_tokens'), usage.get('completion_tokens')
            details = usage.get('completion_tokens_details')
            reasoning = details.get('reasoning_tokens') if isinstance(details, dict) else None
            if integer(prompt) and integer(completion):
                attempt['usage'] = {'prompt_tokens': prompt, 'completion_tokens': completion,
                                    'reasoning_tokens': reasoning if integer(reasoning) and reasoning <= completion else None}
                check_reply(completion <= self.max_tokens and prompt + completion <= self.context_tokens,
                        'Статистика local превышает заявленное окно или предел выхода')
        choice, = envelope['choices']
        message = choice['message']
        check_reply(choice.get('finish_reason') != 'length', 'Выход local обрезан сервером')
        check_reply(choice.get('finish_reason') == 'stop' and not message.get('tool_calls')
                and not message.get('function_call') and not message.get('refusal'),
                'Local не завершил выдачу решения')
        content = message['content']
        check_reply(isinstance(content, str) and content.strip(), 'Пустое итоговое поле content local')
        proposal = parse_json(content)
        check_reply(isinstance(proposal, dict), 'Решение local должно быть объектом JSON')
        json.dumps(proposal, ensure_ascii=False, allow_nan=False).encode('utf-8')
        return proposal

    @staticmethod
    def correction_for(error):
        return ('\nПредыдущая попытка отклонена. ' + error
                + '. Исправь указанное условие по тому же view и template. Верни один объект JSON.')

    def retry(self, context, previous):
        attempts = previous.get('attempts', [])
        diagnostic = attempts[-1].get('diagnostic') if attempts else None
        correction = self.correction_for(f"{diagnostic['path']}: {diagnostic['condition']}") if diagnostic else ''
        return self.decide(context, correction)

    def decide(self, context, correction=''):
        prompt = prompt_for(context)
        metadata = {'provider': 'local', 'model': self.model, 'attempts': [],
                    'session': self.limits.session, 'response_format': self.response_format,
                    'context_tokens': self.context_tokens, 'max_tokens': self.max_tokens,
                    'template_tokens': self.template_tokens, 'retries': self.retries,
                    'timeout': self.timeout, 'sampling': self.sampling, 'context_check': 'utf8_bytes'}
        payload = {'model': self.model, 'stream': False, 'max_tokens': self.max_tokens, **self.sampling}
        if self.response_format == 'json_object':
            payload['response_format'] = {'type': 'json_object'}
        for _ in range(self.retries + 1):
            system = SYSTEM + correction
            size = len(system.encode()) + len(prompt.encode())
            if size + self.template_tokens + self.max_tokens > self.context_tokens:
                raise ProviderError('Видимый контекст local превышает предварительный бюджет окна',
                                    {**metadata, 'input_bytes': size, 'outcome': 'context_limit'})
            if self.should_stop():
                if metadata['attempts']:
                    raise ProviderInterrupted('Повторы local остановлены ведущим', metadata)
                raise Paused('Локальный запрос остановлен ведущим', 'interrupted')
            try:
                remaining = self.limits.reserve(context.turn)
            except Paused as error:
                if not metadata['attempts']:
                    raise
                raise ProviderInterrupted(str(error), {**metadata, 'outcome': 'session_limit'}) from None
            attempt = {'provider': 'local', 'session': self.limits.session, 'actor': context.actor,
                       'turn': context.turn, 'snapshot': context.snapshot, 'model': self.model,
                       'input_bytes': size, 'usage': None,
                       'parameters': {'sampling': self.sampling, 'context_tokens': self.context_tokens,
                                      'max_tokens': self.max_tokens, 'template_tokens': self.template_tokens,
                                      'timeout': min(remaining, self.timeout), 'format': self.response_format}}
            metadata['attempts'].append(attempt)
            metadata['input_bytes'] = size
            payload['messages'] = [{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}]
            started = monotonic()
            try:
                self.announce(attempt.copy())
                raw = self.send(self.endpoint, self.api_key, payload, min(remaining, self.timeout))
                proposal = self.read_reply(raw, attempt)
            except KeyboardInterrupt:
                attempt['outcome'] = 'interrupted'
                raise ProviderInterrupted('Локальный запрос прерван', metadata) from None
            except HTTPError as error:
                status = error.code
                error.close()
                attempt.update(outcome='http', status=status,
                               error=f'Local HTTP {status}. Проверьте endpoint, модель и параметры сервера')
            except (URLError, OSError, HTTPException):
                attempt.update(outcome='transport', error='Локальный сервер недоступен или истекло время')
            except LocalReplyError as error:
                attempt.update(outcome='format', error=str(error))
            except (ValueError, RecursionError, KeyError, TypeError, AttributeError):
                attempt.update(outcome='format', error='Некорректный JSON или структура ответа local')
            else:
                try:
                    parse_plan(proposal, context)
                except PlanError as error:
                    attempt.update(outcome='invalid', error=str(error), diagnostic=error.diagnostic)
                else:
                    attempt['outcome'] = 'accepted'
                    return Reply(proposal, metadata)
            finally:
                attempt['latency_ms'] = int((monotonic() - started) * 1000)
            if attempt['outcome'] == 'http' and not (attempt['status'] in (408, 429)
                                                    or 500 <= attempt['status'] <= 599):
                break
            correction = self.correction_for(attempt['error'])
        if attempt['outcome'] == 'invalid':
            raise InvalidProposal(attempt['error'], metadata)
        raise ProviderError(attempt['error'], metadata)


def decimal_amount(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError('Некорректная денежная сумма') from error
    require(amount.is_finite() and amount >= 0, 'Некорректная денежная сумма')
    return amount


@dataclass(frozen=True)
class Tariff:
    date: str
    cache_hit: Decimal
    cache_miss: Decimal
    output: Decimal

    @classmethod
    def from_config(cls, config):
        require(config.keys() == {'date', 'cache_hit', 'cache_miss', 'output'}
                and isinstance(config['date'], str) and config['date'],
                'Укажите дату и три ставки тарифа USD за миллион токенов')
        date.fromisoformat(config['date'])
        return cls(config['date'], *(decimal_amount(config[key]) for key in
                                    ('cache_hit', 'cache_miss', 'output')))

    def cost(self, hit, miss, output):
        return (self.cache_hit * hit + self.cache_miss * miss + self.output * output) / 1_000_000

    def upper(self, input_tokens, output_tokens):
        return (max(self.cache_hit, self.cache_miss) * input_tokens + self.output * output_tokens) / 1_000_000


class SessionBudget:
    def __init__(self, usd, requests, per_turn, seconds, session=None):
        require(session is None or isinstance(session, str) and 0 < len(session) <= 80,
                'Некорректный ID игровой сессии')
        self.session = session
        self.usd = decimal_amount(usd)
        require(self.usd > 0 and all(integer(value, 1) for value in (requests, per_turn, seconds)),
                'Нужны положительные лимиты USD, запросов и времени')
        self.requests = requests
        self.per_turn = per_turn
        self.deadline = monotonic() + seconds
        self.spent = Decimal(0)
        self.attempts = 0
        self.turn_attempts = {}

    def restore_usage(self, records):
        if self.session is None:
            return
        for record in records:
            metadata = record['metadata']
            if metadata.get('session') != self.session:
                continue
            for row in metadata['attempts']:
                if 'charge_exact' not in row:
                    continue
                self.spent += decimal_amount(row['charge_exact'])
                self.attempts += 1
                self.deadline -= row['latency_ms'] / 1000
                turn = row['turn']
                self.turn_attempts[turn] = self.turn_attempts.get(turn, 0) + 1

    def reserve(self, turn, upper):
        count = self.turn_attempts.get(turn, 0)
        remaining = self.deadline - monotonic()
        if (self.attempts >= self.requests or count >= self.per_turn or remaining <= 0
                or self.spent + upper > self.usd):
            raise Paused('Достигнут лимит стратегической сессии')
        self.attempts += 1
        self.turn_attempts[turn] = count + 1
        self.spent += upper
        return remaining


class DeepSeekAgent:
    def __init__(self, config, budget, api_key, send=transport, announce=lambda row: None):
        require(config.keys() <= {'endpoint', 'model', 'thinking', 'max_tokens', 'input_bytes',
                                  'timeout', 'provider_context_tokens', 'tariff'},
                'Неизвестное поле профиля DeepSeek')
        self.endpoint = config.get('endpoint', 'https://api.deepseek.com').rstrip('/') + '/chat/completions'
        url = urlsplit(self.endpoint)
        require(not (url.username or url.password or url.query or url.fragment) and (
            url.scheme == 'https' and url.hostname or
            url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1')),
            'Для DeepSeek требуется HTTPS или локальный имитатор')
        self.model = config.get('model', 'deepseek-flash')
        self.thinking = config.get('thinking', 'low')
        self.max_tokens = config.get('max_tokens', 4096)
        self.input_bytes = config.get('input_bytes', 65536)
        self.timeout = config.get('timeout', 60)
        # Полное окно из спецификации даёт верхнюю оценку без токенизатора.
        self.input_bound = config.get('provider_context_tokens', 1_048_576)
        require(isinstance(self.model, str) and self.model and self.thinking in ('none', 'low', 'high', 'max')
                and integer(self.max_tokens, 1) and self.max_tokens <= 393_216
                and integer(self.input_bytes, 1024) and integer(self.timeout, 1)
                and integer(self.input_bound, 1)
                and (self.model != 'deepseek-flash' or self.input_bound >= 1_048_576)
                and (self.model == 'deepseek-flash' or 'provider_context_tokens' in config),
                'Некорректные лимиты, ID или режим размышления DeepSeek')
        self.tariff = Tariff.from_config(config['tariff'])
        self.budget = budget
        self.api_key = api_key
        self.send = send
        self.announce = announce

    def read_usage(self, envelope):
        usage = envelope.get('usage')
        if not isinstance(usage, dict):
            return None
        values = {key: usage.get(key) for key in ('prompt_tokens', 'prompt_cache_hit_tokens',
                                                  'prompt_cache_miss_tokens', 'completion_tokens')}
        if not all(integer(value) for value in values.values()):
            return None
        hit, miss = values['prompt_cache_hit_tokens'], values['prompt_cache_miss_tokens']
        if hit + miss != values['prompt_tokens']:
            return None
        details = usage.get('completion_tokens_details') or {}
        reasoning = details.get('reasoning_tokens') if isinstance(details, dict) else None
        return {**values, 'reasoning_tokens': reasoning if integer(reasoning) else None}

    def decide(self, context):
        prompt = prompt_for(context)
        size = len(SYSTEM.encode()) + len(prompt.encode())
        if size > self.input_bytes:
            raise ProviderError('Видимый контекст не помещается в лимит входа',
                                {'provider': 'deepseek', 'model': self.model, 'input_bytes': size})
        payload = {'model': self.model, 'stream': False, 'max_tokens': self.max_tokens,
                   'response_format': {'type': 'json_object'},
                   'thinking': {'type': 'disabled' if self.thinking == 'none' else 'enabled'},
                   'messages': [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': prompt}]}
        if self.thinking != 'none':
            payload['reasoning_effort'] = self.thinking
        upper = self.tariff.upper(self.input_bound, self.max_tokens)
        remaining = self.budget.reserve(context.turn, upper)
        entry = {'actor': context.actor, 'turn': context.turn, 'upper_usd': float(upper),
                 'charged_usd': float(upper), 'charge_exact': str(upper), 'usage': None}
        metadata = {'provider': 'deepseek', 'model': self.model, 'thinking': self.thinking,
                    'max_tokens': self.max_tokens, 'input_bytes': size, 'tariff_date': self.tariff.date,
                    'session': self.budget.session, 'attempts': [entry]}
        started = monotonic()
        try:
            self.announce(entry.copy())
            raw = self.send(self.endpoint, self.api_key, payload, min(remaining, self.timeout))
            require(len(raw) <= MAX_REPLY_BYTES, 'Ответ DeepSeek превышает допустимый размер')
            envelope = parse_json(raw)
            require(isinstance(envelope, dict), 'Некорректный ответ DeepSeek')
            if isinstance(envelope.get('id'), str):
                entry['request_id'] = envelope['id']
            usage = self.read_usage(envelope)
            if usage is not None:
                charge = self.tariff.cost(usage['prompt_cache_hit_tokens'], usage['prompt_cache_miss_tokens'],
                                          usage['completion_tokens'])
                self.budget.spent += charge - upper
                entry.update(charged_usd=float(charge), charge_exact=str(charge), usage=usage)
                require(usage['prompt_tokens'] <= self.input_bound and usage['completion_tokens'] <= self.max_tokens,
                        'Статистика DeepSeek превышает установленные пределы')
            choice, = envelope['choices']
            require(choice['finish_reason'] == 'stop' and not choice['message'].get('tool_calls'),
                    'DeepSeek не завершил выдачу решения')
            proposal = parse_json(choice['message']['content'])
            require(isinstance(proposal, dict), 'Решение DeepSeek должно быть объектом JSON')
            json.dumps(proposal, ensure_ascii=False, allow_nan=False).encode('utf-8')
        except KeyboardInterrupt:
            raise ProviderInterrupted('Запрос прерван, расход оценён по резерву', metadata) from None
        except HTTPError as error:
            status = error.code
            error.close()
            raise ProviderError(f'DeepSeek HTTP {status}', metadata) from None
        except (URLError, OSError):
            raise ProviderError('Соединение с DeepSeek недоступно или истекло время', metadata) from None
        except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
            raise ProviderError('Некорректный, пустой или неполный ответ DeepSeek', metadata) from None
        finally:
            entry['latency_ms'] = int((monotonic() - started) * 1000)
        return Reply(proposal, metadata)


def configure_strategy(simulation, config, allow_paid, notify):
    require(config.keys() <= {'provider', 'actors', 'fallback', 'mock', 'deepseek', 'budget',
                              'local', 'local_limits'},
            'Неизвестное поле профиля стратегии')
    require(simulation.council is not None, 'В сценарии нет самостоятельных акторов')
    overrides = config.get('actors', {})
    require(overrides.keys() <= simulation.council.resources.keys(), 'Неизвестный актор в профиле')
    profiles = {actor: overrides.get(actor, config.get('provider', 'rule'))
                for actor in simulation.council.resources}
    selected = {actor: profile.get('provider', config.get('provider', 'rule'))
                if isinstance(profile, dict) else profile for actor, profile in profiles.items()}
    require(all(provider in ('rule', 'mock', 'deepseek', 'human', 'local') for provider in selected.values()),
            'Неизвестный стратегический провайдер')
    providers = {'mock': MockAgent(config.get('mock')), 'human': HumanAgent()}
    agents = {}
    if 'deepseek' in selected.values():
        require(allow_paid, 'Запуск DeepSeek требует явного --allow-paid')
        key = _model_setting('DEEPSEEK_API_KEY')
        require(bool(key), 'Укажите DEEPSEEK_API_KEY в окружении или .env')
        budget = SessionBudget(**config['budget'])
        budget.restore_usage(simulation.strategy.records.values())
    if 'local' in selected.values():
        limits = LocalLimits(**config.get('local_limits', {}))
        limits.restore_usage(simulation.strategy.records.values())
    for actor, provider in selected.items():
        profile = profiles[actor] if isinstance(profiles[actor], dict) else {}
        changes = {key: value for key, value in profile.items() if key != 'provider'}
        if provider == 'deepseek':
            require(changes.keys() <= {'thinking', 'max_tokens', 'input_bytes'},
                    'Неизвестная настройка профиля актора')
            agents[actor] = DeepSeekAgent({**config['deepseek'], **changes}, budget, key, announce=notify)
        elif provider == 'local':
            agents[actor] = LocalAgent({**config.get('local', {}), **changes}, limits,
                                       _model_setting('WORLD_SIMULATION_LOCAL_API_KEY'), announce=notify,
                                       should_stop=lambda: simulation.strategy.should_stop())
        else:
            require(not changes, 'Неизвестная настройка профиля актора')
            if provider != 'rule':
                agents[actor] = providers[provider]
    simulation.strategy.configure(agents, config.get(
        'fallback', 'pause' if {'deepseek', 'human', 'local'} & set(selected.values()) else 'rule'))
