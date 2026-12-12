"""Доставка донесений, выбор и разрешение дел в календаре торгового движка."""

from copy import deepcopy
from dataclasses import asdict

from world_simulation.actors.choices import Action, Agreement, Choice, Evidence, Goal, Project, Request, Station, View, unavailable
from world_simulation.politics.allegiances import POLITICAL_ACTIONS
from world_simulation.strategy.controller import RuleBasedAgent
from world_simulation.core.dispatcher import Commitment, MessageQueue, PlannedOrder, order_id, record_id


class Council:
    def __init__(self, data, require, integer):
        self.require = require
        self.integer = integer
        self.resources = {}
        self.goals = {}
        self.actions = {}
        self.retained = {}
        self.inboxes = {}
        self.pending = {}
        self.declined = {}
        self.ultimatum_refused = {}
        self.reports = {}
        self.profiles = {}
        self.dossiers = {}
        self.net_production = {}
        self.agreements: dict[str, Agreement] = {}
        self.relations: dict[str, dict[str, dict[str, int | None]]] = {}
        self.observations: dict[str, dict[tuple[str, str], Request]] = {}
        self.public_resources: dict[str, tuple[str, ...]] = {}
        self.projects: dict[tuple[str, str], Project] = {}
        self.messages = MessageQueue()
        self.note = None
        self.turn = 0
        self.handlers = {'produce': self.produce, 'request': self.request,
                         'treaty': self.request, 'ultimatum': self.request,
                         'raid': self.raid, 'observe': self.observe,
                         'terminate': self.terminate}
        self.split_parents = set()
        self.posts = None
        self.energy = None
        self.units = None
        self.survey = None
        self.domain = None
        self.domains = {}
        self.allegiances = None
        self.territory = {}
        self.incidents = {}

        require(isinstance(data, dict), 'actors: ожидается объект с именованными записями')
        for actor, record in data.items():
            self.add_actor(actor, record)
        for actor in self.resources:
            self.validate_actor(actor)
        self.initial_resources = self.totals()

    def add_actor(self, actor, record):
        require = self.require
        integer = self.integer
        require(isinstance(actor, str) and actor and isinstance(record, dict),
                'actors: нужны идентификатор и запись актора')
        require(actor not in self.resources, f'{actor}: актор уже зарегистрирован')
        require(record.get('provenance') in ('canon', 'hypothesis', 'example'),
                f'{actor}: укажите происхождение данных')
        profile = {key: record[key] for key in ('provenance', 'source', 'motive') if key in record}
        require(all(isinstance(value, str) and value for value in profile.values()),
                f'{actor}: неверный источник или мотив')
        self.profiles[actor] = profile
        dossier = record.get('dossier', {})
        require(isinstance(dossier, dict)
                and dossier.keys() <= {'character', 'knowledge', 'mandate'}
                and all(isinstance(text, str) and 0 < len(text.strip()) <= 2000
                        for text in dossier.values()), f'{actor}: неверное досье')
        self.dossiers[actor] = dict(dossier)
        pool = record['resources']
        require(isinstance(pool, dict) and all(key and integer(amount) for key, amount in pool.items()),
                f'{actor}: неверные остатки ресурсов')
        self.resources[actor] = dict(pool)
        self.goals[actor] = tuple(Goal(**goal) for goal in record['goals'])
        actions = []
        for entry in record['actions']:
            payload = dict(entry)
            if payload.get('evidence') is not None:
                payload['evidence'] = Evidence(**payload['evidence'])
            if payload.get('station') is not None:
                payload['station'] = Station(**payload['station'])
            if 'transit_routes' in payload:
                require(isinstance(payload['transit_routes'], list), f'{actor}: требуется список маршрутов')
            actions.append(Action(**payload))
        self.actions[actor] = tuple(actions)
        public = record.get('public_resources', [])
        require(isinstance(public, list) and all(key in pool for key in public),
                f'{actor}: неверные открытые ресурсы')
        self.public_resources[actor] = tuple(public)
        self.observations[actor] = {}
        self.retained[actor] = dict(record.get('retain', {}))
        self.relations[actor] = {target: dict(profile) for target, profile in record.get('relations', {}).items()}
        self.inboxes[actor] = []
        self.incidents[actor] = {}
        self.pending[actor] = set()
        self.declined[actor] = set()
        self.ultimatum_refused[actor] = set()
        self.reports[actor] = []

    def validate_actor(self, actor):
        require = self.require
        integer = self.integer
        pool = self.resources[actor]
        channels = {'diplomacy', 'economy', 'military', 'ideology', 'religion', 'technology', 'intelligence'}
        require(all(other in self.resources and other != actor and profile.keys() <= channels
                    and all(score is None or type(score) is int and -100 <= score <= 100
                            for score in profile.values())
                    for other, profile in self.relations[actor].items()), f'{actor}: неверные отношения')
        goals = self.goals[actor]
        actions = self.actions[actor]
        require(len({goal.id for goal in goals}) == len(goals)
                and all(isinstance(goal.id, str) and goal.id and goal.resource in pool
                        and integer(goal.minimum, 1) and integer(goal.priority)
                        and integer(goal.starts, 1) and integer(goal.deadline, goal.starts)
                        and integer(goal.review_every, 1)
                        and (goal.risk_limit is None or integer(goal.risk_limit))
                        and (goal.allowed_actions is None or isinstance(goal.allowed_actions, list)
                             and all(key in {action.id for action in actions} for key in goal.allowed_actions))
                        for goal in goals), f'{actor}: неверные цели')
        require(all(key in pool and integer(amount) for key, amount in self.retained[actor].items()),
                f'{actor}: неверные обязательства по запасам')
        require(len({action.id for action in actions}) == len(actions),
                f'{actor}: повторяющийся ID действия')
        for action in actions:
            require(isinstance(action.id, str) and action.id
                    and (action.resource in pool
                         or action.kind in ('observe', 'rotate', 'deploy', 'survey', 'raid', 'terminate')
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
                     and action.target in self.resources and action.target != actor
                     and action.resource in self.resources[action.target])
            valid = valid or (
                action.kind == 'raid' and action.target in self.resources and action.target != actor
                and action.resource in self.resources[action.target] and action.station is not None
                and action.duration == 1 and action.deliveries == 1
            )
            valid = valid or (
                action.kind in POLITICAL_ACTIONS and (action.target is None or isinstance(action.target, str))
                and isinstance(action.resource, str) and action.duration == action.deliveries == action.amount == 1
                and action.station is None and not action.period
            )
            valid = valid or (
                action.kind == 'terminate' and action.target in self.resources and action.target != actor
                and (action.resource in pool or action.resource in self.resources[action.target])
                and action.duration == 1 and not action.period and action.deliveries == action.amount == 1
            )
            valid = valid or (
                action.kind == 'observe' and action.target in self.resources and action.target != actor
                and action.resource in self.public_resources[action.target]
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
            require(isinstance(action.mana, dict) and (not action.mana or action.kind == 'produce')
                    and all(integer(amount, 1) for amount in action.mana.values()),
                    f'{action.id}: некорректный расход маны')
            evidence = action.evidence
            require(evidence is None or (evidence.target in self.public_resources
                    and evidence.resource in self.public_resources[evidence.target]
                    and integer(evidence.minimum) and integer(evidence.max_age, 1)),
                    f'{actor}: неверное условие наблюдения')

    def attach_territory(self, places, require) -> None:
        for actor, actions in self.actions.items():
            for action in actions:
                if action.kind == 'raid':
                    require(action.station.node in places
                            and places[action.station.node].get('owner') == action.target,
                            f'{action.id}: налёт требует поста на территории цели')

    def attach_posts(self, map_state, require) -> None:
        self.posts = map_state
        for actor, actions in self.actions.items():
            for action in actions:
                if action.kind != 'rotate':
                    continue
                require(map_state is not None and action.resource in map_state.posts
                        and map_state.posts[action.resource].owner == actor,
                        f'{action.id}: неизвестный пост или нет полномочий')
        if map_state is not None:
            self.handlers['rotate'] = self.rotate

    def rotate(self, actor, action) -> bool:
        if not self.posts.rotate(actor, action):
            return False
        self.note('actor_post', actor, 'Смена приняла пост',
                  post=action.resource, formation=self.posts.holders[action.resource])
        return True

    def attach_units(self, units, require) -> None:
        self.units = units
        for actor, actions in self.actions.items():
            for action in actions:
                if action.station is not None:
                    require(units is not None and units.origin.get(action.station.unit) == actor
                            and action.station.node in units.simulation.nodes,
                            f'{action.id}: неизвестное формирование или место поручения')
                if action.kind == 'deploy':
                    require(units is not None and units.origin.get(action.resource) == actor
                            and action.target in units.simulation.nodes,
                            f'{action.id}: неизвестное формирование или нет полномочий')
        if units is not None:
            self.handlers['deploy'] = self.deploy

    def deploy(self, actor, action) -> bool:
        return self.units.deploy(actor, action.resource, action.target, self.turn, self.note)

    def attach_survey(self, survey, require) -> None:
        self.survey = survey
        for actions in self.actions.values():
            for action in actions:
                if action.kind == 'survey':
                    require(survey is not None and action.resource in survey.links
                            and action.station is not None
                            and action.station.node in survey.links[action.resource],
                            f'{action.id}: разведка требует неизвестной связи и формирования у её узла')
        if survey is not None:
            self.handlers['survey'] = self.request_survey

    def request_survey(self, actor, action) -> bool:
        return self.survey.request(actor, action.resource, action.station.unit, self.turn, self.note)

    def totals(self):
        totals = {}
        for pool in self.resources.values():
            for resource, amount in pool.items():
                totals[resource] = totals.get(resource, 0) + amount
        for _, _, kind, request in self.queue:
            if kind == 'grant':
                totals[request.resource] += request.amount
        return totals

    @property
    def queue(self) -> list[tuple]:
        return self.messages.entries

    def schedule(self, kind, request):
        self.messages.put(self.turn + 1, kind, request)

    def deliver(self):
        for _, _, kind, request in self.messages.ready(self.turn):
            recipient = (request.recipient if kind in ('request', 'ultimatum', 'raid', 'treaty_terminated')
                         else request.sender)
            report = {'turn': self.turn, 'kind': kind, 'request': asdict(request)}
            self.reports[recipient].append(report)
            self.note('actor_report', recipient, kind, request=asdict(request))
            if kind in ('request', 'ultimatum'):
                self.inboxes[recipient].append(request)
            elif kind != 'raid':
                relation = (request.recipient, request.resource)
                if (kind in ('decline', 'treaty_completed', 'treaty_breached')
                        or kind == 'grant' and request.deliveries == 1 or kind == 'observation'):
                    self.pending[recipient].discard(relation)
                if kind == 'treaty_terminated':
                    self.pending[recipient].discard((request.sender, request.resource))
                if kind == 'decline':
                    self.declined[recipient].add(relation)
                    if request.ultimatum:
                        self.ultimatum_refused[recipient].add(relation)
                        self.shift(recipient, request.recipient, 'diplomacy', -30)
                        self.shift(request.recipient, recipient, 'diplomacy', -10)
                elif kind == 'grant':
                    self.resources[recipient][request.resource] += request.amount
                elif kind == 'observation':
                    previous = self.observations[recipient].get(relation)
                    if previous is None or previous.turn < request.turn:
                        self.observations[recipient][relation] = request
                elif kind == 'treaty_breached':
                    profile = self.relations[recipient].get(request.recipient, {})
                    score = profile.get('diplomacy')
                    if score is not None:
                        profile['diplomacy'] = max(-100, score - 30)
                elif kind == 'treaty_terminated':
                    profile = self.relations[recipient].get(request.sender, {})
                    score = profile.get('diplomacy')
                    if score is not None:
                        profile['diplomacy'] = max(-100, score - 30)

    def attach_allegiances(self, allegiances):
        self.allegiances = allegiances
        for kind in POLITICAL_ACTIONS:
            self.handlers[kind] = allegiances.apply

    def actor_view(self, actor):
        actions = self.actions[actor]
        if domain := self.domains.get(actor):
            actions += domain.actions()
        return View(actor, self.turn, dict(self.resources[actor]), self.goals[actor],
                    actions, () if actor in self.split_parents else tuple(self.inboxes[actor]),
                    frozenset(self.pending[actor]),
                    frozenset(self.declined[actor]), dict(self.retained[actor]),
                    tuple(project for project in self.projects.values() if project.actor == actor),
                    {target: dict(profile) for target, profile in self.relations[actor].items()},
                    dict(self.observations[actor]),
                    self.posts.rotatable_posts(actor) if self.posts is not None else frozenset(),
                    dict(self.incidents[actor]),
                    self.energy.known_mana(actor) if self.energy is not None else {},
                    self.units.known_moves(actor) if self.units is not None else frozenset(),
                    frozenset(Station(key, form.node) for key, form in self.units.forms.items()
                              if key in self.units.units and form.owner == actor
                              and self.units.units[key].target is None) if self.units is not None else frozenset(),
                    self.survey.available(actor) if self.survey is not None else frozenset(),
                    frozenset((terms.recipient if terms.sender == actor else terms.sender, terms.resource)
                              for agreement in self.agreements.values() if agreement.status == 'active'
                              for terms in (agreement.terms,)
                              if actor in (terms.sender, terms.recipient)),
                    frozenset(self.ultimatum_refused[actor]),
                    {action.id: self.allegiances.unavailable(actor, action)
                     for action in actions if action.kind in POLITICAL_ACTIONS}
                    if self.allegiances is not None else {})

    def choose(self, actor):
        view = self.actor_view(actor)
        choice, choices = RuleBasedAgent().decide(view)
        goal = next((goal for goal in view.goals if goal.id == choice.goal), None)
        review = min(goal.deadline + 1, self.turn + goal.review_every) if goal else self.turn + 1
        self.note('actor_decision', actor, choice.reason, selected=asdict(choice),
                  order_id=order_id(self.turn, 'actor', actor),
                  considered=[asdict(candidate) for candidate in choices], review=review)
        return choice

    def produce(self, actor, action):
        project = Project(actor, action.id, action.resource, action.amount, self.turn + action.duration - 1)
        if project.due == self.turn:
            self.finish_project(project)
        else:
            self.projects[(actor, action.id)] = project

    def finish_project(self, project: Project):
        self.resources[project.actor][project.resource] += project.amount
        self.net_production[project.resource] = self.net_production.get(project.resource, 0) + project.amount
        self.note('actor_project_finished', project.actor, 'Завершено исполнение приказа', **asdict(project))

    def request(self, actor, action):
        self.pending[actor].add((action.target, action.resource))
        self.schedule('ultimatum' if action.kind == 'ultimatum' else 'request',
                      Request(actor, action.target, action.resource, action.amount, self.turn,
                              action.deliveries, action.interval,
                              action.transit_routes, action.transit_turns,
                              ultimatum=action.kind == 'ultimatum'))

    def shift(self, judge, subject, channel, delta):
        profile = self.relations[judge].setdefault(subject, {})
        score = profile.get(channel)
        profile[channel] = max(-100, min(100, (score if score is not None else 0) + delta))

    def raid(self, actor, action):
        if self.territory and self.territory.get(action.station.node, {}).get('owner') != action.target:
            return False
        pool = self.resources[action.target]
        drained = min(action.amount, pool[action.resource])
        if drained <= 0:
            return False
        pool[action.resource] -= drained
        own = self.resources[actor]
        if action.resource in own:
            own[action.resource] += drained
        else:
            self.net_production[action.resource] = self.net_production.get(action.resource, 0) - drained
        self.shift(action.target, actor, 'diplomacy', -20)
        self.schedule('raid', Request(actor, action.target, action.resource, drained, self.turn))
        if self.allegiances is not None:
            self.allegiances.accords.hostility(actor, action.target)
            self.allegiances.devastation.record_raid(actor, action)
        self.note('actor_raid', actor, 'Налёт на чужие запасы', target=action.target,
                  resource=action.resource, amount=drained)
        return True

    def terminate(self, actor, action):
        ended = False
        for key, agreement in sorted(self.agreements.items()):
            terms = agreement.terms
            if (agreement.status != 'active' or terms.resource != action.resource
                    or {terms.sender, terms.recipient} != {actor, action.target}):
                continue
            agreement.status = 'terminated'
            agreement.breached_at = self.turn
            other = terms.recipient if terms.sender == actor else terms.sender
            self.schedule('treaty_terminated', Request(actor, other, terms.resource, terms.amount, self.turn))
            self.note('actor_treaty', actor, 'Договор разорван', treaty=key, terminated=other)
            ended = True
        return ended

    def observe(self, actor, action):
        self.pending[actor].add((action.target, action.resource))
        amount = self.resources[action.target][action.resource]
        self.schedule('observation', Request(actor, action.target, action.resource, amount, self.turn))

    def successor_record(self, parent, successor):
        return {
            'provenance': successor.provenance, 'source': successor.source, 'motive': successor.motive,
            'resources': dict(successor.resources), 'goals': deepcopy(successor.goals),
            'actions': deepcopy(successor.actions), 'retain': dict(successor.retain),
            'dossier': dict(successor.dossier), 'public_resources': list(successor.public_resources),
            'relations': (deepcopy(successor.relations) if successor.relations is not None
                          else {target: dict(profile) for target, profile in self.relations[parent].items()}),
        }

    def split(self, parent, successors, structural=False):
        require = self.require
        require(parent in self.resources and parent not in self.split_parents,
                f'{parent}: раскол требует действующего актора')
        require(parent not in self.domains,
                f'{parent}: носитель домена не разделяется')
        ids = [successor.id for successor in successors]
        require(len(set(ids)) == len(ids) and all(sid not in self.resources for sid in ids),
                f'{parent}: некорректные преемники')
        pool = self.resources[parent]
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
        self.hollow(parent)

    def cancel_projects(self, actor, note):
        for key in sorted(self.projects):
            if key[0] == actor:
                project = self.projects.pop(key)
                note('actor_project_cancelled', actor, 'Приказ отменён при расколе', **asdict(project))

    def hollow(self, actor):
        self.split_parents.add(actor)
        self.goals[actor] = ()
        self.actions[actor] = ()
        self.retained[actor] = {}
        self.resources[actor] = {key: 0 for key in self.resources[actor]}

    def transit_until(self, actor: str, *, known: bool) -> dict[str, int]:
        rights = self.allegiances.accords.transit(actor, known=known) if self.allegiances is not None else {}
        for agreement in self.agreements.values():
            terms = agreement.terms
            if (terms.sender != actor or self.turn < agreement.starts
                    or agreement.breached_at is not None
                    and agreement.breached_at + int(known) <= self.turn):
                continue
            expires = agreement.starts + terms.transit_turns - 1
            if expires >= self.turn:
                for route in terms.transit_routes:
                    rights[route] = max(rights.get(route, 0), expires)
        return rights

    def service_agreements(self):
        for key, agreement in sorted(self.agreements.items(), key=lambda entry: (entry[1].due, entry[0])):
            if agreement.status != 'active' or agreement.due > self.turn:
                continue
            terms = agreement.terms
            pool = self.resources[terms.recipient]
            surplus = pool[terms.resource] - self.retained[terms.recipient].get(terms.resource, 0)
            if surplus < terms.amount:
                agreement.status = 'breached'
                agreement.breached_at = self.turn
                self.schedule('treaty_breached', terms)
                self.note('actor_treaty', terms.recipient, 'Не исполнена поставка по договору', treaty=key)
                continue
            pool[terms.resource] -= terms.amount
            self.schedule('grant', terms)
            agreement.remaining -= 1
            if agreement.remaining:
                agreement.due += terms.interval
            else:
                agreement.status = 'fulfilled'
                self.schedule('treaty_completed', terms)
            self.note('actor_treaty', terms.recipient, 'Отправлена поставка по договору',
                      treaty=key, remaining=agreement.remaining, status=agreement.status)

    def execute(self, actor: str, choice: Choice) -> bool:
        action = choice.action
        request = choice.request
        if action is not None:
            pool = self.resources[actor]
            problem = unavailable(self.actor_view(actor), action)
            if problem is not None:
                self.note('actor_blocked', actor, problem, action=action.id)
                return False
            if self.handlers[action.kind](actor, action) is False:
                self.note('actor_blocked', actor, 'Действие больше недоступно', action=action.id)
                return False
            for source, amount in action.mana.items():
                self.energy.spend_mana(source, amount)
                self.note('mana_spent', actor, 'Израсходована мана источника', source=source, amount=amount)
            for key, cost in action.cost.items():
                pool[key] -= cost
                self.net_production[key] = self.net_production.get(key, 0) - cost
        elif request is not None:
            pool = self.resources[actor]
            surplus = pool[request.resource] - self.retained[actor].get(request.resource, 0)
            accepted = choice.kind == 'grant' and surplus >= request.amount
            self.inboxes[actor].remove(request)
            if accepted and request.deliveries > 1:
                key = f'treaty:{self.messages.serial + 1}'
                self.agreements[key] = Agreement(request, self.turn + 1, request.deliveries, starts=self.turn + 1)
                self.schedule('treaty_signed', request)
                self.note('actor_treaty', actor, 'Согласован договор поставки', treaty=key, terms=asdict(request))
            elif accepted:
                pool[request.resource] -= request.amount
                self.schedule('grant', request)
            else:
                self.schedule('decline', request)
        else:
            return False
        self.note('actor_action', actor, choice.kind, choice=asdict(choice))
        return True

    def advance(self, turn, note):
        self.turn, self.note = turn, note
        self.deliver()
        for key, project in sorted(self.projects.items()):
            if project.due <= turn:
                self.finish_project(project)
                del self.projects[key]
        self.service_agreements()
        if not self.balance_ok():
            raise RuntimeError('Нарушен баланс ресурсов акторов')

    def plan_orders(self) -> list[PlannedOrder[Choice]]:
        orders = []
        for actor in sorted(self.resources):
            choice = self.choose(actor)
            orders.append(PlannedOrder(order_id(self.turn, 'actor', actor), actor, actor,
                                       choice, choice.kind != 'wait'))
        return orders

    def commitments(self, actor: str | None = None):
        for project in self.projects.values():
            if actor is None or actor == project.actor:
                yield Commitment(record_id('project', project.due, project.actor, project.action), 'project',
                                 project.actor, project.due, project.action)
        for key, agreement in self.agreements.items():
            terms = agreement.terms
            if actor is None or actor == terms.recipient:
                if agreement.status != 'active':
                    continue
                due = agreement.due
            elif actor == terms.sender:
                relevant = [report['kind'] for report in self.reports[actor]
                            if all(report['request'].get(field) == getattr(terms, field)
                                   for field in ('sender', 'recipient', 'resource', 'turn'))]
                if ('treaty_signed' not in relevant or
                        any(kind in relevant for kind in ('treaty_completed', 'treaty_breached'))):
                    continue
                due = agreement.starts + relevant.count('grant') * terms.interval
            else:
                continue
            yield Commitment(key, 'treaty', terms.recipient, due, terms.resource, terms.sender)

    def balance_ok(self):
        return self.totals() == {resource: amount + self.net_production.get(resource, 0)
                                 for resource, amount in self.initial_resources.items()}

    def restore(self, state, turn, require):
        actors = set(self.resources)
        require(all(set(state[key]) == actors for key in
                    ('resources', 'reports', 'inboxes', 'pending', 'declined')),
                'Контрольная точка акторов: изменился состав участников')
        require(all(set(pool) == set(self.resources[actor])
                    and all(type(amount) is int and amount >= 0 for amount in pool.values())
                    for actor, pool in state['resources'].items()),
                'Контрольная точка акторов: неверные запасы')
        self.turn = turn
        self.resources = state['resources']
        self.reports = state['reports']
        self.inboxes = {actor: [Request(**request) for request in requests]
                        for actor, requests in state['inboxes'].items()}
        self.pending = {actor: {tuple(relation) for relation in relations}
                        for actor, relations in state['pending'].items()}
        self.declined = {actor: {tuple(relation) for relation in relations}
                         for actor, relations in state['declined'].items()}
        self.ultimatum_refused = {actor: {tuple(relation) for relation in relations}
                                  for actor, relations in state.get('ultimatum_refused', {}).items()}
        for actor in actors:
            self.ultimatum_refused.setdefault(actor, set())
        entries = [(due, seq, kind, Request(**request)) for due, seq, kind, request in state['queue']]
        self.messages.restore(entries, state['serial'], turn)
        self.net_production = state['net_production']
        if 'relations' in state:
            self.relations = state['relations']
        for actor, reports in state.get('observations', {}).items():
            require(actor in actors, 'Контрольная точка акторов: неизвестный наблюдатель')
            for evidence in reports:
                request = Request(**evidence)
                require(request.sender == actor and request.recipient in self.public_resources
                        and request.resource in self.public_resources[request.recipient]
                        and type(request.turn) is int and 0 < request.turn < turn
                        and type(request.amount) is int and request.amount >= 0,
                        'Контрольная точка акторов: неверное наблюдение')
                self.observations[actor][(request.recipient, request.resource)] = request
        self.agreements = {
            key: Agreement(**{**entry, 'terms': Request(**entry['terms'])})
            for key, entry in state.get('agreements', {}).items()
        }
        require(all(agreement.status in ('active', 'fulfilled', 'breached', 'terminated')
                    and agreement.terms.sender in actors and agreement.terms.recipient in actors
                    and agreement.terms.resource in self.resources[agreement.terms.recipient]
                    and agreement.terms.resource in self.resources[agreement.terms.sender]
                    and type(agreement.terms.amount) is int and agreement.terms.amount > 0
                    and type(agreement.terms.interval) is int and agreement.terms.interval > 0
                    and type(agreement.remaining) is int and agreement.remaining >= 0
                    and type(agreement.due) is int and agreement.due >= 1
                    and type(agreement.starts) is int and 0 <= agreement.starts <= turn + 1
                    and (agreement.breached_at is None or
                         type(agreement.breached_at) is int and agreement.starts <= agreement.breached_at <= turn)
                    and (not agreement.terms.transit_routes
                         or agreement.starts > 0 and type(agreement.terms.transit_turns) is int
                         and agreement.terms.transit_turns > 0
                         and (agreement.status != 'breached' or agreement.breached_at is not None))
                    for agreement in self.agreements.values()), 'Контрольная точка акторов: неверный договор')
        records = [Project(**entry) for entry in state.get('projects', [])]
        self.projects = {(project.actor, project.action): project for project in records}
        require(len(self.projects) == len(records) and all(
            project.actor in actors and project.resource in self.resources[project.actor]
            and type(project.amount) is int and project.amount > 0
            and type(project.due) is int and project.due > turn
            and any(action.id == project.action and action.kind == 'produce'
                    and action.resource == project.resource and action.amount == project.amount
                    for action in self.actions[project.actor])
            for project in records), 'Контрольная точка акторов: неверный продолжающийся приказ')
        require(all(kind in ('request', 'ultimatum', 'raid', 'grant', 'decline',
                             'treaty_signed', 'treaty_completed', 'treaty_breached', 'treaty_terminated',
                             'observation')
                        and request.sender in actors and request.recipient in actors
                        and (request.resource in self.resources[request.sender]
                             or kind in ('observation', 'raid', 'treaty_terminated'))
                        and (request.resource in self.resources[request.recipient]
                             or kind == 'treaty_terminated')
                        and type(request.amount) is int and request.amount >= (0 if kind == 'observation' else 1)
                        for due, seq, kind, request in self.queue),
                'Контрольная точка акторов: неверная очередь')
        require(self.balance_ok(), 'Контрольная точка акторов: нарушен баланс ресурсов')

    def snapshot(self):
        return {
            'resources': {actor: dict(pool) for actor, pool in self.resources.items()},
            'reports': {actor: list(reports) for actor, reports in self.reports.items()},
            'inboxes': {actor: [asdict(request) for request in requests]
                        for actor, requests in self.inboxes.items()},
            'pending': {actor: [list(relation) for relation in sorted(relations)]
                        for actor, relations in self.pending.items()},
            'declined': {actor: [list(relation) for relation in sorted(relations)]
                         for actor, relations in self.declined.items()},
            **({'ultimatum_refused': {actor: [list(relation) for relation in sorted(relations)]
                                      for actor, relations in self.ultimatum_refused.items() if relations}}
               if any(self.ultimatum_refused.values()) else {}),
            'queue': [[turn, serial, kind, asdict(request)]
                      for turn, serial, kind, request in sorted(self.queue)],
            'serial': self.messages.serial,
            'net_production': dict(self.net_production),
            **({'observations': {actor: [asdict(claim) for _, claim in sorted(claims.items())]
                                 for actor, claims in self.observations.items() if claims}}
               if any(self.observations.values()) else {}),
            **({'relations': {actor: {target: dict(profile) for target, profile in relations.items()}
                               for actor, relations in self.relations.items()}}
               if any(self.relations.values()) else {}),
            **({'agreements': {key: asdict(value) for key, value in self.agreements.items()}}
               if self.agreements else {}),
            **({'projects': [asdict(project) for _, project in sorted(self.projects.items())]} if self.projects else {}),
        }
