"""Бои за узлы по приказам формирований."""

from dataclasses import asdict, dataclass, replace

from world_simulation.core.model import combat_points, combat_value, integer, named_records, require


OCCUPATION = 'военный контроль'


def combat_loss(engaged, own, enemy, side, winner):
    if not engaged or not enemy:
        return 0
    rate = 30 if winner is None else 20 if winner == side else 40
    divisor = (own + enemy) * 100
    loss = (engaged * enemy * rate + divisor // 2) // divisor
    return max(1, loss) if winner is not None and winner != side else loss


@dataclass(frozen=True)
class Assault:
    authority: str
    target: str
    opponent: str
    committed: bool
    position_reduction: int = 0


class Battles:
    def __init__(self, units):
        self.units = units
        self.assaults: dict[str, Assault] = {}

    def cancel(self, key):
        self.assaults.pop(key, None)

    def ready(self, key):
        unit = self.units.units[key]
        return unit.readiness > 0 and unit.mobility == 'ground'

    def position_bonus(self, node, defender, military_holder, defenders):
        sim = self.units.simulation
        if sim.map is None or not defenders:
            return 0, {}
        position = sim.map['places'][node]
        holder = military_holder if military_holder is not None else position.get('owner')
        if holder not in (None, defender):
            return 0, {}
        forts = sim.fortifications
        if forts is None:
            return sim.settlements.defense(node, combat_points(position.get('defense_bonus', 0))), {}
        if node not in forts.sites:
            return forts.defense(node, 0), {}
        people = sum(forts.available_people(key) for key in defenders)
        bonus = forts.defense(node, people)
        return bonus, {'fortification': dict(level=forts.states[node].level,
                                             durability=combat_value(forts.remaining(node)),
                                             garrison=people, defense=combat_value(bonus))}

    def flank_bonus(self, node, attackers):
        regional_map = self.units.simulation.map
        if regional_map is None:
            return 0
        origins = {self.units.forms[key].node for key in attackers} - {node}
        if len(origins) < 2:
            return 0
        return combat_points(regional_map['places'][node].get('flank_bonus', 0))

    def step(self, turn, arrivals, occupied, note):
        by_node = {}
        for key in sorted(arrivals):
            assault = self.assaults[key]
            if not self.ready(key):
                self.cancel(key)
                note('unit_blocked', key, 'Приказ на захват прекращён: утрачена боеготовность', target=assault.target)
                continue
            form = self.units.forms[key]
            by_node.setdefault(assault.target, {}).setdefault((form.owner, assault.opponent), []).append(key)
        for node, groups in sorted(by_node.items()):
            if len(groups) != 1:
                note('battle_pending', node, 'Конкурирующие приказы о захвате узла',
                     attackers=sorted(key for group in groups.values() for key in group))
                continue
            (owner, opponent), attackers = next(iter(groups.items()))
            contacts = self.units.contacts
            holder = contacts.claims.get(node, {}).get(OCCUPATION)
            if node in self.units.simulation.settlements.sites:
                holder = self.units.node_holder(node)
            if holder is None:
                holder = self.units.fort_holder(node)
            if holder is not None and holder not in (owner, opponent):
                note('battle_pending', node, 'Узел удерживает третья сторона', attackers=attackers)
                continue
            present = sorted(key for key, form in self.units.forms.items()
                             if form.owner == opponent and contacts.present(key, node))
            if (self.units.simulation.scales.focus.get(node) == 'pf2e'
                    or any(self.units.forms[key].scale != 'ordinary' or key not in self.units.units
                           for key in present)):
                note('battle_pending', node, 'Бой за узел требует разрешения ведущего', attackers=attackers)
                continue
            defenders = [key for key in present if self.units.units[key].target is None
                         and self.units.units[key].readiness > 0]
            participants = attackers + defenders
            if occupied.intersection(participants):
                note('battle_pending', node, 'Формирование уже участвовало в столкновении')
                continue
            occupied.update(participants)
            sides = {owner: attackers, opponent: defenders}
            engaged = {key: combat_points(self.units.units[key].readiness) for key in participants}
            strength = {side: sum(engaged[key] for key in keys) for side, keys in sides.items()}
            position, fort_record = self.position_bonus(node, opponent, holder, defenders)
            reduction = min(position, max(self.assaults[key].position_reduction for key in attackers))
            defense = position - reduction
            flank = self.flank_bonus(node, attackers) if defenders else 0
            effective = {owner: strength[owner] + flank, opponent: strength[opponent] + defense}
            if defenders:
                rolls, scores, winner = contacts.roll(effective)
            else:
                rolls, scores, winner = {}, strength, owner
            bonuses = {}
            if position:
                bonuses[opponent] = combat_value(defense)
            if flank:
                bonuses[owner] = combat_value(flank)
            position_record = {'position_bonus': bonuses} if bonuses else {}
            if reduction:
                position_record['siege_reduction'] = combat_value(reduction)
            if winner is not None:
                contacts.claims.setdefault(node, {})[OCCUPATION] = winner
            losses = contacts.casualties(sides, engaged, effective, winner)
            for side, keys in sides.items():
                for key in keys:
                    unit = self.units.units[key]
                    form = self.units.forms[key]
                    assault = self.assaults.get(key)
                    if side != owner and not unit.readiness and assault is not None:
                        self.cancel(key)
                    if side == owner:
                        if winner == owner:
                            self.units.forms[key] = replace(form, node=node)
                            note('unit_move', key, 'Формирование заняло узел', node=node)
                        if winner == owner or not assault.committed or not unit.readiness:
                            self.cancel(key)
                    contacts.report(key, winner, losses, note, kind='battle_report', text='Получен исход боя за узел',
                                    node=node, continuing=key in self.assaults, **position_record)
            note('battle', node, 'Бой за узел' if defenders else 'Узел занят без боя',
                 turn=turn, sides=sides, rolls=rolls, winner=winner, **losses,
                 strength={side: combat_value(points) for side, points in strength.items()},
                 scores={side: combat_value(points) for side, points in scores.items()},
                 **position_record, **fort_record)

    def snapshot(self):
        return {key: {field: value for field, value in asdict(assault).items()
                      if field != 'position_reduction' or value}
                for key, assault in self.assaults.items()}

    def restore(self, state):
        assaults = named_records(state, 'assaults', Assault)
        for key, assault in assaults.items():
            require(key in self.units.units and self.ready(key)
                    and isinstance(assault.authority, str) and bool(assault.authority)
                    and assault.target in self.units.simulation.nodes
                    and isinstance(assault.opponent, str) and bool(assault.opponent)
                    and type(assault.committed) is bool and integer(assault.position_reduction)
                    and (not assault.position_reduction
                         or assault.position_reduction == self.units.sieges.works_value(assault.target))
                    and self.units.units[key].target in (None, assault.target),
                    'Некорректное состояние приказа на захват')
        self.assaults = assaults
