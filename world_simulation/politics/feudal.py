"""Договоры военной службы и передача местного управления."""

from dataclasses import asdict, dataclass

from world_simulation.core.dispatcher import record_id
from world_simulation.core.model import integer, require


SERVICE_ACTIONS = ('offer_service', 'accept_service', 'decline_service', 'end_service')
COALITION_ACTIONS = ('join_coalition', 'leave_coalition')
CONTROL_ACTIONS = ('cede_control', 'assume_control')
FEUDAL_ACTIONS = SERVICE_ACTIONS + COALITION_ACTIONS + CONTROL_ACTIONS


@dataclass(frozen=True)
class ServiceTerms:
    proposer: str
    patron: str
    vassal: str
    unit: str
    duration: int
    price: dict[str, int]
    concession: str | None = None
    counter_to: str | None = None
    demand: bool = False


@dataclass
class ServiceDecision:
    offered: int
    answer: str | None = None
    answered: int | None = None
    ended: int | None = None


class Feudal:
    def __init__(self, allegiances, data):
        self.allegiances = allegiances
        self.sim = allegiances.sim
        self.terms = {}
        self.decisions = {}
        self.coalitions = data.get('political_coalitions', {})
        self.memberships = {}
        self.controllers = {}
        self.depots = {}
        self.node_regions = {}
        self.contests = {}
        self.initial_controllers = {}
        jurisdictions = data.get('political_jurisdictions', {})
        terms = data.get('service_terms', {})
        require(isinstance(jurisdictions, dict) and isinstance(terms, dict)
                and isinstance(self.coalitions, dict)
                and (not (jurisdictions or terms or self.coalitions) or allegiances.regions),
                'Условия службы и местная власть требуют политического региона')
        for key, entry in self.coalitions.items():
            require(isinstance(entry, dict) and entry.keys() == {'founder', 'members', 'purpose'}
                    and isinstance(entry['founder'], str)
                    and entry['founder'] in allegiances.by_actor
                    and isinstance(entry['members'], list)
                    and all(isinstance(member, str) and member in allegiances.participants(
                        allegiances.by_actor[entry['founder']]) for member in entry['members'])
                    and len(set(entry['members'])) == len(entry['members']) >= 2
                    and entry['founder'] in entry['members']
                    and isinstance(entry['purpose'], str) and entry['purpose'].strip(),
                    f'{key}: некорректный состав или цель коалиции')
        for node, entry in jurisdictions.items():
            require(isinstance(entry, dict) and {'controller', 'depots'} <= entry.keys()
                    <= {'controller', 'depots', 'contest'},
                    f'{node}: некорректное описание местной власти')
            owner, depots = entry['controller'], entry['depots']
            region = allegiances.by_actor.get(owner) if isinstance(owner, str) else None
            places = self.sim.map['places'] if self.sim.map else {}
            require(region is not None and node in allegiances.regions[region]['nodes']
                    and (not places or places[node].get('owner') == owner)
                    and isinstance(depots, list) and all(isinstance(key, str) and key in self.sim.depots
                        and self.sim.depots[key].node == node and self.sim.depots[key].owner == owner
                        for key in depots) and len(set(depots)) == len(depots),
                    f'{node}: некорректный владелец узла или складов')
            self.controllers[node] = owner
            self.depots[node] = tuple(depots)
            self.node_regions[node] = region
            if 'contest' in entry:
                objective = entry['contest']
                require(isinstance(objective, str) and self.sim.contacts is not None,
                        f'{node}: требуется название местного спора за управление')
                sides = {frozenset(contact.sides) for contact in self.sim.contacts.events
                         if contact.node == node and contact.objective == objective}
                require(len(sides) == 1 and all(len(pair) == 2 and owner in pair
                        and all(allegiances.by_actor.get(side) == region for side in pair) for pair in sides),
                        f'{node}: у спора за управление должны быть две местные стороны')
                self.contests[node] = objective, sides.pop()
        self.initial_controllers = dict(self.controllers)
        for key, row in terms.items():
            require(isinstance(row, dict) and {'proposer', 'patron', 'vassal', 'unit', 'duration', 'price'}
                    <= row.keys() <= set(ServiceTerms.__dataclass_fields__),
                    f'{key}: неверные ключи условий службы')
            term = ServiceTerms(**row)
            require(all(isinstance(value, str) for value in (term.proposer, term.patron, term.vassal, term.unit))
                    and term.proposer in (term.patron, term.vassal)
                    and isinstance(term.demand, bool)
                    and (term.counter_to is None or isinstance(term.counter_to, str))
                    and allegiances.permitted(term.vassal, term.unit, term.patron)
                    and integer(term.duration, 1) and isinstance(term.price, dict)
                    and all(integer(amount, 1)
                            and resource in self.sim.council.resources[term.patron]
                            and resource in self.sim.council.resources[term.vassal]
                            for resource, amount in term.price.items())
                    and (term.concession is None or isinstance(term.concession, str)
                         and self.can_cede(term.patron, term.vassal, term.concession)),
                    f'{key}: неверные участники, срок, плата или уступка')
            self.terms[key] = term
        for key, term in self.terms.items():
            if term.counter_to is None:
                continue
            parent = self.terms.get(term.counter_to)
            require(parent is not None and parent.counter_to is None and parent.proposer != term.proposer
                    and {parent.patron, parent.vassal} == {term.patron, term.vassal},
                    f'{key}: встречные условия требуют исходное предложение другой стороны')

    @property
    def enabled(self):
        return bool(self.terms or self.controllers or self.coalitions)

    def can_cede(self, owner, target, node):
        region = self.node_regions.get(node)
        return (region is not None and owner != target
                and self.allegiances.by_actor.get(owner) == self.allegiances.by_actor.get(target) == region
                and (not self.depots[node] or target in self.sim.wallets))

    def permitted(self, actor, action):
        if action.kind in COALITION_ACTIONS:
            return action.target is None and actor in self.coalitions.get(action.resource, {}).get('members', ())
        if action.kind == 'cede_control':
            return self.can_cede(actor, action.target, action.resource)
        if action.kind == 'assume_control':
            contest = self.contests.get(action.resource)
            return (contest is not None and self.can_cede(action.target, actor, action.resource)
                    and contest[1] == {actor, action.target})
        term = self.terms.get(action.resource)
        if term is None or action.target is not None:
            return False
        if action.kind == 'end_service':
            return actor in (term.patron, term.vassal)
        return actor == term.proposer if action.kind == 'offer_service' else (
            actor in (term.patron, term.vassal) and actor != term.proposer)

    def expires(self, key, decision):
        return decision.answered + self.terms[key].duration

    def active_service(self, unit):
        for key, row in self.decisions.items():
            term = self.terms[key]
            if term.unit == unit and self.service_in_force(key, row):
                return term
        return None

    def service_in_force(self, key, decision):
        return (decision is not None and decision.answer == 'accepted'
                and decision.ended is None and self.sim.turn < self.expires(key, decision))

    def control_problem(self, owner, target, node, viewer=None):
        if self.controllers[node] != owner:
            return 'власть над узлом принадлежит другой стороне'
        if viewer in (None, target) and not any(form.owner == target and form.node == node
                   and self.sim.units.units[key].target is None and self.sim.units.units[key].readiness > 0
                   for key, form in self.sim.units.forms.items() if key in self.sim.units.units):
            return 'у принимающей стороны нет готового формирования в узле'
        return None

    def contest_problem(self, actor, node):
        objective, _ = self.contests[node]
        for record in reversed(self.sim.journal):
            if record['turn'] >= self.sim.turn:
                continue
            for entry in reversed(record['entries']):
                if entry['kind'] == 'political_control' and entry['node'] == node:
                    return 'нужен исход спора после последней смены управления'
                if entry['subject'] == node and entry.get('objective') == objective:
                    if entry['kind'] == 'contact_pending':
                        return 'исход спора ещё неизвестен'
                    if entry['kind'] == 'contact':
                        return (None if entry.get('winner') == actor else
                                'последний исход спора не даёт права принять управление')
        return 'нет полученного исхода спора за узел'

    def agreement_problem(self, term, viewer):
        council = self.sim.council
        if viewer in (None, term.patron) and any(
            council.resources[term.patron][resource] - council.retained[term.patron].get(resource, 0) < amount
            for resource, amount in term.price.items()
        ):
            return 'покровитель не может выделить оговорённую плату'
        if not self.allegiances.permitted(term.vassal, term.unit, term.patron):
            return 'вассал утратил право распоряжаться формированием'
        if viewer in (None, term.vassal) and (
            term.unit in self.allegiances.pledges or self.active_service(term.unit)
        ):
            return 'формирование уже связано обязательством'
        if term.concession is not None:
            return self.control_problem(term.patron, term.vassal, term.concession, viewer)
        return None

    def unavailable(self, actor, action):
        if not self.permitted(actor, action):
            return 'нет полномочий на эти условия службы или передачу узла'
        if action.kind == 'cede_control':
            return self.control_problem(actor, action.target, action.resource, actor)
        if action.kind == 'assume_control':
            return (self.control_problem(action.target, actor, action.resource, actor)
                    or self.contest_problem(actor, action.resource))
        if action.kind in COALITION_ACTIONS:
            coalition = self.coalitions[action.resource]
            members = self.memberships.get(action.resource, {})
            if action.kind == 'leave_coalition':
                return None if actor in members else 'актор не состоит в коалиции'
            if actor in members:
                return 'актор уже состоит в коалиции'
            if actor != coalition['founder'] and not any(
                joined < self.sim.turn and member != actor for member, joined in members.items()
            ):
                return 'нет полученного приглашения в действующую коалицию'
            return None
        key = action.resource
        term = self.terms[key]
        decision = self.decisions.get(key)
        if action.kind == 'end_service':
            if not self.service_in_force(key, decision):
                return 'служба по этим условиям не действует'
            if decision.answered >= self.sim.turn:
                return 'подтверждение службы ещё не получено'
            return None
        if action.kind == 'offer_service':
            if decision is not None and decision.answer is None:
                return 'предложение уже ожидает ответа'
            if self.service_in_force(key, decision):
                return 'служба по этим условиям уже действует'
            if term.counter_to is not None:
                parent = self.decisions.get(term.counter_to)
                if parent is None or parent.answer is not None or parent.offered >= self.sim.turn:
                    return 'нет полученного предложения для встречных условий'
            return self.agreement_problem(term, actor)
        if decision is None or decision.answer is not None or decision.offered >= self.sim.turn:
            return 'нет полученного предложения о службе'
        if action.kind == 'accept_service':
            return self.agreement_problem(term, actor)
        return None

    def transfer(self, owner, target, node, *, disputed=False):
        self.controllers[node] = target
        if self.sim.map is not None:
            self.sim.map['places'][node]['owner'] = target
        for key in self.depots[node]:
            self.sim.depots[key].owner = target
        self.sim.note('political_control', target if disputed else owner,
                      'Управление принято по исходу спора' if disputed else 'Передано управление узлом',
                      target=target, node=node, region=self.node_regions[node],
                      **({'previous_owner': owner} if disputed else {}))

    def apply(self, actor, action):
        if self.unavailable(actor, action) is not None:
            return False
        if action.kind in CONTROL_ACTIONS:
            disputed = action.kind == 'assume_control'
            owner, target = (action.target, actor) if disputed else (actor, action.target)
            if self.control_problem(owner, target, action.resource) is not None:
                return False
            if disputed and any(entry['kind'] == 'political_control' and entry['node'] == action.resource
                                 for entry in self.sim.current):
                return False
            self.transfer(owner, target, action.resource, disputed=disputed)
            return True
        if action.kind in COALITION_ACTIONS:
            members = self.memberships.setdefault(action.resource, {})
            if action.kind == 'join_coalition':
                members[actor] = self.sim.turn
                message = 'Актор вступил в коалицию'
            else:
                del members[actor]
                message = 'Актор покинул коалицию'
            self.sim.note('political_coalition', actor, message, coalition=action.resource)
            return True
        key = action.resource
        term = self.terms[key]
        target = term.patron if actor == term.vassal else term.vassal
        if action.kind == 'offer_service':
            self.decisions[key] = ServiceDecision(self.sim.turn)
            if term.counter_to is not None:
                parent = self.decisions[term.counter_to]
                parent.answer = 'countered'
                parent.answered = self.sim.turn
                text = 'Выдвинуты встречные условия службы'
            else:
                text = 'Предъявлено требование об условиях службы' if term.demand else 'Предложены условия службы'
        elif action.kind == 'end_service':
            self.decisions[key].ended = self.sim.turn
            relations = self.sim.council.relations[target].get(actor, {})
            if 'diplomacy' in relations:
                relations['diplomacy'] = max(-100, relations['diplomacy'] - 30)
            text = 'Служба прекращена досрочно'
        elif action.kind == 'accept_service':
            if self.agreement_problem(term, None) is not None:
                return False
            self.decisions[key].answer = 'accepted'
            self.decisions[key].answered = self.sim.turn
            pools = self.sim.council.resources
            for resource, amount in term.price.items():
                pools[term.patron][resource] -= amount
                pools[term.vassal][resource] += amount
            if term.concession is not None:
                self.transfer(term.patron, term.vassal, term.concession)
            text = 'Условия службы приняты'
        else:
            self.decisions[key].answer = 'declined'
            self.decisions[key].answered = self.sim.turn
            text = 'В службе отказано'
        self.sim.note('political_service', actor, text, target=target, terms=key)
        return True

    def visible(self, actor):
        result = {}
        for key, term in self.terms.items():
            if actor not in (term.patron, term.vassal):
                continue
            result[key] = asdict(term)
            if term.counter_to is None:
                del result[key]['counter_to']
            if not term.demand:
                del result[key]['demand']
            decision = self.decisions.get(key)
            if decision is not None and (actor == term.proposer or decision.offered < self.sim.turn):
                result[key]['offered'] = decision.offered
                if decision.answer is not None and (actor != term.proposer or decision.answered < self.sim.turn):
                    result[key]['answer'] = decision.answer
                    if decision.answer == 'accepted':
                        result[key]['expires'] = self.expires(key, decision)
                        if decision.ended is not None and decision.ended < self.sim.turn:
                            result[key]['ended'] = decision.ended
        return result

    def known_nodes(self, actor):
        if not self.controllers:
            return {}
        sim = self.sim
        previous = next((row for row in reversed(sim.journal[-2:]) if row['turn'] < sim.turn), None)
        controllers = previous['state']['allegiances']['feudal']['controllers'] if previous else self.initial_controllers
        return {node: self.controllers[node] if actor == self.controllers[node] else owner
                for node, owner in controllers.items()
                if actor in self.allegiances.participants(self.node_regions[node])}

    def visible_coalitions(self, actor):
        sim = self.sim
        previous = next((row for row in reversed(sim.journal[-2:]) if row['turn'] < sim.turn), None)
        known = previous['state'].get('allegiances', {}).get('feudal', {}).get('memberships', {}) if previous else {}
        visible = {}
        for key, coalition in self.coalitions.items():
            if actor not in coalition['members']:
                continue
            members = dict(known.get(key, {}))
            members.pop(actor, None)
            if actor in self.memberships.get(key, {}):
                members[actor] = self.memberships[key][actor]
            visible[key] = {'founder': coalition['founder'], 'purpose': coalition['purpose'], 'joined': members}
        return visible

    def evidence(self, actor, entry, observed):
        if entry['kind'] == 'political_service' and entry['target'] == actor:
            details = {'terms': entry['terms']}
        elif entry['kind'] == 'political_coalition' and actor != entry['subject'] and (
            actor in self.coalitions[entry['coalition']]['members']
        ):
            details = {'coalition': entry['coalition']}
        elif entry['kind'] == 'political_control' and actor != entry['subject'] and (
            actor in self.allegiances.participants(entry['region'])
        ):
            details = {'node': entry['node'], 'target': entry['target'], 'region': entry['region']}
        elif entry['kind'] in ('contact', 'contact_pending') and (
            (contest := self.contests.get(entry['subject'])) is not None
            and entry.get('objective') == contest[0] and actor in contest[1]
        ):
            details = {'node': entry['subject'], 'objective': contest[0]}
            if entry.get('winner') is not None:
                details['winner'] = entry['winner']
        else:
            return None
        return {'id': record_id(entry['kind'], entry['subject'], *details.values(), observed),
                'turn': observed + 1, 'observed': observed,
                'source': entry['subject'], 'text': entry['text'], **details}

    def snapshot(self):
        return {'controllers': dict(self.controllers),
                'decisions': {key: {field: value for field, value in asdict(row).items()
                                    if field != 'ended' or value is not None}
                              for key, row in self.decisions.items()},
                **({'memberships': {key: dict(members) for key, members in self.memberships.items()}}
                   if self.memberships else {})}

    def restore(self, state):
        require(isinstance(state, dict) and {'controllers', 'decisions'} <= state.keys()
                <= {'controllers', 'decisions', 'memberships'}
                and isinstance(state['controllers'], dict) and state['controllers'].keys() == self.controllers.keys()
                and isinstance(state['decisions'], dict) and isinstance(state.get('memberships', {}), dict),
                'Некорректный реестр службы и местной власти')
        for key, members in state.get('memberships', {}).items():
            require(key in self.coalitions and isinstance(members, dict) and all(
                actor in self.coalitions[key]['members'] and integer(joined, 1) and joined <= self.sim.turn
                for actor, joined in members.items()
            ), 'Некорректный состав коалиции')
        self.memberships = {key: dict(members) for key, members in state.get('memberships', {}).items()}
        for node, owner in state['controllers'].items():
            require(isinstance(owner, str) and self.allegiances.by_actor.get(owner) == self.node_regions[node]
                    and all(self.sim.depots[key].owner == owner for key in self.depots[node]),
                    'Некорректный владелец узла или его склада')
            if self.sim.map is not None:
                self.sim.map['places'][node]['owner'] = owner
        self.controllers = dict(state['controllers'])
        for key, row in state['decisions'].items():
            require(key in self.terms and isinstance(row, dict)
                    and {'offered', 'answer', 'answered'} <= row.keys() <= ServiceDecision.__dataclass_fields__.keys()
                    and integer(row['offered'], 1) and row['offered'] <= self.sim.turn
                    and (row['answer'] is None and row['answered'] is None
                         or row['answer'] in ('accepted', 'declined', 'countered')
                         and integer(row['answered'], row['offered'] + 1) and row['answered'] <= self.sim.turn)
                    and ('ended' not in row or row['answer'] == 'accepted'
                         and integer(row['ended'], row['answered'] + 1)
                         and row['ended'] <= self.sim.turn and row['ended'] < row['answered'] + self.terms[key].duration),
                    'Некорректное решение об условиях службы')
            self.decisions[key] = ServiceDecision(**row)
