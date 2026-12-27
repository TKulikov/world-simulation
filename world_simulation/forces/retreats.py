"""Выход с проигранной позиции и сдача отдельного отряда."""

from dataclasses import asdict, dataclass, replace

from world_simulation.forces.prisoners import Prisoners
from world_simulation.forces.records import UnitOrder


@dataclass(frozen=True)
class Withdrawal:
    war: str
    owner: str
    opponent: str
    node: str
    since: int
    approaches: list[str]
    blocked_turns: int = 0


class Retreats:
    def __init__(self, units):
        self.units = units
        self.sim = units.simulation
        self.rules = {key: war.retreat for key, war in self.sim.wars.rules.items() if war.retreat}
        self.active: dict[str, Withdrawal] = {}
        self.surrenders: list[UnitOrder] = []
        self.prisoners = Prisoners(units)

    def interrupt(self, key, note):
        units = self.units
        units.stop(units.units[key])
        units.battles.cancel(key)
        units.marches.pop(key, None)
        units.sieges.cancel(key, note)
        if self.sim.siege_parks is not None:
            self.sim.siege_parks.cancel(key, note)
        units.contacts.vacate(key, note)
        if key in units.reinforcement_transfers:
            units.reinforcements.cancel(key, note, 'retreat')

    def affected(self, key, *, crossing):
        unit = self.units.units.get(key)
        return (unit is not None and self.sim.mobility.ground_capable(key) and self.units.forms[key].troops
                and (crossing or key not in self.active))

    def defeat(self, war, winner, sides, node, note, *, approaches=(), crossing=False):
        """После потерь. На дороге и при неудачном штурме отряд уже у исходного узла."""
        if war not in self.rules or winner is None:
            return
        units = self.units
        owner = next(side for side in sides if side != winner)
        for key in sorted(sides[owner]):
            if not self.affected(key, crossing=crossing):
                continue
            unit, form = units.units[key], units.forms[key]
            before = unit.readiness
            unit.readiness = self.rules[war].after_defeat(before)
            withdraw = not crossing and form.node == node
            if withdraw:
                self.interrupt(key, note)
                self.active[key] = Withdrawal(war, owner, winner, node, self.sim.turn, sorted(approaches))
            elif not crossing:
                units.battles.cancel(key)
            note('unit_routed', key, 'Нужно покинуть позицию' if withdraw else 'Отряд отошёл к началу перехода',
                 war=war, owner=owner, opponent=winner, node=form.node, before=before,
                 readiness=unit.readiness, withdrawal=withdraw,
                 **({'approaches': sorted(approaches)} if withdraw else {}))

    def pressed(self, state):
        units = self.units
        return any(form.owner == state.opponent and key in units.units
                   and units.contacts.present(key, state.node) and units.battles.ready(key)
                   for key, form in units.forms.items())

    def end(self, key, reason, note):
        state = self.active.pop(key)
        messages = {'arrived': 'Отряд вышел с проигранной позиции', 'relief': 'Противник больше не удерживает отряд',
                    'ceasefire': 'При прекращении огня обязательный отход снят',
                    'disbanded': 'В строю не осталось людей', 'owner': 'Сменился владелец отряда'}
        note('withdrawal_ended', key, messages[reason], war=state.war, reason=reason,
             node=self.units.forms[key].node, owner=state.owner)

    def prune(self, note):
        for key, state in sorted(self.active.items()):
            form = self.units.forms[key]
            if not form.troops:
                self.units.stop(self.units.units[key])
                self.end(key, 'disbanded', note)
            elif form.owner != state.owner:
                self.end(key, 'owner', note)
            elif not self.sim.wars.hostile(state.owner, state.opponent):
                self.end(key, 'ceasefire', note)
            elif self.units.units[key].target is None and not self.pressed(state):
                self.end(key, 'relief', note)

    def safe_destination(self, key, target):
        state = self.active[key]
        sim, units = self.sim, self.units
        return (target not in state.approaches and not sim.scales.is_tactical(target)
                and units.node_holder(target) in (None, state.owner)
                and sim.politics.allows_move(state.owner, target, units.units[key])
                and not any(sim.wars.hostile(state.owner, form.owner) and units.contacts.present(other, target)
                            for other, form in units.forms.items()))

    def exits(self, key, *, live=True):
        """В первую очередь свои позиции. Для каждой дороги действуют обычные условия отхода."""
        state = self.active[key]
        units, sim = self.units, self.sim
        unit = units.units[key]
        speed = units.movement.speed(key)
        if not speed or unit.target is not None or sim.scales.is_tactical(state.node):
            return []
        choices = {}
        for edge, road in sim.edges.items():
            if state.node not in road.nodes or not units.movement.allowed(unit, edge, state.owner, live=live):
                continue
            target = road.nodes[1 - road.nodes.index(state.node)]
            if not self.safe_destination(key, target):
                continue
            if unit.reserve < unit.upkeep and not (
                    road.cost <= speed and units.supply_crises.allows_withdrawal(key, target)):
                continue
            choices[target] = min(choices.get(target, road.cost), road.cost)
        return sorted(choices, key=lambda node: (units.node_holder(node) != state.owner, choices[node], node))

    def start(self, note):
        """Сначала командир мог сам выбрать выход. Остальные получают обычный приказ retreat."""
        for key, state in sorted(self.active.items()):
            if self.units.units[key].target is not None:
                continue
            targets = self.exits(key, live=False)
            if not targets:
                continue
            commander = self.sim.allegiances.commander(key, state.owner)
            order = UnitOrder(self.sim.turn, commander, key, 'retreat', targets[0])
            if self.units.issue(key, order, note):
                note('unit_retreat', key, 'Начат автоматический отход', war=state.war,
                     node=state.node, target=targets[0], owner=state.owner)

    def pocket_opponents(self, key, *, verify=False):
        pockets = self.sim.pockets
        if not self.rules or pockets is None:
            return []
        return pockets.opponents(key, self.rules, verify=verify)

    def encircled(self, key):
        if key in self.active:
            return self.active[key].blocked_turns > 0
        return key in self.units.units and bool(self.pocket_opponents(key))

    def surrender_to(self, key, *, verify=False):
        units = self.units
        form, unit = units.forms[key], units.units[key]
        if (not form.troops or not self.sim.mobility.ground_capable(key) or unit.target is not None
                or self.sim.scales.is_tactical(form.node)
                or self.sim.allegiances.commander(key, form.owner) != form.owner):
            return None
        if state := self.active.get(key):
            if self.pressed(state) and not self.exits(key):
                return state.opponent
            return None
        opponents = self.pocket_opponents(key, verify=verify)
        return opponents[0] if len(opponents) == 1 else None

    def capture(self, key, opponent, reason, note):
        war = self.sim.wars.between(self.units.forms[key].owner, opponent)
        self.interrupt(key, note)
        self.active.pop(key, None)
        self.prisoners.capture(key, war, opponent, reason, note)

    def advance(self, note):
        """Решаем судьбу отрядов после всех боёв. За время хода могла подойти помощь."""
        self.prune(note)
        captures = {}
        for order in sorted(self.surrenders, key=lambda row: row.unit):
            if self.units.commands.resolve_order(order, note):
                captures[order.unit] = (order.opponent, 'surrender')
        self.surrenders.clear()
        for key, state in sorted(self.active.items()):
            unit = self.units.units[key]
            if key in captures or self.sim.scales.is_tactical(state.node):
                continue
            blocked = unit.target is None and not self.exits(key)
            turns = state.blocked_turns + 1 if blocked else 0
            if turns == state.blocked_turns:
                continue
            self.active[key] = replace(state, blocked_turns=turns)
            limit = self.rules[state.war].capture_after
            note('unit_encircled' if blocked else 'withdrawal_open', key,
                 'Нет пути отхода' if blocked else 'Путь отхода открыт', node=state.node,
                 war=state.war, owner=state.owner, opponent=state.opponent,
                 blocked_turns=turns, capture_after=limit)
            if turns >= limit:
                captures[key] = (state.opponent, 'encirclement')
            elif turns <= 1 or turns == limit - 1:
                commander = self.sim.allegiances.commander(key, state.owner)
                note('field_report', commander, 'Отряд окружён' if blocked else 'Появился выход из окружения',
                     unit=key, node=state.node, blocked_turns=turns, capture_after=limit)
        for key, (opponent, reason) in sorted(captures.items()):
            self.capture(key, opponent, reason, note)

    def describe(self, key):
        if not self.rules:
            return {}
        row = {}
        if state := self.active.get(key):
            row['withdrawal'] = dict(opponent=state.opponent, since=state.since,
                                     blocked_turns=state.blocked_turns, exits=self.exits(key),
                                     capture_after=self.rules[state.war].capture_after)
        elif opponents := self.pocket_opponents(key):
            row['pocket'] = opponents
        if row and (opponent := self.surrender_to(key)):
            row['surrender_to'] = opponent
        return row

    def snapshot(self):
        return {
            **({'withdrawals': {key: asdict(row) for key, row in sorted(self.active.items())}}
               if self.active else {}),
            **({'prisoners': self.prisoners.snapshot()} if self.prisoners.held else {}),
        }
