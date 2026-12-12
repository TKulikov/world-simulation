"""Тарифы, бюджет сессии и контроллер DeepSeek."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from world_simulation.core.model import integer, require
from world_simulation.strategy.plans import Paused, ProviderError, ProviderInterrupted, Reply
from world_simulation.strategy.protocol import SYSTEM, MAX_REPLY_BYTES, parse_json, transport, prompt_for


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
