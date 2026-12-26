from typing import TYPE_CHECKING

from world_simulation.strategy.plans import number
from world_simulation.strategy.replay import decision_outcome, recovered_after_retry

if TYPE_CHECKING:
    from world_simulation.strategy.controller import Strategy


class StrategyReports:
    def __init__(self, strategy: "Strategy"):
        self.strategy = strategy

    def actor_summary(self, actor):
        strategy = self.strategy
        plan = strategy.plans.get(actor)
        if plan is None:
            return None
        record = strategy.records[plan['record']]
        return {'plan': plan, 'proposal': record.get('proposal') if plan['accepted'] else None}

    def summary(self):
        strategy = self.strategy
        decisions = list(strategy.records.values())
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
            if record['turn'] != strategy.simulation.turn:
                continue
            metadata = record['metadata']
            history = metadata.get('attempts', [])
            recent.append({
                **{key: record.get(key) for key in ('actor', 'turn', 'cause', 'error', 'invalid')},
                'reason': (record.get('proposal') or {}).get('reason'),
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
        for actor, plan in sorted(strategy.plans.items()):
            proposal = strategy.records[plan['record']].get('proposal') if plan['accepted'] else None
            active[actor] = {
                'review': plan['review'], 'objective': proposal['objective'] if proposal else None,
                'reason': proposal['reason'] if proposal else None,
                'stages': dict(plan['status']),
            }
        return {
            'phase': 'planning' if strategy.paused else 'between_turns',
            'waiting_for': strategy.waiting[0] if strategy.waiting is not None else None,
            'pause_reason': strategy.pause_reason,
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
