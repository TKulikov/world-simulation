"""Местные споры двух согласованных сторон в общем календаре."""

from dataclasses import asdict, dataclass, field
from random import Random

from world_simulation.core.model import COMBAT_SCALE, combat_points, combat_value
from world_simulation.forces.battles import DISPUTE_OBJECTIVE, OCCUPATION, combat_loss
from world_simulation.forces.troops import TroopBalance, Troops
from world_simulation.politics.wars import Wars
from world_simulation.world.records import Condition


MEETING_OBJECTIVE = 'встреча'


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
    def __init__(self, data, owners, nodes, named_records, require, integer, council=None, *, wars=None, places=None):
        seed = data['seed']
        require(type(seed) is int, 'seed: требуется целое число')
        self.rng = Random(seed)
        self.legacy_through = 0
        self.troops = Troops(data)
        self.formations = named_records(data, 'formations', Formation)
        self.posts = named_records(data, 'posts', Post) if 'posts' in data else {}
        self.holders: dict[str, str | None] = {}
        self.claims: dict[str, dict[str, str]] = {}
        self.losses: dict[str, dict[str, dict[str, int]]] = {}
        self.council = council
        self.owners = set(owners)
        self.wars = wars if wars is not None else Wars(data, owners)
        self.places = places if places is not None else data.get('map', {}).get('places', {})
        self.units = None
        self.fired: set[int] = set()
        self.pending: dict[tuple[str, str], list[str]] = {}
        self.pending_combat: set[tuple[str, str]] = set()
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
            require(integer(result.turn, 1) and key not in seen
                    and (result.winner is None or isinstance(result.winner, str)),
                    'Некорректный исход сцены')
            if result.objective == DISPUTE_OBJECTIVE:
                require(result.winner is None or result.winner in self.owners, 'Некорректный исход спора штурма')
            else:
                require(any(event.node == result.node and event.objective == result.objective
                            and event.turn < result.turn
                            and (result.winner is None or result.winner in event.sides)
                            for event in self.events), 'Некорректный исход сцены')
            seen.add(key)

    def relief(self, key: str) -> str | None:
        roster = self.posts[key].roster
        holder = self.holders[key]
        offset = roster.index(holder) + 1 if holder is not None else 0
        occupied = set(self.holders.values())
        return next((group for group in roster[offset:] + roster[:offset] if group not in occupied
                     and (self.units is None or group not in self.units.retreats.active)
                     and self.present(group, self.posts[key].node)), None)

    def vacate(self, key, note):
        for post, holder in self.holders.items():
            if holder == key:
                self.holders[post] = None
                note('post_vacated', key, 'Формирование оставило пост', post=post, node=self.posts[post].node)

    def rotatable_posts(self, owner: str) -> frozenset[str]:
        return frozenset(key for key, post in self.posts.items() if post.owner == owner and self.relief(key))

    def rotate(self, owner, action) -> bool:
        key = action.resource
        if key not in self.posts or self.posts[key].owner != owner:
            return False
        if self.units is not None and self.units.node_holder(self.posts[key].node) not in (None, owner):
            return False
        next_holder = self.relief(key)
        if next_holder is None:
            return False
        self.holders[key] = next_holder
        return True

    @staticmethod
    def military(contact):
        return contact.metric == 'combat' or contact.objective == OCCUPATION

    def node_holder(self, node):
        owner = self.places.get(node, {}).get('owner')
        return self.claims.get(node, {}).get(OCCUPATION, owner)

    def outside_holder(self, node, objective, sides):
        if objective == OCCUPATION:
            holder = self.node_holder(node)
            if holder is not None and holder not in sides:
                return holder
        return None

    def combat_limit(self, contact):
        if not self.wars.enabled or not self.military(contact):
            return None
        if not self.wars.combat_allowed(contact.sides):
            return 'Стороны столкновения не находятся в состоянии войны'
        if self.outside_holder(contact.node, contact.objective, contact.sides):
            return 'Узел удерживает третья сторона'
        if any(key not in self.formations or self.formations[key].owner != side
               for side, group in contact.sides.items() for key in group):
            return 'Изменился состав или владелец формирований'
        return None

    def defer(self, contact, note, text, *, track_pending=True, **details):
        key = (contact.node, contact.objective)
        if track_pending:
            self.pending[key] = sorted(contact.sides)
            if self.wars.enabled and self.military(contact):
                self.pending_combat.add(key)
            else:
                self.pending_combat.discard(key)
        if self.wars.enabled:
            details.update(metric=contact.metric, sides=contact.sides)
        elif 'strength' not in details:
            details['sides'] = contact.sides
        # Для остановки колонн на дороге нет отдельной сцены в scene_resolutions.
        kind = 'crossing_standoff' if self.wars.enabled and not track_pending else 'contact_pending'
        note(kind, contact.node, text, objective=contact.objective, **details)

    def prune_combats(self, note):
        for key in sorted(self.pending_combat):
            sides = self.pending[key]
            holder = self.outside_holder(*key, sides)
            if holder is not None or not self.wars.combat_allowed(sides):
                self.pending_combat.remove(key)
                del self.pending[key]
                text = ('Военная сцена закрыта при переходе узла к третьей стороне' if holder is not None
                        else 'Военная сцена закрыта после прекращения огня')
                note('contact_cancelled', key[0], text, objective=key[1], sides=sides,
                     **({'holder': holder} if holder is not None else {}))

    def step(self, turn, note, external=(), occupied=None):
        # За время исполнения приказов держатель узла мог смениться.
        self.prune_combats(note)
        for result in self.resolutions:
            if result.turn != turn:
                continue
            key = (result.node, result.objective)
            sides = self.pending.get(key, [])
            if not sides or (result.winner is not None and result.winner not in sides):
                note('scene_rejected', result.node, 'Нет открытой сцены для указанного исхода',
                     objective=result.objective)
                continue
            war = self.wars.reference(sides) if key in self.pending_combat else {}
            del self.pending[key]
            self.pending_combat.discard(key)
            if result.winner is not None:
                self.claims.setdefault(result.node, {})[result.objective] = result.winner
            note('contact', result.node, 'Ведущий внёс исход сцены', objective=result.objective,
                 winner=result.winner, decision_source='gm', **war)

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
            if reason := self.combat_limit(contact):
                note('contact_blocked', contact.node, reason,
                     objective=contact.objective, sides=sorted(contact.sides))
                continue
            if contact.node in external:
                self.defer(contact, note, 'Исход детальной сцены вводит ведущий')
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
        if self.units is not None and key in self.units.units:
            self.units.set_composition(key, after)
        else:
            self.formations[key] = after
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
        care = getattr(self.units, 'simulation', None) if self.units is not None else None
        care = care.care if care is not None else None
        if care is not None:
            wounded_map = {}
            wf = getattr(getattr(self.units, 'simulation', None), 'warfare', None)
            for key, lost in troops.items():
                if wf is not None and not wf.unit_trait(key, 'heal'):
                    continue
                row = {kind: count * care.percent // 100 for kind, count in lost.items()
                       if count * care.percent // 100 > 0}
                if row:
                    wounded_map[key] = row
            if wounded_map:
                return dict(combat_losses=combat, troop_losses=troops,
                            branch_losses=branches, wounded_troops=wounded_map)
        return dict(combat_losses=combat, troop_losses=troops, branch_losses=branches)

    def report(self, key, winner, losses, note, *, kind, text, **details):
        """Донесение командиру содержит только состав его формирования."""
        form = self.formations[key]
        commander = form.owner
        if self.units is not None and key in self.units.units:
            commander = self.units.simulation.allegiances.commander(key, form.owner)
            readiness = self.units.units[key].readiness
            # Донесение предшествует записи об отходе, но командиру нужен итог боя.
            retreats = self.units.retreats
            rule = retreats.rules.get(self.wars.between(form.owner, winner))
            if rule and retreats.affected(key, crossing='edge' in details):
                readiness = rule.after_defeat(readiness)
            details['readiness'] = readiness
        note(kind, commander, text, unit=key, winner=winner, combat=form.combat,
             combat_lost=losses['combat_losses'].get(key, 0), headcount=sum(form.troops.values()),
             troop_losses=losses['troop_losses'].get(key, {}),
             branch_losses=losses['branch_losses'].get(key, {}), **details)

    def resolve(self, contact, occupied, note, track_pending=True, *, meeting=False):
        positional = track_pending or meeting
        participants = {key for groups in contact.sides.values() for key in groups}
        if (len(contact.sides) != 2 or participants & occupied
                or any(key not in self.formations or self.formations[key].scale != 'ordinary'
                       or positional and not self.present(key, contact.node) for key in participants)):
            if meeting:
                text = 'Встреча в узле осталась без боя'
            else:
                text = ('Встречные колонны остановились без боя' if self.wars.enabled and not track_pending
                        else 'Для разрешения контакта требуется решение ведущего')
            self.defer(contact, note, text, track_pending=track_pending and not meeting)
            return
        occupied.update(participants)
        penalties = self.losses.setdefault(contact.node, {}).setdefault(contact.objective, {})
        eligible = {owner: [key for key in groups if penalties.get(key, 0) < 2]
                    for owner, groups in contact.sides.items()}
        def effective(key):
            if (not self.formations[key].troops or positional and self.units is not None
                    and key in self.units.retreats.active):
                return 0
            base = getattr(self.formations[key], contact.metric)
            if (contact.metric == 'combat' and contact.turn > self.legacy_through
                    and self.units is not None and key in self.units.units):
                base = min(base, self.units.units[key].readiness)
            return max(0, combat_points(base) - penalties.get(key, 0) * COMBAT_SCALE)

        engaged = {key: effective(key) for key in participants}
        strength = {owner: sum(engaged[key] for key in groups) for owner, groups in eligible.items()}
        if not all(strength.values()):
            self.defer(contact, note, 'Обычный спор неприменим к одной из сторон',
                       track_pending=track_pending and not meeting,
                       strength={owner: combat_value(value) for owner, value in strength.items()})
            return
        rolls, scores, winner = self.roll(strength)
        losses = {}
        if contact.metric == 'combat' and contact.turn > self.legacy_through:
            losses = self.casualties(eligible, engaged, strength, winner)
            location = {'node' if positional else 'edge': contact.node}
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
            if not meeting:
                self.claims.setdefault(contact.node, {})[contact.objective] = winner
            for owner, groups in eligible.items():
                if owner != winner:
                    for key in groups:
                        penalties[key] = penalties.get(key, 0) + 1
        if track_pending:
            self.pending.pop((contact.node, contact.objective), None)
            self.pending_combat.discard((contact.node, contact.objective))
        war = self.wars.reference(contact.sides) if self.military(contact) else {}
        retreat = self.units is not None and war.get('war') in self.units.retreats.rules
        note('contact', contact.node, 'Спор разрешён' if winner else 'Спор остаётся открытым',
                 objective=contact.objective, metric=contact.metric, rolls=rolls, **losses, **war,
                 **({'sides': contact.sides} if war else {}),
                 **({'crossing': True} if retreat and not positional else {}),
                 strength={owner: combat_value(value) for owner, value in strength.items()},
                 scores={owner: combat_value(value) for owner, value in scores.items()}, winner=winner)
        if retreat and contact.metric == 'combat':
            self.units.retreats.defeat(war['war'], winner, eligible, contact.node, note,
                                       crossing=not positional)
        return winner

    def node_meetings(self, turn, occupied, note):
        if not self.wars.enabled or self.units is None:
            return
        units = self.units
        sim = units.simulation
        by_node = {}
        irregular = getattr(units.simulation, 'irregular', None)
        for key, form in self.formations.items():
            if (key in units.units and form.scale == 'ordinary' and key not in occupied
                    and key not in units.retreats.active and self.present(key, form.node)
                    and (irregular is None or not irregular.concealed(key))):
                by_node.setdefault(form.node, {}).setdefault(form.owner, []).append(key)
        assault_targets = {assault.target for assault in units.battles.assaults.values()}
        scene_nodes = {event.node for index, event in enumerate(self.events)
                       if (event.turn == turn and not self.conditions[index])
                       or self.conditions[index] and index not in self.fired}
        pending_nodes = {node for node, _ in self.pending}
        for node, groups in sorted(by_node.items()):
            if (node in assault_targets or node in scene_nodes or node in pending_nodes
                    or sim.scales.is_tactical(node)):
                continue
            sides = {owner: sorted(keys) for owner, keys in sorted(groups.items()) if keys}
            owners = sorted(sides)
            links = {owner: {other for other in owners if other != owner and self.wars.hostile(owner, other)}
                     for owner in owners}
            seen = set()
            for owner in owners:
                if owner in seen or not links[owner]:
                    continue
                stack, component = [owner], set()
                while stack:
                    current = stack.pop()
                    if current in component:
                        continue
                    component.add(current)
                    stack.extend(links[current] - component)
                seen |= component
                local = {side: sides[side] for side in sorted(component)}
                if not any(key in units.movement.arrived for keys in local.values() for key in keys):
                    continue
                self.resolve(Contact(turn, node, MEETING_OBJECTIVE, 'combat', local),
                             occupied, note, track_pending=False, meeting=True)

    def snapshot(self):
        version, words, gaussian = self.rng.getstate()
        return {
            'rng': [version, list(words), gaussian],
            **({'formations': {key: asdict(form) for key, form in self.formations.items()}}
               if self.units is None else {}),
            **({'fired': sorted(self.fired)} if self.fired else {}),
            **({'pending': [[node, objective, sides] for (node, objective), sides in sorted(self.pending.items())]}
               if self.pending else {}),
            **({'pending_combat': [list(key) for key in sorted(self.pending_combat)]}
               if self.pending_combat else {}),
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
        optional = {'fired', 'pending'}
        if self.wars.enabled:
            optional.add('pending_combat')
        require(set(state) - optional == expected, 'Неверное состояние столкновений')
        self.fired = set(state.get('fired', []))
        require(all(type(index) is int and 0 <= index < len(self.events) and self.conditions[index]
                    for index in self.fired), 'Неверный список начатых контактных событий')
        pending = state.get('pending', [])
        require(isinstance(pending, list) and all(
            isinstance(row, list) and len(row) == 3 and isinstance(row[0], str) and isinstance(row[1], str)
            and isinstance(row[2], list) for row in pending), 'Некорректный список открытых сцен')
        self.pending = {(node, objective): sides for node, objective, sides in pending}
        require(len(self.pending) == len(pending) and all(
                any(event.node == node and event.objective == objective and sorted(event.sides) == sides
                    for event in self.events) for (node, objective), sides in self.pending.items()),
                'Некорректный список открытых сцен')
        if self.wars.enabled:
            military = state.get('pending_combat', [])
            require(isinstance(military, list) and all(
                isinstance(key, list) and len(key) == 2 and all(isinstance(item, str) for item in key)
                for key in military), 'Некорректный список открытых военных сцен')
            self.pending_combat = {tuple(key) for key in military}
            require(len(self.pending_combat) == len(military) and self.pending_combat <= self.pending.keys() and all(
                any((event.node, event.objective) == key and sorted(event.sides) == sides
                    and self.military(event) == (key in self.pending_combat) for event in self.events)
                and (key not in self.pending_combat or self.wars.combat_allowed(sides))
                for key, sides in self.pending.items()), 'Некорректное состояние открытых военных сцен')
        holders = state.get('posts', {})
        occupied = [group for group in holders.values() if group is not None]
        can_vacate = (self.units is not None and (self.units.retreats.rules or any(
            war.surrender is not None for war in self.wars.rules.values())))
        require(set(holders) == set(self.posts) and len(set(occupied)) == len(occupied)
                and all(group in self.posts[key].roster or group is None and can_vacate
                        for key, group in holders.items()),
                'Некорректное распределение формирований по постам')
        self.holders = dict(holders)
        version, words, gaussian = state['rng']
        self.rng.setstate((version, tuple(words), gaussian))
        self.claims = state['claims']
        self.losses = state['losses']
