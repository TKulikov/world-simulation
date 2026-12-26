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
    truce: str | None = None
    peace: str | None = None
    cooperation: list[str] = field(default_factory=list)
    command: list[list[str]] = field(default_factory=list)
    withdraw: list[dict] = field(default_factory=list)
    control: list[dict] = field(default_factory=list)
    exchange: list[dict] = field(default_factory=list)
    payments: list[dict] = field(default_factory=list)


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
        self.reported = {}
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
            settlement = row.keys() & {'truce', 'peace'}
            if settlement:
                war = row[next(iter(settlement))]
                require(len(settlement) == 1 and isinstance(war, str) and war in simulation.wars.rules
                        and set(simulation.wars.rules[war].parties) <= set(term.parties),
                        f'{key}: для truce или peace нужны обе стороны одной войны из wars')
            require(all(isinstance(pairs, list) and all(
                isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
                and all(actor in term.parties for actor in pair) for pair in pairs
            ) for pairs in (term.restraint, term.guarantees)), f'{key}: неверные обязательства сторон')
            require(isinstance(term.cooperation, list)
                    and all(isinstance(item, str) and item in ('defense', 'battle', 'supply')
                            for item in term.cooperation)
                    and len(set(term.cooperation)) == len(term.cooperation),
                    f'{key}: некорректный список cooperation')
            require(isinstance(term.command, list) and all(
                isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
                and all(actor in term.parties for actor in pair) for pair in term.command
            ) and len({tuple(pair) for pair in term.command}) == len(term.command),
                f'{key}: command задаёт пары [владелец, командир] из parties соглашения')
            require(all(isinstance(permits, dict) and all(
                route in simulation.routes and simulation.routes[route].authority in term.parties
                and isinstance(actors, list) and actors
                and all(actor in term.parties and actor != simulation.routes[route].authority for actor in actors)
                for route, actors in permits.items()
            ) for permits in (term.transit, term.military_transit)),
                f'{key}: транзит может предоставить только сторона, управляющая маршрутом')
            require(isinstance(term.withdraw, list) and all(
                isinstance(w, dict) and set(w) == {'side', 'from', 'to'}
                and w['side'] in term.parties and w['from'] in simulation.nodes and w['to'] in simulation.nodes
                and w['from'] != w['to']
                and any({w['from'], w['to']} == set(edge.nodes) for edge in simulation.edges.values())
                for w in term.withdraw), f'{key}: неверные правила отвода войск withdraw')
            require(isinstance(term.control, list) and all(
                isinstance(c, dict) and set(c) == {'node', 'side'}
                and c['node'] in simulation.nodes and c['side'] in term.parties for c in term.control)
                and len({c['node'] for c in term.control}) == len(term.control),
                f'{key}: неверные условия передачи контроля control')
            require(isinstance(term.exchange, list) and all(
                isinstance(e, dict) and {'war', 'owner', 'count'} <= e.keys()
                <= {'war', 'owner', 'count', 'per_turn'}
                and e['war'] in simulation.wars.rules
                and set(simulation.wars.rules[e['war']].parties) <= set(term.parties)
                and e['owner'] in simulation.wars.rules[e['war']].parties
                and integer(e['count'], 1)
                and ('per_turn' not in e or integer(e['per_turn'], 1))
                for e in term.exchange)
                and len({(e['war'], e['owner']) for e in term.exchange}) == len(term.exchange),
                f'{key}: неверные правила обмена пленными exchange')
            require(isinstance(term.payments, list) and all(
                isinstance(p, dict) and {'payer', 'payee', 'amount'} <= p.keys()
                <= {'payer', 'payee', 'amount', 'per_turn', 'due_turn'}
                and p['payer'] in term.parties and p['payee'] in term.parties and p['payer'] != p['payee']
                and p['payer'] in simulation.wallets and p['payee'] in simulation.wallets
                and integer(p['amount'], 1)
                and ('per_turn' not in p or integer(p['per_turn'], 1))
                and ('due_turn' not in p or integer(p['due_turn'], 1))
                for p in term.payments), f'{key}: неверные условия выплат payments')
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

    def active(self, key, talks, *, known=False, turn=None):
        turn = self.sim.turn if turn is None else turn
        if talks is None or talks.ended is not None and talks.ended + int(known) <= turn:
            return False
        start = self.start(key, talks)
        return start is not None and start <= turn < start + self.terms[key].duration

    def protections(self, turn):
        """Соглашения на начало хода, до новых решений сторон."""
        result = {}
        for key, term in sorted(self.terms.items()):
            war = term.truce or term.peace
            if war is None:
                continue
            talks = self.talks.get(key)
            if self.active(key, talks, turn=turn):
                end = self.start(key, talks) + term.duration - 1
                result.setdefault(war, {})[key] = ('truce' if term.truce else 'peace', end)
        return result

    def cooperation_between(self, first, second, *, known=False, turn=None):
        result = set()
        if first == second:
            return result
        for key, talks in self.talks.items():
            if self.active(key, talks, known=known, turn=turn):
                term = self.terms[key]
                if first in term.parties and second in term.parties:
                    result.update(term.cooperation)
        return result

    def pending(self, key, talks):
        return talks is not None and talks.ended is None and self.start(key, talks) is None

    def unavailable(self, actor, action, *, turn=None):
        if not self.permitted(actor, action):
            return 'актор не имеет полномочий на это соглашение'
        key = action.resource
        term, talks = self.terms[key], self.talks.get(key)
        turn = self.sim.turn if turn is None else turn
        if action.kind == 'propose_accord':
            if self.pending(key, talks) or self.active(key, talks, turn=turn) or (
                talks is not None and talks.ended is None and self.start(key, talks) == turn + 1
            ):
                return 'по этим условиям уже идут переговоры или действует соглашение'
            if term.counter_to is not None:
                original = self.talks.get(term.counter_to)
                if not self.pending(term.counter_to, original) or original.offered >= turn:
                    return 'нет полученного предложения для встречных условий'
            return None
        if action.kind == 'leave_accord':
            return None if self.active(key, talks, known=True, turn=turn) else 'соглашение ещё не действует или уже завершено'
        if not self.pending(key, talks) or talks.offered >= turn:
            return 'нет полученного предложения для ответа'
        if action.kind == 'sign_accord' and actor in talks.signatures:
            return 'актор уже подписал предложенные условия'
        return None

    def close(self, key, outcome, turn):
        self.talks[key].ended = turn
        self.talks[key].outcome = outcome

    def apply(self, actor, action):
        return self.record(actor, action, self.sim.turn, self.sim.note)

    def record(self, actor, action, turn, note):
        if self.unavailable(actor, action, turn=turn) is not None:
            return False
        key, kind = action.resource, action.kind
        term = self.terms[key]
        if kind == 'propose_accord':
            self.talks[key] = AccordTalks(turn, {actor: turn})
            if term.counter_to is not None:
                self.close(term.counter_to, 'countered', turn)
            text = 'Разосланы встречные условия' if term.counter_to is not None else 'Разослано предложение о соглашении'
        elif kind == 'sign_accord':
            self.talks[key].signatures[actor] = turn
            text = 'Сторона подписала соглашение'
        elif kind == 'reject_accord':
            self.close(key, 'rejected', turn)
            text = 'Сторона отклонила условия'
        else:
            if not self.active(key, self.talks[key], turn=turn):
                return False
            self.close(key, 'withdrawn', turn)
            text = 'Сторона вышла из соглашения'
        note('diplomatic_accord', actor, text, accord=key, recipients=term.parties)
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

    def breach(self, key, aggressor, target, turn, note):
        term = self.terms.get(key)
        require(term is not None and [aggressor, target] in term.restraint
                and self.active(key, self.talks.get(key), turn=turn),
                'Неверное нарушение дипломатического соглашения')
        self.close(key, 'breached', turn)
        note('diplomatic_accord', aggressor, 'Нарушено обязательство воздержаться от нападения',
             accord=key, target=target, recipients=term.parties)

    def hostility(self, aggressor, target):
        for key, talks in sorted(self.talks.items()):
            if not self.active(key, talks):
                continue
            term = self.terms[key]
            guarantors = [actor for actor, protected in term.guarantees if protected == target and actor != aggressor]
            if [aggressor, target] in term.restraint:
                self.breach(key, aggressor, target, self.sim.turn, self.sim.note)
            if guarantors:
                if self.sim.wars.enabled:
                    # Несколько формирований могут исполнить один общий замысел за ход.
                    notice = (key, aggressor, target)
                    if self.reported.get(notice) == self.sim.turn:
                        continue
                    self.reported[notice] = self.sim.turn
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
        target = [entry['target']] if self.sim.wars.enabled and entry['kind'] == 'diplomatic_guarantee' else []
        return {'id': record_id(entry['kind'], entry['accord'], entry['subject'], *target, observed),
                'turn': observed + 1, 'observed': observed, 'source': entry['subject'],
                'text': entry['text'], 'accord': entry['accord'],
                **({'target': entry['target']} if 'target' in entry else {})}

    def snapshot(self):
        return {key: asdict(row) for key, row in self.talks.items()}

    def read_talks(self, key, row, turn):
        term = self.terms.get(key)
        require(term is not None and isinstance(row, dict) and row.keys() == AccordTalks.__dataclass_fields__.keys()
                and integer(row['offered'], 1) and row['offered'] <= turn
                and isinstance(row['signatures'], dict) and row['signatures'].get(term.proposer) == row['offered']
                and all(actor in term.parties and integer(date, row['offered'] + int(actor != term.proposer))
                        and date <= turn for actor, date in row['signatures'].items())
                and (row['ended'] is None and row['outcome'] is None
                     or integer(row['ended'], max(row['signatures'].values()))
                     and row['ended'] <= turn
                     and row['outcome'] in ('countered', 'rejected', 'withdrawn', 'breached')),
                f'{key}: некорректное состояние переговоров')
        return AccordTalks(**row)

    def restore(self, state):
        require(isinstance(state, dict), 'Некорректный реестр дипломатических соглашений')
        self.talks = {key: self.read_talks(key, row, self.sim.turn) for key, row in state.items()}
