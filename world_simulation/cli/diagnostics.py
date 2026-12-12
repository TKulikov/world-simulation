"""Диагностика сохранённой партии без вызова контроллеров."""

from collections import Counter
import json

from world_simulation.core.model import require
from world_simulation.strategy.plans import bounded_text
from world_simulation.strategy.replay import recovered_after_retry


def strategy_report(simulation, notes):
    records = sorted(simulation.strategy.records.values(), key=lambda row: (row['turn'], row['actor']))
    require(notes.keys() <= simulation.strategy.records.keys(), 'Оценка относится к неизвестному решению')
    for note in notes.values():
        require(isinstance(note, dict) and set(note) == {'category', 'reason'}
                and note['category'] in ('A', 'B', 'C') and bounded_text(note['reason']),
                'Для оценки укажите category (A, B или C) и reason')
    classifications = {key: [] for key in 'ABCD'}
    decisions = []
    attempts = []
    for row in records:
        metadata = row['metadata']
        ref = {key: row[key] for key in ('id', 'actor', 'turn', 'cause')}
        decision = {**ref, 'snapshot': row['context'][2], 'context_version': json.loads(row['context'][3])['version'],
                    'provider': metadata.get('provider'), 'model': metadata.get('model'),
                    'recovered_after_retry': recovered_after_retry(row)}
        if 'diagnostic' in metadata:
            decision['diagnostic'] = metadata['diagnostic']
        if 'error' in row:
            decision.update(status='error', error=row['error'])
            classifications['D'].append({**ref, 'reason': row['error']})
        elif 'invalid' in row:
            decision.update(status='invalid', error=row['invalid'])
            classifications['C'].append({**ref, 'reason': row['invalid']})
        else:
            proposal = row['proposal']
            decision.update(status='valid', objective=proposal['objective'], reason=proposal['reason'],
                            intent=proposal['intent'])
            if proposal['intent'] is not None:
                classifications['B'].append({**ref, 'intent': proposal['intent']})
        if row['id'] in notes:
            note = notes[row['id']]
            require(note['category'] != 'A' or decision['status'] == 'valid',
                    'Категория A требует допустимого решения')
            classifications[note['category']].append({**ref, 'reason': note['reason'], 'reviewed': True})
        decisions.append(decision)
        for number, attempt in enumerate(metadata.get('attempts', []), 1):
            result = {**ref, 'snapshot': decision['snapshot'], 'provider': metadata.get('provider'),
                      'model': metadata.get('model'), **attempt, 'number': number}
            attempts.append(result)
            outcome = attempt.get('outcome')
            if outcome not in (None, 'accepted'):
                category = 'C' if outcome == 'invalid' else 'D'
                classifications[category].append({**result, 'scope': 'attempt'})
    summary = simulation.strategy.summary()
    pause = summary['pause_reason']
    if pause is not None and pause['category'] == 'session_limit':
        classifications['D'].append({'actor': summary['waiting_for'], 'turn': simulation.turn,
                                     'reason': pause['message'], 'scope': 'pause'})
    stages = []
    rule_choices = []
    journal = simulation.journal
    if simulation.strategy.paused:
        journal = [*journal, {'turn': simulation.turn, 'entries': simulation.current}]
    for turn in journal:
        for entry in turn['entries']:
            if entry['kind'] == 'actor_decision':
                rule_choices.append({'turn': turn['turn'], 'actor': entry['subject'],
                                     'selected': entry['selected']})
            if entry['kind'] in ('actor_stage', 'actor_stage_result'):
                result = {'turn': turn['turn'], **entry}
                stages.append(result)
                if entry['status'] == 'failed':
                    classifications['C'].append({**result, 'scope': 'execution'})
    usage = [row['usage'] for row in attempts if row['usage'] is not None]
    request_turns = {row['turn'] for row in attempts}
    return {
        'seed': simulation.scenario.get('seed'),
        'completed_turns': len(simulation.journal),
        'turns_without_requests': sum(row['turn'] not in request_turns for row in simulation.journal),
        'balance_ok': simulation.balance_ok(),
        'actor_balance_ok': simulation.council.balance_ok() if simulation.council is not None else None,
        'strategy': summary,
        'decision_counts': dict(Counter(row['status'] for row in decisions)),
        'eligible_for_review': [row['id'] for row in decisions if row['status'] == 'valid' and row['id'] not in notes],
        'request_outcomes': dict(Counter(row.get('outcome', 'unspecified') for row in attempts)),
        'usage': {
            'requests_with_usage': len(usage), 'requests_without_usage': len(attempts) - len(usage),
            'requests_with_reasoning_count': sum(row.get('reasoning_tokens') is not None for row in usage),
            **{key: sum(values) if (values := [row[key] for row in usage if row.get(key) is not None]) else None
               for key in ('prompt_tokens', 'completion_tokens', 'reasoning_tokens')},
            'latency_ms': sum(row['latency_ms'] for row in attempts),
        },
        'categories': classifications, 'decisions': decisions, 'attempts': attempts,
        'stages': stages, 'rule_choices': rule_choices,
    }


def text_report(report):
    strategy = report['strategy']
    lines = [
        f"Seed {report['seed']} · завершено ходов {report['completed_turns']} · "
        f"без запросов {report['turns_without_requests']}",
        f"Решений {len(report['decisions'])} · допустимых {report['decision_counts'].get('valid', 0)} · "
        f"HTTP-запросов {strategy['requests']} · суммарная задержка {report['usage']['latency_ms']} мс",
        f"Выборов RuleBased {len(report['rule_choices'])}",
        f"Без usage {report['usage']['requests_without_usage']} из {strategy['requests']} запросов",
        f"Сбоев на первой попытке {strategy['initial_request_failures']} · "
        f"принято после повтора {strategy['recovered_after_retry']}",
        f"Баланс механики {'в норме' if report['balance_ok'] else 'нарушен'}",
        f"Фаза {strategy['phase']} · ожидающий актор {strategy['waiting_for'] or '—'}",
    ]
    for key, label in (
            ('A', 'сомнительные допустимые решения по оценке ведущего'),
            ('B', 'недостающие операции или сведения, намерения ведущему'),
            ('C', 'сигналы для проверки валидации, исполнения, состояния или сведений'),
            ('D', 'формат, транспорт и лимиты')):
        lines.append(f"{key} · {len(report['categories'][key])} · {label}")
    usage = report['usage']
    if usage['requests_with_usage']:
        lines.append(f"Токены по usage · вход {usage['prompt_tokens']} · выход {usage['completion_tokens']} "
                     f"· reasoning в составе выхода {usage['reasoning_tokens'] if usage['reasoning_tokens'] is not None else '—'}")
    if strategy['pause_reason'] is not None:
        lines.append(strategy['pause_reason']['message'])
    for attempt in report['attempts']:
        if 'error' in attempt:
            lines.append(f"Ход {attempt['turn']} · {attempt['actor']} · {attempt['provider']}/{attempt['model']}"
                         f" · снимок {attempt['snapshot']} · попытка {attempt['number']}"
                         f" · {attempt['outcome']} · {attempt['error']}")
    lines.append(f"Допустимых решений без оценки ведущего {len(report['eligible_for_review'])}")
    return '\n'.join(lines)
