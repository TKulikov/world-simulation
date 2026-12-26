"""Расход снаряжения и материалов в походе: подвоз, износ, ремонт и обеспеченность в бою."""

from dataclasses import dataclass

from world_simulation.core.model import integer, named_records, require
from world_simulation.forces.troops import rounded


@dataclass(frozen=True)
class GearItem:
    store: str
    battle_cost: int = 1
    wear: int = 0
    carry: int = 10
    initial_stock: int | None = None
    initial_condition: int = 100
    supply_per_turn: int = 10
    repair_cost: int = 1
    repair_amount: int = 20
    min_factor: float | int = 0.5


class Gear:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) == {'items'} and isinstance(data['items'], dict)
                and data['items'], 'gear: нужен непустой раздел items')
        require(sim.units is not None, 'gear требует формирований units')
        self.items = {}
        self.resources = {}
        for key, row in data['items'].items():
            require(key == 'default' or key in sim.units.troops.types, f'{key}: неизвестный тип войск в gear.items')
            parsed = named_records({'items': {key: row}}, 'items', GearItem)[key]
            require(parsed.store in sim.stores and integer(parsed.battle_cost)
                    and integer(parsed.wear) and integer(parsed.carry, 1)
                    and (parsed.initial_stock is None or integer(parsed.initial_stock)
                         and parsed.initial_stock <= parsed.carry)
                    and integer(parsed.initial_condition) and parsed.initial_condition <= 100
                    and integer(parsed.supply_per_turn, 1)
                    and integer(parsed.repair_cost, 1) and integer(parsed.repair_amount, 1)
                    and parsed.repair_amount <= 100
                    and type(parsed.min_factor) in (int, float) and 0 <= parsed.min_factor <= 1
                    and round(parsed.min_factor, 3) == parsed.min_factor,
                    f'{key}: некорректные параметры снаряжения')
            self.items[key] = parsed
            self.resources[key] = sim.stores[parsed.store].resource
        self.unit_rule = {}
        self.stocks = {}
        self.conditions = {}
        for key, form in sim.units.forms.items():
            rule_key = self.rule_key(form)
            if rule_key is None:
                continue
            rule = self.items[rule_key]
            self.unit_rule[key] = rule_key
            self.stocks[key] = rule.carry if rule.initial_stock is None else rule.initial_stock
            self.conditions[key] = rule.initial_condition
        self.consumed = {}
        self.battle_day = {}
        self.initial_snapshot = (dict(self.stocks), dict(self.conditions))

    def rule_key(self, form):
        kinds = [kind for kind, count in (form.troops or {}).items()
                 if count > 0 and kind in self.items and kind != 'default']
        if kinds:
            return sorted(kinds, key=lambda kind: (-form.troops[kind], kind))[0]
        return 'default' if 'default' in self.items else None

    def factor_milli(self, key):
        if key not in self.unit_rule:
            return 1000
        rule = self.items[self.unit_rule[key]]
        stock = self.stocks.get(key, 0)
        condition = self.conditions.get(key, 100)
        need = max(1, rule.battle_cost)
        stock_milli = min(1000, stock * 1000 // need)
        cond_milli = condition * 10
        avail = min(stock_milli, cond_milli)
        floor = int(round(rule.min_factor * 1000))
        return floor + (1000 - floor) * avail // 1000

    def effective_points(self, key, base_points):
        if key not in self.unit_rule:
            return base_points
        return rounded(base_points * self.factor_milli(key), 1000)

    def service(self, note):
        units = self.sim.units
        for key in sorted(self.stocks):
            if key not in units.units:
                continue
            rule = self.items[self.unit_rule[key]]
            resource = self.resources[self.unit_rule[key]]
            form, unit = units.forms[key], units.units[key]
            if unit.target is None and units.contacts.present(key, form.node):
                store = self.sim.stores[rule.store]
                if store.node == form.node:
                    free = max(0, store.grain - self.sim.trade.reserved_stock(rule.store))
                    amount = min(rule.carry - self.stocks.get(key, 0), free, rule.supply_per_turn)
                    if amount > 0:
                        store.grain -= amount
                        self.stocks[key] += amount
                        note('gear_supply', key, 'Подвоз снаряжения на отряд со склада',
                             store=rule.store, resource=resource, amount=amount,
                             before=self.stocks[key] - amount, stock=self.stocks[key], node=form.node)
            stock = self.stocks.get(key, 0)
            condition = self.conditions.get(key, 100)
            if unit.target is None and condition < 100 and stock >= rule.repair_cost:
                batches = min(stock // rule.repair_cost, -(-(100 - condition) // rule.repair_amount))
                spent = batches * rule.repair_cost
                new_condition = min(100, condition + batches * rule.repair_amount)
                if spent:
                    self.stocks[key] = stock - spent
                    self.conditions[key] = new_condition
                    self.consumed[resource] = self.consumed.get(resource, 0) + spent
                    note('gear_repair', key, 'Ремонт снаряжения из полевого запаса',
                         resource=resource, spent=spent, before=condition, condition=new_condition,
                         stock=self.stocks[key], node=form.node)

    def check_battle(self, keys, note):
        for key in sorted(keys):
            if key not in self.unit_rule:
                continue
            rule_key = self.unit_rule[key]
            note('gear_check', key, 'Обеспеченность снаряжением перед боем',
                 resource=self.resources[rule_key], stock=self.stocks.get(key, 0),
                 condition=self.conditions.get(key, 100), factor_milli=self.factor_milli(key))

    def consume_battle(self, keys, note):
        turn = self.sim.turn
        for key in sorted(keys):
            if key not in self.unit_rule or self.battle_day.get(key) == turn:
                continue
            self.battle_day[key] = turn
            rule = self.items[self.unit_rule[key]]
            resource = self.resources[self.unit_rule[key]]
            stock = self.stocks.get(key, 0)
            spent = min(stock, rule.battle_cost)
            before_c = self.conditions.get(key, 100)
            after_c = max(0, before_c - rule.wear)
            self.stocks[key] = stock - spent
            self.conditions[key] = after_c
            self.consumed[resource] = self.consumed.get(resource, 0) + spent
            note('gear_used', key, 'Списан фактический расход снаряжения за бой',
                 node=self.sim.units.forms[key].node if key in self.sim.units.forms else None,
                 resource=resource, spent=spent, before=stock, stock=self.stocks[key],
                 condition=after_c, wear=rule.wear)

    def outside_stores_totals(self):
        totals = {}
        for key, stock in self.stocks.items():
            resource = self.resources[self.unit_rule[key]]
            totals[resource] = totals.get(resource, 0) + stock
        for resource, spent in self.consumed.items():
            totals[resource] = totals.get(resource, 0) + spent
        return totals

    def describe(self, key):
        if key not in self.unit_rule:
            return {}
        return {'gear_stock': self.stocks.get(key, 0), 'gear_condition': self.conditions.get(key, 100)}

    def snapshot(self):
        return {'stocks': dict(sorted(self.stocks.items())),
                'conditions': dict(sorted(self.conditions.items())),
                'consumed': dict(sorted(self.consumed.items()))}

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) == {'stocks', 'conditions', 'consumed'},
                'Некорректное состояние снаряжения в сохранении')
        stocks, conditions = self.initial_snapshot[0].copy(), self.initial_snapshot[1].copy()
        consumed = {}
        for record in journal:
            for row in record['entries']:
                kind = row['kind']
                if kind not in ('gear_supply', 'gear_repair', 'gear_used'):
                    continue
                key = row.get('subject')
                require(isinstance(key, str) and key in self.unit_rule, 'Неизвестный отряд в журнале снаряжения')
                rule = self.items[self.unit_rule[key]]
                resource = self.resources[self.unit_rule[key]]
                require(row['resource'] == resource, 'Ресурс снаряжения расходится с правилом')
                if kind == 'gear_supply':
                    before, amount, after = row['before'], row['amount'], row['stock']
                    require(integer(amount, 1) and before == stocks.get(key, 0)
                            and after == before + amount and after <= rule.carry,
                            'Некорректная запись подвоза снаряжения')
                    stocks[key] = after
                elif kind == 'gear_repair':
                    before_c, cond, spent, stock = row['before'], row['condition'], row['spent'], row['stock']
                    require(integer(spent, 1) and before_c == conditions.get(key, 100)
                            and stock == stocks.get(key, 0) - spent
                            and spent % rule.repair_cost == 0
                            and cond == min(100, before_c + (spent // rule.repair_cost) * rule.repair_amount),
                            'Некорректная запись ремонта снаряжения')
                    stocks[key], conditions[key] = stock, cond
                    consumed[resource] = consumed.get(resource, 0) + spent
                else:
                    before, spent, after, cond = row['before'], row['spent'], row['stock'], row['condition']
                    require(spent == min(before, rule.battle_cost) and after == before - spent
                            and stocks.get(key, 0) == before and row['wear'] == rule.wear
                            and cond == max(0, conditions.get(key, 100) - rule.wear),
                            'Некорректная запись расхода снаряжения')
                    stocks[key], conditions[key] = after, cond
                    consumed[resource] = consumed.get(resource, 0) + spent
        expected = {'stocks': dict(sorted(stocks.items())),
                    'conditions': dict(sorted(conditions.items())),
                    'consumed': dict(sorted(consumed.items()))}
        require(state == expected, 'Сохранённое снаряжение расходится с журналом')
        self.stocks, self.conditions, self.consumed = stocks, conditions, consumed
