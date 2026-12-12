"""Местные споры двух согласованных сторон в общем календаре."""

from dataclasses import dataclass, field
from random import Random

from world_simulation.core.model import COMBAT_SCALE, combat_points, combat_rating, combat_value
from world_simulation.world.records import Condition


@dataclass(frozen=True)
class Formation:
    owner: str
    node: str
    control: int
    combat: int | float
    scale: str
    provenance: str
    card: dict | None = None


@dataclass(frozen=True)
class Post:
    owner: str
    node: str
    roster: list[str]


@dataclass(frozen=True)
class Contact:
    turn: int
    node: str
    objective: str
    metric: str
    sides: dict[str, list[str]]
    when: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class SceneResolution:
    turn: int
    node: str
    objective: str
    winner: str | None


class Contacts:
    def __init__(self, data, owners, nodes, named_records, require, integer, council=None):
        seed = data['seed']
        require(type(seed) is int, 'seed: требуется целое число')
        self.rng = Random(seed)
        self.formations = named_records(data, 'formations', Formation)
        self.posts = named_records(data, 'posts', Post) if 'posts' in data else {}
        self.holders: dict[str, str] = {}
        self.claims: dict[str, dict[str, str]] = {}
        self.losses: dict[str, dict[str, dict[str, int]]] = {}
        self.council = council
        self.units = None
        self.fired: set[int] = set()
        self.pending: dict[tuple[str, str], list[str]] = {}
        self.resolutions = [SceneResolution(**record) for record in data.get('scene_resolutions', [])]
        self.conditions = []
        self.events = [Contact(**entry) for entry in data.get('contacts', [])]
        for key, formation in self.formations.items():
            require(formation.owner in owners and formation.node in nodes
                    and integer(formation.control) and combat_rating(formation.combat) and formation.combat <= 3
                    and formation.scale in ('ordinary', 'exceptional', 'unknown')
                    and formation.provenance in ('canon', 'hypothesis', 'example'),
                    f'{key}: проверьте владельца, узел, масштаб и показатели формирования')
        for key, post in self.posts.items():
            require(post.owner in owners and post.node in nodes and isinstance(post.roster, list)
                    and bool(post.roster) and len(set(post.roster)) == len(post.roster)
                    and all(group in self.formations and self.formations[group].owner == post.owner
                            and self.formations[group].node == post.node
                            and self.formations[group].scale == 'ordinary' for group in post.roster),
                    f'{key}: проверьте владельца и состав смен поста')
            self.holders[key] = post.roster[0]
        require(len(set(self.holders.values())) == len(self.holders), 'Формирование занято на двух постах')
        occurrences = set()
        for contact in self.events:
            occurrence = (contact.turn, contact.node, contact.objective)
            require(integer(contact.turn, 1) and contact.node in nodes and isinstance(contact.objective, str)
                    and bool(contact.objective) and contact.metric in ('control', 'combat')
                    and isinstance(contact.sides, dict) and len(contact.sides) >= 2
                    and occurrence not in occurrences, 'Некорректное или повторное местное столкновение')
            occurrences.add(occurrence)
            conditions = [Condition(**record) for record in contact.when]
            require(not conditions or council is not None and all(
                condition.actor in contact.sides and condition.actor in council.resources
                and condition.resource in council.resources[condition.actor]
                and integer(condition.minimum, 1) for condition in conditions),
                'Контакт: некорректное условие готовности')
            self.conditions.append(conditions)
            for owner, groups in contact.sides.items():
                require(owner in owners and isinstance(groups, list) and bool(groups)
                        and len(groups) == len(set(groups))
                        and all(key in self.formations and self.formations[key].owner == owner
                                and (self.formations[key].node == contact.node or key in data.get('units', {}))
                                for key in groups),
                        'Контакт: проверьте местоположение и полномочия формирований')

        self.validate_resolutions(self.resolutions, require, integer)

    def validate_resolutions(self, resolutions, require, integer):
        seen = set()
        for result in resolutions:
            key = (result.turn, result.node, result.objective)
            require(integer(result.turn, 1) and key not in seen and any(
                event.node == result.node and event.objective == result.objective and event.turn < result.turn
                and (result.winner is None or result.winner in event.sides) for event in self.events),
                'Некорректный исход сцены')
            seen.add(key)

    def relief(self, key: str) -> str | None:
        roster = self.posts[key].roster
        offset = roster.index(self.holders[key]) + 1
        occupied = set(self.holders.values())
        return next((group for group in roster[offset:] + roster[:offset] if group not in occupied), None)

    def rotatable_posts(self, owner: str) -> frozenset[str]:
        return frozenset(key for key, post in self.posts.items() if post.owner == owner and self.relief(key))

    def rotate(self, owner, action) -> bool:
        key = action.resource
        if key not in self.posts or self.posts[key].owner != owner:
            return False
        next_holder = self.relief(key)
        if next_holder is None:
            return False
        self.holders[key] = next_holder
        return True

    def step(self, turn, note, external=(), occupied=None):
        for result in self.resolutions:
            if result.turn != turn:
                continue
            key = (result.node, result.objective)
            sides = self.pending.get(key, [])
            if not sides or (result.winner is not None and result.winner not in sides):
                note('scene_rejected', result.node, 'Нет открытой сцены для указанного исхода',
                     objective=result.objective)
                continue
            del self.pending[key]
            if result.winner is not None:
                self.claims.setdefault(result.node, {})[result.objective] = result.winner
            note('contact', result.node, 'Ведущий внёс исход сцены', objective=result.objective,
                 winner=result.winner, decision_source='gm')

        occupied = set() if occupied is None else occupied
        for index, contact in sorted(enumerate(self.events), key=lambda row: (row[1].node, row[1].objective)):
            conditions = self.conditions[index]
            if conditions:
                if index in self.fired or turn < contact.turn or not all(
                    self.council.resources[item.actor][item.resource] >= item.minimum for item in conditions
                ):
                    continue
                if not all(self.present(key, contact.node)
                           for group in contact.sides.values() for key in group):
                    continue
                self.fired.add(index)
            elif contact.turn != turn:
                continue
            if contact.node in external:
                self.pending[(contact.node, contact.objective)] = sorted(contact.sides)
                note('contact_pending', contact.node, 'Исход детальной сцены вводит ведущий',
                     objective=contact.objective, sides=contact.sides)
            else:
                self.resolve(contact, occupied, note)

    def clear_losses(self, key):
        for objectives in self.losses.values():
            for penalties in objectives.values():
                penalties.pop(key, None)

    def merge_losses(self, key, other):
        for objectives in self.losses.values():
            for penalties in objectives.values():
                if other in penalties:
                    penalties[key] = penalties.get(key, 0) + penalties.pop(other)

    def present(self, key, node):
        unit = self.units.units.get(key) if self.units is not None else None
        return (key in self.formations and self.formations[key].node == node
                and (unit is None or unit.mobility != 'flight' or unit.target is None))

    def roll(self, strength):
        rolls = {owner: self.rng.randint(1, 6) for owner in sorted(strength)}
        scores = {owner: strength[owner] + rolls[owner] * COMBAT_SCALE for owner in strength}
        first, second = sorted(scores, key=scores.get, reverse=True)
        return rolls, scores, first if scores[first] > scores[second] else None

    def resolve(self, contact, occupied, note, track_pending=True):
        participants = {key for groups in contact.sides.values() for key in groups}
        if (len(contact.sides) != 2 or participants & occupied
                or any(key not in self.formations or self.formations[key].scale != 'ordinary'
                       or track_pending and not self.present(key, contact.node) for key in participants)):
            if track_pending:
                self.pending[(contact.node, contact.objective)] = sorted(contact.sides)
            note('contact_pending', contact.node, 'Для разрешения контакта требуется решение ведущего',
                 objective=contact.objective, sides=contact.sides)
            return
        occupied.update(participants)
        penalties = self.losses.setdefault(contact.node, {}).setdefault(contact.objective, {})
        eligible = {owner: [key for key in groups if penalties.get(key, 0) < 2]
                    for owner, groups in contact.sides.items()}
        def effective(key):
            base = getattr(self.formations[key], contact.metric)
            if contact.metric == 'combat' and self.units is not None and key in self.units.units:
                base = min(base, self.units.units[key].readiness)
            return max(0, combat_points(base) - penalties.get(key, 0) * COMBAT_SCALE)

        strength = {owner: sum(effective(key) for key in groups) for owner, groups in eligible.items()}
        if not all(strength.values()):
            if track_pending:
                self.pending[(contact.node, contact.objective)] = sorted(contact.sides)
            note('contact_pending', contact.node, 'Обычный спор неприменим к одной из сторон',
                 objective=contact.objective,
                 strength={owner: combat_value(value) for owner, value in strength.items()})
            return
        rolls, scores, winner = self.roll(strength)
        if winner is not None:
            self.claims.setdefault(contact.node, {})[contact.objective] = winner
            for owner, groups in eligible.items():
                if owner != winner:
                    for key in groups:
                        penalties[key] = penalties.get(key, 0) + 1
        self.pending.pop((contact.node, contact.objective), None)
        note('contact', contact.node, 'Спор разрешён' if winner else 'Спор остаётся открытым',
                 objective=contact.objective, metric=contact.metric, rolls=rolls,
                 strength={owner: combat_value(value) for owner, value in strength.items()},
                 scores={owner: combat_value(value) for owner, value in scores.items()}, winner=winner)
        return winner

    def snapshot(self):
        version, words, gaussian = self.rng.getstate()
        return {
            'rng': [version, list(words), gaussian],
            **({'fired': sorted(self.fired)} if self.fired else {}),
            **({'pending': [[node, objective, sides] for (node, objective), sides in sorted(self.pending.items())]}
               if self.pending else {}),
            **({'posts': dict(self.holders)} if self.posts else {}),
            'claims': {node: dict(claims) for node, claims in self.claims.items()},
            'losses': {node: {objective: dict(groups) for objective, groups in objectives.items()}
                       for node, objectives in self.losses.items()},
        }

    def restore(self, state, require):
        expected = {'rng', 'claims', 'losses'} | ({'posts'} if self.posts else set())
        require(set(state) - {'fired', 'pending'} == expected, 'Неверное состояние столкновений')
        self.fired = set(state.get('fired', []))
        require(all(type(index) is int and 0 <= index < len(self.events) and self.conditions[index]
                    for index in self.fired), 'Неверный список начатых контактных событий')
        self.pending = {(node, objective): sides for node, objective, sides in state.get('pending', [])}
        require(all(any(event.node == node and event.objective == objective and sorted(event.sides) == sides
                        for event in self.events) for (node, objective), sides in self.pending.items()),
                'Некорректный список открытых сцен')
        holders = state.get('posts', {})
        require(set(holders) == set(self.posts) and len(set(holders.values())) == len(holders)
                and all(group in self.posts[key].roster for key, group in holders.items()),
                'Некорректное распределение формирований по постам')
        self.holders = dict(holders)
        version, words, gaussian = state['rng']
        self.rng.setstate((version, tuple(words), gaussian))
        self.claims = state['claims']
        self.losses = state['losses']
