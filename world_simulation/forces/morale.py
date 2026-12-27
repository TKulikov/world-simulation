"""Полевой боевой дух отрядов: стойкость, преждевременный отход и дезертирство."""

from world_simulation.core.model import integer, require
from world_simulation.forces.records import UnitOrder
from world_simulation.forces.troops import rounded


class Morale:
    CAUSES = (
        'losses', 'victory', 'draw', 'defeat', 'retreat', 'encircled',
        'commander_change', 'commander_loss', 'shortage', 'deployment',
        'calm', 'rest', 'split', 'merge',
    )
    SIGNED = (
        'victory', 'draw', 'defeat', 'retreat', 'encircled',
        'commander_change', 'commander_loss', 'shortage', 'deployment',
    )

    def __init__(self, sim, data):
        self.sim = sim
        self.units = sim.units
        units = sim.units
        require(units is not None, 'morale: требуется раздел units')
        fields = {
            'initial', 'initial_values', 'loss_weight', 'rest_recovery', 'calm_recovery',
            'shaken_threshold', 'attack_min', 'rout_threshold', 'desertion_threshold',
            'desertion_after', 'desertion_percent', *self.SIGNED,
        }
        require(isinstance(data, dict) and set(data) <= fields, 'morale: неизвестные поля')
        defaults = {
            'initial': 70, 'loss_weight': 1.0, 'rest_recovery': 20, 'calm_recovery': 2,
            'shaken_threshold': 45, 'attack_min': 30, 'rout_threshold': 20,
            'desertion_threshold': 15, 'desertion_after': 3, 'desertion_percent': 10,
            'victory': 10, 'draw': 0, 'defeat': -20, 'retreat': -10, 'encircled': -15,
            'commander_change': -10, 'commander_loss': -20, 'shortage': -10, 'deployment': -2,
        }
        self.cfg = {**defaults, **{k: v for k, v in data.items() if k != 'initial_values'}}
        for name, value in self.cfg.items():
            if name == 'loss_weight':
                require(type(value) in (int, float) and 0 <= value <= 20 and round(value, 2) == value,
                        'morale.loss_weight: число 0..20 с точностью до сотых')
            elif name in self.SIGNED:
                require(type(value) is int and -100 <= value <= 100, f'morale.{name}: целое -100..100')
            elif name in ('rest_recovery', 'calm_recovery'):
                require(integer(value) and value <= 100, f'morale.{name}: целое 0..100')
            else:
                require(integer(value) and value <= 100, f'morale.{name}: целое 0..100')
        require(self.cfg['desertion_threshold'] <= 100 and self.cfg['desertion_after'] >= 1
                and integer(self.cfg['desertion_after'], 1) and integer(self.cfg['desertion_percent'], 1)
                and self.cfg['desertion_percent'] <= 100,
                'morale: некорректные параметры дезертирства')
        initial_values = data.get('initial_values', {})
        require(isinstance(initial_values, dict) and set(initial_values) <= set(units.units)
                and all(integer(v) and v <= 100 for v in initial_values.values()),
                'morale.initial_values: известные отряды и значения 0..100')
        self.base_initial = self.cfg['initial']
        self.initial_values = dict(sorted(initial_values.items()))
        self.values = {key: initial_values.get(key, self.base_initial) for key in sorted(units.units)}
        self.applied = {}
        self.crisis = {}
        self.home = {key: units.forms[key].node for key in self.values}
        self.commanders = {key: sim.allegiances.commander(key, units.forms[key].owner)
                           for key in sorted(units.units)}

    def initial_for(self, key):
        return self.initial_values.get(key, self.base_initial)

    def value(self, key):
        return self.values.get(key, self.base_initial)

    def _trait_on(self, key, flag='morale'):
        wf = getattr(self.sim, 'warfare', None)
        return wf is None or (wf.unit_trait(key, flag) and (flag != 'morale' or key in self.values))

    def can_assault(self, key):
        if not self._trait_on(key):
            return True
        return self.value(key) >= self.cfg['attack_min']

    def can_stand(self, key):
        if not self._trait_on(key):
            return True
        return self.value(key) > self.cfg['rout_threshold']

    def describe(self, key):
        value = self.value(key)
        state = ('broken' if value < self.cfg['rout_threshold']
                 else 'shaken' if value < self.cfg['shaken_threshold'] else 'steady')
        return {'morale': value, 'morale_state': state}

    def apply(self, key, cause, delta, note, *, absolute=False, **extra):
        if not self._trait_on(key):
            return
        current = self.value(key)
        if self.applied.get(key, {}).get(cause) == self.sim.turn:
            return current
        target = max(0, min(100, delta)) if absolute else max(0, min(100, current + delta))
        self.values[key] = target
        self.applied.setdefault(key, {})[cause] = self.sim.turn
        if note is not None:
            note('unit_morale', key, 'Изменён боевой дух формирования', cause=cause,
                 before=current, morale=target, delta=target - current, **extra)
        return target

    def recover(self, key, note):
        return self.apply(key, 'rest', self.cfg['rest_recovery'], note)

    def on_split(self, parent, child, note):
        self.applied[child] = dict(self.applied.get(parent, {}))
        self.home[child] = self.home.get(parent, self.sim.units.forms[child].node)
        self.crisis[child] = self.crisis.get(parent, 0)
        self.commanders[child] = self.commanders.get(parent)
        self.values[child] = self.value(parent)
        self.apply(child, 'split', self.value(parent), note, absolute=True, copy_from=parent)

    def on_merge(self, target, other, note, target_people, other_people):
        target_value = self.value(target)
        other_value = self.value(other)
        total = target_people + other_people
        combined = rounded(target_value * target_people + other_value * other_people, total) if total else target_value
        merged = dict(self.applied.get(target, {}))
        for cause, turn in self.applied.get(other, {}).items():
            merged[cause] = max(turn, merged.get(cause, 0))
        self.values.pop(other, None)
        self.applied.pop(other, None)
        self.crisis.pop(other, None)
        self.commanders.pop(other, None)
        self.home.pop(other, None)
        self.applied[target] = merged
        self.apply(target, 'merge', combined, note, absolute=True, absorb=other,
                   weights=[target_people, other_people])

    def _withdraw_target(self, key):
        units = self.units
        unit, form = units.units[key], units.forms[key]
        owner = form.owner
        choices = {}
        for edge, road in sorted(units.simulation.edges.items()):
            if form.node not in road.nodes or not units.movement.allowed(unit, edge, owner):
                continue
            target = road.nodes[1 - road.nodes.index(form.node)]
            if (units.node_holder(target) not in (None, owner)
                    or units.entry_restricted(target, owner)
                    or units.simulation.scales.is_tactical(target)
                    or not units.simulation.politics.allows_move(owner, target, unit)):
                continue
            cost = units.simulation.seasons.edge_cost(edge) if units.simulation.seasons is not None else road.cost
            choices[target] = min(choices.get(target, cost), cost)
        if not choices:
            return None
        return sorted(choices, key=lambda node: (units.node_holder(node) != owner, choices[node], node))[0]

    def _try_retreat(self, key, note, phase):
        units = self.units
        unit, form = units.units[key], units.forms[key]
        if unit.target is not None or key in units.retreats.active or key in units.contacts.holders.values():
            return False
        target = self._withdraw_target(key)
        if target is None:
            return False
        commander = self.sim.allegiances.commander(key, form.owner)
        order = UnitOrder(self.sim.turn, commander, key, 'retreat', target)
        if units.commands.issue(key, order, note):
            note('unit_morale_retreat', key, 'Низкий боевой дух вынудил отряд к отходу',
                 morale=self.value(key), node=form.node, target=target, phase=phase)
            return True
        return False

    def prepare_battles(self, note):
        units = self.units
        for key, assault in sorted(list(units.battles.assaults.items())):
            if key in units.units and not self.can_assault(key):
                units.battles.cancel(key)
                if units.units[key].target is not None:
                    units.stop(units.units[key])
                units.marches.pop(key, None)
                note('unit_morale_refusal', key, 'Отряд отказался продолжать штурм из-за низкого духа',
                     morale=self.value(key), threshold=self.cfg['attack_min'],
                     target=assault.target, reason='assault')
        target_nodes = {a.target for a in units.battles.assaults.values()}
        for key in sorted(list(units.units)):
            form = units.forms[key]
            if self.can_stand(key) or form.node not in target_nodes:
                continue
            if not self._try_retreat(key, note, 'before_battle'):
                note('unit_morale_refusal', key, 'Сломленный отряд не держит оборону',
                     morale=self.value(key), node=form.node, reason='defense')

    def review_draws(self, mark, note):
        units = self.units
        for event in self.sim.current[mark:]:
            if event['kind'] not in ('battle', 'contact') or event.get('winner') is not None or not event.get('rolls'):
                continue
            for keys in event.get('sides', {}).values():
                for key in keys:
                    assault = units.battles.assaults.get(key)
                    if assault is None or not assault.committed or key not in units.units:
                        continue
                    morale = self.value(key)
                    if morale < self.cfg['attack_min']:
                        units.stop(units.units[key])
                        units.battles.cancel(key)
                        outcome = 'withdraw'
                    elif morale < self.cfg['shaken_threshold']:
                        from dataclasses import replace
                        units.battles.assaults[key] = replace(assault, committed=False)
                        outcome = 'reserve'
                    else:
                        continue
                    note('assault_review', key, 'Оценка штурма по боевому духу после ничьей',
                         outcome=outcome, morale=morale, node=event['subject'])

    def advance(self, note):
        sim = self.sim
        units = sim.units
        losses, outcomes, retreated, encircled, shortages = {}, {}, set(), set(), set()
        battle_participants = set()
        for event in sim.current:
            kind = event['kind']
            if kind == 'unit_shortage':
                shortages.add(event['subject'])
            if kind == 'unit_retreat':
                retreated.add(event['subject'])
            if kind == 'unit_order' and event.get('action') == 'retreat' and event.get('applied'):
                retreated.add(event['subject'])
            if kind == 'unit_encircled' or (kind == 'pocket_started'):
                encircled.update((event.get('unit') or event['subject'],))
                for keys in event.get('sides', {}).values():
                    encircled.update(keys)
            if kind in ('battle', 'contact', 'battle_stage') and event.get('sides') and 'winner' in event:
                winner = event.get('winner')
                for side, keys in event['sides'].items():
                    for key in keys:
                        if key not in units.units:
                            continue
                        battle_participants.add(key)
                        lost_map = event.get('troop_losses', {}).get(key, {})
                        losses[key] = losses.get(key, 0) + sum(lost_map.values())
                        result = 'draw' if winner is None else 'victory' if winner == side else 'defeat'
                        old = outcomes.get(key)
                        rank = {'defeat': 3, 'draw': 2, 'victory': 1}
                        if old is None or rank[result] > rank[old]:
                            outcomes[key] = result

        for key in sorted(list(units.units)):
            if not self._trait_on(key):
                continue
            form = units.forms[key]
            if not form.troops:
                continue
            negative_today = False
            if losses.get(key, 0) > 0 and self.cfg['loss_weight'] > 0:
                lost = losses[key]
                base = sum(form.troops.values()) + lost
                delta = -max(1, int(round(100 * lost / base * self.cfg['loss_weight']))) if base else 0
                self.apply(key, 'losses', delta, note, lost=lost, loss_base=base)
                negative_today = negative_today or delta < 0
            if key in outcomes:
                outcome = outcomes[key]
                delta = self.cfg[outcome]
                self.apply(key, outcome, delta, note)
                negative_today = negative_today or delta < 0
            for cause, flag in (('retreat', key in retreated), ('encircled', key in encircled or units.retreats.encircled(key)),
                                ('shortage', key in shortages)):
                if flag:
                    delta = self.cfg[cause]
                    self.apply(key, cause, delta, note)
                    negative_today = negative_today or delta < 0
            home_node = self.home.get(key, form.node)
            if form.node != home_node and self.cfg['deployment']:
                delta = self.cfg['deployment']
                self.apply(key, 'deployment', delta, note, home=home_node)
                negative_today = negative_today or delta < 0
            commander = sim.allegiances.commander(key, form.owner)
            previous = self.commanders.get(key, commander)
            if commander != previous:
                cause = ('commander_loss' if previous != form.owner and commander == form.owner
                         else 'commander_change')
                delta = self.cfg[cause]
                self.apply(key, cause, delta, note, commander=commander, previous_commander=previous)
                negative_today = negative_today or delta < 0
            self.commanders[key] = commander
            if not negative_today and units.units[key].missed_streak == 0 and self.value(key) < self.initial_for(key):
                if self.cfg['calm_recovery']:
                    self.apply(key, 'calm', self.cfg['calm_recovery'], note)

        for key in sorted(list(self.values)):
            if key not in units.units:
                self.values.pop(key, None)
                self.applied.pop(key, None)
                self.crisis.pop(key, None)
                self.commanders.pop(key, None)
                self.home.pop(key, None)

        for key in sorted(list(units.units)):
            if key not in self.values or not self._trait_on(key, 'desertion') or not self._trait_on(key):
                continue
            value = self.value(key)
            self.crisis[key] = self.crisis.get(key, 0) + 1 if value <= self.cfg['desertion_threshold'] else 0
            headcount = sum(units.forms[key].troops.values())
            streak = self.crisis[key]
            if (streak >= self.cfg['desertion_after'] and headcount > 0
                    and self.cfg['desertion_percent'] > 0):
                number = min(headcount, max(1, rounded(headcount * self.cfg['desertion_percent'], 100)))
                people, change = units.contacts.lose_people(key, number, desertion=True)
                form, unit = units.forms[key], units.units[key]
                note('unit_desertion', key, 'Дезертирство при длительном кризисе боевого духа',
                     reason='morale', morale=value, crisis_turns=streak, node=form.node,
                     owner=form.owner, lost=change, troop_losses=people,
                     branch_losses=units.troops.by_branch(people), headcount=sum(form.troops.values()),
                     combat=form.combat, readiness=unit.readiness)
                if not form.troops:
                    units.stop(unit)
                    units.battles.cancel(key)
                    units.marches.pop(key, None)

        for key in sorted(list(units.units)):
            if key not in self.values or not self._trait_on(key) or self.can_stand(key):
                continue
            form = units.forms[key]
            enemy_present = sim.wars.enabled and any(
                other_form.owner != form.owner and sim.wars.hostile(other_form.owner, form.owner)
                and units.contacts.present(other_key, form.node)
                for other_key, other_form in units.forms.items() if other_key != key
            )
            if key in battle_participants or enemy_present or key in retreated:
                self._try_retreat(key, note, 'after_battle')

        note('morale_state', 'morale', 'Состояние боевого духа за ход', turn=sim.turn,
             values=dict(sorted(self.values.items())),
             applied={key: dict(sorted(row.items())) for key, row in sorted(self.applied.items()) if row},
             crisis={key: value for key, value in sorted(self.crisis.items()) if value},
             commanders={key: value for key, value in sorted(self.commanders.items()) if value is not None})

    def summary(self):
        by_owner = {}
        for key, value in self.values.items():
            if key in self.sim.units.forms:
                by_owner.setdefault(self.sim.units.forms[key].owner, []).append(value)
        return {owner: {'average': rounded(sum(rows), len(rows)), 'units': len(rows)}
                for owner, rows in sorted(by_owner.items()) if rows}

    def snapshot(self):
        return {
            'values': dict(sorted(self.values.items())),
            'applied': {key: dict(sorted(row.items())) for key, row in sorted(self.applied.items()) if row},
            'crisis': {key: value for key, value in sorted(self.crisis.items()) if value},
            'commanders': {key: value for key, value in sorted(self.commanders.items()) if value is not None},
        }

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) <= {'values', 'applied', 'crisis', 'commanders'},
                'Некорректное состояние боевого духа в сохранении')
        initial_units = self.sim.scenario['units']
        values = {key: self.initial_values.get(key, self.base_initial) for key in initial_units}
        applied = {}
        initial_forms = self.sim.scenario['formations']
        home = {key: initial_forms[key]['node'] for key in initial_units}
        commanders = {key: self.commanders.get(key) for key in initial_units}
        last_row = None
        for record in journal:
            rows = [row for row in record['entries'] if row['kind'] == 'morale_state']
            require(len(rows) == 1 and rows[0].get('turn') == record['turn'],
                    'Запись состояния боевого духа должна быть одна за ход')
            last_row = rows[0]
            for entry in record['entries']:
                if entry['kind'] != 'unit_morale':
                    continue
                key, cause = entry.get('subject'), entry.get('cause')
                before, target = entry.get('before'), entry.get('morale')
                turn = record['turn']
                require(isinstance(key, str) and cause in self.CAUSES
                        and integer(before) and before <= 100 and integer(target) and target <= 100
                        and entry.get('delta') == target - before,
                        'Запись боевого духа некорректна')
                if cause == 'split':
                    source = entry.get('copy_from')
                    require(source in values and key not in values and before == values[source]
                            and target == before, 'Деление в боевом духе расходится с родителем')
                    applied[key] = dict(applied.get(source, {}))
                    applied[key][cause] = turn
                    home[key] = home.get(source)
                    commanders[key] = commanders.get(source)
                elif cause == 'merge':
                    absorbed = entry.get('absorb')
                    weights = entry.get('weights')
                    require(absorbed in values and key in values and absorbed != key
                            and isinstance(weights, list) and len(weights) == 2
                            and all(integer(n, 1) for n in weights) and before == values[key]
                            and target == rounded(values[key] * weights[0] + values[absorbed] * weights[1], sum(weights)),
                            'Слияние в боевом духе расходится с весами')
                    merged = dict(applied.get(key, {}))
                    for name, day in applied.pop(absorbed, {}).items():
                        merged[name] = max(day, merged.get(name, 0))
                    merged[cause] = turn
                    applied[key] = merged
                    values.pop(absorbed, None)
                    commanders.pop(absorbed, None)
                    home.pop(absorbed, None)
                else:
                    require(key in values and values[key] == before
                            and applied.get(key, {}).get(cause) != turn,
                            'Повторная причина или неверная база боевого духа')
                    applied.setdefault(key, {})[cause] = turn
                    if cause in ('commander_change', 'commander_loss'):
                        require(isinstance(entry.get('commander'), str), 'Нужен новый командир в событии духа')
                        commanders[key] = entry['commander']
                values[key] = target
        expected_crisis = last_row['crisis'] if last_row else {}
        expected = {
            'values': values, 'applied': applied, 'crisis': expected_crisis,
            'commanders': {key: value for key, value in commanders.items() if value is not None},
        }
        if last_row is not None:
            require(last_row['values'] == expected['values']
                    and last_row['applied'] == expected['applied']
                    and last_row['commanders'] == expected['commanders'],
                    'Сводка боевого духа расходится с событиями журнала')
        require(state == expected, 'Сохранённый боевой дух расходится с журналом')
        self.values = dict(values)
        self.applied = {key: dict(row) for key, row in applied.items()}
        self.crisis = {key: value for key, value in expected_crisis.items()}
        self.commanders = dict(expected['commanders'])
        self.home = home
