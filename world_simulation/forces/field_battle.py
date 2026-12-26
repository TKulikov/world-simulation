"""Ширина фронта, местность, совместимость родов войск, резерв и подготовка обороны."""

from dataclasses import dataclass

from world_simulation.core.model import combat_points, combat_value, integer, require
from world_simulation.forces.troops import rounded


@dataclass(frozen=True)
class BranchRule:
    compatible: tuple[str, ...] = ()
    synergy: float = 0.0
    isolated_penalty: float = 0.0


class FieldBattle:
    LOSS_DEFAULT = ('move', 'march', 'attack', 'besiege', 'retreat', 'split', 'merge', 'stop')

    def __init__(self, units, data):
        self.units = units
        self.sim = units.simulation
        require(isinstance(data, dict) and set(data) <= {
            'terrain', 'default_width', 'branches', 'reserve_factor',
            'defend_turns', 'defend_bonus', 'defend_lost_on',
        }, 'field_battle: неизвестные поля')
        self.terrain = {}
        terrain = data.get('terrain', {})
        require(isinstance(terrain, dict), 'field_battle.terrain: ожидается объект по узлам')
        for node, row in terrain.items():
            require(isinstance(node, str) and node in self.sim.nodes and isinstance(row, dict)
                    and set(row) <= {'width', 'defense_modifier', 'attack_modifier'}
                    and ('width' not in row or integer(row['width'], 1)),
                    f'field_battle.terrain.{node}: некорректные параметры местности')
            for key in ('defense_modifier', 'attack_modifier'):
                if key in row:
                    value = row[key]
                    require(type(value) in (int, float) and -0.9 <= value <= 10
                            and round(value, 2) == value, f'field_battle.terrain.{node}.{key}: число')
            self.terrain[node] = dict(row)
        width = data.get('default_width')
        self.default_width = width
        require(width is None or integer(width, 1), 'field_battle.default_width: целое >= 1')
        self.branches = {}
        raw_branches = data.get('branches', {})
        require(isinstance(raw_branches, dict), 'field_battle.branches: ожидается объект по родам войск')
        known_branches = set(units.troops.branches)
        for branch, row in raw_branches.items():
            require(isinstance(branch, str) and branch in known_branches and isinstance(row, dict)
                    and set(row) <= {'compatible', 'synergy', 'isolated_penalty'},
                    f'field_battle.branches.{branch}: некорректная запись')
            compatible = row.get('compatible', [])
            synergy, penalty = row.get('synergy', 0.0), row.get('isolated_penalty', 0.0)
            require(isinstance(compatible, list) and all(isinstance(c, str) and c in known_branches
                    and c != branch for c in compatible)
                    and len(set(compatible)) == len(compatible)
                    and type(synergy) in (int, float) and synergy >= 0 and round(synergy, 2) == synergy
                    and type(penalty) in (int, float) and 0 <= penalty <= 1 and round(penalty, 2) == penalty,
                    f'field_battle.branches.{branch}: некорректная совместимость или коэффициенты')
            self.branches[branch] = BranchRule(tuple(sorted(compatible)), synergy, penalty)
        reserve_factor = data.get('reserve_factor', 0.25)
        require(type(reserve_factor) in (int, float) and 0 <= reserve_factor <= 2
                and round(reserve_factor, 2) == reserve_factor, 'field_battle.reserve_factor: число 0..2')
        self.reserve_factor = reserve_factor
        self.reserve_factor_milli = int(round(reserve_factor * 1000))
        defend_turns = data.get('defend_turns', 1)
        defend_bonus = data.get('defend_bonus', 0)
        loss = data.get('defend_lost_on', list(self.LOSS_DEFAULT))
        require(integer(defend_turns, 1) and type(defend_bonus) in (int, float) and defend_bonus >= 0
                and round(defend_bonus, 1) == defend_bonus
                and isinstance(loss, list) and all(isinstance(item, str) for item in loss)
                and len(set(loss)) == len(loss), 'field_battle: некорректные параметры defend')
        self.defend_turns = defend_turns
        self.defend_bonus_points = combat_points(defend_bonus)
        self.loss_actions = frozenset(loss)
        self.defend = {}

    def width(self, node):
        return self.terrain.get(node, {}).get('width', self.default_width)

    def record_defend(self, key, node):
        old = self.defend.get(key)
        since = old['since'] if old is not None and old['node'] == node else self.sim.turn
        self.defend[key] = {'node': node, 'since': since}

    def clear_defend(self, key):
        self.defend.pop(key, None)

    def prune(self):
        for key in list(self.defend):
            form = self.units.forms.get(key)
            unit = self.units.units.get(key)
            if (form is None or unit is None or form.node != self.defend[key]['node']
                    or unit.readiness <= 0 or key in self.units.retreats.active):
                del self.defend[key]

    def prepared_ratio(self, key):
        row = self.defend.get(key)
        if row is None:
            return 0.0
        prepared = min(self.defend_turns, max(0, self.sim.turn - row['since'] + 1))
        return prepared / self.defend_turns

    def composition_factor(self, owners_keys):
        counts = {}
        total = 0
        for key in owners_keys:
            branch_counts = self.units.troops.by_branch(self.units.forms[key].troops or {})
            for branch, number in branch_counts.items():
                counts[branch] = counts.get(branch, 0) + number
                total += number
        if not total:
            return 1.0
        weighted = 0.0
        for branch, number in counts.items():
            rule = self.branches.get(branch)
            factor = 1.0
            if rule is not None and rule.compatible:
                if any(other in counts for other in rule.compatible):
                    factor += rule.synergy
                else:
                    factor = max(0.1, factor - rule.isolated_penalty)
            weighted += number * factor
        return weighted / total

    def side_effects(self, keys, engaged, role, node):
        units = self.units
        people = sum(units.troops.engaged(units.forms[key], engaged[key]) for key in keys)
        base = sum(engaged[key] for key in keys)
        width = self.width(node)
        front_people = min(people, width) if width is not None else people
        reserve_people = people - front_people
        front_points = rounded(base * front_people, people) if people else base
        reserve_points = base - front_points
        reserve_contrib = reserve_points * self.reserve_factor_milli // 1000
        front_delta = front_points - base
        after_front = front_points + reserve_contrib
        comp_factor = self.composition_factor(keys)
        comp_milli = int(round(comp_factor * 1000))
        comp_points = after_front * comp_milli // 1000 - after_front
        terrain_row = self.terrain.get(node, {})
        modifier = terrain_row.get('defense_modifier' if role == 'defend' else 'attack_modifier', 0)
        modifier_milli = int(round(modifier * 1000))
        terrain_points = base * modifier_milli // 1000 if modifier_milli else 0
        defend_points = 0
        ratio = max((self.prepared_ratio(key) for key in keys), default=0.0) if role == 'defend' else 0.0
        if ratio:
            ratio_milli = int(round(ratio * 1000))
            defend_points = self.defend_bonus_points * ratio_milli // 1000
        effects = {
            'front': front_delta, 'reserve': reserve_contrib, 'composition': comp_points,
            'terrain': terrain_points, 'defend': defend_points,
        }
        detail = {
            'people': people, 'front_people': front_people, 'reserve_people': reserve_people,
            'width': width, 'composition_factor': round(comp_factor, 3),
            'defend_ratio': round(ratio, 3),
        }
        return effects, detail

    def snapshot(self):
        return {key: dict(row) for key, row in sorted(self.defend.items())}

    def restore(self, state):
        require(isinstance(state, dict), 'Некорректное состояние подготовки обороны')
        for key, row in state.items():
            require(key in self.units.units and isinstance(row, dict) and set(row) == {'node', 'since'}
                    and isinstance(row['node'], str) and row['node'] in self.sim.nodes
                    and integer(row['since'], 1) and row['since'] <= self.sim.turn
                    and self.units.forms[key].node == row['node'],
                    f'{key}: некорректная подготовка обороны в сохранении')
            self.defend[key] = dict(row)
