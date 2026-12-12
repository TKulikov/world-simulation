"""Местные споры двух согласованных сторон в общем календаре."""

from dataclasses import asdict, dataclass, field
from random import Random

from world_simulation.core.model import COMBAT_SCALE, combat_points, combat_value
from world_simulation.forces.battles import combat_loss
from world_simulation.forces.troops import TroopBalance, Troops
from world_simulation.world.records import Condition


@dataclass(frozen=True)
class Formation:
    owner: str
    node: str
    control: int
    scale: str
    provenance: str
    combat: int | float | None = None
    card: dict | None = None
    troops: dict[str, int] | None = None
    branch_limits: dict[str, int] | None = None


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
        self.legacy_through = 0
        self.troops = Troops(data)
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
            for name in ('troops', 'branch_limits', 'combat'):
                require(name not in data['formations'][key] or getattr(formation, name) is not None,
                        f'{key}: {name} не может быть null')
            require(formation.owner in owners and formation.node in nodes
                    and integer(formation.control)
                    and formation.scale in ('ordinary', 'exceptional', 'unknown')
                    and formation.provenance in ('canon', 'hypothesis', 'example'),
                    f'{key}: проверьте владельца, узел, масштаб и показатели формирования')
            self.formations[key] = self.troops.prepare(key, formation)
        self.balance = TroopBalance(self.troops, self.formations)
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
        return next((group for group in roster[offset:] + roster[:offset] if group not in occupied
                     and self.present(group, self.posts[key].node)), None)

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
                and (self.formations[key].scale != 'ordinary' or bool(self.formations[key].troops))
                and (unit is None or unit.target is None))

    def roll(self, strength):
        rolls = {owner: self.rng.randint(1, 6) for owner in sorted(strength)}
        scores = {owner: strength[owner] + rolls[owner] * COMBAT_SCALE for owner in strength}
        first, second = sorted(scores, key=scores.get, reverse=True)
        return rolls, scores, first if scores[first] > scores[second] else None

    def lose_people(self, key, number, *, desertion=False):
        form = self.formations[key]
        after, lost = self.troops.losses(form, number, desertion=desertion)
        self.formations[key] = after
        if self.units is not None and key in self.units.units:
            unit = self.units.units[key]
            unit.readiness = min(unit.readiness, after.combat)
        return lost, combat_value(combat_points(form.combat) - combat_points(after.combat))

    def casualties(self, sides, engaged, strength, winner):
        """Все потери считаются по силам сторон до столкновения."""
        combat, troops, branches = {}, {}, {}
        for side, keys in sides.items():
            enemy = next(value for owner, value in strength.items() if owner != side)
            for key in keys:
                people = self.troops.engaged(self.formations[key], engaged[key])
                number = combat_loss(people, strength[side], enemy, side, winner)
                if number:
                    troops[key], combat[key] = self.lose_people(key, number)
                    branches[key] = self.troops.by_branch(troops[key])
        return dict(combat_losses=combat, troop_losses=troops, branch_losses=branches)

    def report(self, key, winner, losses, note, *, kind, text, **details):
        """Донесение командиру содержит только состав его формирования."""
        form = self.formations[key]
        commander = form.owner
        if self.units is not None and key in self.units.units:
            commander = self.units.simulation.allegiances.commander(key, form.owner)
            details['readiness'] = self.units.units[key].readiness
        note(kind, commander, text, unit=key, winner=winner, combat=form.combat,
             combat_lost=losses['combat_losses'].get(key, 0), headcount=sum(form.troops.values()),
             troop_losses=losses['troop_losses'].get(key, {}),
             branch_losses=losses['branch_losses'].get(key, {}), **details)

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
            if not self.formations[key].troops:
                return 0
            base = getattr(self.formations[key], contact.metric)
            if (contact.metric == 'combat' and contact.turn > self.legacy_through
                    and self.units is not None and key in self.units.units):
                base = min(base, self.units.units[key].readiness)
            return max(0, combat_points(base) - penalties.get(key, 0) * COMBAT_SCALE)

        engaged = {key: effective(key) for key in participants}
        strength = {owner: sum(engaged[key] for key in groups) for owner, groups in eligible.items()}
        if not all(strength.values()):
            if track_pending:
                self.pending[(contact.node, contact.objective)] = sorted(contact.sides)
            note('contact_pending', contact.node, 'Обычный спор неприменим к одной из сторон',
                 objective=contact.objective,
                 strength={owner: combat_value(value) for owner, value in strength.items()})
            return
        rolls, scores, winner = self.roll(strength)
        losses = {}
        if contact.metric == 'combat' and contact.turn > self.legacy_through:
            losses = self.casualties(eligible, engaged, strength, winner)
            location = {'node' if track_pending else 'edge': contact.node}
            for groups in eligible.values():
                for key in groups:
                    self.report(key, winner, losses, note, kind='contact_report', text='Получен исход столкновения',
                                objective=contact.objective, **location)
            if self.units is not None:
                for key in losses['troop_losses']:
                    if key in self.units.units and not self.formations[key].troops:
                        self.units.battles.cancel(key)
                        self.units.marches.pop(key, None)
                        self.units.stop(self.units.units[key])
        if winner is not None:
            self.claims.setdefault(contact.node, {})[contact.objective] = winner
            for owner, groups in eligible.items():
                if owner != winner:
                    for key in groups:
                        penalties[key] = penalties.get(key, 0) + 1
        self.pending.pop((contact.node, contact.objective), None)
        note('contact', contact.node, 'Спор разрешён' if winner else 'Спор остаётся открытым',
                 objective=contact.objective, metric=contact.metric, rolls=rolls, **losses,
                 strength={owner: combat_value(value) for owner, value in strength.items()},
                 scores={owner: combat_value(value) for owner, value in scores.items()}, winner=winner)
        return winner

    def snapshot(self):
        version, words, gaussian = self.rng.getstate()
        return {
            'rng': [version, list(words), gaussian],
            **({'formations': {key: asdict(form) for key, form in self.formations.items()}}
               if self.units is None else {}),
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
        if self.units is None:
            expected.add('formations')
            require(isinstance(state.get('formations'), dict)
                    and state['formations'].keys() == self.formations.keys(),
                    'Некорректное состояние местных формирований')
            for key, form in self.formations.items():
                saved = state['formations'][key]
                require(isinstance(saved, dict) and saved.keys() == asdict(form).keys(),
                        'Некорректный состав местного формирования')
                self.formations[key] = self.troops.prepare(key, Formation(**saved), saved=True)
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
