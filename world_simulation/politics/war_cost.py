"""Цена войны по потерям, длительности, дефициту жителей и расходам казны."""

from world_simulation.core.model import integer, require


class WarCost:
    FIELDS = ('loss_weight', 'turn_weight', 'unserved_weight', 'money_weight',
              'expense_per_turn', 'peace_threshold')

    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= set(self.FIELDS) | {'mode'} and sim.wars.enabled,
                'war_cost: допустимы веса цены, peace_threshold и mode (legacy/incremental); требуется wars')
        self.mode = data.get('mode', 'legacy')
        require(self.mode in ('legacy', 'incremental'), 'war_cost.mode: legacy или incremental')
        numeric = {k: v for k, v in data.items() if k != 'mode'}
        defaults = {'loss_weight': 1.0, 'turn_weight': 1.0, 'unserved_weight': 0.5,
                    'money_weight': 1.0, 'expense_per_turn': 0, 'peace_threshold': 30}
        self.cfg = {**defaults, **numeric}
        for key, value in self.cfg.items():
            require(type(value) in (int, float) and value >= 0 and round(value, 2) == value,
                    f'war_cost.{key}: неотрицательное число с точностью до сотых')
        self._j_cursor = 0
        self._duration = {}
        self._losses = {}
        self._exp = {}
        self._ensure_base()

    def _ensure_base(self):
        parties_by_war = {wk: tuple(w.parties) for wk, w in self.sim.wars.rules.items()}
        sides = {s for row in parties_by_war.values() for s in row}
        if (set(parties_by_war) != set(self._duration)
                or any(set(self._losses.get(wk, {})) != set(parties_by_war[wk]) for wk in parties_by_war)
                or set(self._exp) != sides):
            self._duration = {wk: 0 for wk in sorted(parties_by_war)}
            self._losses = {wk: {side: 0 for side in sorted(parties_by_war[wk])} for wk in sorted(parties_by_war)}
            self._exp = {side: 0.0 for side in sorted(sides)}
            journal = getattr(self.sim, 'journal', [])
            self._fold_records(journal, self._duration, self._losses, self._exp)
            self._j_cursor = len(journal)

    def _fold_records(self, records, duration, losses, expense):
        war_keys = list(duration)
        for record in records:
            state_wars = record.get('state', {}).get('wars', {})
            for wk in war_keys:
                row = state_wars.get(wk)
                if row is not None and row.get('status') == 'war':
                    duration[wk] += 1
            self._fold_entries(record.get('entries', ()), losses, expense)

    def _fold_entries(self, entries, losses, expense):
        war_keys = list(losses)
        for entry in entries:
            kind = entry['kind']
            if kind in ('battle', 'contact') and entry.get('troop_losses'):
                wars_ref = entry.get('wars') or ([entry['war']] if entry.get('war') else [])
                if wars_ref:
                    tmap = entry['troop_losses']
                    sides_map = entry.get('sides', {})
                    for wk in war_keys:
                        if wk not in wars_ref:
                            continue
                        lrow = losses[wk]
                        for side, keys in sides_map.items():
                            if side in lrow:
                                lrow[side] += sum(sum(tmap.get(k, {}).values()) for k in keys)
            elif kind in ('mobilization_payment', 'obligation_payment'):
                payer = entry.get('payer')
                if payer in expense:
                    expense[payer] += entry['amount']

    def _sync(self):
        self._ensure_base()
        journal = getattr(self.sim, 'journal', [])
        new_records = journal[self._j_cursor:]
        if new_records:
            self._fold_records(new_records, self._duration, self._losses, self._exp)
            self._j_cursor = len(journal)

    def _snapshot_ledger(self):
        self._sync()
        duration = dict(self._duration)
        losses = {wk: dict(row) for wk, row in self._losses.items()}
        expense = dict(self._exp)
        journal = getattr(self.sim, 'journal', [])
        if not journal or journal[-1]['turn'] != self.sim.turn:
            state_wars = {wk: {'status': st.status} for wk, st in self.sim.wars.states.items()}
            self._fold_records([{'state': {'wars': state_wars}, 'entries': self.sim.current}],
                               duration, losses, expense)
        return {'duration': duration, 'losses': losses, 'expense': expense}

    def snapshot(self):
        return {'mode': self.mode, 'ledger': self._snapshot_ledger()}

    def restore(self, state, journal, planning=()):
        require(isinstance(state, dict) and set(state) == {'mode', 'ledger'}
                and state.get('mode') == self.mode and isinstance(state.get('ledger'), dict),
                'Некорректный снимок инкрементальной цены войны')
        duration = {wk: 0 for wk in sorted(self.sim.wars.rules)}
        losses = {wk: {side: 0 for side in sorted(self.sim.wars.rules[wk].parties)} for wk in sorted(self.sim.wars.rules)}
        sides = {s for row in losses.values() for s in row}
        expense = {side: 0.0 for side in sorted(sides)}
        self._fold_records(journal, duration, losses, expense)
        expected = {'duration': duration, 'losses': losses, 'expense': expense}
        if planning:
            state_wars = {wk: {'status': st.status} for wk, st in self.sim.wars.states.items()}
            self._fold_records([{'state': {'wars': state_wars}, 'entries': planning}], duration, losses, expense)
        require(state['ledger'] == expected, 'Инкрементальная цена войны расходится с реплеем журнала')
        self._duration = {wk: 0 for wk in sorted(self.sim.wars.rules)}
        self._losses = {wk: {side: 0 for side in sorted(self.sim.wars.rules[wk].parties)} for wk in sorted(self.sim.wars.rules)}
        self._exp = {side: 0.0 for side in sorted(sides)}
        self._fold_records(journal, self._duration, self._losses, self._exp)
        self._j_cursor = len(journal)

    def expenses(self, side):
        self._sync()
        return self._exp.get(side, 0.0)

    def scores(self, war_key):
        sim = self.sim
        self._sync()
        parties = sim.wars.rules[war_key].parties
        duration = self._duration.get(war_key, 0)
        losses_row = self._losses.get(war_key, {})
        unserved_field = 'unserved_person_turns' if self.mode == 'incremental' else 'unserved'
        result = {}
        for side in parties:
            unserved = (sum(getattr(state_row, unserved_field, 0)
                            for node, state_row in sim.settlements.states.items()
                            if state_row.holder == side) if sim.settlements is not None else 0)
            expense = self._exp.get(side, 0.0) + self.cfg['expense_per_turn'] * duration
            cost = (self.cfg['loss_weight'] * losses_row.get(side, 0)
                    + self.cfg['turn_weight'] * duration
                    + self.cfg['unserved_weight'] * unserved
                    + self.cfg['money_weight'] * expense)
            result[side] = round(cost, 3)
        return result

    def summary(self):
        return {war_key: self.scores(war_key) for war_key in sorted(self.sim.wars.rules)}

    def visible(self, actor):
        result = {}
        for war_key, war in sorted(self.sim.wars.rules.items()):
            if actor in war.parties:
                threshold = self.cfg['peace_threshold']
                war_support = getattr(self.sim, 'war_support', None)
                if war_support is not None:
                    threshold = war_support.threshold_for(war_key, actor, threshold)
                result[war_key] = {'own': self.scores(war_key)[actor],
                                   'threshold': threshold}
        return result
