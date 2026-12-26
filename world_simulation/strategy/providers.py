"""Подключение стратегических контроллеров. По умолчанию сеть выключена."""

from world_simulation.core.model import require
from world_simulation.strategy.campaign import CampaignAgent
from world_simulation.strategy.deepseek import SessionBudget, DeepSeekAgent
from world_simulation.strategy.local import LocalLimits, LocalAgent
from world_simulation.strategy.plans import Paused, Reply, decision_template
from world_simulation.strategy.settings import _model_setting


class MockAgent:
    def __init__(self, fixtures=None):
        self.fixtures = fixtures or {}

    def decide(self, context):
        from copy import deepcopy
        decision = decision_template(context.actor, context.turn, context.snapshot)
        decision.update(reason='Тестовое решение', objective='Сохранить положение',
                        review_turn=context.turn + 6)
        decision.update(deepcopy(self.fixtures.get(context.actor, {}).get(str(context.turn), {})))
        return Reply(decision, {'provider': 'mock', 'model': 'fixture'})


class HumanAgent:
    def decide(self, context):
        raise Paused('Ожидается ручной ответ. Экспортируйте снимок командой context')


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
    require(all(provider in ('rule', 'mock', 'deepseek', 'human', 'local', 'campaign')
                for provider in selected.values()),
            'Неизвестный стратегический провайдер')
    providers = {'mock': MockAgent(config.get('mock')), 'human': HumanAgent(),
                 'campaign': CampaignAgent()}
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
