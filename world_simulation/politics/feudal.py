"""Договоры военной службы и передача местного управления."""

from dataclasses import asdict

from world_simulation.core.model import integer, require
from world_simulation.politics.service_reports import ServiceReports
from world_simulation.politics.service_rules import ServiceRules
from world_simulation.politics.terms import (
    COALITION_ACTIONS, CONTROL_ACTIONS, ServiceTerms, ServiceDecision,
)


EXTRA_FIELDS = frozenset({'tribute', 'exit_penalty', 'exit_channel', 'cross_region'})
RELATION_CHANNELS = frozenset({'diplomacy', 'economy', 'military', 'ideology', 'religion', 'technology', 'intelligence'})


class Feudal:
    def __init__(self, allegiances, data):
        self.rules = ServiceRules(self)
        self.reports = ServiceReports(self)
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
        contracts = data.get('allegiance_contracts', {})
        require(isinstance(jurisdictions, dict) and isinstance(terms, dict) and isinstance(contracts, dict)
                and not (set(terms) & set(contracts)) and isinstance(self.coalitions, dict)
                and (not (jurisdictions or terms or contracts or self.coalitions) or allegiances.regions
                     or not (jurisdictions or self.coalitions)
                     and all(isinstance(row, dict) and row.get('cross_region') is True for row in contracts.values())),
                'Условия службы и местная власть требуют политического региона или флага cross_region')
        self.extra_terms = {key: {k: v for k, v in row.items() if k in EXTRA_FIELDS}
                            for key, row in contracts.items() if isinstance(row, dict)}
        all_terms = {**terms, **contracts}
        self.cross_region_nodes = set()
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
            cross_node = isinstance(entry, dict) and entry.get('cross_region') is True
            allowed_keys = {'controller', 'depots', 'contest', 'cross_region'} if cross_node else {'controller', 'depots', 'contest'}
            require(isinstance(entry, dict) and {'controller', 'depots'} <= entry.keys() <= allowed_keys,
                    f'{node}: некорректное описание местной власти')
            owner, depots = entry['controller'], entry['depots']
            places = self.sim.map['places'] if self.sim.map else {}
            if cross_node:
                region = next((r for r, rec in allegiances.regions.items() if node in rec['nodes']), None)
                owner_ok = self.sim.council is not None and owner in self.sim.council.resources
            else:
                region = allegiances.by_actor.get(owner) if isinstance(owner, str) else None
                owner_ok = region is not None and allegiances.by_actor.get(owner) == region
            require(region is not None and owner_ok and node in allegiances.regions[region]['nodes']
                    and (not cross_node or owner_ok)
                    and (not places or places[node].get('owner') == owner)
                    and isinstance(depots, list) and all(isinstance(key, str) and key in self.sim.depots
                        and self.sim.depots[key].node == node and self.sim.depots[key].owner == owner
                        for key in depots) and len(set(depots)) == len(depots),
                    f'{node}: некорректный владелец узла или складов')
            if cross_node:
                self.cross_region_nodes.add(node)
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
        fields = set(ServiceTerms.__dataclass_fields__)
        for key, row in all_terms.items():
            require(isinstance(row, dict) and {'proposer', 'patron', 'vassal', 'unit', 'duration', 'price'}
                    <= row.keys() <= fields | EXTRA_FIELDS,
                    f'{key}: неверные ключи условий службы')
            extra = self.extra_of(key)
            require(type(extra.get('cross_region', False)) is bool
                    and (extra.get('exit_penalty') is None or integer(extra['exit_penalty']))
                    and (extra.get('exit_channel') is None or extra['exit_channel'] in RELATION_CHANNELS)
                    and ('tribute' not in extra or isinstance(extra['tribute'], dict)
                         and all(isinstance(r, str) and integer(v, 1) for r, v in extra['tribute'].items())),
                    f'{key}: некорректные дополнительные условия договора')
            term = ServiceTerms(**{k: v for k, v in row.items() if k in fields})
            tribute_ok = all(
                r in self.sim.council.resources[term.patron] and r in self.sim.council.resources[term.vassal]
                for r in extra.get('tribute', {})
            ) if term.patron in self.sim.council.resources and term.vassal in self.sim.council.resources else False
            require(all(isinstance(value, str) for value in (term.proposer, term.patron, term.vassal, term.unit))
                    and term.proposer in (term.patron, term.vassal)
                    and isinstance(term.demand, bool)
                    and (term.counter_to is None or isinstance(term.counter_to, str))
                    and tribute_ok
                    and self.unit_mandate_ok(key, term)
                    and integer(term.duration, 1) and isinstance(term.price, dict)
                    and all(integer(amount, 1)
                            and resource in self.sim.council.resources[term.patron]
                            and resource in self.sim.council.resources[term.vassal]
                            for resource, amount in term.price.items())
                    and (term.concession is None or isinstance(term.concession, str)
                         and self.rules.can_cede(term.patron, term.vassal, term.concession)),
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

    def expires(self, key, decision):
        return decision.answered + self.terms[key].duration

    def active_service(self, unit):
        for key, row in self.decisions.items():
            term = self.terms[key]
            if term.unit == unit and self.service_in_force(key, row):
                return term
        return None

    def extra_of(self, key):
        return getattr(self, 'extra_terms', {}).get(key, {})

    def key_of(self, term):
        return next(key for key, row in self.terms.items() if row is term)

    def unit_mandate_ok(self, key, term):
        if self.extra_of(key).get('cross_region'):
            forms = self.sim.units.forms if self.sim.units is not None else {}
            forms_map = forms if isinstance(forms, dict) else {}
            form = forms_map.get(term.unit)
            return (self.sim.council is not None and term.patron in self.sim.council.resources
                    and form is not None and form.owner == term.vassal
                    and term.unit in self.sim.units.units)
        return self.allegiances.permitted(term.vassal, term.unit, term.patron)

    def owner_valid_for_node(self, node, owner):
        if node in self.cross_region_nodes:
            return self.sim.council is not None and owner in self.sim.council.resources
        return self.allegiances.by_actor.get(owner) == self.node_regions.get(node)

    def advance_tribute(self, note):
        council = self.sim.council
        if council is None:
            return
        for key, term in sorted(self.terms.items()):
            tribute = self.extra_of(key).get('tribute')
            if not tribute or not self.service_in_force(key, self.decisions.get(key)):
                continue
            for resource, amount in sorted(tribute.items()):
                pool = council.resources[term.vassal]
                pay = min(amount, max(0, pool.get(resource, 0)
                                      - council.retained.get(term.vassal, {}).get(resource, 0)))
                if pay <= 0:
                    continue
                pool[resource] -= pay
                council.resources[term.patron][resource] += pay
                note('political_tribute', term.patron, 'Выполнена регулярная плата договора подчинения',
                     terms=key, payer=term.vassal, recipient=term.patron, resource=resource, amount=pay)

    def service_in_force(self, key, decision):
        return (decision is not None and decision.answer == 'accepted'
                and decision.ended is None and self.sim.turn < self.expires(key, decision))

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
        if self.rules.unavailable(actor, action) is not None:
            return False
        if action.kind in CONTROL_ACTIONS:
            disputed = action.kind == 'assume_control'
            owner, target = (action.target, actor) if disputed else (actor, action.target)
            if self.rules.control_problem(owner, target, action.resource) is not None:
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
            channel = self.extra_of(key).get('exit_channel', 'diplomacy')
            penalty = self.extra_of(key).get('exit_penalty', 30)
            if channel in relations:
                relations[channel] = max(-100, relations[channel] - penalty)
            text = 'Служба прекращена досрочно'
        elif action.kind == 'accept_service':
            if self.rules.agreement_problem(term, None) is not None:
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

    def snapshot(self):
        return {'controllers': dict(self.controllers),
                'decisions': {key: {field: value for field, value in asdict(row).items()
                                    if field != 'ended' or value is not None}
                              for key, row in self.decisions.items()},
                **({'memberships': {key: dict(members) for key, members in self.memberships.items()}}
                   if self.memberships else {})}

    def restore(self, state, journal=None):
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
            require(isinstance(owner, str) and self.owner_valid_for_node(node, owner)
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
        if journal is not None:
            for record in journal:
                for entry in record['entries']:
                    if entry['kind'] == 'political_tribute':
                        key = entry.get('terms')
                        tribute = self.extra_of(key).get('tribute', {})
                        require(key in self.terms and entry.get('resource') in tribute
                                and entry.get('payer') == self.terms[key].vassal
                                and entry.get('recipient') == self.terms[key].patron
                                and integer(entry.get('amount'), 1)
                                and entry['amount'] <= tribute[entry['resource']],
                                'Некорректная запись платы договора подчинения')

    def permitted(self, actor, action):
        return self.rules.permitted(actor, action)

    def unavailable(self, actor, action):
        return self.rules.unavailable(actor, action)

    def visible(self, actor):
        return self.reports.visible(actor)

    def known_nodes(self, actor):
        return self.reports.known_nodes(actor)

    def visible_coalitions(self, actor):
        return self.reports.visible_coalitions(actor)

    def evidence(self, actor, entry, observed):
        return self.reports.evidence(actor, entry, observed)
