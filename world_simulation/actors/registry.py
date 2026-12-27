from copy import deepcopy
from typing import TYPE_CHECKING

from world_simulation.actors.choices import Action, Evidence, Goal, Station
from world_simulation.core.compat import normalize_action_payload
from world_simulation.politics.allegiances import POLITICAL_ACTIONS

if TYPE_CHECKING:
    from world_simulation.actors.council import Council


class ActorRegistry:
    def __init__(self, council: "Council"):
        self.council = council

    def add_actor(self, actor, record):
        council = self.council
        require = council.require
        integer = council.integer
        require(isinstance(actor, str) and actor and isinstance(record, dict),
                'actors: нужны идентификатор и запись актора')
        require(actor not in council.resources, f'{actor}: актор уже зарегистрирован')
        require(record.get('provenance') in ('canon', 'hypothesis', 'example'),
                f'{actor}: укажите происхождение данных')
        profile = {key: record[key] for key in ('provenance', 'source', 'motive') if key in record}
        require(all(isinstance(value, str) and value for value in profile.values()),
                f'{actor}: неверный источник или мотив')
        council.profiles[actor] = profile
        dossier = record.get('dossier', {})
        require(isinstance(dossier, dict)
                and dossier.keys() <= {'character', 'knowledge', 'mandate'}
                and all(isinstance(text, str) and 0 < len(text.strip()) <= 2000
                        for text in dossier.values()), f'{actor}: неверное досье')
        council.dossiers[actor] = dict(dossier)
        pool = record['resources']
        require(isinstance(pool, dict) and all(key and integer(amount) for key, amount in pool.items()),
                f'{actor}: неверные остатки ресурсов')
        council.resources[actor] = dict(pool)
        council.goals[actor] = tuple(Goal(**goal) for goal in record['goals'])
        actions = []
        for entry in record['actions']:
            payload = normalize_action_payload(entry)
            if payload.get('evidence') is not None:
                payload['evidence'] = Evidence(**payload['evidence'])
            if payload.get('station') is not None:
                payload['station'] = Station(**payload['station'])
            if 'transit_routes' in payload:
                require(isinstance(payload['transit_routes'], list), f'{actor}: требуется список маршрутов')
            actions.append(Action(**payload))
        council.actions[actor] = tuple(actions)
        public = record.get('public_resources', [])
        require(isinstance(public, list) and all(key in pool for key in public),
                f'{actor}: неверные открытые ресурсы')
        council.public_resources[actor] = tuple(public)
        council.observations[actor] = {}
        council.retained[actor] = dict(record.get('retain', {}))
        council.relations[actor] = {target: dict(profile) for target, profile in record.get('relations', {}).items()}
        council.inboxes[actor] = []
        council.incidents[actor] = {}
        council.pending[actor] = set()
        council.declined[actor] = set()
        council.ultimatum_refused[actor] = set()
        council.reports[actor] = []

    def validate_actor(self, actor):
        council = self.council
        require = council.require
        integer = council.integer
        pool = council.resources[actor]
        channels = {'diplomacy', 'economy', 'military', 'ideology', 'religion', 'technology', 'intelligence'}
        require(all(other in council.resources and other != actor and profile.keys() <= channels
                    and all(score is None or type(score) is int and -100 <= score <= 100
                            for score in profile.values())
                    for other, profile in council.relations[actor].items()), f'{actor}: неверные отношения')
        goals = council.goals[actor]
        actions = council.actions[actor]
        require(len({goal.id for goal in goals}) == len(goals)
                and all(isinstance(goal.id, str) and goal.id and goal.resource in pool
                        and integer(goal.minimum, 1) and integer(goal.priority)
                        and integer(goal.starts, 1) and integer(goal.deadline, goal.starts)
                        and integer(goal.review_every, 1)
                        and (goal.risk_limit is None or integer(goal.risk_limit))
                        and (goal.allowed_actions is None or isinstance(goal.allowed_actions, list)
                             and all(key in {action.id for action in actions} for key in goal.allowed_actions))
                        for goal in goals), f'{actor}: неверные цели')
        require(all(key in pool and integer(amount) for key, amount in council.retained[actor].items()),
                f'{actor}: неверные обязательства по запасам')
        require(len({action.id for action in actions}) == len(actions),
                f'{actor}: повторяющийся ID действия')
        for action in actions:
            require(isinstance(action.id, str) and action.id
                    and (action.resource in pool
                         or action.kind in ('observe', 'rotate', 'deploy', 'survey', 'raid', 'terminate', 'effect',
                                            'group_order', 'group_order_cancel', 'covert', 'infrastructure')
                         or action.kind in POLITICAL_ACTIONS)
                    and integer(action.amount, 1) and isinstance(action.cost, dict)
                    and integer(action.starts, 1) and integer(action.duration, 1)
                    and integer(action.period) and integer(action.risk)
                    and integer(action.deliveries, 1) and integer(action.interval, 1)
                    and all(key in pool and integer(cost, 1) for key, cost in action.cost.items()),
                    f'{actor}: неверный профиль действия')
            valid = (action.kind == 'produce' and action.target is None and action.deliveries == 1 or
                     action.kind in ('request', 'treaty', 'ultimatum') and action.duration == 1
                     and not action.period
                     and (action.deliveries > 1 if action.kind == 'treaty' else action.deliveries == 1)
                     and action.target in council.resources and action.target != actor
                     and action.resource in council.resources[action.target])
            valid = valid or (
                action.kind == 'raid' and action.target in council.resources and action.target != actor
                and action.resource in council.resources[action.target] and action.station is not None
                and action.duration == 1 and action.deliveries == 1
            )
            valid = valid or (
                action.kind in POLITICAL_ACTIONS and (action.target is None or isinstance(action.target, str))
                and isinstance(action.resource, str) and action.duration == action.deliveries == action.amount == 1
                and action.station is None and not action.period
            )
            valid = valid or (
                action.kind == 'terminate' and action.target in council.resources and action.target != actor
                and (action.resource in pool or action.resource in council.resources[action.target])
                and action.duration == 1 and not action.period and action.deliveries == action.amount == 1
            )
            valid = valid or (
                action.kind == 'infrastructure' and (action.target is None or isinstance(action.target, str))
                and action.duration == action.deliveries == action.amount == 1
                and action.station is None
            )
            valid = valid or (
                action.kind == 'covert' and (action.target is None or isinstance(action.target, str))
                and action.duration == action.deliveries == action.amount == 1
                and action.station is None
            )
            valid = valid or (
                action.kind == 'war_dynamics' and (action.target is None or isinstance(action.target, str))
                and action.duration == action.deliveries == action.amount == 1
                and action.station is None
            )
            valid = valid or (
                action.kind == 'warfare' and (action.target is None or isinstance(action.target, str))
                and action.duration == action.deliveries == action.amount == 1
                and action.station is None
            )
            valid = valid or (
                action.kind == 'diplomacy' and (action.target is None or isinstance(action.target, str))
                and action.duration == action.deliveries == 1 and integer(action.period) and action.period >= 0
                and action.station is None
            )
            valid = valid or (
                action.kind in ('group_order', 'group_order_cancel') and action.target is None
                and action.duration == action.deliveries == action.amount == 1
                and action.station is None
            )
            valid = valid or (
                action.kind == 'effect' and (action.target is None or isinstance(action.target, str))
                and action.duration == action.deliveries == action.amount == 1
                and action.station is None
            )
            valid = valid or (
                action.kind == 'observe' and action.target in council.resources and action.target != actor
                and action.resource in council.public_resources[action.target]
                and action.duration == 1 and action.deliveries == 1 and action.period >= 1
            )
            valid = valid or (
                action.kind in ('rotate', 'survey') and action.target is None and action.duration == 1
                and action.deliveries == action.amount == 1 and action.period >= 1
            )
            valid = valid or (
                action.kind == 'deploy' and isinstance(action.target, str) and action.duration == 1
                and action.deliveries == action.amount == 1 and action.period >= 1
            )
            require(valid, f'{actor}: неверный вид действия или адресат')
            require(integer(action.transit_turns)
                    and (not action.transit_routes and not action.transit_turns
                         or action.kind == 'treaty' and action.transit_turns > 0 and bool(action.transit_routes)
                         and all(isinstance(route, str) and route for route in action.transit_routes)
                         and len(set(action.transit_routes)) == len(action.transit_routes)),
                    f'{actor}: неверные условия транзита')
            require(isinstance(action.mana, dict) and (not action.mana or action.kind in ('produce', 'effect'))
                    and all(integer(amount, 1) for amount in action.mana.values()),
                    f'{action.id}: некорректный расход маны')
            evidence = action.evidence
            require(evidence is None or (evidence.target in council.public_resources
                    and evidence.resource in council.public_resources[evidence.target]
                    and integer(evidence.minimum) and integer(evidence.max_age, 1)),
                    f'{actor}: неверное условие наблюдения')

    def successor_record(self, parent, successor):
        council = self.council
        return {
            'provenance': successor.provenance, 'source': successor.source, 'motive': successor.motive,
            'resources': dict(successor.resources), 'goals': deepcopy(successor.goals),
            'actions': deepcopy(successor.actions), 'retain': dict(successor.retain),
            'dossier': dict(successor.dossier), 'public_resources': list(successor.public_resources),
            'relations': (deepcopy(successor.relations) if successor.relations is not None
                          else {target: dict(profile) for target, profile in council.relations[parent].items()}),
        }

    def split(self, parent, successors, structural=False):
        council = self.council
        require = council.require
        require(parent in council.resources and parent not in council.split_parents,
                f'{parent}: раскол требует действующего актора')
        require(parent not in council.domains,
                f'{parent}: носитель домена не разделяется')
        ids = [successor.id for successor in successors]
        require(len(set(ids)) == len(ids) and all(sid not in council.resources for sid in ids),
                f'{parent}: некорректные преемники')
        pool = council.resources[parent]
        if not structural:
            for successor in successors:
                require(set(successor.resources) <= set(pool),
                        f'{successor.id}: доля содержит неизвестный запас')
            for key, amount in pool.items():
                require(sum(s.resources.get(key, 0) for s in successors) == amount,
                        f'{parent}: запас {key} распределён между преемниками не полностью')
        for successor in successors:
            self.add_actor(successor.id, self.successor_record(parent, successor))
        for successor in successors:
            self.validate_actor(successor.id)
        if not structural:
            for successor in successors:
                for key, amount in successor.resources.items():
                    pool[key] -= amount
        council.activity.hollow(parent)
