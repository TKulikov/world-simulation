"""Доставка донесений, выбор и разрешение дел в календаре торгового движка."""

from dataclasses import asdict

from world_simulation.actors.actions import ActorActions
from world_simulation.actors.agreements import Agreements
from world_simulation.actors.checkpoints import CouncilCheckpoint
from world_simulation.actors.choices import Agreement, Choice, Project, Request, RuleBasedAgent, Station, View
from world_simulation.actors.registry import ActorRegistry
from world_simulation.core.dispatcher import MessageQueue, PlannedOrder, order_id
from world_simulation.politics.allegiances import POLITICAL_ACTIONS


class Council:
    def __init__(self, data, require, integer):
        self.registry = ActorRegistry(self)
        self.activity = ActorActions(self)
        self.diplomacy = Agreements(self)
        self.checkpoints = CouncilCheckpoint(self)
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
        self.handlers = {'produce': self.activity.produce, 'request': self.activity.request,
                         'treaty': self.activity.request, 'ultimatum': self.activity.request,
                         'raid': self.activity.raid, 'observe': self.activity.observe,
                         'terminate': self.activity.terminate}
        self.split_parents = set()
        self.posts = None
        self.energy = None
        self.effects = None
        self.covert = None
        self.infrastructure = None
        self.units = None
        self.survey = None
        self.domain = None
        self.domains = {}
        self.allegiances = None
        self.territory = {}
        self.incidents = {}

        require(isinstance(data, dict), 'actors: ожидается объект с именованными записями')
        for actor, record in data.items():
            self.registry.add_actor(actor, record)
        for actor in self.resources:
            self.registry.validate_actor(actor)
        self.initial_resources = self.totals()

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

    def attach_allegiances(self, allegiances):
        self.allegiances = allegiances
        for kind in POLITICAL_ACTIONS:
            self.handlers[kind] = allegiances.apply

    def attach_effects(self, effects):
        self.effects = effects
        self.handlers['effect'] = effects.apply_action

    def attach_covert(self, covert):
        self.covert = covert
        self.handlers['covert'] = covert.apply_action

    def attach_infrastructure(self, infrastructure):
        self.infrastructure = infrastructure
        self.handlers['infrastructure'] = infrastructure.apply_action

    def actor_view(self, actor):
        actions = self.actions[actor]
        if domain := self.domains.get(actor):
            actions += domain.actions()
        limits = ({action.id: self.allegiances.unavailable(actor, action)
                   for action in actions if action.kind in POLITICAL_ACTIONS or action.kind == 'raid'}
                  if self.allegiances is not None else {})
        if self.effects is not None:
            for action in actions:
                if action.kind == 'effect':
                    limits[action.id] = self.effects.unavailable(actor, action)
        if self.covert is not None:
            for action in actions:
                if action.kind == 'covert':
                    limits[action.id] = self.covert.unavailable(actor, action)
        if self.infrastructure is not None:
            for action in actions:
                if action.kind == 'infrastructure':
                    limits[action.id] = self.infrastructure.unavailable(actor, action)
        return View(actor, self.turn, dict(self.resources[actor]), self.goals[actor],
                    actions, () if actor in self.split_parents else tuple(self.inboxes[actor]),
                    frozenset(self.pending[actor]),
                    frozenset(self.declined[actor]), dict(self.retained[actor]),
                    tuple(project for project in self.projects.values() if project.actor == actor),
                    {target: dict(profile) for target, profile in self.relations[actor].items()},
                    dict(self.observations[actor]),
                    self.posts.rotatable_posts(actor) if self.posts is not None else frozenset(),
                    dict(self.incidents[actor]),
                    self.energy.accessible_sources(actor) if self.energy is not None else {},
                    self.units.known_moves(actor) if self.units is not None else frozenset(),
                    frozenset(Station(key, form.node) for key, form in self.units.forms.items()
                              if key in self.units.units and form.owner == actor and form.troops
                              and key not in self.units.retreats.active
                              and self.units.units[key].target is None) if self.units is not None else frozenset(),
                    self.survey.available(actor) if self.survey is not None else frozenset(),
                    frozenset((terms.recipient if terms.sender == actor else terms.sender, terms.resource)
                              for agreement in self.agreements.values() if agreement.status == 'active'
                              for terms in (agreement.terms,)
                              if actor in (terms.sender, terms.recipient)),
                    frozenset(self.ultimatum_refused[actor]),
                    limits)

    def choose(self, actor):
        view = self.actor_view(actor)
        choice, choices = RuleBasedAgent().decide(view)
        goal = next((goal for goal in view.goals if goal.id == choice.goal), None)
        review = min(goal.deadline + 1, self.turn + goal.review_every) if goal else self.turn + 1
        self.note('actor_decision', actor, choice.reason, selected=asdict(choice),
                  order_id=order_id(self.turn, 'actor', actor),
                  considered=[asdict(candidate) for candidate in choices], review=review)
        return choice

    def advance(self, turn, note):
        self.turn, self.note = turn, note
        self.diplomacy.deliver()
        for key, project in sorted(self.projects.items()):
            if project.due <= turn:
                self.activity.finish_project(project)
                del self.projects[key]
        self.diplomacy.service_agreements()
        if not self.balance_ok():
            raise RuntimeError('Нарушен баланс ресурсов акторов')

    def plan_orders(self) -> list[PlannedOrder[Choice]]:
        orders = []
        for actor in sorted(self.resources):
            choice = self.choose(actor)
            orders.append(PlannedOrder(order_id(self.turn, 'actor', actor), actor, actor,
                                       choice, choice.kind != 'wait'))
        return orders

    def balance_ok(self):
        return self.totals() == {resource: amount + self.net_production.get(resource, 0)
                                 for resource, amount in self.initial_resources.items()}

    def split(self, parent, successors, structural=False):
        return self.registry.split(parent, successors, structural)

    def cancel_projects(self, actor, note):
        return self.activity.cancel_projects(actor, note)

    def execute(self, actor: str, choice: Choice) -> bool:
        return self.activity.execute(actor, choice)

    def transit_until(self, actor: str, *, known: bool) -> dict[str, int]:
        return self.diplomacy.transit_until(actor, known=known)

    def commitments(self, actor: str | None = None):
        return self.diplomacy.commitments(actor)

    def restore(self, state, turn, require):
        return self.checkpoints.restore(state, turn, require)

    def snapshot(self):
        return self.checkpoints.snapshot()

    def schedule(self, kind, request):
        return self.diplomacy.schedule(kind, request)
