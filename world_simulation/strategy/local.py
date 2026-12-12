"""Локальный контроллер и лимиты запросов."""

from http.client import HTTPException
from ipaddress import ip_address
import json
from math import isfinite
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from world_simulation.core.model import integer, require
from world_simulation.strategy.plans import (
    InvalidProposal, Paused, PlanError, ProviderError, ProviderInterrupted, Reply, parse_plan,
)
from world_simulation.strategy.protocol import (
    SYSTEM, MAX_REPLY_BYTES, parse_json, local_transport, prompt_for,
)
from world_simulation.strategy.settings import _model_setting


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
