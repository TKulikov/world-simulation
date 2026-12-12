"""Многосторонние соглашения, сроки, транзит и нарушения."""

from dataclasses import asdict, dataclass, field

from world_simulation.core.dispatcher import record_id
from world_simulation.core.model import integer, require


ACCORD_ACTIONS = ('propose_accord', 'sign_accord', 'reject_accord', 'leave_accord')


@dataclass(frozen=True)
class AccordTerms:
    proposer: str
    parties: list[str]
    purpose: str
    duration: int
    restraint: list[list[str]] = field(default_factory=list)
    guarantees: list[list[str]] = field(default_factory=list)
    transit: dict[str, list[str]] = field(default_factory=dict)
    military_transit: dict[str, list[str]] = field(default_factory=dict)
    counter_to: str | None = None


@dataclass
class AccordTalks:
    offered: int
    signatures: dict[str, int]
    ended: int | None = None
    outcome: str | None = None


class Accords:
    def __init__(self, simulation, data):
        self.sim = simulation
        self.terms = {}
        self.talks = {}
        rows = data.get('diplomatic_accords', {})
        require(isinstance(rows, dict) and (not rows or simulation.council is not None),
                'Для соглашений нужны политические акторы')
        for key, row in rows.items():
            require(isinstance(row, dict) and {'proposer', 'parties', 'purpose', 'duration'} <= row.keys()
                    <= AccordTerms.__dataclass_fields__.keys(), f'{key}: неверные поля соглашения')
            term = AccordTerms(**row)
            require(isinstance(term.parties, list) and len(term.parties) >= 2
                    and all(isinstance(actor, str) and actor in simulation.council.resources for actor in term.parties)
                    and len(set(term.parties)) == len(term.parties) and term.proposer in term.parties
                    and isinstance(term.purpose, str) and term.purpose.strip() and integer(term.duration, 1)
                    and (term.counter_to is None or isinstance(term.counter_to, str)),
                    f'{key}: неверные стороны, цель или срок соглашения')
            require(all(isinstance(pairs, list) and all(
                isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
                and all(actor in term.parties for actor in pair) for pair in pairs
            ) for pairs in (term.restraint, term.guarantees)), f'{key}: неверные обязательства сторон')
            require(all(isinstance(permits, dict) and all(
                route in simulation.routes and simulation.routes[route].authority in term.parties
                and isinstance(actors, list) and actors
                and all(actor in term.parties and actor != simulation.routes[route].authority for actor in actors)
                for route, actors in permits.items()
            ) for permits in (term.transit, term.military_transit)),
                f'{key}: транзит может предоставить только сторона, управляющая маршрутом')
            self.terms[key] = term
        for key, term in self.terms.items():
            if term.counter_to is None:
                continue
            original = self.terms.get(term.counter_to)
            require(original is not None and original.counter_to is None and original.proposer != term.proposer
                    and set(original.parties) == set(term.parties),
                    f'{key}: встречное соглашение требует исходного предложения от другой стороны')

    def permitted(self, actor, action):
        term = self.terms.get(action.resource)
        if term is None or action.target is not None:
            return False
        if action.kind == 'propose_accord':
            return actor == term.proposer
        if action.kind == 'leave_accord':
            return actor in term.parties
        return actor in term.parties and actor != term.proposer

    def start(self, key, talks):
        return max(talks.signatures.values()) + 1 if talks.signatures.keys() == set(self.terms[key].parties) else None

    def active(self, key, talks, *, known=False):
        if talks is None or talks.ended is not None and talks.ended + int(known) <= self.sim.turn:
            return False
        start = self.start(key, talks)
        return start is not None and start <= self.sim.turn < start + self.terms[key].duration

    def pending(self, key, talks):
        return talks is not None and talks.ended is None and self.start(key, talks) is None

    def unavailable(self, actor, action):
        if not self.permitted(actor, action):
            return 'актор не имеет полномочий на это соглашение'
        key = action.resource
        term, talks = self.terms[key], self.talks.get(key)
        turn = self.sim.turn
        if action.kind == 'propose_accord':
            if self.pending(key, talks) or self.active(key, talks) or (
                talks is not None and talks.ended is None and self.start(key, talks) == turn + 1
            ):
                return 'по этим условиям уже идут переговоры или действует соглашение'
            if term.counter_to is not None:
                original = self.talks.get(term.counter_to)
                if not self.pending(term.counter_to, original) or original.offered >= turn:
                    return 'нет полученного предложения для встречных условий'
            return None
        if action.kind == 'leave_accord':
            return None if self.active(key, talks, known=True) else 'соглашение ещё не действует или уже завершено'
        if not self.pending(key, talks) or talks.offered >= turn:
            return 'нет полученного предложения для ответа'
        if action.kind == 'sign_accord' and actor in talks.signatures:
            return 'актор уже подписал предложенные условия'
        return None

    def close(self, key, outcome):
        self.talks[key].ended = self.sim.turn
        self.talks[key].outcome = outcome

    def apply(self, actor, action):
        if self.unavailable(actor, action) is not None:
            return False
        key, kind = action.resource, action.kind
        term = self.terms[key]
        turn = self.sim.turn
        if kind == 'propose_accord':
            self.talks[key] = AccordTalks(turn, {actor: turn})
            if term.counter_to is not None:
                self.close(term.counter_to, 'countered')
            text = 'Разосланы встречные условия' if term.counter_to is not None else 'Разослано предложение о соглашении'
        elif kind == 'sign_accord':
            self.talks[key].signatures[actor] = turn
            text = 'Сторона подписала соглашение'
        elif kind == 'reject_accord':
            self.close(key, 'rejected')
            text = 'Сторона отклонила условия'
        else:
            if not self.active(key, self.talks[key]):
                return False
            self.close(key, 'withdrawn')
            text = 'Сторона вышла из соглашения'
        self.sim.note('diplomatic_accord', actor, text, accord=key, recipients=term.parties)
        return True

    def transit(self, actor, *, known, military=False):
        rights = {}
        for key, talks in self.talks.items():
            if self.active(key, talks, known=known):
                term = self.terms[key]
                until = self.start(key, talks) + term.duration - 1
                permits = term.military_transit if military else term.transit
                for route, allowed in permits.items():
                    if actor in allowed:
                        rights[route] = max(rights.get(route, 0), until)
        return rights

    def hostility(self, aggressor, target):
        for key, talks in sorted(self.talks.items()):
            if not self.active(key, talks):
                continue
            term = self.terms[key]
            guarantors = [actor for actor, protected in term.guarantees if protected == target and actor != aggressor]
            if [aggressor, target] in term.restraint:
                self.close(key, 'breached')
                self.sim.note('diplomatic_accord', aggressor, 'Нарушено обязательство воздержаться от нападения',
                              accord=key, target=target, recipients=term.parties)
            if guarantors:
                self.sim.note('diplomatic_guarantee', aggressor, 'Поступит донесение о нападении на защищаемую сторону',
                              accord=key, target=target, recipients=guarantors)

    def visible(self, actor):
        result = {}
        for key, term in self.terms.items():
            if actor not in term.parties:
                continue
            talks = self.talks.get(key)
            if actor != term.proposer and (talks is None or talks.offered >= self.sim.turn):
                continue
            if actor == term.proposer and talks is None and term.counter_to is not None:
                original = self.talks.get(term.counter_to)
                if original is None or original.offered >= self.sim.turn:
                    continue
            result[key] = {name: value for name, value in asdict(term).items() if value}
            if talks is None:
                continue
            row = result[key]
            row['offered'] = talks.offered
            row['signatures'] = {signer: turn for signer, turn in talks.signatures.items()
                                 if signer == actor or turn < self.sim.turn}
            start = self.start(key, talks)
            if start is not None and row['signatures'].keys() == set(term.parties):
                row['starts'] = start
                row['expires'] = start + term.duration - 1
            if talks.ended is not None and talks.ended < self.sim.turn:
                row.update(ended=talks.ended, outcome=talks.outcome)
        return result

    def evidence(self, actor, entry, observed):
        if entry['kind'] not in ('diplomatic_accord', 'diplomatic_guarantee') or actor not in entry['recipients']:
            return None
        if actor == entry['subject']:
            return None
        return {'id': record_id(entry['kind'], entry['accord'], entry['subject'], observed),
                'turn': observed + 1, 'observed': observed, 'source': entry['subject'],
                'text': entry['text'], 'accord': entry['accord'],
                **({'target': entry['target']} if 'target' in entry else {})}

    def snapshot(self):
        return {key: asdict(row) for key, row in self.talks.items()}

    def restore(self, state):
        require(isinstance(state, dict), 'Некорректный реестр дипломатических соглашений')
        for key, row in state.items():
            term = self.terms.get(key)
            require(term is not None and isinstance(row, dict) and row.keys() == AccordTalks.__dataclass_fields__.keys()
                    and integer(row['offered'], 1) and row['offered'] <= self.sim.turn
                    and isinstance(row['signatures'], dict) and row['signatures'].get(term.proposer) == row['offered']
                    and all(actor in term.parties and integer(date, row['offered'] + int(actor != term.proposer))
                            and date <= self.sim.turn for actor, date in row['signatures'].items())
                    and (row['ended'] is None and row['outcome'] is None
                         or integer(row['ended'], max(row['signatures'].values()))
                         and row['ended'] <= self.sim.turn
                         and row['outcome'] in ('countered', 'rejected', 'withdrawn', 'breached')),
                    f'{key}: некорректное состояние переговоров')
            self.talks[key] = AccordTalks(**row)
