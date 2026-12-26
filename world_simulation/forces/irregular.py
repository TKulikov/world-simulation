"""Нерегулярные силы: местная поддержка, скрытое присутствие, обнаружение и повторное укрытие."""

from world_simulation.core.model import integer, require


class Irregular:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'units', 'support_step'}
                and isinstance(data.get('units'), dict) and data['units'] and sim.units is not None,
                'irregular: нужен непустой объект units и раздел units')
        step = data.get('support_step', 5)
        require(integer(step) and step <= 50, 'irregular.support_step: целое 0..50')
        self.support_step = step
        self.rules = {}
        self.states = {}
        for key, row in sorted(data['units'].items()):
            require(key in sim.units.forms and isinstance(row, dict)
                    and set(row) <= {'concealment', 'support', 'hide_after', 'hidden'},
                    f'irregular.{key}: отряд должен существовать и иметь корректные поля')
            concealment = row.get('concealment', 50)
            support = row.get('support', 50)
            hide_after = row.get('hide_after', 2)
            hidden = row.get('hidden', True)
            require(integer(concealment) and concealment <= 100 and integer(support)
                    and support <= 100 and integer(hide_after, 1) and type(hidden) is bool,
                    f'irregular.{key}: неверные concealment, support, hide_after или hidden')
            self.rules[key] = {'concealment': concealment, 'hide_after': hide_after}
            self.states[key] = {'hidden': hidden, 'support': support, 'detected_by': [], 'quiet': 0}
        self.initial_snapshot = self.snapshot()

    def concealed(self, key):
        row = self.states.get(key)
        return row is not None and row['hidden'] and not row['detected_by']

    def visible_to(self, key, viewer_owner):
        row = self.states.get(key)
        if row is None:
            return True
        form = self.sim.units.forms.get(key)
        if form is not None and form.owner == viewer_owner:
            return True
        return viewer_owner in row['detected_by']

    def describe(self, key):
        row = self.states[key]
        return {'support': row['support'], 'concealed': self.concealed(key)}

    def expose(self, key, viewer_owner, note, reason='attack'):
        row = self.states.get(key)
        form = self.sim.units.forms.get(key)
        if (row is None or form is None or not viewer_owner or viewer_owner == form.owner
                or viewer_owner in row['detected_by']):
            return False
        row['detected_by'] = sorted([*row['detected_by'], viewer_owner])
        row['quiet'] = 0
        note('irregular_detected', key, 'Нерегулярный отряд раскрыт противником',
             owner=form.owner, detected_by=viewer_owner, node=form.node,
             reason=reason, people=sum((form.troops or {}).values()))
        return True

    def _hostile_observers(self, key, node):
        sim = self.sim
        units = sim.units
        form = units.forms[key]
        wars = sim.wars
        result = {}
        for other_key, other_unit in units.units.items():
            other_form = units.forms[other_key]
            if (other_key == key or other_form.owner == form.owner
                    or not other_unit.readiness or other_key in units.retreats.active
                    or not units.contacts.present(other_key, node)):
                continue
            if wars.enabled and not wars.hostile(other_form.owner, form.owner):
                continue
            if not wars.enabled and other_form.owner == form.owner:
                continue
            result.setdefault(other_form.owner, []).append(other_key)
        return result

    def advance(self, note):
        sim = self.sim
        units = sim.units
        for key in sorted(list(self.states)):
            form = units.forms.get(key)
            if key not in units.units or form is None or not form.troops:
                del self.states[key]
                continue
            node = form.node
            if sim.scales.focus.get(node) == 'pf2e':
                continue
            row = self.states[key]
            holder = units.node_holder(node)
            observers = self._hostile_observers(key, node)
            if holder == form.owner:
                row['support'] = min(100, row['support'] + self.support_step)
            elif holder is not None and holder != form.owner:
                row['support'] = max(0, row['support'] - self.support_step)

            threshold = self.rules[key]['concealment'] + max(0, row['support'] - 50) // 4
            for side in sorted(observers):
                keys = observers[side]
                score = sum(int(round(units.units[o].readiness * 10)) for o in keys)
                if score >= threshold and side not in row['detected_by']:
                    row['detected_by'] = sorted([*row['detected_by'], side])
                    row['quiet'] = 0
                    note('irregular_detected', key, 'Отряд обнаружен вражескими силами в узле',
                         owner=form.owner, detected_by=side, node=node, reason='search',
                         score=score, threshold=threshold,
                         people=sum((form.troops or {}).values()))

            if row['detected_by']:
                still_here = any(side in observers for side in row['detected_by'])
                row['quiet'] = 0 if still_here else row['quiet'] + 1
                if row['quiet'] >= self.rules[key]['hide_after']:
                    row['detected_by'] = []
                    row['hidden'] = True
                    row['quiet'] = 0
                    note('irregular_hidden', key, 'Нерегулярный отряд снова скрылся от противника',
                         owner=form.owner, node=node, hide_after=self.rules[key]['hide_after'],
                         people=sum((form.troops or {}).values()))

        note('irregular_state', 'irregular', 'Состояние нерегулярных сил за ход',
             states={key: {**row, 'detected_by': list(row['detected_by'])}
                     for key, row in sorted(self.states.items())})

    def snapshot(self):
        return {key: {**row, 'detected_by': list(row['detected_by'])}
                for key, row in sorted(self.states.items())}

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) <= set(self.rules),
                'Некорректное состояние нерегулярных сил в сохранении')
        last = None
        for record in journal:
            rows = [e for e in record['entries'] if e['kind'] == 'irregular_state']
            require(len(rows) == 1 and isinstance(rows[0].get('states'), dict),
                    'За каждый ход должна быть одна запись состояния нерегулярных сил')
            last = rows[0]['states']
        expected = self.initial_snapshot if last is None else last
        for key, row in state.items():
            require(key in expected and isinstance(row, dict)
                    and set(row) == {'hidden', 'support', 'detected_by', 'quiet'}
                    and type(row['hidden']) is bool and integer(row['support']) and row['support'] <= 100
                    and isinstance(row['detected_by'], list)
                    and all(isinstance(v, str) for v in row['detected_by'])
                    and len(set(row['detected_by'])) == len(row['detected_by'])
                    and integer(row['quiet']),
                    f'{key}: некорректная запись нерегулярного отряда')
        require(state == expected, 'Состояние нерегулярных сил расходится с журналом')
        self.states = {key: {**row, 'detected_by': list(row['detected_by'])}
                       for key, row in state.items()}

    def summary(self):
        return {key: {**row, 'concealed': self.concealed(key),
                      'node': self.sim.units.forms[key].node if key in self.sim.units.forms else None}
                for key, row in sorted(self.states.items())}
