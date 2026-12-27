from typing import TYPE_CHECKING

from world_simulation.politics.terms import COALITION_ACTIONS

if TYPE_CHECKING:
    from world_simulation.politics.feudal import Feudal


class ServiceRules:
    def __init__(self, feudal: "Feudal"):
        self.feudal = feudal

    def can_cede(self, owner, target, node):
        feudal = self.feudal
        if node in feudal.cross_region_nodes:
            return (owner != target and node in feudal.controllers
                    and (not feudal.depots[node] or target in feudal.sim.wallets))
        region = feudal.node_regions.get(node)
        return (region is not None and owner != target
                and feudal.allegiances.by_actor.get(owner) == feudal.allegiances.by_actor.get(target) == region
                and (not feudal.depots[node] or target in feudal.sim.wallets))

    def permitted(self, actor, action):
        feudal = self.feudal
        if action.kind in COALITION_ACTIONS:
            return action.target is None and actor in feudal.coalitions.get(action.resource, {}).get('members', ())
        if action.kind == 'cede_control':
            return self.can_cede(actor, action.target, action.resource)
        if action.kind == 'assume_control':
            contest = feudal.contests.get(action.resource)
            return (contest is not None and self.can_cede(action.target, actor, action.resource)
                    and contest[1] == {actor, action.target})
        term = feudal.terms.get(action.resource)
        if term is None or action.target is not None:
            return False
        if action.kind == 'end_service':
            return actor in (term.patron, term.vassal)
        return actor == term.proposer if action.kind == 'offer_service' else (
            actor in (term.patron, term.vassal) and actor != term.proposer)

    def control_problem(self, owner, target, node, viewer=None):
        feudal = self.feudal
        if feudal.controllers[node] != owner:
            return 'власть над узлом принадлежит другой стороне'
        if viewer in (None, target) and not any(form.owner == target and form.node == node
                   and feudal.sim.units.units[key].target is None and feudal.sim.units.units[key].readiness > 0
                   for key, form in feudal.sim.units.forms.items() if key in feudal.sim.units.units):
            return 'у принимающей стороны нет готового формирования в узле'
        return None

    def contest_problem(self, actor, node):
        feudal = self.feudal
        objective, _ = feudal.contests[node]
        for record in reversed(feudal.sim.journal):
            if record['turn'] >= feudal.sim.turn:
                continue
            for entry in reversed(record['entries']):
                if entry['kind'] == 'political_control' and entry['node'] == node:
                    return 'нужен исход спора после последней смены управления'
                if entry['subject'] == node and entry.get('objective') == objective:
                    if entry['kind'] == 'contact_pending':
                        return 'исход спора ещё неизвестен'
                    if entry['kind'] == 'contact_cancelled':
                        return 'столкновение прекращено без решения об управлении'
                    if entry['kind'] == 'contact':
                        return (None if entry.get('winner') == actor else
                                'последний исход спора не даёт права принять управление')
        return 'нет полученного исхода спора за узел'

    def agreement_problem(self, term, viewer):
        feudal = self.feudal
        council = feudal.sim.council
        if viewer in (None, term.patron) and any(
            council.resources[term.patron][resource] - council.retained[term.patron].get(resource, 0) < amount
            for resource, amount in term.price.items()
        ):
            return 'покровитель не может выделить оговорённую плату'
        if not feudal.unit_mandate_ok(feudal.key_of(term), term):
            return 'вассал утратил право распоряжаться формированием'
        if viewer in (None, term.vassal) and (
            term.unit in feudal.allegiances.pledges or feudal.active_service(term.unit)
        ):
            return 'формирование уже связано обязательством'
        if term.concession is not None:
            return self.control_problem(term.patron, term.vassal, term.concession, viewer)
        return None

    def unavailable(self, actor, action):
        feudal = self.feudal
        if not self.permitted(actor, action):
            return 'нет полномочий на эти условия службы или передачу узла'
        if action.kind == 'cede_control':
            return self.control_problem(actor, action.target, action.resource, actor)
        if action.kind == 'assume_control':
            return (self.control_problem(action.target, actor, action.resource, actor)
                    or self.contest_problem(actor, action.resource))
        if action.kind in COALITION_ACTIONS:
            coalition = feudal.coalitions[action.resource]
            members = feudal.memberships.get(action.resource, {})
            if action.kind == 'leave_coalition':
                return None if actor in members else 'актор не состоит в коалиции'
            if actor in members:
                return 'актор уже состоит в коалиции'
            if actor != coalition['founder'] and not any(
                joined < feudal.sim.turn and member != actor for member, joined in members.items()
            ):
                return 'нет полученного приглашения в действующую коалицию'
            return None
        key = action.resource
        term = feudal.terms[key]
        decision = feudal.decisions.get(key)
        if action.kind == 'end_service':
            if not feudal.service_in_force(key, decision):
                return 'служба по этим условиям не действует'
            if decision.answered >= feudal.sim.turn:
                return 'подтверждение службы ещё не получено'
            return None
        if action.kind == 'offer_service':
            if decision is not None and decision.answer is None:
                return 'предложение уже ожидает ответа'
            if feudal.service_in_force(key, decision):
                return 'служба по этим условиям уже действует'
            if term.counter_to is not None:
                parent = feudal.decisions.get(term.counter_to)
                if parent is None or parent.answer is not None or parent.offered >= feudal.sim.turn:
                    return 'нет полученного предложения для встречных условий'
            return self.agreement_problem(term, actor)
        if decision is None or decision.answer is not None or decision.offered >= feudal.sim.turn:
            return 'нет полученного предложения о службе'
        if action.kind == 'accept_service':
            return self.agreement_problem(term, actor)
        return None
