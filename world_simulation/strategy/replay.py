"""Воспроизведение решений и их результаты."""

from world_simulation.core.dispatcher import record_id
from world_simulation.strategy.plans import ProviderError, InvalidProposal, Reply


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
