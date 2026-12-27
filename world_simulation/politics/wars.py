"""Состояние войны между сторонами на весь ход, включая фазу выбора."""

from dataclasses import asdict, dataclass, field, replace
from itertools import combinations

from world_simulation.core.dispatcher import record_id
from world_simulation.core.model import combat_points, combat_rating, combat_value, integer, named_records, require


@dataclass(frozen=True)
class RetreatRule:
    capture_after: int
    readiness_loss: int | float = 0

    def after_defeat(self, readiness):
        return combat_value(max(0, combat_points(readiness) - combat_points(self.readiness_loss)))


@dataclass(frozen=True)
class SurrenderRule:
    garrison: str = 'stay'
    supplies: str = 'keep'
    fallback: str = 'capture'


@dataclass(frozen=True)
class War:
    parties: list[str]
    initial: str = 'peace'
    retreat: RetreatRule | None = None
    surrender: SurrenderRule | None = None
    goals: dict | None = None


@dataclass(frozen=True)
class WarEvent:
    turn: int
    war: str
    status: str
    cause: str
    duration: int | None = None

    def record(self):
        return {key: value for key, value in asdict(self).items() if value is not None}


def parse_war_event(**row):
    require({'turn', 'war', 'status', 'cause'} <= row.keys() <= WarEvent.__dataclass_fields__.keys()
            and ('duration' in row) == (row['status'] == 'truce'),
            'war_events: для перемирия нужен duration, для войны и мира срок не задаётся')
    return WarEvent(**row)


@dataclass(frozen=True)
class WarState:
    status: str
    since: int = 0
    # Перемирие ведущего и договоры могут закончиться в разные ходы.
    truce_until: int | None = None
    accords: dict[str, int] = field(default_factory=dict)
    declared_by: list[str] = field(default_factory=list)

    def record(self):
        row = {'status': self.status, 'since': self.since}
        if self.truce_until is not None:
            row['truce_until'] = self.truce_until
        if self.accords:
            row['accords'] = dict(self.accords)
        if self.declared_by:
            row['declared_by'] = list(self.declared_by)
        return row


