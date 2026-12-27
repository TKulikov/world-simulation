"""Поддержка войны населением стороны и узлов: набор, дезертирство, удержание и порог мира."""

from world_simulation.core.model import integer, require
from world_simulation.forces.battles import OCCUPATION
from world_simulation.forces.troops import rounded

WEIGHT_DEFAULTS = {
    'defense_turn': 1.0, 'conquest_turn': -2.0, 'loss_weight': -0.2,
    'disability_weight': -0.5, 'unserved_weight': -0.2, 'ruins_weight': -0.3,
    'requisition_weight': -0.05, 'front_weight': -0.3, 'exchange_weight': 0.15,
    'return_weight': 0.05, 'peace_recovery': 1.0,
}


def compute_reasons(weights, metrics):
    reasons = {}
    if metrics['war_turn'] and metrics['character'] == 'defense':
        reasons['defense_turn'] = round(weights['defense_turn'], 3)
    if metrics['war_turn'] and metrics['character'] == 'conquest':
        reasons['conquest_turn'] = round(weights['conquest_turn'], 3)
    for reason, weight_name, metric_name in (
        ('loss_weight', 'loss_weight', 'losses'),
        ('disability_weight', 'disability_weight', 'disabled'),
        ('unserved_weight', 'unserved_weight', 'unserved'),
        ('ruins_weight', 'ruins_weight', 'devastation'),
        ('requisition_weight', 'requisition_weight', 'requisition'),
        ('front_weight', 'front_weight', 'front'),
        ('exchange_weight', 'exchange_weight', 'exchanged'),
        ('return_weight', 'return_weight', 'returned'),
    ):
        value = round(weights[weight_name] * metrics[metric_name], 3)
        if value:
            reasons[reason] = value
    if not metrics['war_turn']:
        value = round(weights['peace_recovery'], 3)
        if value:
            reasons['peace_recovery'] = value
    return dict(sorted(reasons.items()))


def holder_of(node, claims, owners):
    return claims.get(node, {}).get(OCCUPATION, owners.get(node))


