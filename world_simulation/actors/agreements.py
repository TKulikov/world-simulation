from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.core.dispatcher import Commitment, record_id

if TYPE_CHECKING:
    from world_simulation.actors.council import Council


class Agreements:
    def __init__(self, council: "Council"):
        self.council = council

    def schedule(self, kind, request):
        council = self.council
        council.messages.put(council.turn + 1, kind, request)

    def deliver(self):
        council = self.council
        for _, _, kind, request in council.messages.ready(council.turn):
            recipient = (request.recipient if kind in ('request', 'ultimatum', 'raid', 'treaty_terminated')
                         else request.sender)
            report = {'turn': council.turn, 'kind': kind, 'request': asdict(request)}
            council.reports[recipient].append(report)
            council.note('actor_report', recipient, kind, request=asdict(request))
            if kind in ('request', 'ultimatum'):
                council.inboxes[recipient].append(request)
            elif kind != 'raid':
                relation = (request.recipient, request.resource)
                if (kind in ('decline', 'treaty_completed', 'treaty_breached')
                        or kind == 'grant' and request.deliveries == 1 or kind == 'observation'):
                    council.pending[recipient].discard(relation)
                if kind == 'treaty_terminated':
                    council.pending[recipient].discard((request.sender, request.resource))
                if kind == 'decline':
                    council.declined[recipient].add(relation)
                    if request.ultimatum:
                        council.ultimatum_refused[recipient].add(relation)
                        council.activity.shift(recipient, request.recipient, 'diplomacy', -30)
                        council.activity.shift(request.recipient, recipient, 'diplomacy', -10)
                elif kind == 'grant':
                    council.resources[recipient][request.resource] += request.amount
                elif kind == 'observation':
                    previous = council.observations[recipient].get(relation)
                    if previous is None or previous.turn < request.turn:
                        council.observations[recipient][relation] = request
                elif kind == 'treaty_breached':
                    profile = council.relations[recipient].get(request.recipient, {})
                    score = profile.get('diplomacy')
                    if score is not None:
                        profile['diplomacy'] = max(-100, score - 30)
                elif kind == 'treaty_terminated':
                    profile = council.relations[recipient].get(request.sender, {})
                    score = profile.get('diplomacy')
                    if score is not None:
                        profile['diplomacy'] = max(-100, score - 30)

    def transit_until(self, actor: str, *, known: bool) -> dict[str, int]:
        council = self.council
        rights = council.allegiances.accords.transit(actor, known=known) if council.allegiances is not None else {}
        for agreement in council.agreements.values():
            terms = agreement.terms
            if (terms.sender != actor or council.turn < agreement.starts
                    or agreement.breached_at is not None
                    and agreement.breached_at + int(known) <= council.turn):
                continue
            expires = agreement.starts + terms.transit_turns - 1
            if expires >= council.turn:
                for route in terms.transit_routes:
                    rights[route] = max(rights.get(route, 0), expires)
        return rights

    def service_agreements(self):
        council = self.council
        for key, agreement in sorted(council.agreements.items(), key=lambda entry: (entry[1].due, entry[0])):
            if agreement.status != 'active' or agreement.due > council.turn:
                continue
            terms = agreement.terms
            pool = council.resources[terms.recipient]
            surplus = pool[terms.resource] - council.retained[terms.recipient].get(terms.resource, 0)
            if surplus < terms.amount:
                agreement.status = 'breached'
                agreement.breached_at = council.turn
                self.schedule('treaty_breached', terms)
                council.note('actor_treaty', terms.recipient, 'Не исполнена поставка по договору', treaty=key)
                continue
            pool[terms.resource] -= terms.amount
            self.schedule('grant', terms)
            agreement.remaining -= 1
            if agreement.remaining:
                agreement.due += terms.interval
            else:
                agreement.status = 'fulfilled'
                self.schedule('treaty_completed', terms)
            council.note('actor_treaty', terms.recipient, 'Отправлена поставка по договору',
                      treaty=key, remaining=agreement.remaining, status=agreement.status)

    def commitments(self, actor: str | None = None):
        council = self.council
        for project in council.projects.values():
            if actor is None or actor == project.actor:
                yield Commitment(record_id('project', project.due, project.actor, project.action), 'project',
                                 project.actor, project.due, project.action)
        for key, agreement in council.agreements.items():
            terms = agreement.terms
            if actor is None or actor == terms.recipient:
                if agreement.status != 'active':
                    continue
                due = agreement.due
            elif actor == terms.sender:
                relevant = [report['kind'] for report in council.reports[actor]
                            if all(report['request'].get(field) == getattr(terms, field)
                                   for field in ('sender', 'recipient', 'resource', 'turn'))]
                if ('treaty_signed' not in relevant or
                        any(kind in relevant for kind in ('treaty_completed', 'treaty_breached'))):
                    continue
                due = agreement.starts + relevant.count('grant') * terms.interval
            else:
                continue
            yield Commitment(key, 'treaty', terms.recipient, due, terms.resource, terms.sender)