class Wars:
    def __init__(self, data, owners):
        self.enabled = 'wars' in data
        require(not self.enabled or data.get('version') == 2, 'wars требует версии 2')
        require(self.enabled or 'war_events' not in data, 'war_events требует раздела wars')
        self.rules = named_records(data, 'wars', War) if self.enabled else {}
        self.owners = set(owners)
        self.goal_tracker = None
        self.pairs = {}
        self.states = {}
        for key, war in sorted(self.rules.items()):
            require(key.strip() and isinstance(war.parties, list) and len(war.parties) == 2
                    and all(isinstance(side, str) and side in owners for side in war.parties)
                    and war.parties[0] != war.parties[1] and war.initial in ('peace', 'war'),
                    f'{key}: в wars нужны две разные известные стороны и initial peace или war')
            if 'retreat' in data['wars'][key]:
                rule = named_records({'retreat': {key: war.retreat}}, 'retreat', RetreatRule)[key]
                require('units' in data and integer(rule.capture_after, 1) and combat_rating(rule.readiness_loss),
                        f'{key}: для retreat нужны units, положительный срок capture_after '
                        'и неотрицательная потеря готовности readiness_loss с точностью до десятых')
                self.rules[key] = replace(war, retreat=rule)
            if 'surrender' in data['wars'][key]:
                rule = named_records({'surrender': {key: war.surrender}}, 'surrender', SurrenderRule)[key]
                require(rule.garrison in ('stay', 'exit', 'disarm', 'capture')
                        and rule.supplies in ('keep', 'transfer', 'shared')
                        and rule.fallback in ('capture', 'disarm', 'stay')
                        and (rule.garrison == 'stay' or 'units' in data),
                        f'{key}: некорректное правило surrender (garrison, supplies, fallback)')
                self.rules[key] = replace(war, surrender=rule)
            require(war.goals is None or isinstance(war.goals, dict) and all(
                isinstance(row, dict) for row in war.goals.values()),
                f'{key}: goals войны ожидаются объектом записей')
            pair = frozenset(war.parties)
            require(pair not in self.pairs, f'{key}: повторная пара сторон в wars')
            self.pairs[pair] = key
            self.states[key] = WarState(war.initial)
        require(all(isinstance(row, dict) for row in data.get('war_events', [])),
                'war_events: ожидаются записи о смене состояния войны')
        self.events = [parse_war_event(**row) for row in data.get('war_events', [])]
        self.validate(self.events)

    def add_pair(self, key, parties, initial, turn):
        """Открывает новую парную войну без изменения прежних пар и их истории."""
        if (not self.enabled or not isinstance(key, str) or not key.strip() or key in self.rules
                or not isinstance(parties, list) or len(parties) != 2 or parties[0] == parties[1]
                or any(p not in self.owners for p in parties) or initial not in ('war', 'peace')
                or frozenset(parties) in self.pairs):
            return False, 'invalid_pair'
        self.rules[key] = War(parties=list(parties), initial=initial)
        self.pairs[frozenset(parties)] = key
        self.states[key] = WarState(initial, turn if initial == 'war' else 0)
        return True, None

    def validate(self, events):
        seen = set()
        for event in events:
            require(integer(event.turn, 1) and isinstance(event.war, str) and event.war in self.rules
                    and event.status in ('peace', 'war', 'truce')
                    and isinstance(event.cause, str) and event.cause.strip()
                    and (integer(event.duration, 1) if event.status == 'truce' else event.duration is None)
                    and (event.turn, event.war) not in seen,
                    'war_events: некорректная или повторная смена состояния войны')
            seen.add((event.turn, event.war))

    def hostile(self, first, second):
        if not self.enabled:
            return first != second
        key = self.between(first, second)
        return key is not None and self.states[key].status == 'war'

    def between(self, first, second):
        return self.pairs.get(frozenset((first, second)))

    def reference(self, sides):
        key = self.pairs.get(frozenset(sides))
        return {'war': key} if key is not None else {}

    def combat_allowed(self, sides):
        return all(self.hostile(a, b) for a, b in combinations(sides, 2))

    def unavailable(self, actor, key):
        if key not in self.rules or actor not in self.rules[key].parties:
            return 'нет полномочий на объявление этой войны'
        state = self.states[key]
        if state.status == 'war' or actor in state.declared_by:
            return 'война уже объявлена'
        if state.status == 'truce' or state.accords:
            return 'действует соглашение о прекращении огня'
        return None

    def declare(self, actor, key, turn, note):
        if self.unavailable(actor, key):
            return False
        state = self.states[key]
        self.states[key] = replace(state, declared_by=sorted([*state.declared_by, actor]))
        note('war_declared', actor, 'Объявлена война со следующего хода', war=key, effective=turn + 1)
        return True

    def advance(self, turn, protections, note):
        """Учитываем только решения, известные к началу хода. Мир закрывает саму войну."""
        if not self.enabled:
            return
        events = {event.war: event for event in self.events if event.turn == turn}
        for key, old in self.states.items():
            event = events.get(key)
            fighting = old.status != 'peace' or bool(old.declared_by)
            until = old.truce_until if old.truce_until and old.truce_until >= turn else None
            if event is not None:
                if event.status == 'truce':
                    if fighting:
                        until = max(until or 0, turn + event.duration - 1)
                else:
                    fighting = event.status == 'war'
                    until = None
            terms = protections.get(key, {})
            if any(outcome == 'peace' for outcome, _ in terms.values()):
                fighting = False
            if not fighting:
                until = None
            status = 'peace' if not fighting else 'truce' if until or terms else 'war'
            state = WarState(status, old.since if status == old.status else turn, until,
                             {name: end for name, (_, end) in terms.items()})
            self.states[key] = state
            if old != state or event is not None:
                label = {'peace': 'Мир', 'war': 'Война', 'truce': 'Перемирие'}[status]
                note('war_status', key, label, previous=old.status, **state.record(),
                     **({'declared_by': old.declared_by} if old.declared_by else {}),
                     **({'cause': event.cause} if event is not None else {}))

    def snapshot(self):
        return {key: state.record() for key, state in self.states.items()}

    def visible(self, actor=None):
        return {key: {'parties': list(self.rules[key].parties), **state.record(),
                      **({'retreat': asdict(self.rules[key].retreat)} if self.rules[key].retreat else {}),
                      **({'surrender': asdict(self.rules[key].surrender)} if self.rules[key].surrender else {}),
                      **({'goals': self.goal_tracker.visible_for_war(key)}
                         if self.goal_tracker is not None and self.goal_tracker.visible_for_war(key) else {})}
                for key, state in self.states.items()
                if actor is None or actor in self.rules[key].parties}

    def evidence(self, actor, sim):
        if not self.enabled:
            return
        from world_simulation.core.journal_index import get_journal_index
        items = [(t, entry) for t, _, entry in get_journal_index(sim).for_kinds('war_status')]
        if sim.turn > len(sim.journal):
            items.extend((sim.turn, entry) for entry in sim.current if entry['kind'] == 'war_status')
        for turn, entry in items:
            key = entry['subject']
            if entry['kind'] == 'war_status' and actor in self.rules[key].parties:
                yield {**entry, 'id': record_id('war', key, turn), 'turn': turn,
                       'observed': turn, 'source': 'состояние войны'}
