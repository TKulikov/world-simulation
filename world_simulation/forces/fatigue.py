"""Полевая усталость и состояние формирования, ничья и преследование."""

from dataclasses import replace

from world_simulation.core.model import combat_points, combat_value, integer, require
from world_simulation.forces.troops import rounded


class Fatigue:
    CAUSES = ('march', 'battle', 'shortage', 'rest', 'split', 'merge')

    def __init__(self, units, data):
        self.units = units
        self.sim = units.simulation
        require(isinstance(data, dict) and set(data) <= {
            'march_loss', 'battle_loss', 'shortage_loss', 'rest_recovery',
            'committed_limit', 'withdraw_limit',
        }, 'fatigue: неизвестные поля')
        defaults = {'march_loss': 20, 'battle_loss': 30, 'shortage_loss': 20, 'rest_recovery': 50,
                    'committed_limit': 40, 'withdraw_limit': 80}
        cfg = {**defaults, **data}
        require(all(integer(value) and value <= 100 for value in cfg.values())
                and cfg['committed_limit'] <= cfg['withdraw_limit'],
                'fatigue: значения должны быть целыми 0..100 и committed_limit <= withdraw_limit')
        self.cfg = cfg
        self.values = {}
        self.applied = {}
        self.retreat_turns = {}

    def apply(self, key, cause, amount, note, absolute=False, **extra):
        current = self.values.get(key, 0)
        last = self.applied.get(key, {}).get(cause)
        if cause in ('march', 'battle', 'shortage') and last == self.sim.turn:
            return current
        target = max(0, min(100, amount)) if absolute else max(0, min(100, current + amount))
        self.values[key] = target
        self.applied.setdefault(key, {})[cause] = self.sim.turn
        if note is not None:
            note('unit_fatigue', key, 'Изменена усталость формирования', cause=cause,
                 before=current, fatigue=target, delta=target - current, **extra)
        return target

    def recover(self, key, note):
        return self.apply(key, 'rest', -self.cfg['rest_recovery'], note)

    def effective_points(self, key, base_points):
        fatigue = self.values.get(key, 0)
        return rounded(base_points * (100 - fatigue), 100) if fatigue else base_points

    def effective_readiness(self, key):
        unit = self.units.units[key]
        return combat_value(self.effective_points(key, combat_points(unit.readiness)))

    def on_split(self, parent, child, note):
        value = self.values.get(parent, 0)
        self.applied[child] = dict(self.applied.get(parent, {}))
        self.apply(child, 'split', value, note, absolute=True, copy_from=parent)

    def on_merge(self, target, other, note):
        other_value = self.values.get(other, 0)
        combined = max(self.values.get(target, 0), other_value)
        merged = dict(self.applied.get(target, {}))
        for cause, turn in self.applied.get(other, {}).items():
            merged[cause] = max(turn, merged.get(cause, 0))
        self.applied.pop(other, None)
        self.values.pop(other, None)
        self.retreat_turns.pop(other, None)
        self.applied[target] = merged
        self.apply(target, 'merge', combined, note, absolute=True, absorb=other)

    def record_retreat(self, key):
        self.retreat_turns[key] = self.sim.turn

    def pursuit_node(self, key, opponent, fallback_target):
        units = self.units
        candidates = []
        for unit_key, form in units.forms.items():
            if unit_key not in units.units or form.owner != opponent or not form.troops:
                continue
            if unit_key in units.retreats.active:
                since = units.retreats.active[unit_key].since
            elif unit_key in self.retreat_turns:
                since = self.retreat_turns[unit_key]
            else:
                continue
            if since < self.sim.turn:
                candidates.append((form.node != fallback_target, form.node, unit_key))
        if not candidates:
            return None
        candidates.sort()
        return candidates[0][1]

    def review_draws(self, mark, note):
        units = self.units
        for event in self.sim.current[mark:]:
            if event['kind'] != 'battle' or event.get('winner') is not None or not event.get('rolls'):
                continue
            sides = event.get('sides', {})
            for side, keys in sides.items():
                for key in keys:
                    assault = units.battles.assaults.get(key)
                    if assault is None or not assault.committed or key not in units.units:
                        continue
                    fatigue = self.values.get(key, 0)
                    if fatigue < self.cfg['committed_limit']:
                        outcome = 'continue'
                    elif fatigue < self.cfg['withdraw_limit']:
                        units.battles.assaults[key] = replace(assault, committed=False)
                        outcome = 'reserve'
                    else:
                        units.stop(units.units[key])
                        units.battles.cancel(key)
                        outcome = 'withdraw'
                    note('assault_review', key, 'Оценка продолжения штурма после ничьей',
                         outcome=outcome, fatigue=fatigue, node=event['subject'])

    def describe(self, key):
        unit = self.units.units[key]
        return {
            'fatigue': self.values.get(key, 0),
            'effective_readiness': combat_value(self.effective_points(key, combat_points(unit.readiness))),
        }

    def snapshot(self):
        row = {}
        if self.values:
            row['values'] = {key: value for key, value in sorted(self.values.items())}
        if self.applied:
            row['applied'] = {key: dict(sorted(causes.items()))
                              for key, causes in sorted(self.applied.items())}
        if self.retreat_turns:
            row['retreat_turns'] = dict(sorted(self.retreat_turns.items()))
        return row

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) <= {'values', 'applied', 'retreat_turns'},
                'Некорректное состояние усталости в сохранении')
        replayed_values = {}
        replayed_applied = {}
        for record in journal:
            turn = record['turn']
            for entry in record['entries']:
                if entry['kind'] != 'unit_fatigue':
                    continue
                key, cause = entry.get('subject'), entry.get('cause')
                before, target = entry.get('before'), entry.get('fatigue')
                require(isinstance(key, str) and cause in self.CAUSES
                        and integer(before) and before <= 100 and integer(target) and target <= 100
                        and replayed_values.get(key, 0) == before
                        and entry.get('delta') == target - before,
                        'Запись усталости расходится с накопленным значением')
                if cause == 'split':
                    source = entry.get('copy_from')
                    require(isinstance(source, str), 'Для split в усталости нужен copy_from')
                    replayed_applied[key] = dict(replayed_applied.get(source, {}))
                    replayed_applied[key][cause] = turn
                elif cause == 'merge':
                    absorbed = entry.get('absorb')
                    require(isinstance(absorbed, str), 'Для merge в усталости нужен absorb')
                    merged = dict(replayed_applied.get(key, {}))
                    for name, day in replayed_applied.pop(absorbed, {}).items():
                        merged[name] = max(day, merged.get(name, 0))
                    merged[cause] = turn
                    replayed_applied[key] = merged
                    replayed_values.pop(absorbed, None)
                else:
                    replayed_applied.setdefault(key, {})[cause] = turn
                replayed_values[key] = target
        require(state.get('values', {}) == replayed_values,
                'Сохранённая усталость расходится с журналом')
        saved_applied = state.get('applied', {})
        require(isinstance(saved_applied, dict) and saved_applied == replayed_applied,
                'Причины усталости расходятся с журналом')
        for key, turn in state.get('retreat_turns', {}).items():
            require(key in self.units.units and integer(turn, 1) and turn <= self.sim.turn,
                    'Некорректный ход начала отхода')
        self.values = dict(replayed_values)
        self.applied = {key: dict(row) for key, row in replayed_applied.items()}
        self.retreat_turns = dict(state.get('retreat_turns', {}))
