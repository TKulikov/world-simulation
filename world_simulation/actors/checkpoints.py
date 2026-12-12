from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.actors.choices import Agreement, Project, Request

if TYPE_CHECKING:
    from world_simulation.actors.council import Council


class CouncilCheckpoint:
    def __init__(self, council: "Council"):
        self.council = council

    def restore(self, state, turn, require):
        council = self.council
        actors = set(council.resources)
        require(all(set(state[key]) == actors for key in
                    ('resources', 'reports', 'inboxes', 'pending', 'declined')),
                'Контрольная точка акторов: изменился состав участников')
        require(all(set(pool) == set(council.resources[actor])
                    and all(type(amount) is int and amount >= 0 for amount in pool.values())
                    for actor, pool in state['resources'].items()),
                'Контрольная точка акторов: неверные запасы')
        council.turn = turn
        council.resources = state['resources']
        council.reports = state['reports']
        council.inboxes = {actor: [Request(**request) for request in requests]
                        for actor, requests in state['inboxes'].items()}
        council.pending = {actor: {tuple(relation) for relation in relations}
                        for actor, relations in state['pending'].items()}
        council.declined = {actor: {tuple(relation) for relation in relations}
                         for actor, relations in state['declined'].items()}
        council.ultimatum_refused = {actor: {tuple(relation) for relation in relations}
                                  for actor, relations in state.get('ultimatum_refused', {}).items()}
        for actor in actors:
            council.ultimatum_refused.setdefault(actor, set())
        entries = [(due, seq, kind, Request(**request)) for due, seq, kind, request in state['queue']]
        council.messages.restore(entries, state['serial'], turn)
        council.net_production = state['net_production']
        if 'relations' in state:
            council.relations = state['relations']
        for actor, reports in state.get('observations', {}).items():
            require(actor in actors, 'Контрольная точка акторов: неизвестный наблюдатель')
            for evidence in reports:
                request = Request(**evidence)
                require(request.sender == actor and request.recipient in council.public_resources
                        and request.resource in council.public_resources[request.recipient]
                        and type(request.turn) is int and 0 < request.turn < turn
                        and type(request.amount) is int and request.amount >= 0,
                        'Контрольная точка акторов: неверное наблюдение')
                council.observations[actor][(request.recipient, request.resource)] = request
        council.agreements = {
            key: Agreement(**{**entry, 'terms': Request(**entry['terms'])})
            for key, entry in state.get('agreements', {}).items()
        }
        require(all(agreement.status in ('active', 'fulfilled', 'breached', 'terminated')
                    and agreement.terms.sender in actors and agreement.terms.recipient in actors
                    and agreement.terms.resource in council.resources[agreement.terms.recipient]
                    and agreement.terms.resource in council.resources[agreement.terms.sender]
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
                    for agreement in council.agreements.values()), 'Контрольная точка акторов: неверный договор')
        records = [Project(**entry) for entry in state.get('projects', [])]
        council.projects = {(project.actor, project.action): project for project in records}
        require(len(council.projects) == len(records) and all(
            project.actor in actors and project.resource in council.resources[project.actor]
            and type(project.amount) is int and project.amount > 0
            and type(project.due) is int and project.due > turn
            and any(action.id == project.action and action.kind == 'produce'
                    and action.resource == project.resource and action.amount == project.amount
                    for action in council.actions[project.actor])
            for project in records), 'Контрольная точка акторов: неверный продолжающийся приказ')
        require(all(kind in ('request', 'ultimatum', 'raid', 'grant', 'decline',
                             'treaty_signed', 'treaty_completed', 'treaty_breached', 'treaty_terminated',
                             'observation')
                        and request.sender in actors and request.recipient in actors
                        and (request.resource in council.resources[request.sender]
                             or kind in ('observation', 'raid', 'treaty_terminated'))
                        and (request.resource in council.resources[request.recipient]
                             or kind == 'treaty_terminated')
                        and type(request.amount) is int and request.amount >= (0 if kind == 'observation' else 1)
                        for due, seq, kind, request in council.queue),
                'Контрольная точка акторов: неверная очередь')
        require(council.balance_ok(), 'Контрольная точка акторов: нарушен баланс ресурсов')

    def snapshot(self):
        council = self.council
        return {
            'resources': {actor: dict(pool) for actor, pool in council.resources.items()},
            'reports': {actor: list(reports) for actor, reports in council.reports.items()},
            'inboxes': {actor: [asdict(request) for request in requests]
                        for actor, requests in council.inboxes.items()},
            'pending': {actor: [list(relation) for relation in sorted(relations)]
                        for actor, relations in council.pending.items()},
            'declined': {actor: [list(relation) for relation in sorted(relations)]
                         for actor, relations in council.declined.items()},
            **({'ultimatum_refused': {actor: [list(relation) for relation in sorted(relations)]
                                      for actor, relations in council.ultimatum_refused.items() if relations}}
               if any(council.ultimatum_refused.values()) else {}),
            'queue': [[turn, serial, kind, asdict(request)]
                      for turn, serial, kind, request in sorted(council.queue)],
            'serial': council.messages.serial,
            'net_production': dict(council.net_production),
            **({'observations': {actor: [asdict(claim) for _, claim in sorted(claims.items())]
                                 for actor, claims in council.observations.items() if claims}}
               if any(council.observations.values()) else {}),
            **({'relations': {actor: {target: dict(profile) for target, profile in relations.items()}
                               for actor, relations in council.relations.items()}}
               if any(council.relations.values()) else {}),
            **({'agreements': {key: asdict(value) for key, value in council.agreements.items()}}
               if council.agreements else {}),
            **({'projects': [asdict(project) for _, project in sorted(council.projects.items())]} if council.projects else {}),
        }
