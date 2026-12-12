"""Общие сценарии и имитатор ответов контроллера."""

import json
from pathlib import Path

from world_simulation.core.persistence import read_json


ROOT = Path(__file__).resolve().parents[1]


def scenario(name):
    return read_json(ROOT / 'scenarios' / (name + '.json'))


def stage(key, op, args, turn, after=()):
    return {'id': key, 'op': op, 'args': args, 'earliest': turn, 'after': list(after)}


def wire_mock(payload, modify=lambda answer: None):
    context = json.loads(payload['messages'][1]['content'])
    view = context['view']
    proposal = {
        'schema': 1, 'actor': view['actor'], 'snapshot': context['snapshot'],
        'reason': 'Имитатор API', 'objective': 'Удержать позицию', 'evidence': [],
        'hypotheses': [], 'review_turn': view['turn'] + 6, 'steps': [], 'watch': [],
        'forecast': None, 'intent': None,
    }
    modify(proposal)
    return {
        'id': f'fixture-{view["actor"]}-{view["turn"]}',
        'choices': [{'finish_reason': 'stop', 'message': {
            'content': json.dumps(proposal), 'reasoning_content': 'Текст вне журнала'}}],
        'usage': {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90,
                  'completion_tokens': 25, 'completion_tokens_details': {'reasoning_tokens': 12}},
    }
