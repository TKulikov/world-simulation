"""Мандат совета домов и непрерывность его работы."""

from copy import deepcopy
from dataclasses import dataclass

from world_simulation.core.model import integer, named_records, require


@dataclass(frozen=True)
class House:
    name: str
    head: str
    deputy: str
    preference: int
    opportunity: int
    shortage: int
    threat: int
    deputy_preference: int
    work: str
    motive: str
    units: list[str]


@dataclass(frozen=True)
class MandateRules:
    version: int
    actor: str
    target: str
    chair: str
    command: str
    quorum: int
    majority: int
    support_threshold: int
    service_floor: int
    report_age: int
    report_confidence: int
    emergency_vacancies: int
    opportunity_facts: list[str]
    threat_facts: list[str]
    successor_resource: str
    evidence_source: str


class CouncilMandate:
    def __init__(self, politics, data):
        self.politics = politics
        self.sim = politics.sim
        require(isinstance(data, dict) and 'houses' in data, 'council_mandate: нужны правила и состав совета')
        self.houses = named_records(data, 'houses', House)
        rules = {key: value for key, value in data.items() if key != 'houses'}
        try:
            self.rules = MandateRules(**deepcopy(rules))
        except TypeError as error:
            raise ValueError(f'council_mandate: {error}') from error
        self.validate()
        self.actor = self.rules.actor
        self.target = self.rules.target
        self.facts = frozenset(self.rules.opportunity_facts + self.rules.threat_facts)
        self.vote = None

    def validate(self):
        rules = self.rules
        require(type(rules.version) is int and rules.version == 1,
                'council_mandate: неподдерживаемая версия')
        require(isinstance(rules.actor, str) and rules.actor in self.politics.profiles
                and isinstance(rules.target, str) and rules.target in self.sim.nodes
                and isinstance(rules.chair, str) and rules.chair in self.houses
                and isinstance(rules.command, str) and rules.command in self.houses
                and all(integer(value, 1) and value <= len(self.houses)
                        for value in (rules.quorum, rules.majority, rules.emergency_vacancies))
                and type(rules.support_threshold) is int and -100 <= rules.support_threshold <= 100
                and integer(rules.service_floor, 1) and integer(rules.report_age)
                and integer(rules.report_confidence) and rules.report_confidence <= 100
                and isinstance(rules.successor_resource, str)
                and rules.successor_resource in self.sim.council.resources[rules.actor]
                and isinstance(rules.evidence_source, str) and bool(rules.evidence_source.strip()),
                'council_mandate: некорректные параметры мандата')
        pairs = (rules.opportunity_facts, rules.threat_facts)
        require(all(isinstance(pair, list) and len(pair) == 2
                    and all(isinstance(fact, str) and fact.strip() for fact in pair) for pair in pairs)
                and len(set(rules.opportunity_facts + rules.threat_facts)) == 4,
                'council_mandate: нужны две разные пары фактов')
        offices = self.politics.profiles[rules.actor].offices
        forms = self.sim.contacts.formations if self.sim.contacts is not None else {}
        delegates = set()
        assigned = set()
        for key, house in self.houses.items():
            require(all(isinstance(text, str) and text.strip()
                        for text in (house.name, house.head, house.deputy, house.work, house.motive))
                    and house.head != house.deputy
                    and {house.head, house.deputy} <= offices.keys()
                    and not delegates & {house.head, house.deputy}
                    and all(type(value) is int for value in (house.preference, house.opportunity,
                            house.shortage, house.threat, house.deputy_preference))
                    and isinstance(house.units, list)
                    and all(isinstance(unit, str) and unit in forms and forms[unit].owner == rules.actor
                            for unit in house.units)
                    and len(set(house.units)) == len(house.units) and not assigned.intersection(house.units),
                    f'council_mandate: некорректная запись дома {key}')
            delegates.update((house.head, house.deputy))
            assigned.update(house.units)

    def seats(self):
        losses = self.politics.losses(self.actor)
        seats = {}
        for key, house in self.houses.items():
            if house.head not in losses:
                seats[key] = house.head
            elif house.deputy not in losses and self.sim.turn > losses[house.head]:
                seats[key] = house.deputy
            else:
                seats[key] = None
        return seats, losses

    def confirmed(self, yes, no):
        reports = [report for report in self.sim.actor_reports if report.actor == self.actor
                   and report.fact in (yes, no) and report.turn <= self.sim.turn
                   and self.sim.turn - report.observed <= self.rules.report_age
                   and report.status in ('observed', 'refuted', 'disputed')]
        if not reports:
            return False
        latest = max(report.observed for report in reports)
        newest = [report for report in reports if report.observed == latest]
        return all(report.fact == yes and report.status == 'observed'
                   and report.confidence >= self.rules.report_confidence
                   for report in newest)

    def calculate(self, suspended=False):
        sim = self.sim
        rules = self.rules
        seats, losses = self.seats()
        gap = sum(person is None for person in seats.values())
        # После первого хода собрание с кворумом ведёт заседание коллегиально.
        chair_loss = losses.get(self.houses[rules.chair].head)
        chair_missing = (chair_loss is not None
                         and (sim.turn == chair_loss or gap > len(self.houses) - rules.quorum))
        budget = sim.council.resources[self.actor][self.politics.profiles[self.actor].reserve]
        shortage = max(0, (rules.service_floor - budget) * 100 // rules.service_floor)
        opportunity = 100 * self.confirmed(*rules.opportunity_facts)
        threat = 100 * self.confirmed(*rules.threat_facts)
        deployed_without_command = (
            seats[rules.command] is None and sim.units is not None
            and any(form.owner == self.actor and form.troops
                    and (form.node == self.target or sim.units.units[key].target == self.target)
                    for key, form in sim.units.forms.items() if key in sim.units.units)
        )
        votes = {}
        for key, house in self.houses.items():
            person = seats[key]
            if person is None:
                votes[key] = {'delegate': None, 'support': None, 'yes': False}
                continue
            modifier = house.deputy_preference if person == house.deputy else 0
            support = (100 * (house.preference + modifier) + house.opportunity * opportunity
                       + house.shortage * shortage - house.threat * threat)
            support = min(100, max(-100, support / 100))
            votes[key] = {'delegate': person, 'support': support, 'yes': support >= rules.support_threshold}
        count = sum(vote['yes'] for vote in votes.values())
        return {
            'turn': sim.turn, 'target': self.target, 'votes': votes, 'yes': count, 'required': rules.majority,
            'authorized': (count >= rules.majority and not suspended and budget > 0
                           and seats[rules.command] is not None and self.actor not in sim.council.split_parents),
            'budget': budget, 'shortage': shortage, 'opportunity': opportunity, 'threat': threat,
            'vacant_seats': gap, 'chair_missing': chair_missing, 'suspended': suspended,
            'deployed_without_command': deployed_without_command,
        }

    def advance(self, shocks):
        sim = self.sim
        suspended = any(event.kind == 'mandate_broken' for event in shocks)
        previous = self.vote
        self.vote = self.calculate(suspended)
        vote = self.vote
        quorum_lost = vote['vacant_seats'] > len(self.houses) - self.rules.quorum
        lost_turns = (previous.get('quorum_break_turns', 0) + 1 if previous else 1) if quorum_lost else 0
        vote['quorum_break_turns'] = lost_turns
        services_at_risk = (vote['vacant_seats'] >= self.rules.emergency_vacancies or vote['budget'] == 0
                            or vote['deployed_without_command'])
        divides = lost_turns >= 3 or lost_turns >= 2 and services_at_risk
        if shocks or quorum_lost or previous and previous['vacant_seats']:
            outcome = 'split' if divides else 'vacuum' if quorum_lost else 'continuity'
            sim.note('political_crisis', self.actor,
                     {'split': 'Дома возобновили самостоятельное управление',
                      'vacuum': 'Совет временно лишён кворума',
                      'continuity': 'Совет способен продолжать работу'}[outcome],
                     events=[event.record() for event in shocks], outcome=outcome,
                     offices=self.politics.offices(self.actor), council_vote=vote)
        if previous is None or any(vote[key] != previous[key] for key in vote if key != 'turn'):
            sim.note('political_vote', self.actor, 'Совет рассмотрел мандат на выступление', vote=vote,
                     authorization_changed=(vote['authorized'] != (previous or {}).get('authorized', False)))
        return divides

    def commands(self):
        seats, _ = self.seats()
        names = self.politics.profiles[self.actor].offices
        return {
            key: {'leader': names[seats[key]] if seats[key] else f'Действующие службы дома {house.name}',
                  'motive': house.motive, 'goal': house.work, 'action': 'prepare_' + house.work,
                  'units': house.units}
            for key, house in self.houses.items()
        }