class WarSupport:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and sim.wars.enabled and sim.units is not None,
                'war_support: нужны включённый блок wars и раздел units')
        fields = {
            'initial', 'weights', 'wars', 'nodes', 'recruit_min', 'offense_min',
            'peace_support', 'desertion_support', 'desertion_percent', 'desertion_interval',
            'peace_shift_weight', 'occupation_weight',
        }
        require(set(data) <= fields, f'war_support: неизвестные поля {sorted(set(data) - fields)}')
        self.initial = data.get('initial', 70)
        require(integer(self.initial) and self.initial <= 100, 'war_support.initial: целое 0..100')
        self.weights = self._check_weights(data.get('weights', {}))
        wars_cfg = data.get('wars')
        require(isinstance(wars_cfg, dict) and wars_cfg, 'war_support.wars: непустой объект')
        self.war_rules = {}
        for war_key, sides in sorted(wars_cfg.items()):
            require(war_key in sim.wars.rules and isinstance(sides, dict) and sides
                    and set(sides) <= set(sim.wars.rules[war_key].parties),
                    f'war_support.wars.{war_key}: стороны должны быть из wars')
            for side, row in sorted(sides.items()):
                require(isinstance(row, dict) and set(row) <= {'initial', 'character', 'weights'},
                        f'war_support.wars.{war_key}.{side}: неизвестные поля стороны')
                initial = row.get('initial', self.initial)
                character = row.get('character')
                require(integer(initial) and initial <= 100
                        and character in (None, 'defense', 'conquest'),
                        f'war_support.{war_key}.{side}: initial 0..100, character defense/conquest')
                self.war_rules[(war_key, side)] = {
                    'initial': initial, 'character': character,
                    'weights': self._check_weights({**self.weights, **row.get('weights', {})}),
                }
        nodes_cfg = data.get('nodes', {})
        require(isinstance(nodes_cfg, dict)
                and all(node in sim.nodes and isinstance(row, dict) and set(row) <= {'initial'}
                        and integer(row.get('initial', 70)) and row.get('initial', 70) <= 100
                        for node, row in nodes_cfg.items()),
                'war_support.nodes: известные узлы и initial 0..100')
        self.nodes_cfg = {node: row.get('initial', self.initial) for node, row in sorted(nodes_cfg.items())}

        self.recruit_min = self._threshold(data, 'recruit_min', 15)
        self.offense_min = self._threshold(data, 'offense_min', 25)
        self.peace_support = self._threshold(data, 'peace_support', 30)
        self.desertion_support = self._threshold(data, 'desertion_support', 20)
        self.desertion_percent = data.get('desertion_percent', 5)
        self.desertion_interval = data.get('desertion_interval', 2)
        require(integer(self.desertion_percent, 1) and self.desertion_percent <= 100
                and integer(self.desertion_interval, 1), 'war_support: некорректный дезертирство-процент или интервал')
        for name, default, upper in (('peace_shift_weight', 0.5, 5.0), ('occupation_weight', 0.05, 2.0)):
            value = data.get(name, default)
            require(type(value) in (int, float) and 0 <= value <= upper and round(value, 3) == value,
                    f'war_support.{name}: число 0..{upper} до тысячных')
            setattr(self, name, value)

        self.adj = {node: [] for node in sim.nodes}
        for edge in sim.edges.values():
            left, right = edge.nodes
            self.adj[left].append(right)
            self.adj[right].append(left)
        self.owners = {node: (sim.map['places'][node].get('owner') if sim.map else None)
                       for node in sim.nodes}

        self.initial_values = self._fresh_values()
        self.values = {wk: {side: dict(row) for side, row in s.items()} for wk, s in self.initial_values.items()}
        for wk, s in self.values.items():
            for side, row in s.items():
                row['nodes'] = dict(row['nodes'])

    @staticmethod
    def _threshold(data, name, default):
        value = data.get(name, default)
        require(integer(value) and value <= 100, f'war_support.{name}: целое 0..100')
        return value

    @staticmethod
    def _check_weights(row):
        require(isinstance(row, dict) and set(row) <= set(WEIGHT_DEFAULTS), 'war_support.weights: неизвестные веса')
        weights = {**WEIGHT_DEFAULTS, **row}
        for key, value in weights.items():
            require(type(value) in (int, float) and -100 <= value <= 100 and round(value, 3) == value,
                    f'war_support.weights.{key}: число -100..100 до тысячных')
        return {key: round(weights[key], 3) for key in sorted(weights)}

    def _fresh_values(self):
        values = {}
        for (war_key, side), rule in sorted(self.war_rules.items()):
            row = values.setdefault(war_key, {}).setdefault(side, {})
            row['side'] = rule['initial']
            row['nodes'] = {node: initial for node, initial in self.nodes_cfg.items()}
        return values

    def character(self, war_key, side, claims):
        override = self.war_rules[(war_key, side)]['character']
        if override is not None:
            return override
        goals = self.sim.wars.rules[war_key].goals or {}
        for row in goals.values():
            if row.get('side') != side:
                continue
            node = row.get('node') or row.get('settlement')
            state = row.get('state') or ('open' if row.get('route') else 'control')
            if node and state in ('control', 'owner') and holder_of(node, claims, self.owners) != side:
                return 'conquest'
        return 'defense'

    def value(self, war_key, side, node=None):
        row = self.values[war_key][side]
        return row['side'] if node is None or node not in self.nodes_cfg else row['nodes'][node]

    def support_for(self, side, node=None):
        """Минимальная поддержка стороны по настроенным войнам (приоритет идущих войн)."""
        keys = [wk for (wk, s) in self.war_rules if s == side]
        base = None
        if keys:
            active = [wk for wk in keys if self.sim.wars.states[wk].status == 'war']
            use = active or keys
            base = min(self.value(wk, side, node) for wk in use)
        soc = getattr(self.sim, 'society', None)
        if soc is not None:
            base = soc.war_support_value(side, node, base)
        dip = getattr(self.sim, 'diplomacy', None)
        if dip is not None and node is not None:
            return dip.local_support_adjust(side, node, base)
        return base

    def _metrics(self, *, war_key, side, scope, status, character, claims, other_side, entries, settlements):
        node_filter = (lambda node: node == scope) if scope is not None else (lambda node: True)
        owners_h = lambda n: holder_of(n, claims, self.owners)
        war_ref = lambda e: war_key in (e.get('wars') or ([e['war']] if e.get('war') else []))
        losses = disabled = unserved = devastation = requisition = front = exchanged = returned = 0
        homes = self._homes_for(entries, scope)
        for e in entries:
            kind = e['kind']
            if kind in ('battle', 'contact') and e.get('troop_losses') and war_ref(e):
                if scope is None:
                    keys = e.get('sides', {}).get(side, [])
                    losses += sum(sum(e['troop_losses'].get(k, {}).values()) for k in keys)
                else:
                    for k, counts in e['troop_losses'].items():
                        if homes.get(k) == scope:
                            losses += sum(counts.values())
            elif kind == 'unit_disease_death':
                if (scope is None and e.get('owner') == side) or (scope is not None and homes.get(e['subject']) == scope):
                    losses += sum(e['troop_losses'].values())
            elif kind == 'care_outcome':
                if scope is None and e.get('owner') == side:
                    disabled += sum(e['disabled_by_node'].values())
                elif scope is not None:
                    disabled += e['disabled_by_node'].get(scope, 0)
            elif kind == 'unit_sick_invalid':
                if (scope is None and e.get('owner') == side) or (scope is not None and homes.get(e['subject']) == scope):
                    disabled += sum(e['troop_losses'].values())
            elif kind == 'devastation' and integer(e.get('amount')):
                node = e.get('node')
                if node in self.owners and ((scope is None and owners_h(node) == side)
                                           or (scope is not None and node == scope)):
                    requisition += e['amount']
            elif kind == 'prisoners_exchanged' and scope is None:
                if e.get('war') == war_key and e.get('owner') == side:
                    exchanged += e['people']
            elif kind in ('mobilization_discharged', 'service_demobilized'):
                if (scope is None and e.get('owner') == side) or (scope is not None and homes.get(e['subject']) == scope):
                    returned += e['people']
        for node, srow in settlements.items():
            if scope is None and srow['holder'] == side:
                unserved += srow['unserved']
                devastation += srow['ruins']
            elif scope is not None and node == scope:
                unserved += srow['unserved']
                devastation += srow['ruins']
        if scope is None:
            front = sum(1 for node in self.owners
                        if owners_h(node) == side
                        and any(owners_h(nb) == other_side for nb in self.adj.get(node, ())))
        else:
            front = sum(1 for nb in self.adj.get(scope, ()) if owners_h(nb) == other_side)
        return {
            'losses': losses, 'disabled': disabled, 'unserved': unserved, 'devastation': devastation,
            'requisition': requisition, 'front': front, 'exchanged': exchanged, 'returned': returned,
            'war_turn': 1 if status == 'war' else 0, 'character': character,
        }

    def _homes_for(self, entries, scope):
        return self._last_homes

    def _homes_from_records(self, records, current_entries):
        home = {k: row['node'] for k, row in self.sim.scenario.get('formations', {}).items()}
        batches = [r['entries'] for r in records] + ([current_entries] if current_entries is not None else [])
        for batch in batches:
            for e in batch:
                if e['kind'] == 'unit_order' and e.get('action') == 'split' and e.get('applied'):
                    t = e.get('target')
                    if t not in home and e.get('subject') in home:
                        home[t] = home[e['subject']]
        return home

    def _fold_home(self, home, entries):
        for e in entries:
            if e['kind'] == 'unit_order' and e.get('action') == 'split' and e.get('applied'):
                t = e.get('target')
                if t not in home and e.get('subject') in home:
                    home[t] = home[e['subject']]
        return home

    def _current_homes(self):
        cache = getattr(self, '_home_cache', None)
        cursor = getattr(self, '_home_cursor', 0)
        if cache is None or cursor > len(self.sim.journal):
            cache = {k: row['node'] for k, row in self.sim.scenario.get('formations', {}).items()}
            cursor = 0
        new_records = self.sim.journal[cursor:]
        if new_records:
            cache = dict(cache)
            for r in new_records:
                self._fold_home(cache, r['entries'])
            self._home_cache = cache
            self._home_cursor = len(self.sim.journal)
        else:
            self._home_cache = cache
            self._home_cursor = cursor
        result = dict(self._home_cache)
        self._fold_home(result, self.sim.current)
        return result

    def advance(self, note):
        sim = self.sim
        claims = sim.contacts.claims
        settlements = ({node: {'holder': st.holder, 'unserved': st.unserved, 'ruins': getattr(st, 'ruins', 0)}
                        for node, st in sim.settlements.states.items()}
                       if sim.settlements is not None else {})
        self._last_homes = self._current_homes()
        new_values = {wk: {side: {'side': row['side'], 'nodes': dict(row['nodes'])} for side, row in s.items()}
                      for wk, s in self.values.items()}
        for (war_key, side), rule in sorted(self.war_rules.items()):
            other_side = next(p for p in sim.wars.rules[war_key].parties if p != side)
            status = sim.wars.states[war_key].status
            character = self.character(war_key, side, claims)
            for scope in [None, *self.nodes_cfg]:
                current = new_values[war_key][side]['side'] if scope is None else new_values[war_key][side]['nodes'][scope]
                metrics = self._metrics(war_key=war_key, side=side, scope=scope, status=status,
                                        character=character, claims=claims, other_side=other_side,
                                        entries=sim.current, settlements=settlements)
                reasons = compute_reasons(rule['weights'], metrics)
                delta = round(sum(reasons.values()), 3)
                target = round(max(0.0, min(100.0, current + delta)), 3)
                if scope is None:
                    new_values[war_key][side]['side'] = target
                else:
                    new_values[war_key][side]['nodes'][scope] = target
                note('war_support', side, 'Изменена поддержка войны', war=war_key, side=side, scope=scope,
                     before=current, support=target, delta=delta, reasons=reasons, metrics=metrics)
        self.values = new_values
        note('war_support_state', 'war_support', 'Состояние поддержки войны за ход', turn=sim.turn,
             values=self._copy_values(self.values))

    def desertions(self, note):
        sim = self.sim
        units = sim.units
        if sim.turn % self.desertion_interval != 0:
            return
        self._last_homes = self._current_homes()
        homes = self._last_homes
        wf = getattr(sim, 'warfare', None)
        for key in sorted(units.units):
            form = units.forms[key]
            headcount = sum((form.troops or {}).values())
            if headcount <= 0:
                continue
            if wf is not None and not wf.unit_trait(key, 'desertion'):
                continue
            home_node = homes.get(key, form.node)
            s_val = self.support_for(form.owner, home_node)
            if s_val is None or s_val > self.desertion_support:
                continue
            number = min(headcount, max(1, rounded(headcount * self.desertion_percent, 100)))
            people, change = units.contacts.lose_people(key, number, desertion=True)
            unit, form = units.units[key], units.forms[key]
            note('unit_desertion', key, 'Дезертирство из отряда жителей регионов с низкой поддержкой войны',
                 reason='war_support', support=s_val, node=form.node, owner=form.owner,
                 lost=change, troop_losses=people, branch_losses=units.troops.by_branch(people),
                 headcount=sum(form.troops.values()), combat=form.combat, readiness=unit.readiness)
            if not form.troops:
                units.stop(unit)
                units.battles.cancel(key)
                units.marches.pop(key, None)

    def limit_recruitment(self, node, people, owner):
        s_val = self.support_for(owner, node)
        if s_val is None:
            return people, None
        if s_val <= self.recruit_min:
            return 0, 'war_support'
        scaled = rounded(people * int(round(s_val * 1000)), 100_000)
        scaled = min(people, scaled)
        if scaled <= 0 and people > 0:
            return 0, 'war_support'
        return scaled, None

    def occupation_delta(self, side, node):
        s_val = self.support_for(side, node)
        if s_val is None:
            return 0
        return int(round((s_val - 50) * self.occupation_weight))

    def threshold_for(self, war_key, side, base_threshold):
        if (war_key, side) not in self.war_rules:
            return base_threshold
        drop = max(0.0, self.war_rules[(war_key, side)]['initial'] - self.value(war_key, side))
        return round(max(0.0, base_threshold - drop * self.peace_shift_weight), 3)

    def summary(self):
        sim = self.sim
        claims = sim.contacts.claims
        result = {}
        for war_key, sides in sorted(self.values.items()):
            result[war_key] = {}
            for side, row in sorted(sides.items()):
                result[war_key][side] = {
                    'support': row['side'], 'nodes': dict(row['nodes']),
                    'character': self.character(war_key, side, claims),
                    **({'threshold': self.threshold_for(war_key, side, sim.war_cost.cfg['peace_threshold'])}
                       if sim.war_cost is not None else {}),
                }
        return result

    def visible(self, actor):
        sim = self.sim
        claims = sim.contacts.claims
        result = {}
        for (war_key, side) in sorted(self.war_rules):
            if side != actor or actor not in sim.wars.rules[war_key].parties:
                continue
            row = self.values[war_key][side]
            result[war_key] = {
                'support': row['side'], 'nodes': dict(row['nodes']),
                'character': self.character(war_key, side, claims),
                'recruit_min': self.recruit_min, 'offense_min': self.offense_min,
                'peace_support': self.peace_support,
            }
        return result

    @staticmethod
    def _copy_values(values):
        return {wk: {side: {'side': r['side'], 'nodes': dict(r['nodes'])} for side, r in s.items()}
                for wk, s in values.items()}

    def snapshot(self):
        return self._copy_values(self.values)

    def restore(self, state, journal):
        require(isinstance(state, dict), 'Некорректное состояние поддержки войны')
        values = self._copy_values(self.initial_values)
        home = {k: row['node'] for k, row in self.sim.scenario.get('formations', {}).items()}
        last_state = None
        for index, record in enumerate(journal):
            rows = [e for e in record['entries'] if e['kind'] == 'war_support_state']
            require(len(rows) == 1 and rows[0].get('turn') == record['turn'],
                    'Запись war_support_state должна быть одна за ход')
            last_state = rows[0]
            state_wars = record['state'].get('wars', {})
            claims = record['state'].get('contacts', {}).get('claims', {})
            raw_settlements = record['state'].get('settlements', {})
            settlements = {node: {'holder': row.get('holder'), 'unserved': row.get('unserved', 0),
                                  'ruins': row.get('ruins', 0)}
                           for node, row in raw_settlements.items()}
            self._fold_home(home, record['entries'])
            self._last_homes = home
            entries = record['entries']
            support_events = [e for e in entries if e['kind'] == 'war_support']
            by_scope = {}
            for e in support_events:
                require(isinstance(e.get('war'), str) and isinstance(e.get('side'), str)
                        and (e.get('scope') is None or isinstance(e.get('scope'), str)),
                        'Некорректный контур в событии war_support')
                key = (e.get('war'), e.get('side'), e.get('scope'))
                require(key not in by_scope, 'Повтор события war_support для одного контура за ход')
                by_scope[key] = e
            expected_keys = {(wk, side, scope)
                             for (wk, side) in self.war_rules for scope in [None, *self.nodes_cfg]}
            require(set(by_scope) == expected_keys, 'Состав событий поддержки войны за ход не совпадает с правилами')
            new_values = self._copy_values(values)
            for (war_key, side), rule in sorted(self.war_rules.items()):
                other_side = next(p for p in self.sim.wars.rules[war_key].parties if p != side)
                status = state_wars.get(war_key, {}).get('status')
                character = self.character(war_key, side, claims)
                for scope in [None, *self.nodes_cfg]:
                    e = by_scope[(war_key, side, scope)]
                    current = values[war_key][side]['side'] if scope is None else values[war_key][side]['nodes'][scope]
                    metrics = self._metrics(war_key=war_key, side=side, scope=scope, status=status,
                                            character=character, claims=claims, other_side=other_side,
                                            entries=entries, settlements=settlements)
                    reasons = compute_reasons(rule['weights'], metrics)
                    delta = round(sum(reasons.values()), 3)
                    target = round(max(0.0, min(100.0, current + delta)), 3)
                    require(e.get('before') == current and e.get('metrics') == metrics
                            and e.get('reasons') == reasons and e.get('delta') == delta
                            and e.get('support') == target and e.get('subject') == side,
                            f'Событие поддержки войны расходится с расчётом ({war_key}, {side}, {scope})')
                    if scope is None:
                        new_values[war_key][side]['side'] = target
                    else:
                        new_values[war_key][side]['nodes'][scope] = target
            values = new_values
        initial_expected = self._copy_values(self.initial_values)
        expected = values if last_state is not None else initial_expected
        require(state == expected and (last_state is None or last_state.get('values') == expected),
                'Сохранённая поддержка войны расходится с журналом')
        self.values = self._copy_values(expected)
        self._home_cache = dict(home)
        self._home_cursor = len(journal)
        self._last_homes = home
