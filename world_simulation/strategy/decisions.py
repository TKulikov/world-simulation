from copy import deepcopy
from typing import TYPE_CHECKING

from world_simulation.core.dispatcher import record_id
from world_simulation.strategy.plans import (
    PlanError, Paused, ProviderError, ProviderInterrupted, InvalidProposal, Context, parse_plan,
)
from world_simulation.strategy.replay import ReplayMismatch

if TYPE_CHECKING:
    from world_simulation.strategy.controller import Strategy


class Decisions:
    def __init__(self, strategy: "Strategy"):
        self.strategy = strategy

    def needs_review(self, actor, evidence):
        strategy = self.strategy
        sim = strategy.simulation
        old = strategy.plans.get(actor)
        if old is None:
            return 'инициализация'
        if any(old['turn'] < turn <= sim.turn for turn in strategy.reviews.get(actor, [])):
            return 'пересмотр ведущим'
        if any(row['turn'] >= old['turn'] and row['id'] not in old['evidence'] for row in evidence):
            return 'доставлено новое донесение'
        if any(status == 'failed' for status in old['status'].values()):
            return 'этап не исполнен'
        proposal = strategy.records[old['record']].get('proposal') if old['accepted'] else None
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
        strategy = self.strategy
        sim = strategy.simulation
        old = strategy.plans.get(actor)
        previous = None
        if old is not None:
            previous = {key: old[key] for key in ('turn', 'status', 'review')}
            if old['accepted']:
                previous['proposal'] = strategy.records[old['record']]['proposal']
        context = strategy.briefing.context(actor, evidence, previous, cause)
        if strategy.paused and strategy.waiting is not None and strategy.waiting[0] == actor:
            if context.snapshot != strategy.waiting[2]:
                raise Paused('Ожидающий снимок изменился. Продолжение требует исходного состояния')
            context = Context(*strategy.waiting)
        key = record_id(sim.turn, 'strategy', actor, context.snapshot)
        manual = strategy.manual.get(actor)
        saved = strategy.records.get(key)
        retrying = (strategy.retry_local and saved is not None and strategy.waiting == saved['context']
                    and saved['metadata'].get('provider') == 'local')
        if saved is not None and manual is None and not retrying:
            if strategy.fallback in ('pause', 'human') and ('error' in saved or 'invalid' in saved):
                strategy.waiting = saved['context']
                message = 'Записанное решение недопустимо. Введите ответ или выберите резервный режим'
                if saved['metadata'].get('provider') == 'local':
                    message = 'Записан сбой local. Доступны --retry-local, ручной ответ и резервный режим'
                raise Paused(message)
            return saved
        record = {'id': key, 'actor': actor, 'turn': sim.turn, 'cause': cause,
                  'context': [actor, sim.turn, context.snapshot, context.json], 'metadata': {}}
        agent = strategy.agents.get(actor)
        superseded = None
        try:
            if strategy.should_stop():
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
            elif strategy.fallback == 'campaign':
                from world_simulation.strategy.campaign import CampaignAgent
                reply = CampaignAgent().decide(context)
            elif strategy.fallback in ('pause', 'human'):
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
            strategy.waiting = record['context']
            raise
        except ProviderInterrupted as error:
            record.update(error=str(error), metadata=error.metadata)
            self.store_decision(record, superseded)
            strategy.waiting = record['context']
            raise Paused(str(error), error.metadata.get('outcome', 'interrupted')) from None
        except InvalidProposal as error:
            record.update(invalid=str(error), metadata=error.metadata)
            superseded = error.superseded if error.superseded is not None else superseded
        except ProviderError as error:
            record.update(error=str(error), metadata=error.metadata)
            superseded = error.superseded if error.superseded is not None else superseded
        except ReplayMismatch:
            strategy.waiting = record['context']
            raise
        except PlanError as error:
            record.pop('proposal', None)
            record['invalid'] = str(error)
            record['metadata']['diagnostic'] = error.diagnostic
        except ValueError as error:
            record['invalid'] = str(error)
        self.store_decision(record, superseded)
        if ('error' in record or 'invalid' in record) and strategy.fallback in ('pause', 'human'):
            strategy.waiting = record['context']
            raise Paused('Контроллер не дал допустимого решения')
        strategy.manual.pop(actor, None)
        return record

    def store_decision(self, record, superseded):
        strategy = self.strategy
        if superseded is not None:
            proposal = record.pop('proposal', None) if strategy.context_version == 1 else None
            record['superseded'] = deepcopy(superseded)
            if proposal is not None:
                record['proposal'] = proposal
            if strategy.retry_local and record['metadata'].get('provider') == 'local':
                previous = superseded['metadata'].get('attempts', [])
                record['metadata']['attempts'] = previous + record['metadata'].get('attempts', [])
                strategy.retry_local = False
        strategy.records[record['id']] = record
