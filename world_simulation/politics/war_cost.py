"""Цена войны по потерям, длительности, дефициту жителей и расходам казны."""

from world_simulation.core.model import require


class WarCost:
    FIELDS = ('loss_weight', 'turn_weight', 'unserved_weight', 'money_weight',
              'expense_per_turn', 'peace_threshold')

    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= set(self.FIELDS) and sim.wars.enabled,
                'war_cost: допустимы веса цены и peace_threshold, требуется блок wars')
        defaults = {'loss_weight': 1.0, 'turn_weight': 1.0, 'unserved_weight': 0.5,
                    'money_weight': 1.0, 'expense_per_turn': 0, 'peace_threshold': 30}
        self.cfg = {**defaults, **data}
        for key, value in self.cfg.items():
            require(type(value) in (int, float) and value >= 0 and round(value, 2) == value,
                    f'war_cost.{key}: неотрицательное число с точностью до сотых')

    def expenses(self, side):
        total = 0.0
        for record in self.sim.journal:
            for entry in record['entries']:
                if (entry['kind'] in ('mobilization_payment', 'obligation_payment')
                        and entry.get('payer') == side):
                    total += entry['amount']
        return total

    def scores(self, war_key):
        sim = self.sim
        parties = sim.wars.rules[war_key].parties
        duration = sum(1 for record in sim.journal
                       if record['state']['wars'][war_key]['status'] == 'war')
        losses = {side: 0 for side in parties}
        for record in sim.journal:
            for entry in record['entries']:
                if entry['kind'] not in ('battle', 'contact') or not entry.get('troop_losses'):
                    continue
                wars_ref = entry.get('wars') or ([entry['war']] if entry.get('war') else [])
                if war_key not in wars_ref:
                    continue
                for side, keys in entry.get('sides', {}).items():
                    if side in losses:
                        losses[side] += sum(sum(entry['troop_losses'].get(k, {}).values())
                                            for k in keys)
        result = {}
        for side in parties:
            unserved = (sum(state_row.unserved for node, state_row in sim.settlements.states.items()
                            if state_row.holder == side) if sim.settlements is not None else 0)
            expense = self.expenses(side) + self.cfg['expense_per_turn'] * duration
            cost = (self.cfg['loss_weight'] * losses[side]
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
