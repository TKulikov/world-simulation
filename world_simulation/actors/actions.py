from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.actors.choices import Agreement, Choice, Project, Request, unavailable

if TYPE_CHECKING:
    from world_simulation.actors.council import Council


class ActorActions:
    def __init__(self, council: "Council"):
        self.council = council

    def produce(self, actor, action):
        council = self.council
        project = Project(actor, action.id, action.resource, action.amount, council.turn + action.duration - 1)
        if project.due == council.turn:
            self.finish_project(project)
        else:
            council.projects[(actor, action.id)] = project

    def finish_project(self, project: Project):
        council = self.council
        council.resources[project.actor][project.resource] += project.amount
        council.net_production[project.resource] = council.net_production.get(project.resource, 0) + project.amount
        council.note('actor_project_finished', project.actor, 'Завершено исполнение приказа', **asdict(project))

    def request(self, actor, action):
        council = self.council
        council.pending[actor].add((action.target, action.resource))
        council.diplomacy.schedule('ultimatum' if action.kind == 'ultimatum' else 'request',
                      Request(actor, action.target, action.resource, action.amount, council.turn,
                              action.deliveries, action.interval,
                              action.transit_routes, action.transit_turns,
                              ultimatum=action.kind == 'ultimatum'))

    def shift(self, judge, subject, channel, delta):
        council = self.council
        profile = council.relations[judge].setdefault(subject, {})
        score = profile.get(channel)
        profile[channel] = max(-100, min(100, (score if score is not None else 0) + delta))

    def raid(self, actor, action):
        council = self.council
        if council.territory and council.territory.get(action.station.node, {}).get('owner') != action.target:
            return False
        pool = council.resources[action.target]
        drained = min(action.amount, pool[action.resource])
        if drained <= 0:
            return False
        pool[action.resource] -= drained
        own = council.resources[actor]
        if action.resource in own:
            own[action.resource] += drained
        else:
            council.net_production[action.resource] = council.net_production.get(action.resource, 0) - drained
        self.shift(action.target, actor, 'diplomacy', -20)
        council.diplomacy.schedule('raid', Request(actor, action.target, action.resource, drained, council.turn))
        if council.allegiances is not None:
            council.allegiances.accords.hostility(actor, action.target)
            council.allegiances.devastation.record_raid(actor, action)
        council.note('actor_raid', actor, 'Налёт на чужие запасы', target=action.target,
                  resource=action.resource, amount=drained)
        return True

    def terminate(self, actor, action):
        council = self.council
        ended = False
        for key, agreement in sorted(council.agreements.items()):
            terms = agreement.terms
            if (agreement.status != 'active' or terms.resource != action.resource
                    or {terms.sender, terms.recipient} != {actor, action.target}):
                continue
            agreement.status = 'terminated'
            agreement.breached_at = council.turn
            other = terms.recipient if terms.sender == actor else terms.sender
            council.diplomacy.schedule('treaty_terminated', Request(actor, other, terms.resource, terms.amount, council.turn))
            council.note('actor_treaty', actor, 'Договор разорван', treaty=key, terminated=other)
            ended = True
        return ended

    def observe(self, actor, action):
        council = self.council
        council.pending[actor].add((action.target, action.resource))
        amount = council.resources[action.target][action.resource]
        council.diplomacy.schedule('observation', Request(actor, action.target, action.resource, amount, council.turn))

    def cancel_projects(self, actor, note):
        council = self.council
        for key in sorted(council.projects):
            if key[0] == actor:
                project = council.projects.pop(key)
                note('actor_project_cancelled', actor, 'Приказ отменён при расколе', **asdict(project))

    def hollow(self, actor):
        council = self.council
        council.split_parents.add(actor)
        council.goals[actor] = ()
        council.actions[actor] = ()
        council.retained[actor] = {}
        council.resources[actor] = {key: 0 for key in council.resources[actor]}

    def execute(self, actor: str, choice: Choice) -> bool:
        council = self.council
        action = choice.action
        request = choice.request
        if action is not None:
            pool = council.resources[actor]
            problem = unavailable(council.actor_view(actor), action)
            if problem is not None:
                council.note('actor_blocked', actor, problem, action=action.id)
                return False
            handler = council.handlers.get(action.kind)
            if handler is None or handler(actor, action) is False:
                council.note('actor_blocked', actor, 'Действие больше недоступно', action=action.id)
                return False
            for source, amount in action.mana.items():
                council.energy.spend_source(source, amount)
                council.note(council.energy.spend_event, actor, council.energy.spend_text,
                             source=source, amount=amount)
            for key, cost in action.cost.items():
                pool[key] -= cost
                council.net_production[key] = council.net_production.get(key, 0) - cost
        elif request is not None:
            pool = council.resources[actor]
            surplus = pool[request.resource] - council.retained[actor].get(request.resource, 0)
            accepted = choice.kind == 'grant' and surplus >= request.amount
            council.inboxes[actor].remove(request)
            if accepted and request.deliveries > 1:
                key = f'treaty:{council.messages.serial + 1}'
                council.agreements[key] = Agreement(request, council.turn + 1, request.deliveries, starts=council.turn + 1)
                council.diplomacy.schedule('treaty_signed', request)
                council.note('actor_treaty', actor, 'Согласован договор поставки', treaty=key, terms=asdict(request))
            elif accepted:
                pool[request.resource] -= request.amount
                council.diplomacy.schedule('grant', request)
            else:
                council.diplomacy.schedule('decline', request)
        else:
            return False
        council.note('actor_action', actor, choice.kind, choice=asdict(choice))
        return True
