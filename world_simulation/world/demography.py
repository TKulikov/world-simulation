"""Демография поселений: рождаемость/смертность, группы, миграции с путём, корзины и эпидемии."""

from collections import deque
from dataclasses import replace
import random

from world_simulation.core.model import integer, require


STATE_KEYS = frozenset({
    'base_pop', 'groups', 'carry_b', 'carry_d', 'carry_h', 'carry_t', 'births', 'deaths',
    'in_transit', 'serial', 'epidemics', 'sick', 'epi_due', 'tiers', 'admin_short',
})


def allocate(total, weights):
    """Метод наибольших остатков: целые доли, сумма ровно max(0, total)."""
    total = max(0, int(total))
    result = {key: 0 for key in weights}
    pos = {k: int(round(v * 1_000_000)) for k, v in weights.items() if v > 0}
    pos = {k: v for k, v in pos.items() if v > 0}
    if total == 0:
        return result
    if not pos:
        result[sorted(result)[0]] = total
        return result
    weight_sum = sum(pos.values())
    nums = {k: total * v for k, v in pos.items()}
    for k in result:
        result[k] = int(nums.get(k, 0) // weight_sum)
    rem = total - sum(result.values())
    order = sorted(pos, key=lambda k: (-(nums[k] % weight_sum), k))
    for i in range(rem):
        result[order[i % len(order)]] += 1
    return result


def calc_basket_unserved(pop, items, draws):
    """Недовыдача потребительской корзины в эквиваленте жителей (0..pop)."""
    if pop <= 0:
        return 0
    num = 0
    den = 0
    critical_floor = 0
    for idx, item in enumerate(items):
        drawn = draws[idx]['drawn']
        sub_people = sum(n * next(s['people_per_unit'] for s in item['substitutes'] if s['store'] == k)
                         for k, n in draws[idx]['subs'].items())
        uncovered_people = max(0, pop - drawn * item['people_per_unit'] - sub_people)
        w = int(round(item['weight'] * 1000))
        num += uncovered_people * w
        den += w
        if item.get('critical') and uncovered_people > 0:
            critical_floor = max(critical_floor, uncovered_people)
    weighted = (num * 2 + den) // (2 * den) if den else 0
    return max(0, min(pop, max(critical_floor, weighted)))


class Demography:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'groups', 'labor_group', 'birth_group', 'defaults', 'nodes', 'transitions',
            'migration', 'baskets', 'epidemics', 'tiers',
        }, 'demography: неизвестные поля блока')
        require(sim.settlements is not None and sim.settlements.sites,
                'demography требует непустые settlements')
        nodes_set = set(sim.settlements.sites)
        raw_groups = data.get('groups', {'population': 1.0})
        require(isinstance(raw_groups, dict) and raw_groups and all(
            isinstance(g, str) and g and type(v) in (int, float) and v >= 0 for g, v in raw_groups.items())
            and sum(raw_groups.values()) > 0, 'demography.groups: неверные доли начальных групп')
        self.group_keys = sorted(raw_groups)
        self.labor_group = data.get('labor_group')
        require(self.labor_group is None or self.labor_group in raw_groups,
                'demography: labor_group должен быть ключом groups')
        self.birth_group = data.get('birth_group', self.labor_group or self.group_keys[0])
        require(self.birth_group in raw_groups, 'demography: birth_group должен быть ключом groups')
        self.initial_shares = {g: float(raw_groups[g]) / sum(raw_groups.values()) for g in self.group_keys}

        defaults = data.get('defaults', {})
        node_rows = data.get('nodes', {})
        require(isinstance(defaults, dict) and isinstance(node_rows, dict)
                and set(node_rows) <= nodes_set and set(defaults) <= {
                    'birth_per_mille', 'death_per_mille', 'hungry_death_per_mille', 'capacity'},
                'demography.defaults/nodes: неизвестные поля ставок или узлов')
        allowed_node_keys = {'birth_per_mille', 'death_per_mille', 'hungry_death_per_mille', 'capacity'}
        self.rates = {}
        for node in sorted(nodes_set):
            merged = {**defaults, **node_rows.get(node, {})}
            require(set(merged) <= allowed_node_keys, f'demography.{node}: неизвестные поля ставок')
            for key in ('birth_per_mille', 'death_per_mille', 'hungry_death_per_mille'):
                value = merged.get(key, 0)
                require(type(value) in (int, float) and value >= 0 and round(value, 3) == value,
                        f'demography.{node}.{key}: неотрицательное число до тысячных')
                merged[key + '_ppm'] = int(round(value * 1000))
            cap = merged.get('capacity')
            require(cap is None or integer(cap) and cap >= 1, f'demography.{node}: capacity >= 1 или null')
            if cap is None:
                climate = getattr(sim, 'climate', None)
                cap = climate.carrying_capacity(node) if climate is not None else None
            merged['capacity'] = cap
            self.rates[node] = merged

        self.transitions = data.get('transitions', {})
        require(isinstance(self.transitions, dict), 'demography.transitions: ожидается объект')
        self.trans_ppm = {}
        for src, mapping in self.transitions.items():
            require(src in raw_groups and isinstance(mapping, dict), f'transitions: неизвестная группа {src}')
            for dst, rate in mapping.items():
                require(dst in raw_groups and dst != src and type(rate) in (int, float) and rate >= 0,
                        f'transitions.{src}: неверный переход')
                self.trans_ppm[(src, dst)] = int(round(rate * 1000))

        self.migration = self._parse_migration(data.get('migration'))
        self.baskets = self._parse_baskets(data.get('baskets', {}))
        self.epidemics_cfg = self._parse_epidemics(data.get('epidemics'))
        self.tiers_cfg = self._parse_tiers(data.get('tiers'))
        self.tiers_state = {}
        self.admin_short = {}
        self._pre_issue = {}
        self._base_prod = {key: site for key, site in sim.production.sites.items()}
        self._base_hospitals = dict(sim.care.hospitals) if sim.care is not None else {}
        self._base_goals = ({a: tuple(gs) for a, gs in sim.council.goals.items()}
                            if sim.council is not None else {})

        initial_base = {node: sim.settlements.sites[node].population for node in sorted(nodes_set)}
        self.initial_base = dict(initial_base)
        self.initial_total = sum(initial_base.values())
        self.base_pop = dict(initial_base)
        self.groups = {node: allocate(base, {g: self.initial_shares[g] for g in self.group_keys})
                       for node, base in initial_base.items()}
        self.carry_b = {node: 0 for node in self.base_pop}
        self.carry_d = {node: 0 for node in self.base_pop}
        self.carry_h = {node: 0 for node in self.base_pop}
        self.carry_t = {(node, src, dst): 0 for node in self.base_pop for (src, dst) in self.trans_ppm}
        self.births_total = 0
        self.deaths_total = 0
        self.in_transit = []
        self.serial = 0
        self.epidemics = set(self.epidemics_cfg['initial']) if self.epidemics_cfg else set()
        self.sick = {node: 0 for node in self.base_pop}
        if self.epidemics_cfg:
            self.sick.update(self.epidemics_cfg['initial_sick'])
        self.epi_due = {}
        if self.tiers_cfg is not None:
            order = self.tiers_cfg['order']
            levels = self.tiers_cfg['levels']
            for node, base in initial_base.items():
                initial_tier = self.tiers_cfg['initial']
                if initial_tier is None:
                    fits = [name for name in order if base >= levels[name]['min_population']]
                    initial_tier = fits[-1] if fits else order[0]
                self.tiers_state[node] = initial_tier
            self.admin_short = {node: 0 for node in initial_base}
        self._apply_tier_effects()
        self._sync_sites()

    def _parse_migration(self, row):
        if row is None:
            return None
        allowed = {'per_turn', 'rate', 'min_pop', 'transit_turns', 'max_hops', 'min_push', 'weights',
                   'allow', 'food_per_person'}
        require(isinstance(row, dict) and set(row) <= allowed, 'demography.migration: неизвестные поля')
        weights_default = {'unserved': 1.0, 'siege': 0.5, 'epidemic': 2.0, 'morale': 0.2}
        weights = {**weights_default, **row.get('weights', {})}
        require(isinstance(row.get('weights', {}), dict) and set(weights) == set(weights_default)
                and all(type(v) in (int, float) and v >= 0 for v in weights.values()),
                'demography.migration.weights: неверные веса')
        per_turn = row.get('per_turn', 3)
        require(integer(per_turn, 1) and type(row.get('rate', 0.05)) in (int, float)
                and 0 <= row.get('rate', 0.05) <= 1 and integer(row.get('min_pop', 0))
                and integer(row.get('transit_turns', 1), 1) and integer(row.get('max_hops', 4), 1)
                and type(row.get('min_push', 0.1)) in (int, float) and row.get('min_push', 0.1) >= 0
                and isinstance(row.get('allow', {}), dict) and integer(row.get('food_per_person', 0)),
                'demography.migration: неверные лимиты или allow')
        allow = row.get('allow', {})
        for src, dests in allow.items():
            require(src in self.sim.settlements.sites and isinstance(dests, list)
                    and all(d in self.sim.settlements.sites for d in dests),
                    'demography.migration.allow: узлы вне поселений')
        return {'per_turn': per_turn, 'rate': float(row.get('rate', 0.05)), 'min_pop': row.get('min_pop', 0),
                'transit_turns': row.get('transit_turns', 1), 'max_hops': row.get('max_hops', 4),
                'min_push': float(row.get('min_push', 0.1)), 'weights': {k: float(v) for k, v in weights.items()},
                'allow': {k: sorted(v) for k, v in allow.items()}, 'food_per_person': row.get('food_per_person', 0)}

    def _parse_tiers(self, row):
        if row is None:
            return None
        require(isinstance(row, dict) and set(row) <= {'order', 'initial', 'levels', 'check_every'},
                'demography.tiers: неизвестные поля')
        order = row.get('order')
        require(isinstance(order, list) and order and all(isinstance(n, str) and n for n in order)
                and len(set(order)) == len(order), 'demography.tiers.order: неверный список уровней')
        initial = row.get('initial')
        require(initial is None or initial in order, 'demography.tiers.initial: уровень вне order')
        check_every = row.get('check_every', 1)
        require(integer(check_every, 1), 'demography.tiers.check_every: целое >= 1')
        raw_levels = row.get('levels')
        require(isinstance(raw_levels, dict) and set(raw_levels) == set(order),
                'demography.tiers.levels: ключи должны совпадать с order')
        allowed = {'min_population', 'min_output', 'min_infra', 'production_mult', 'store_cap',
                   'hospital_add', 'admin_cost', 'goal_minimum'}
        levels = {}
        for name in order:
            lv = raw_levels[name]
            require(isinstance(lv, dict) and set(lv) <= allowed, f'demography.tiers.{name}: неизвестные поля')
            prod_mult = lv.get('production_mult', 1.0)
            store_cap = lv.get('store_cap')
            admin_cost = lv.get('admin_cost', {})
            goal_min = lv.get('goal_minimum', {})
            require(integer(lv.get('min_population', 0)) and integer(lv.get('min_output', 0))
                    and integer(lv.get('min_infra', 0))
                    and type(prod_mult) in (int, float) and prod_mult > 0 and round(prod_mult, 4) == prod_mult
                    and (store_cap is None or integer(store_cap, 1))
                    and type(lv.get('hospital_add', 0)) is int
                    and isinstance(admin_cost, dict) and all(integer(k, 1) for k in admin_cost.values())
                    and all(isinstance(k, str) and k for k in admin_cost)
                    and isinstance(goal_min, dict) and all(integer(v) for v in goal_min.values())
                    and all(isinstance(k, str) and k for k in goal_min),
                    f'demography.tiers.{name}: неверные параметры уровня')
            levels[name] = {
                'min_population': lv.get('min_population', 0), 'min_output': lv.get('min_output', 0),
                'min_infra': lv.get('min_infra', 0), 'production_mult': float(prod_mult),
                'store_cap': store_cap, 'hospital_add': lv.get('hospital_add', 0),
                'admin_cost': dict(sorted(admin_cost.items())),
                'goal_minimum': dict(sorted(goal_min.items())),
            }
        return {'order': list(order), 'initial': initial, 'levels': levels, 'check_every': check_every}

    def _parse_baskets(self, raw):
        require(isinstance(raw, dict) and set(raw) <= set(self.sim.settlements.sites),
                'demography.baskets: ключи вне поселений')
        result = {}
        for node, row in raw.items():
            require(isinstance(row, dict) and set(row) == {'items'} and isinstance(row['items'], list)
                    and row['items'], f'baskets.{node}: нужен непустой items')
            items = []
            for item in row['items']:
                require(isinstance(item, dict)
                        and set(item) <= {'store', 'people_per_unit', 'weight', 'critical', 'substitutes'}
                        and item.get('store') in self.sim.stores
                        and integer(item.get('people_per_unit'), 1)
                        and type(item.get('weight', 1.0)) in (int, float) and item.get('weight', 1.0) > 0
                        and type(item.get('critical', False)) is bool
                        and isinstance(item.get('substitutes', []), list),
                        f'baskets.{node}: неверный пункт корзины')
                subs = []
                for sub in item.get('substitutes', []):
                    require(isinstance(sub, dict) and set(sub) == {'store', 'people_per_unit'}
                            and sub['store'] in self.sim.stores and integer(sub['people_per_unit'], 1),
                            f'baskets.{node}: неверный заменитель')
                    subs.append(dict(sub))
                items.append({'store': item['store'], 'people_per_unit': item['people_per_unit'],
                              'weight': float(item.get('weight', 1.0)),
                              'critical': bool(item.get('critical', False)), 'substitutes': subs})
            require(sum(i['weight'] for i in items) > 0, f'baskets.{node}: сумма весов должна быть > 0')
            result[node] = items
        return result

    def _parse_epidemics(self, row):
        if row is None:
            return None
        allowed = {'initial', 'initial_sick', 'infection_per_mille', 'recovery_per_mille',
                   'mortality_per_mille', 'spread_chance', 'spread_delay', 'quarantine_migration',
                   'trade_block'}
        require(isinstance(row, dict) and set(row) <= allowed, 'demography.epidemics: неизвестные поля')
        initial = sorted(set(row.get('initial', [])))
        nodes_set = set(self.sim.settlements.sites)
        require(set(initial) <= nodes_set and isinstance(row.get('initial_sick', {}), dict),
                'demography.epidemics: неизвестные узлы')
        init_sick = dict(row.get('initial_sick', {}))
        for node in initial:
            init_sick.setdefault(node, max(1, self.sim.settlements.sites[node].population // 20))
        require(all(n in initial and integer(v, 1) and v <= self.sim.settlements.sites[n].population
                    for n, v in init_sick.items()), 'demography.epidemics.initial_sick: неверные числа больных')
        for rate_field in ('infection_per_mille', 'recovery_per_mille', 'mortality_per_mille'):
            val = row.get(rate_field, {'infection_per_mille': 20, 'recovery_per_mille': 150,
                                       'mortality_per_mille': 30}[rate_field])
            require(type(val) in (int, float) and val >= 0 and round(val, 3) == val,
                    f'demography.epidemics.{rate_field}: число')
        cfg = {
            'initial': initial, 'initial_sick': init_sick,
            'infection_ppm': int(round(row.get('infection_per_mille', 20) * 1000)),
            'recovery_ppm': int(round(row.get('recovery_per_mille', 150) * 1000)),
            'mortality_ppm': int(round(row.get('mortality_per_mille', 30) * 1000)),
            'spread_chance': row.get('spread_chance', 0.25),
            'spread_delay': row.get('spread_delay', 0),
            'quarantine_migration': row.get('quarantine_migration', True),
            'trade_block': row.get('trade_block', True),
        }
        require(type(cfg['spread_chance']) in (int, float) and 0 <= cfg['spread_chance'] <= 1
                and integer(cfg['spread_delay']) and type(cfg['quarantine_migration']) is bool
                and type(cfg['trade_block']) is bool, 'demography.epidemics: неверные параметры')
        return cfg

    # --- Доступные методы для других систем ---

    def pop(self, node):
        return self.sim.settlements.population(node)

    def node_output(self, node):
        return sum(self.sim.production.produced.get(k, 0)
                   for k, st in self.sim.stores.items() if st.node == node)

    def infra_count(self, node):
        infra = self.sim.infrastructure
        if infra is None:
            return 0
        return sum(1 for p in infra.projects.values()
                   if p['status'] == 'done' and p['target'] == node and p['scope'] == 'node')

    def _admin_affordable(self, node, lv):
        cost = lv['admin_cost']
        if not cost:
            return True
        council = self.sim.council
        holder = self.sim.settlements.states[node].holder
        if council is None or holder not in council.resources:
            return False
        pool = council.resources[holder]
        retained = council.retained.get(holder, {})
        return all(pool.get(r, 0) - retained.get(r, 0) >= amount for r, amount in cost.items())

    def _pay_admin(self, turn):
        if self.tiers_cfg is None or self.sim.council is None:
            return
        levels = self.tiers_cfg['levels']
        for node in sorted(self.base_pop):
            lv = levels[self.tiers_state[node]]
            holder = self.sim.settlements.states[node].holder
            paid, short = {}, {}
            pool = self.sim.council.resources.get(holder, {})
            retained = self.sim.council.retained.get(holder, {})
            for r, amount in lv['admin_cost'].items():
                take = min(amount, max(0, pool.get(r, 0) - retained.get(r, 0))) if holder in self.sim.council.resources else 0
                paid[r] = take
                short[r] = amount - take
                pool[r] = pool.get(r, 0) - take
                self.sim.council.net_production[r] = self.sim.council.net_production.get(r, 0) - take
            is_short = any(short.values())
            self.admin_short[node] = self.admin_short.get(node, 0) + 1 if is_short else 0
            if lv['admin_cost'] or is_short:
                self.sim.note('demography_admin', node, 'Учтена стоимость администрирования типа поселения',
                              node=node, holder=holder, tier=self.tiers_state[node], paid=paid,
                              short=short, short_turns=self.admin_short[node])

    def _tier_eligible(self, node, lv):
        return (self.base_pop[node] >= lv['min_population']
                and self.node_output(node) >= lv['min_output']
                and self.infra_count(node) >= lv['min_infra'])

    def _check_tiers(self, turn):
        cfg = self.tiers_cfg
        if cfg is None or turn % cfg['check_every'] != 0:
            return
        levels = cfg['levels']
        for node in sorted(self.base_pop):
            current = self.tiers_state[node]
            chosen = cfg['order'][0]
            for name in reversed(cfg['order']):
                lv = levels[name]
                if self._tier_eligible(node, lv) and (self.admin_short.get(node, 0) == 0
                                                     or name == current and self._admin_affordable(node, lv)):
                    chosen = name
                    break
            if chosen != current:
                self.tiers_state[node] = chosen
                self.sim.note('demography_tier', node, 'Изменился тип поселения',
                              node=node, previous=current, tier=chosen,
                              population=self.base_pop[node], output=self.node_output(node))
        self._apply_tier_effects()

    def _apply_tier_effects(self):
        if self.tiers_cfg is None:
            return
        sim = self.sim
        levels = self.tiers_cfg['levels']
        sim.production.sites = {
            key: replace(base_site, amount=(
                max(1, int(round(base_site.amount * levels[self.tiers_state[sim.stores[key].node]]['production_mult'])))
                if base_site.amount > 0 else 0))
            for key, base_site in self._base_prod.items()
        }
        if sim.care is not None:
            hospitals = dict(self._base_hospitals)
            for node, tname in self.tiers_state.items():
                if node in hospitals:
                    hospitals[node] = max(1, self._base_hospitals[node] + levels[tname]['hospital_add'])
            sim.care.hospitals = hospitals
        if sim.council is not None and self._base_goals:
            new_goals = {actor: list(goals) for actor, goals in self._base_goals.items()}
            for node, tname in sorted(self.tiers_state.items()):
                goal_min = levels[tname]['goal_minimum']
                if not goal_min:
                    continue
                holder = sim.settlements.states[node].holder
                if holder not in new_goals:
                    continue
                updated = []
                for g in new_goals[holder]:
                    if g.resource in goal_min and goal_min[g.resource] != g.minimum:
                        g = replace(g, minimum=max(g.minimum, goal_min[g.resource]))
                    updated.append(g)
                new_goals[holder] = updated
            for actor, goals in new_goals.items():
                sim.council.goals[actor] = tuple(goals)

    def _enforce_store_caps(self):
        if self.tiers_cfg is None:
            return
        levels = self.tiers_cfg['levels']
        for node in sorted(self.base_pop):
            cap = levels[self.tiers_state[node]]['store_cap']
            if cap is None:
                continue
            for key, store in sorted(self.sim.stores.items()):
                if store.node != node or store.grain <= cap:
                    continue
                lost = self.sim.lose_inventory(key, store.grain - cap)
                if lost:
                    self.sim.note('demography_store_cap', node, 'Излишки сверх вместимости склада утрачены',
                                  node=node, store=key, amount=lost, cap=cap, tier=self.tiers_state[node])

    def working_people(self, node):
        pop = self.sim.settlements.population(node)
        base = max(1, self.base_pop.get(node, 1))
        if self.labor_group is not None:
            raw_labor = self.groups[node].get(self.labor_group, 0)
            labor = min(pop, (raw_labor * pop + base - 1) // base)
        else:
            labor = min(pop, self.base_pop.get(node, 0))
        sick_here = min(pop, self.sick.get(node, 0))
        return max(0, labor - min(labor, sick_here))

    def trade_blocked(self, store_key):
        node = self.sim.stores[store_key].node
        return bool(self.epidemics_cfg and self.epidemics_cfg['trade_block']
                    and node in self.epidemics and self.sick.get(node, 0) > 0)

    def is_quarantined(self, node):
        return bool(self.epidemics_cfg and self.epidemics_cfg['quarantine_migration']
                    and node in self.epidemics)

    def pre_issue(self, node, pre_upt, pre_short, main_issued):
        self._pre_issue[node] = (pre_upt, pre_short, main_issued)

    def _sync_sites(self):
        settlements = self.sim.settlements
        for node, base in self.base_pop.items():
            site = settlements.sites[node]
            if site.population != base:
                settlements.sites[node] = replace(site, population=base)
        settlements.sync_demand()

    # --- Когорты ---

    def _remove_people(self, node, count):
        count = min(max(0, count), self.base_pop[node])
        groups = self.groups[node]
        take = allocate(count, groups)
        result = {g: min(groups.get(g, 0), take.get(g, 0)) for g in self.group_keys}
        deficit = count - sum(result.values())
        if deficit > 0:
            for g in self.group_keys:
                add = min(groups.get(g, 0) - result[g], deficit)
                result[g] += add
                deficit -= add
                if deficit == 0:
                    break
        for g in self.group_keys:
            groups[g] = groups.get(g, 0) - result[g]
        return sum(result.values())

    def _add_people(self, node, count):
        parts = allocate(count, {g: max(1, self.groups[node].get(g, 0)) for g in self.group_keys})
        for g, n in parts.items():
            self.groups[node][g] = self.groups[node].get(g, 0) + n

    def _rate_people(self, node, ppm, acc, extra_ratio=None):
        weighted = self.base_pop[node] * ppm
        if extra_ratio is not None:
            weighted = (weighted * extra_ratio[0]) // extra_ratio[1]
        total = acc + weighted
        return total // 1_000_000, total % 1_000_000

    def _state_dict(self):
        return {
            'base_pop': {n: self.base_pop[n] for n in sorted(self.base_pop)},
            'groups': {n: {g: self.groups[n][g] for g in self.group_keys} for n in sorted(self.groups)},
            'carry_b': dict(sorted(self.carry_b.items())), 'carry_d': dict(sorted(self.carry_d.items())),
            'carry_h': dict(sorted(self.carry_h.items())),
            'carry_t': [[n, s, d, v] for (n, s, d), v in sorted(self.carry_t.items())],
            'births': self.births_total, 'deaths': self.deaths_total,
            'in_transit': [dict(j) for j in sorted(self.in_transit, key=lambda r: r['id'])],
            'serial': self.serial,
            'epidemics': sorted(self.epidemics),
            'sick': {n: self.sick[n] for n in sorted(self.sick) if self.sick[n] or n in self.epidemics},
            'epi_due': dict(sorted(self.epi_due.items())),
            'tiers': dict(sorted(self.tiers_state.items())),
            'admin_short': {n: self.admin_short.get(n, 0) for n in sorted(self.admin_short)},
        }

    def _set_state(self, state):
        self.base_pop = dict(state['base_pop'])
        self.groups = {n: dict(g) for n, g in state['groups'].items()}
        self.carry_b = dict(state['carry_b'])
        self.carry_d = dict(state['carry_d'])
        self.carry_h = dict(state['carry_h'])
        self.carry_t = {(row[0], row[1], row[2]): row[3] for row in state['carry_t']}
        self.births_total = state['births']
        self.deaths_total = state['deaths']
        self.in_transit = [dict(j) for j in state['in_transit']]
        self.serial = state['serial']
        self.epidemics = set(state['epidemics'])
        self.sick = {n: v for n, v in state['sick'].items()}
        self.epi_due = dict(state['epi_due'])
        self.tiers_state = dict(state['tiers'])
        self.admin_short = dict(state['admin_short'])

    def _record_state(self, phase):
        self._sync_sites()
        self.sim.note('demography_state', 'demography', 'Состояние демографии за фазу',
                      phase=phase, turn=self.sim.turn, snapshot=self._state_dict())

    # --- Фазы хода ---

    def begin_turn(self, turn, note):
        self._pre_issue.clear()
        self._pay_admin(turn)
        epi_deaths = self._epidemic_begin(turn)
        for node in sorted(self.base_pop):
            state = self.sim.settlements.states[node]
            pop = self.base_pop[node]
            cfg = self.rates[node]
            capacity = cfg['capacity']
            b_ppm = cfg['birth_per_mille_ppm']
            if capacity is not None and capacity > 0:
                b_ppm = b_ppm * max(0, capacity - pop) // capacity if pop < capacity else 0
            births, self.carry_b[node] = self._rate_people(node, b_ppm, self.carry_b[node])
            unserved_ratio = (state.unserved, max(1, pop))
            natural, acc_n = self._rate_people(node, cfg['death_per_mille_ppm'], self.carry_d[node])
            self.carry_d[node] = acc_n
            hunger, self.carry_h[node] = self._rate_people(
                node, cfg['hungry_death_per_mille_ppm'], self.carry_h[node], extra_ratio=unserved_ratio)
            epi_d = epi_deaths.get(node, 0)
            deaths_wanted = natural + hunger + epi_d
            self.births_total += births
            self.groups[node][self.birth_group] = self.groups[node].get(self.birth_group, 0) + births
            self.base_pop[node] += births
            removed = self._remove_people(node, deaths_wanted)
            self.base_pop[node] -= removed
            self.deaths_total += removed

            for (src, dst), ppm in sorted(self.trans_ppm.items()):
                key = (node, src, dst)
                acc = self.carry_t.get(key, 0) + self.groups[node].get(src, 0) * ppm
                move_n = min(self.groups[node].get(src, 0), acc // 1_000_000)
                self.carry_t[key] = acc % 1_000_000
                self.groups[node][src] -= move_n
                self.groups[node][dst] = self.groups[node].get(dst, 0) + move_n
            note('demography_vitals', node, 'Учтены рождения и смертность поселения', node=node,
                 births=births, deaths=removed, natural_deaths=natural, hunger_deaths=hunger,
                 epidemic_deaths=epi_d, unserved=state.unserved, population=self.base_pop[node])
        self._check_tiers(turn)
        if self.migration is not None:
            self._migrate_departures(turn)
        self._record_state('begin')

    def end_turn(self, turn, note):
        if self.migration is not None:
            self._migrate_travel(turn)
        self._enforce_store_caps()
        if self.epidemics_cfg is not None:
            self._epidemic_spread(turn)
        self._record_state('end')

    def _epidemic_begin(self, turn):
        epi_deaths = {}
        if self.epidemics_cfg is None:
            return epi_deaths
        for node, due in sorted(list(self.epi_due.items())):
            if due <= turn:
                self.epi_due.pop(node)
                self.epidemics.add(node)
                self.sick[node] = max(self.sick.get(node, 0), max(1, self.pop(node) // 50))
                self.sim.note('demography_epidemic', node, 'Вспышка гражданской эпидемии в поселении',
                              node=node, sick=self.sick[node])
        cfg = self.epidemics_cfg
        for node in sorted(list(self.epidemics)):
            pop = self.pop(node)
            sick = min(pop, self.sick.get(node, 0))
            healthy = max(0, pop - sick)
            new_infect = (healthy * cfg['infection_ppm']) // 1_000_000
            recovered = (sick * cfg['recovery_ppm']) // 1_000_000
            dead = (sick * cfg['mortality_ppm']) // 1_000_000
            sick_now = min(max(0, pop - dead), max(0, sick - recovered - dead) + new_infect)
            self.sick[node] = sick_now
            epi_deaths[node] = dead
            if sick_now == 0 and pop > 0:
                self.epidemics.discard(node)
                self.sim.note('demography_epidemic', node, 'Эпидемия в поселении затухла', node=node, sick=0)
        return epi_deaths

    def _open_adjacency(self):
        adjacency = {node: set() for node in self.sim.nodes}
        for edge_key, edge in self.sim.edges.items():
            if edge_key in self.sim.closed or self.sim.road_hazard(edge_key) is not None:
                continue
            left, right = edge.nodes
            adjacency[left].add(right)
            adjacency[right].add(left)
        return adjacency

    def _epidemic_spread(self, turn):
        cfg = self.epidemics_cfg
        adjacency = self._open_adjacency()
        for src in sorted(list(self.epidemics)):
            for dst in sorted(adjacency.get(src, ()) - self.epidemics):
                if dst not in self.base_pop or dst in self.epi_due:
                    continue
                rng = random.Random(f'{self.sim.scenario.get("seed", 0)}|dem-epi|{turn}|{src}|{dst}')
                if rng.random() < cfg['spread_chance']:
                    due = turn + 1 + cfg['spread_delay']
                    self.epi_due[dst] = due
                    self.sim.note('demography_exposed', dst, 'Возбудитель эпидемии прибыл с соседнего узла',
                                  node=dst, origin=src, due=due)

    def _bfs_path(self, start, goal, adjacency):
        queue = deque([(start, [start])])
        seen = {start}
        while queue:
            _, path = queue.popleft()
            cur = path[-1]
            if cur == goal:
                return path
            for nb in sorted(adjacency.get(cur, ())):
                if nb not in seen:
                    seen.add(nb)
                    queue.append((nb, path + [nb]))
        return None

    def _push_score(self, node):
        w = self.migration['weights']
        st = self.sim.settlements.states[node]
        pop = max(1, st.population(self.sim.settlements.sites[node]))
        unserved_r = st.unserved / pop
        siege = 1.0 if st.siege_turns > 0 else 0.0
        epi = 1.0 if node in self.epidemics else 0.0
        morale_low = (100 - st.morale) / 100
        return (w['unserved'] * unserved_r + w['siege'] * siege + w['epidemic'] * epi
                + w['morale'] * morale_low)

    def _migrate_departures(self, turn):
        cfg = self.migration
        adjacency = self._open_adjacency()
        candidates = []
        for node in sorted(self.base_pop):
            push = self._push_score(node)
            if push <= cfg['min_push']:
                continue
            allowed = cfg['allow'].get(node)
            dests = []
            for dest in sorted(self.base_pop):
                if dest == node or (allowed is not None and dest not in allowed) or self.is_quarantined(dest):
                    continue
                if self._push_score(dest) >= push:
                    continue
                path = self._bfs_path(node, dest, adjacency)
                if path is None or len(path) - 1 > cfg['max_hops']:
                    continue
                dests.append((self._push_score(dest), dest, path))
            if dests:
                _, best_dest, best_path = min(dests, key=lambda row: (row[0], row[1], row[2]))
                candidates.append((-push, node, best_dest, best_path))
        for _, node, dest, path in sorted(candidates):
            base = self.base_pop[node]
            n = min(cfg['per_turn'], max(1, int(base * cfg['rate'])), max(0, base - cfg['min_pop']))
            store_key = self.sim.settlements.sites[node].store
            food_per = cfg['food_per_person']
            supplies = 0
            if food_per and n > 0:
                free_food = max(0, self.sim.stores[store_key].grain
                               - self.sim.trade.reserved_stock(store_key))
                n = min(n, free_food // food_per)
                supplies = n * food_per
            if n <= 0:
                continue
            if supplies and not self.sim.issue_inventory(store_key, supplies):
                continue
            removed = self._remove_people(node, n)
            if removed <= 0:
                continue
            self.base_pop[node] -= removed
            self.serial += 1
            journey = {'id': f'm{self.serial}', 'origin': node, 'dest': dest, 'path': list(path),
                       'pos': 0, 'count': removed, 'depart_turn': turn,
                       'next_move_turn': turn + cfg['transit_turns']}
            self.in_transit.append(journey)
            self.sim.note('demography_departed', node, 'Жители отправились в миграционный путь',
                          journey_id=journey['id'], migrants=removed, origin=node, destination=dest,
                          supplies=supplies, store=store_key)

    def _migrate_travel(self, turn):
        adjacency = self._open_adjacency()
        remaining = []
        for journey in sorted(self.in_transit, key=lambda j: j['id']):
            pos = journey['pos']
            path = journey['path']
            if pos >= len(path) - 1:
                self._arrive_journey(journey)
                continue
            if turn < journey['next_move_turn']:
                remaining.append(journey)
                continue
            cur_node, next_node = path[pos], path[pos + 1]
            quarantined = self.is_quarantined(next_node)
            if next_node not in adjacency.get(cur_node, set()) or quarantined:
                reason = 'quarantine' if quarantined else 'closed'
                self.sim.note('demography_wait', journey['id'], 'Мигранты задержаны в пути',
                              journey_id=journey['id'], at=cur_node, next=next_node, reason=reason)
                remaining.append(journey)
                continue
            journey['pos'] = pos + 1
            journey['next_move_turn'] = turn + self.migration['transit_turns']
            self.sim.note('demography_step', journey['id'], 'Мигранты прошли очередной участок пути',
                          journey_id=journey['id'], pos=journey['pos'], node=next_node)
            if journey['pos'] >= len(path) - 1:
                self._arrive_journey(journey)
            else:
                remaining.append(journey)
        self.in_transit = remaining

    def _arrive_journey(self, journey):
        dest = journey['dest']
        count = journey['count']
        self.base_pop[dest] += count
        self._add_people(dest, count)
        self.sim.note('demography_arrived', journey['origin'], 'Мигранты прибыли в поселение назначения',
                      journey_id=journey['id'], migrants=count, origin=journey['origin'], destination=dest)

    # --- Потребительская корзина ---

    def apply_baskets(self):
        if not self.baskets:
            return
        settlements = self.sim.settlements
        for node, items in sorted(self.baskets.items()):
            if self.sim.scales.is_tactical(node):
                continue
            state = settlements.states[node]
            pop = self.pop(node)
            site = settlements.sites[node]
            pre = self._pre_issue.get(node)
            if pre is not None:
                pre_upt, pre_short, main_issued = pre
            else:
                pre_upt, pre_short, main_issued = state.unserved_person_turns, state.shortage_turns, 0
            draws = []
            for item in items:
                want = -(-pop // item['people_per_unit']) if pop else 0
                store_key = item['store']
                if store_key == site.store:
                    drawn = min(want, main_issued)
                else:
                    store = self.sim.stores[store_key]
                    free = max(0, store.grain - self.sim.trade.reserved_stock(store_key))
                    drawn = min(want, free)
                    if drawn > 0:
                        self.sim.issue_inventory(store_key, drawn)
                sub_draws = {}
                for sub in item['substitutes']:
                    covered_people = (drawn * item['people_per_unit'] + sum(
                        n * s2['people_per_unit'] for k, n in sub_draws.items()
                        for s2 in item['substitutes'] if s2['store'] == k))
                    rem_people = max(0, pop - covered_people)
                    per_sub = sub['people_per_unit']
                    need_sub = -(-rem_people // per_sub)
                    skey = sub['store']
                    sfree = max(0, self.sim.stores[skey].grain - self.sim.trade.reserved_stock(skey))
                    take = min(need_sub, sfree)
                    if take > 0:
                        self.sim.issue_inventory(skey, take)
                        sub_draws[skey] = take
                draws.append({'drawn': drawn, 'subs': sub_draws})
            basket_u = calc_basket_unserved(pop, items, draws)
            state.unserved = basket_u
            state.unserved_person_turns = pre_upt + basket_u
            state.shortage_turns = pre_short + (1 if basket_u else 0)
            self.sim.note('demography_basket', node, 'Учтена потребительская корзина поселения',
                          node=node, pop=pop, draws=draws, basket_unserved=basket_u,
                          after_upt=state.unserved_person_turns, after_short=state.shortage_turns,
                          pre_upt=pre_upt, pre_short=pre_short)

    def visible(self, actor):
        settlements = self.sim.settlements
        result = {}
        for node in sorted(self.base_pop):
            state = settlements.states[node]
            site = settlements.sites[node]
            store_owner = self.sim.stores[site.store].owner
            if actor not in (state.holder, store_owner):
                continue
            result[node] = {
                'population': settlements.population(node), 'base_pop': self.base_pop[node],
                'working': self.working_people(node), 'groups': dict(self.groups[node]),
                'epidemic': node in self.epidemics, 'sick': self.sick.get(node, 0),
            }
            if self.tiers_cfg is not None:
                result[node]['tier'] = self.tiers_state.get(node)
        return result

    # --- Снимок и реплей при восстановлении ---

    def snapshot(self):
        return self._state_dict()

    def restore_prepare(self, journal, planning):
        initial_base = dict(self.initial_base)
        prev = None
        base_series = {}
        last_state = None
        valid_nodes = set(self.base_pop)

        def check_state(snap):
            require(isinstance(snap, dict) and set(snap) == STATE_KEYS,
                    'Демография: неизвестный набор полей в снимке хода')
            base_pop, groups = snap['base_pop'], snap['groups']
            require(set(base_pop) == valid_nodes and set(groups) == valid_nodes,
                    'Демография: изменился список узлов в снимке хода')
            for n in valid_nodes:
                require(integer(base_pop[n]) and isinstance(groups[n], dict)
                        and set(groups[n]) == set(self.group_keys)
                        and all(integer(v) for v in groups[n].values())
                        and sum(groups[n].values()) == base_pop[n],
                        f'Демография: группы {n} не сходятся с базой населения')
            ids = set()
            transit_sum = 0
            for j in snap['in_transit']:
                require(isinstance(j, dict) and j['id'] not in ids and isinstance(j['origin'], str)
                        and isinstance(j['dest'], str) and isinstance(j['path'], list) and len(j['path']) >= 2
                        and integer(j['pos']) and 0 <= j['pos'] < len(j['path']) - 1
                        and integer(j['count'], 1) and integer(j['depart_turn'], 1),
                        'Демография: неверная запись мигрантов в пути')
                ids.add(j['id'])
                transit_sum += j['count']
            require(integer(snap['births']) and integer(snap['deaths']) and integer(snap['serial'])
                    and sum(base_pop.values()) + transit_sum == self.initial_total + snap['births'] - snap['deaths'],
                    'Нарушен закон сохранения людей в демографии')
            require(isinstance(snap['epidemics'], list) and set(snap['epidemics']) <= valid_nodes
                    and isinstance(snap['sick'], dict) and all(integer(v) for v in snap['sick'].values()),
                    'Демография: неверные сведения эпидемий в снимке хода')
            require(isinstance(snap['tiers'], dict) and set(snap['tiers']) <= valid_nodes
                    and isinstance(snap['admin_short'], dict) and set(snap['admin_short']) <= valid_nodes
                    and all(integer(v) for v in snap['admin_short'].values()),
                    'Демография: неверные уровни или расходы в снимке хода')
            if self.tiers_cfg is None:
                require(not snap['tiers'] and not snap['admin_short'], 'Уровни без блока tiers')
            else:
                require(set(snap['tiers']) == valid_nodes and set(snap['admin_short']) == valid_nodes
                        and all(v in self.tiers_cfg['order'] for v in snap['tiers'].values()),
                        'Неверный тип поселения в снимке демографии')

        for record in journal:
            turn = record['turn']
            states = [e['snapshot'] for e in record['entries'] if e['kind'] == 'demography_state']
            require(states, 'Отсутствует demography_state за завершённый ход')
            begin_snap, end_snap = states[0], states[-1]
            if prev is not None:
                require(begin_snap['births'] >= prev['births'] and begin_snap['deaths'] >= prev['deaths'],
                        'Демография: счётчики рождений и смертей не могут убывать')
                if self.tiers_cfg is not None:
                    tier_events = {e['node']: (e['previous'], e['tier'])
                                   for e in record['entries'] if e['kind'] == 'demography_tier'}
                    changed_tiers = {n: (prev['tiers'][n], begin_snap['tiers'][n])
                                     for n in valid_nodes if prev['tiers'][n] != begin_snap['tiers'][n]}
                    require(tier_events == changed_tiers, 'Смена типа поселения не совпадает с журналом')
            arrivals = {}
            for e in record['entries']:
                if e['kind'] == 'demography_arrived':
                    arrivals[e['destination']] = arrivals.get(e['destination'], 0) + e['migrants']
            for n in valid_nodes:
                require(end_snap['base_pop'][n] - begin_snap['base_pop'][n] == arrivals.get(n, 0),
                        'Прибытие мигрантов не сходится с населением в снимке')
            base_series[turn] = dict(begin_snap['base_pop'])
            for snap in states:
                check_state(snap)
                prev = snap
            last_state = states[-1]
            require(record['state'].get('demography') == last_state,
                    'Снимок демографии в итоге хода расходится с demography_state')
        if planning:
            found = False
            for e in planning:
                if e['kind'] == 'demography_state':
                    check_state(e['snapshot'])
                    last_state = e['snapshot']
                    found = True
            if not found and last_state is None:
                last_state = prev
        final_state = last_state if last_state is not None else self._state_dict()
        base_series['final'] = dict(final_state['base_pop'])
        return base_series, final_state

    def finish_restore(self, final_state, saved=None):
        require(saved == final_state, 'Снимок демографии расходится с журналом ходов')
        self._set_state(final_state)
        self._apply_tier_effects()
        self._sync_sites()
