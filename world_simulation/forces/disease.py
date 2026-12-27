"""Болезни и небоевые потери на стыке снабжения, сезонов, скученности и лечения."""

from collections import deque
from random import Random

from world_simulation.core.model import integer, require
from world_simulation.forces.care import unit_homes
from world_simulation.forces.disabled import clean_nested
from world_simulation.forces.troops import distribute


RATE_FIELDS = (
    'base_risk', 'crowd_bonus', 'cold_bonus', 'shortage_bonus', 'ward_bonus',
    'epidemic_bonus', 'contagion_bonus', 'supply_relief', 'warm_relief', 'hospital_relief',
    'recovery_rest', 'recovery_hospital', 'recovery_field', 'severe_rate', 'severe_death_share',
    'epidemic_share',
)


def compute_risk(components):
    gross = sum(components[name] for name in (
        'base', 'crowd', 'cold', 'shortage', 'ward', 'epidemic', 'contagion'))
    relief = components['relief']
    base = (gross * (1_000_000 - relief) // 1_000_000) * components['aging_mult'] // 1_000_000
    climate_mult = components.get('climate_mult', 1_000_000)
    return base * climate_mult // 1_000_000


class Disease:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and sim.units is not None and sim.council is not None
                and sim.disabled_pool is not None,
                'disease: нужен раздел units, акторы council и реестр инвалидов')
        fields = set(RATE_FIELDS) | {
            'crowd_threshold', 'cold_seasons', 'shortage_turns', 'severe_after',
            'epidemic_min_sick', 'initial_epidemics', 'epidemic_blocks_production', 'hospitals',
        }
        require(set(data) <= fields, f'disease: неизвестные поля {sorted(set(data) - fields)}')
        defaults = {
            'crowd_threshold': 50, 'shortage_turns': 2, 'severe_after': 3,
            'epidemic_min_sick': 5, 'epidemic_blocks_production': False,
        }
        rates_default = {
            'base_risk': 0.02, 'crowd_bonus': 0.05, 'cold_bonus': 0.04,
            'shortage_bonus': 0.05, 'ward_bonus': 0.04, 'epidemic_bonus': 0.06,
            'contagion_bonus': 0.06, 'supply_relief': 0.4, 'warm_relief': 0.3,
            'hospital_relief': 0.5, 'recovery_rest': 0.3, 'recovery_hospital': 0.5,
            'recovery_field': 0.08, 'severe_rate': 0.25, 'severe_death_share': 0.5,
            'epidemic_share': 0.25,
        }
        self.cfg = dict(defaults)
        self.ppm = {}
        for name, value in data.items():
            if name in RATE_FIELDS:
                continue
            self.cfg[name] = value
        for name, default in rates_default.items():
            value = data.get(name, default)
            require(type(value) in (int, float) and 0 <= value <= 1 and round(value, 6) == value,
                    f'disease.{name}: число 0..1 с точностью до 6 знаков')
            self.ppm[name] = int(round(value * 1_000_000))
        for name in ('crowd_threshold', 'shortage_turns', 'severe_after', 'epidemic_min_sick'):
            require(integer(self.cfg[name], 1), f'disease.{name}: целое >= 1')
        require(self.cfg['severe_after'] >= 2 and type(self.cfg['epidemic_blocks_production']) is bool,
                'disease: severe_after >= 2 и булево epidemic_blocks_production')
        cold = self.cfg.get('cold_seasons', [])
        require(isinstance(cold, list) and all(isinstance(x, str) for x in cold)
                and len(set(cold)) == len(cold), 'disease.cold_seasons: список имён сезонов')
        if sim.seasons is None:
            require(not cold, 'disease.cold_seasons требует раздел seasons')
        else:
            known = {row['name'] for row in sim.seasons.periods}
            require(set(cold) <= known, f'disease.cold_seasons: неизвестные сезоны {sorted(set(cold) - known)}')
        self.cold_seasons = sorted(cold)
        initial_ep = self.cfg.get('initial_epidemics', [])
        require(isinstance(initial_ep, list) and all(node in sim.settlements.sites for node in initial_ep),
                'disease.initial_epidemics: узлы поселений из settlements')
        self.initial_epidemics = sorted(set(initial_ep))
        hospitals = data.get('hospitals', sim.care.hospitals if sim.care is not None else {})
        require(isinstance(hospitals, dict)
                and all(node in sim.nodes and integer(places, 1) for node, places in hospitals.items()),
                'disease.hospitals: известные узлы и места >= 1')
        self.hospitals = dict(sorted(hospitals.items()))
        self.rng = Random(sim.scenario['seed'] * 1000003 + 5303)
        self.sick = {}
        self.streak = {}
        self.risk = {}
        self.epidemics = set(self.initial_epidemics)

    def on_merge(self, target, other):
        row = self.sick.pop(other, {})
        for kind, count in row.items():
            cur = self.sick.setdefault(target, {})
            cur[kind] = cur.get(kind, 0) + count
        if not self.sick.get(target):
            self.sick.pop(target, None)
        self.streak[target] = max(self.streak.get(target, 0), self.streak.pop(other, 0))
        if not self.streak[target]:
            self.streak.pop(target, None)
        self.risk.pop(other, None)

    @staticmethod
    def epidemic_set(initial, sick_by_node, total_by_node, min_sick, share_ppm):
        result = set(initial)
        nodes = set(sick_by_node) | set(total_by_node) | set(initial)
        for node in nodes:
            sick_n = sick_by_node.get(node, 0)
            total_n = total_by_node.get(node, 0)
            outbreak = sick_n >= min_sick and sick_n * 1_000_000 >= share_ppm * max(1, total_n)
            clear = sick_n < max(1, min_sick // 2)
            if outbreak:
                result.add(node)
            elif clear:
                result.discard(node)
        return result

    def block_production(self, node):
        return (self.cfg['epidemic_blocks_production'] and node in self.epidemics
                and node in self.sim.settlements.sites)

    def _risk_components(self, key, node, fit_n, sick_start_n, stationary, supplied, free_slots,
                         node_stats, epidemics):
        crowd = cold = shortage = ward = epi = contagion = 0
        if stationary and node_stats[node]['people'] > self.cfg['crowd_threshold']:
            crowd = (self.ppm['crowd_bonus'] * (node_stats[node]['people'] - self.cfg['crowd_threshold'])
                     // self.cfg['crowd_threshold'])
        season = self.sim.seasons.current() if self.sim.seasons is not None else None
        if season is not None and season['name'] in self.cold_seasons:
            cold = self.ppm['cold_bonus']
        state = self.sim.settlements.states.get(node)
        if (self.sim.units.units[key].missed_streak >= self.cfg['shortage_turns']
                or (state is not None and state.shortage_turns >= self.cfg['shortage_turns'])):
            shortage = self.ppm['shortage_bonus']
        cap = self.hospitals.get(node, 0)
        care_people = (sum(sum(b['troops'].values()) for b in self.sim.care.batches.values()
                           if b['node'] == node) if self.sim.care is not None else 0)
        if cap and care_people + node_stats[node]['sick'] > cap:
            ward = self.ppm['ward_bonus']
        if node in epidemics and node in self.sim.settlements.sites:
            epi = self.ppm['epidemic_bonus']
        if stationary and node_stats[node]['sick'] > sick_start_n:
            other_sick = node_stats[node]['sick'] - sick_start_n
            other_people = max(1, node_stats[node]['people'] - sick_start_n)
            contagion = self.ppm['contagion_bonus'] * other_sick // other_people
        relief = 0
        if supplied:
            relief += self.ppm['supply_relief']
        if season is not None and season['name'] not in self.cold_seasons:
            relief += self.ppm['warm_relief']
        if cap and free_slots > 0:
            relief += self.ppm['hospital_relief']
        relief = min(900_000, relief)
        service = getattr(self.sim, 'service', None)
        aging_mult = service.disease_multiplier(key) if service is not None else 1_000_000
        components = {'base': self.ppm['base_risk'], 'crowd': crowd, 'cold': cold, 'shortage': shortage,
                      'ward': ward, 'epidemic': epi, 'contagion': contagion, 'relief': relief,
                      'aging_mult': aging_mult}
        climate = getattr(self.sim, 'climate', None)
        if climate is not None:
            components['climate_mult'] = climate.disease_mult_ppm(node)
        return components

    def advance(self, note):
        sim = self.sim
        units = sim.units
        turn = sim.turn
        shortage_events = {e['subject'] for e in sim.current if e['kind'] == 'unit_shortage'}
        node_stats = {}
        wf = getattr(sim, 'warfare', None)
        for key, form in units.forms.items():
            if key not in units.units:
                continue
            if wf is not None and not wf.unit_trait(key, 'disease'):
                continue
            unit = units.units[key]
            node = form.node
            row = node_stats.setdefault(node, {'people': 0, 'sick': 0})
            if unit.target is None:
                s_n = sum(self.sick.get(key, {}).values())
                row['people'] += sum(form.troops.values()) + s_n
                row['sick'] += s_n
        for node in sim.nodes:
            node_stats.setdefault(node, {'people': 0, 'sick': 0})
        sick_by_node = {node: row['sick'] for node, row in node_stats.items()}
        total_by_node = {node: row['people'] for node, row in node_stats.items()}
        new_epidemics = self.epidemic_set(self.epidemics, sick_by_node, total_by_node,
                                          self.cfg['epidemic_min_sick'], self.ppm['epidemic_share'])
        for node in sorted(new_epidemics - self.epidemics):
            note('disease_epidemic', node, 'В поселении началась эпидемия', active=True, owner=units.node_holder(node))
        for node in sorted(self.epidemics - new_epidemics):
            note('disease_epidemic', node, 'Эпидемия в поселении спала', active=False, owner=units.node_holder(node))
        self.epidemics = new_epidemics

        hospital_free = {}
        for node, cap in self.hospitals.items():
            ward_used = sim.care.ward_people(node) if sim.care is not None else 0
            hospital_free[node] = max(0, cap - ward_used)
        free_left = dict(hospital_free)
        stationary_map = {key: units.units[key].target is None for key in units.units}
        treated_map = {}
        for key in sorted(units.units):
            s_n = sum(self.sick.get(key, {}).values())
            form = units.forms[key]
            node = form.node
            t = 0
            if wf is not None and not wf.unit_trait(key, 'disease'):
                treated_map[key] = 0
                continue
            if s_n > 0 and stationary_map[key] and node in free_left:
                t = min(s_n, free_left[node])
                free_left[node] -= t
            treated_map[key] = t

        new_sick, new_streak, new_risk = {}, {}, {}
        rows_out = {}
        for key in sorted(units.units):
            if wf is not None and not wf.unit_trait(key, 'disease'):
                continue
            form, unit = units.forms[key], units.units[key]
            node = form.node
            fit = dict(form.troops or {})
            sick_start = dict(self.sick.get(key, {}))
            sick_start_n = sum(sick_start.values())
            treated = treated_map[key]
            stationary = stationary_map[key]
            supplied = unit.missed_streak == 0 and key not in shortage_events
            rest_ok = supplied and stationary and key not in units.movement.moved
            components = self._risk_components(key, node, sum(fit.values()), sick_start_n,
                                               stationary, supplied, hospital_free.get(node, 0),
                                               node_stats, self.epidemics)
            risk_ppm = compute_risk(components)
            self.risk[key] = risk_ppm

            infected = {}
            for kind in sorted(fit):
                count = 0
                for _ in range(fit[kind]):
                    if self.rng.randrange(1_000_000) < risk_ppm:
                        count += 1
                if count:
                    infected[kind] = count

            treated_by_kind = {}
            left_t = treated
            for kind in sorted(sick_start):
                take = min(sick_start[kind], left_t)
                treated_by_kind[kind] = take
                left_t -= take

            recovered, died, invalid = {}, {}, {}
            prior_streak = self.streak.get(key, 0)
            severe_possible = prior_streak + 1 >= self.cfg['severe_after']
            for kind in sorted(sick_start):
                n_total = sick_start[kind]
                n_hosp = treated_by_kind[kind]
                for index in range(n_total):
                    rec_ppm = (self.ppm['recovery_hospital'] if index < n_hosp
                               else self.ppm['recovery_rest'] if rest_ok else self.ppm['recovery_field'])
                    if self.rng.randrange(1_000_000) < rec_ppm:
                        recovered[kind] = recovered.get(kind, 0) + 1
                    elif severe_possible and self.rng.randrange(1_000_000) < self.ppm['severe_rate']:
                        if self.rng.randrange(1_000_000) < self.ppm['severe_death_share']:
                            died[kind] = died.get(kind, 0) + 1
                        else:
                            invalid[kind] = invalid.get(kind, 0) + 1

            sick_end = {}
            for kind in sick_start.keys() | infected.keys():
                n = sick_start.get(kind, 0) - recovered.get(kind, 0) - died.get(kind, 0) - invalid.get(kind, 0) + infected.get(kind, 0)
                require(n >= 0, f'{key}: отрицательное число больных')
                if n:
                    sick_end[kind] = n
            new_fit = {}
            for kind in fit.keys() | recovered.keys():
                left = fit.get(kind, 0) - infected.get(kind, 0) + recovered.get(kind, 0)
                if left > 0:
                    new_fit[kind] = left
            units.set_composition(key, units.troops.with_counts(form, new_fit))

            if infected:
                note('unit_sick', key, 'В отряде заболели бойцы', owner=form.owner, node=node,
                     risk=risk_ppm, troop_losses=dict(sorted(infected.items())),
                     people=sum(infected.values()), headcount=sum(new_fit.values()),
                     sick=sum(sick_end.values()), branch_losses=units.troops.by_branch(infected))
            if recovered:
                note('unit_sick_return', key, 'Больные выздоровели и вернулись в строй',
                     owner=form.owner, node=node, troops=dict(sorted(recovered.items())),
                     people=sum(recovered.values()), in_hospital=treated > 0,
                     headcount=sum(new_fit.values()), sick=sum(sick_end.values()))
            if died:
                note('unit_disease_death', key, 'Необратимые потери от болезни', owner=form.owner, node=node,
                     troop_losses=dict(sorted(died.items())), people=sum(died.values()))
            if invalid:
                note('unit_sick_invalid', key, 'Болезнь оставила необратимое повреждение здоровья',
                     owner=form.owner, node=node, troop_losses=dict(sorted(invalid.items())),
                     people=sum(invalid.values()))
                for kind, count in invalid.items():
                    sim.disabled_pool.add(form.owner, kind, count)

            if sick_end:
                new_sick[key] = dict(sorted(sick_end.items()))
                new_streak[key] = prior_streak + 1
            rows_out[key] = {
                'node': node, 'fit': dict(sorted(fit.items())), 'stationary': stationary,
                'rest_ok': rest_ok, 'components': components, 'treated': treated,
            }

        self.sick, self.streak = new_sick, new_streak
        self.risk = {key: self.risk[key] for key in sorted(units.units) if key in rows_out and key in self.risk}
        risk_map = {key: compute_risk(rows_out[key]['components']) for key in sorted(rows_out)}
        note('disease_state', 'disease', 'Состояние болезней за ход', turn=turn,
             sick=dict(sorted(self.sick.items())), streak=dict(sorted(self.streak.items())),
             epidemics=sorted(self.epidemics), hospital_free=dict(sorted(hospital_free.items())),
             risk=risk_map, rows=rows_out)

    def summary(self, actor=None):
        units = self.sim.units
        total = sum(count for key, row in self.sick.items()
                    if actor is None or key in units.forms and units.forms[key].owner == actor
                    for count in row.values())
        if actor is not None:
            return {'people': total}
        return {'people': total, 'units': len(self.sick), 'epidemics': sorted(self.epidemics)}

    def describe_unit(self, key):
        return {'sick': sum(self.sick.get(key, {}).values()),
                'disease_risk': round(self.risk.get(key, 0) / 1_000_000, 6)}

    def nearest_hospital(self, node, owner):
        if node in self.hospitals and self._safe_hospital(node, owner):
            return node
        graph = {}
        for edge, road in sorted(self.sim.edges.items()):
            if edge in self.sim.closed or self.sim.road_hazard(edge) is not None:
                continue
            left, right = road.nodes
            graph.setdefault(left, []).append(right)
            graph.setdefault(right, []).append(left)
        queue = deque([(node, None)])
        seen = {node}
        while queue:
            current, first = queue.popleft()
            for neighbor in sorted(graph.get(current, ())):
                if neighbor in seen:
                    continue
                holder = self.sim.units.node_holder(neighbor)
                wars = self.sim.wars
                if wars.enabled and wars.hostile(holder, owner):
                    continue
                hop = first or neighbor
                if neighbor in self.hospitals and self._safe_hospital(neighbor, owner):
                    return neighbor
                seen.add(neighbor)
                queue.append((neighbor, hop))
        return None

    def _safe_hospital(self, node, owner):
        holder = self.sim.units.node_holder(node)
        wars = self.sim.wars
        return not wars.enabled or not wars.hostile(holder, owner)

    def snapshot(self):
        version, words, gauss = self.rng.getstate()
        return {
            'sick': clean_nested(self.sick), 'streak': dict(sorted(self.streak.items())),
            'risk': dict(sorted(self.risk.items())), 'epidemics': sorted(self.epidemics),
            'rng': [version, list(words), gauss],
        }

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) == {'sick', 'streak', 'risk', 'epidemics', 'rng'},
                'Некорректное состояние болезней в сохранении')
        rng = Random(self.sim.scenario['seed'] * 1000003 + 5303)
        prev_sick, prev_streak, prev_ep = {}, {}, set(self.initial_epidemics)
        prev_risk = {}
        for record in journal:
            rows_ev = [e for e in record['entries'] if e['kind'] == 'disease_state']
            require(len(rows_ev) == 1 and rows_ev[0].get('turn') == record['turn'],
                    'Запись disease_state должна быть одна за ход')
            ds = rows_ev[0]
            rows = ds.get('rows')
            require(isinstance(rows, dict) and isinstance(ds.get('hospital_free'), dict)
                    and set(ds['hospital_free']) <= set(self.hospitals),
                    'Некорректная структура disease_state')
            sick_by_node, total_by_node = {}, {}
            for key, row in rows.items():
                require(isinstance(row, dict) and set(row) == {
                    'node', 'fit', 'stationary', 'rest_ok', 'components', 'treated',
                } and isinstance(row['node'], str) and isinstance(row['fit'], dict)
                    and type(row['stationary']) is bool and type(row['rest_ok']) is bool
                    and integer(row['treated']) and self.sim.units.troops.valid_counts(row['fit']),
                    'Некорректная строка disease_state')
                s_n = sum(prev_sick.get(key, {}).values())
                sick_by_node[row['node']] = sick_by_node.get(row['node'], 0) + s_n
                total_by_node[row['node']] = total_by_node.get(row['node'], 0) + sum(row['fit'].values()) + s_n
            expected_ep = self.epidemic_set(prev_ep, sick_by_node, total_by_node,
                                            self.cfg['epidemic_min_sick'], self.ppm['epidemic_share'])
            require(ds.get('epidemics') == sorted(expected_ep), 'Список эпидемий расходится с расчётом')
            ep_events = [e for e in record['entries'] if e['kind'] == 'disease_epidemic']
            expected_ep_events = {n: True for n in expected_ep - prev_ep} | {n: False for n in prev_ep - expected_ep}
            actual_ep_events = {e['subject']: e.get('active') for e in ep_events}
            require(len(ep_events) == len(actual_ep_events) and actual_ep_events == expected_ep_events,
                    'События эпидемий расходятся с переходами')

            free_left = dict(ds['hospital_free'])
            for node, free in free_left.items():
                require(integer(free) and free <= self.hospitals[node], 'Неверные свободные места в госпитале')
            new_sick, new_streak, new_risk = {}, {}, {}
            expected_events = {'unit_sick': {}, 'unit_sick_return': {}, 'unit_disease_death': {}, 'unit_sick_invalid': {}}
            for key in sorted(rows):
                row = rows[key]
                fit, node = row['fit'], row['node']
                sick_start = prev_sick.get(key, {})
                sick_start_n = sum(sick_start.values())
                t_expected = 0
                if sick_start_n > 0 and row['stationary'] and node in free_left:
                    t_expected = min(sick_start_n, free_left[node])
                    free_left[node] -= t_expected
                require(row['treated'] == t_expected, 'Распределение мест лечения расходится с очередью')
                components = row['components']
                expected_ckeys = {'base', 'crowd', 'cold', 'shortage', 'ward', 'epidemic', 'contagion', 'relief', 'aging_mult'}
                if getattr(self.sim, 'climate', None) is not None:
                    expected_ckeys.add('climate_mult')
                require(isinstance(components, dict) and set(components) == expected_ckeys and all(integer(v) for v in components.values()) and 0 <= components['relief'] <= 1_000_000
                        and integer(components['aging_mult'], 1),
                        'Некорректные компоненты риска болезни')
                risk_ppm = compute_risk(components)
                new_risk[key] = risk_ppm

                infected = {}
                for kind in sorted(fit):
                    count = sum(1 for _ in range(fit[kind]) if rng.randrange(1_000_000) < risk_ppm)
                    if count:
                        infected[kind] = count
                treated_by_kind = {}
                left_t = t_expected
                for kind in sorted(sick_start):
                    take = min(sick_start[kind], left_t)
                    treated_by_kind[kind] = take
                    left_t -= take
                recovered, died, invalid = {}, {}, {}
                prior_streak = prev_streak.get(key, 0)
                severe_possible = prior_streak + 1 >= self.cfg['severe_after']
                for kind in sorted(sick_start):
                    for index in range(sick_start[kind]):
                        rec_ppm = (self.ppm['recovery_hospital'] if index < treated_by_kind[kind]
                                   else self.ppm['recovery_rest'] if row['rest_ok'] else self.ppm['recovery_field'])
                        if rng.randrange(1_000_000) < rec_ppm:
                            recovered[kind] = recovered.get(kind, 0) + 1
                        elif severe_possible and rng.randrange(1_000_000) < self.ppm['severe_rate']:
                            if rng.randrange(1_000_000) < self.ppm['severe_death_share']:
                                died[kind] = died.get(kind, 0) + 1
                            else:
                                invalid[kind] = invalid.get(kind, 0) + 1
                sick_end = {}
                for kind in sick_start.keys() | infected.keys():
                    n = sick_start.get(kind, 0) - recovered.get(kind, 0) - died.get(kind, 0) - invalid.get(kind, 0) + infected.get(kind, 0)
                    require(n >= 0, 'Отрицательный остаток больных при восстановлении')
                    if n:
                        sick_end[kind] = n
                if sick_end:
                    new_sick[key] = dict(sorted(sick_end.items()))
                    new_streak[key] = prior_streak + 1
                expected_events['unit_sick'][key] = dict(sorted(infected.items()))
                expected_events['unit_sick_return'][key] = dict(sorted(recovered.items()))
                expected_events['unit_disease_death'][key] = dict(sorted(died.items()))
                expected_events['unit_sick_invalid'][key] = dict(sorted(invalid.items()))

            field_map = {'unit_sick': 'troop_losses', 'unit_sick_return': 'troops',
                         'unit_disease_death': 'troop_losses', 'unit_sick_invalid': 'troop_losses'}
            for kind_name, fmap in field_map.items():
                actual = {}
                for e in record['entries']:
                    if e['kind'] == kind_name:
                        actual[e['subject']] = e.get(fmap)
                expected = {k: v for k, v in expected_events[kind_name].items() if v}
                require(actual == expected, f'События {kind_name} расходятся с расчётом болезней')
            require(ds.get('sick') == new_sick and ds.get('streak') == new_streak
                    and ds.get('risk') == new_risk, 'Итоговые больные/риск хода расходятся с расчётом')
            prev_sick, prev_streak, prev_ep, prev_risk = new_sick, new_streak, expected_ep, new_risk

        version, words, gauss = rng.getstate()
        expected = {
            'sick': prev_sick, 'streak': prev_streak, 'risk': prev_risk,
            'epidemics': sorted(prev_ep), 'rng': [version, list(words), gauss],
        }
        require(state == expected, 'Сохранённое состояние болезней расходится с журналом')
        self.sick = {key: dict(row) for key, row in prev_sick.items()}
        self.streak = dict(prev_streak)
        self.risk = dict(prev_risk)
        self.epidemics = set(prev_ep)
        self.rng.setstate((state['rng'][0], tuple(state['rng'][1]), state['rng'][2]))
