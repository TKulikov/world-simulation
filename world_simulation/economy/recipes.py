"""Рецепты производства и конверсия ресурсов с циклом, КПД, трудом, сезоном и оборудованием."""

from world_simulation.core.model import integer, require


class Recipes:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and data, 'recipes: ожидается непустой объект рецептов')
        self.recipes = {}
        self.total_out = {}
        self.consumed = {}
        sim.production.consumed_inputs = self.consumed
        for rid, row in sorted(data.items()):
            require(isinstance(rid, str) and rid and isinstance(row, dict) and set(row) <= {
                'inputs', 'outputs', 'duration', 'workers', 'skill', 'efficiency', 'partial',
                'slots', 'interval', 'season_factors', 'wear_per_cycle', 'initial_condition',
                'min_condition', 'repair_per_turn', 'node',
            }, f'recipes.{rid}: неизвестные поля рецепта')
            inputs = row.get('inputs', [])
            outputs = row.get('outputs', [])
            require(isinstance(inputs, list) and isinstance(outputs, list) and outputs,
                    f'recipes.{rid}: outputs обязателен и непуст')
            self._check_io(rid, inputs, allow_empty=True)
            self._check_io(rid, outputs, allow_empty=False)
            req_in = {i['store'] for i in inputs}
            out_keys = {o['store'] for o in outputs}
            require(len(req_in) == len(inputs) and len(out_keys) == len(outputs),
                    f'recipes.{rid}: склады внутри inputs/outputs не должны повторяться')
            duration = row.get('duration', 1)
            workers = row.get('workers', 0)
            slots = row.get('slots', 1)
            interval = row.get('interval', 1)
            skill = row.get('skill')
            efficiency = row.get('efficiency', 1.0)
            partial = row.get('partial', False)
            season_factors = row.get('season_factors', {})
            wear = row.get('wear_per_cycle', 0)
            init_cond = row.get('initial_condition', 100)
            min_cond = row.get('min_condition', 0)
            repair = row.get('repair_per_turn', 0)
            node = row.get('node') or sim.stores[outputs[0]['store']].node
            require(node in sim.nodes and integer(duration, 1) and integer(workers) and integer(slots, 1)
                    and integer(interval, 1) and type(partial) is bool
                    and type(efficiency) in (int, float) and 0 < efficiency <= 1 and round(efficiency, 4) == efficiency
                    and isinstance(season_factors, dict) and all(isinstance(k, str) and k and type(v) in (int, float) and v >= 0
                                                                for k, v in season_factors.items())
                    and type(wear) in (int, float) and 0 <= wear <= 100
                    and type(init_cond) in (int, float) and 0 < init_cond <= 100
                    and type(min_cond) in (int, float) and 0 <= min_cond <= 100
                    and type(repair) in (int, float) and 0 <= repair <= 100,
                    f'recipes.{rid}: неверные параметры цикла/труда/оборудования')
            if workers > 0 or skill is not None:
                require(sim.labor is not None, f'recipes.{rid}: для workers/skill нужен блок labor')
            if skill is not None:
                require(skill in sim.labor.skills, f'recipes.{rid}: skill вне labor.skills')
            self.recipes[rid] = {
                'inputs': [dict(i) for i in inputs],
                'outputs': [dict(o) for o in outputs],
                'duration': duration, 'workers': workers, 'skill': skill,
                'efficiency': float(efficiency), 'partial': partial, 'slots': slots,
                'interval': interval, 'season_factors': {k: float(v) for k, v in season_factors.items()},
                'wear_per_cycle': float(wear), 'initial_condition': float(init_cond),
                'min_condition': float(min_cond), 'repair_per_turn': float(repair), 'node': node,
            }
        self.batches = []
        self.condition = {rid: cfg['initial_condition'] for rid, cfg in self.recipes.items()}
        self.serial = 0
        self.cooldown = {}

    def _check_io(self, rid, items, allow_empty):
        require(isinstance(items, list) and (allow_empty or items), f'recipes.{rid}: неверный список товаров')
        for item in items:
            require(isinstance(item, dict) and set(item) == {'store', 'amount'}
                    and item['store'] in self.sim.stores and integer(item['amount'], 1),
                    f'recipes.{rid}: позиция должна содержать store и целый amount >= 1')

    def _season_mult(self, cfg):
        seasons = self.sim.seasons
        if seasons is None:
            return 1.0
        current = seasons.current()
        if not current:
            return 1.0
        return float(cfg['season_factors'].get(current['name'], 1.0))

    def _free_stock(self, store_key):
        return max(0, self.sim.stores[store_key].grain - self.sim.trade.reserved_stock(store_key))

    def _fiscal_factor(self, node):
        fiscal = getattr(self.sim, 'fiscal', None)
        return fiscal.output_factor(node) if fiscal is not None else 1.0

    def _inst_factor(self, node):
        inst = getattr(self.sim, 'institutions', None)
        return inst.output_factor(node) if inst is not None else 1.0

    def _soc_factor(self, node):
        soc = getattr(self.sim, 'society', None)
        return soc.labor_policy_factor(node) if soc is not None else 1.0

    def _active_for(self, rid):
        return sum(1 for b in self.batches if b['recipe'] == rid)

    def advance(self, turn, note):
        done = []
        keep = []
        for b in sorted(self.batches, key=lambda row: (row['due_turn'], row['id'])):
            if b['due_turn'] <= turn:
                done.append(b)
            else:
                keep.append(b)
        self.batches = keep
        for b in done:
            cfg = self.recipes[b['recipe']]
            factor = ((b['scale_ppm'] / 1_000_000) * cfg['efficiency'] * b['cond_factor']
                      * self._season_mult(cfg) * b['labor_factor'] * self._fiscal_factor(b['node'])
                      * self._inst_factor(b['node']) * self._soc_factor(b['node']))
            delivered = {}
            for out in cfg['outputs']:
                amt = max(0, int(out['amount'] * factor + 1e-9))
                if amt <= 0:
                    continue
                store_key = out['store']
                if self.sim.production.allows_output(store_key, amt, 'production'):
                    store = self.sim.stores[store_key]
                    store.grain += amt
                    resource = store.resource
                    self.total_out[resource] = self.total_out.get(resource, 0) + amt
                    delivered[store_key] = delivered.get(store_key, 0) + amt
                    self.sim.note('recipe_output', store_key, 'Получена продукция рецепта',
                                  recipe=b['recipe'], batch=b['id'], node=store.node,
                                  amount=amt, resource=resource)
            note('recipe_finished', b['id'], 'Завершён цикл рецепта',
                 batch=b['id'], recipe=b['recipe'], delivered=delivered, factor=round(factor, 6))

        for rid, cfg in sorted(self.recipes.items()):
            if cfg['repair_per_turn'] > 0 and self._active_for(rid) == 0 and self.condition[rid] < 100:
                self.condition[rid] = min(100.0, round(self.condition[rid] + cfg['repair_per_turn'], 6))

        for rid, cfg in sorted(self.recipes.items()):
            if turn < self.cooldown.get(rid, 1) or self._active_for(rid) >= cfg['slots']:
                continue
            know = getattr(self.sim, 'knowledge', None)
            if know is not None and not know.recipe_unlocked(rid):
                note('recipe_blocked', rid, 'Рецепт ещё не открыт для этого производства', recipe=rid, reason='knowledge')
                continue
            inputs = cfg['inputs']
            avails = [self._free_stock(i['store']) for i in inputs]
            short = any(av < i['amount'] for i, av in zip(inputs, avails))
            scale_ppm = 1_000_000
            if short:
                if not cfg['partial']:
                    note('recipe_blocked', rid, 'Недостаточно входов для запуска рецепта', recipe=rid, reason='inputs')
                    continue
                scale_ppm = min((av * 1_000_000) // i['amount'] for i, av in zip(inputs, avails)) if inputs else 1_000_000
                if scale_ppm <= 0:
                    note('recipe_blocked', rid, 'Недостаточно входов для частичного выпуска', recipe=rid, reason='inputs')
                    continue
            skill_used = sim_labor_claim(self.sim, cfg, b_node=cfg['node'])
            workers_assigned = sum(skill_used.values())
            if cfg['workers'] > 0 and workers_assigned == 0:
                note('recipe_blocked', rid, 'Нет доступных работников для запуска рецепта', recipe=rid, reason='labor')
                continue
            labor_factor = sim_labor_factor(self.sim, workers_assigned, cfg['workers'])

            consumed_stores = {}
            if inputs:
                if short and cfg['partial']:
                    takes = [min(av, max(1, (i['amount'] * scale_ppm) // 1_000_000))
                             for i, av in zip(inputs, avails)]
                else:
                    scale_ppm = 1_000_000
                    takes = [i['amount'] for i in inputs]
                for item, take in zip(inputs, takes):
                    store_key = item['store']
                    store = self.sim.stores[store_key]
                    store.grain -= take
                    res = store.resource
                    self.consumed[res] = self.consumed.get(res, 0) + take
                    consumed_stores[store_key] = consumed_stores.get(store_key, 0) + take
            self.sim.production.consumed_inputs = self.consumed

            cond_factor = round(max(cfg['min_condition'], self.condition[rid]) / 100.0, 6)
            self.condition[rid] = max(0.0, round(self.condition[rid] - cfg['wear_per_cycle'], 6))
            self.cooldown[rid] = turn + cfg['interval']
            self.serial += 1
            bid = f'b{self.serial}'
            self.batches.append({
                'id': bid, 'recipe': rid, 'node': cfg['node'], 'start_turn': turn,
                'due_turn': turn + cfg['duration'], 'scale_ppm': int(scale_ppm),
                'skill_used': skill_used, 'workers_assigned': workers_assigned,
                'workers_required': cfg['workers'], 'labor_factor': labor_factor, 'cond_factor': cond_factor,
            })
            note('recipe_started', bid, 'Запущен цикл рецепта',
                 batch=bid, recipe=rid, node=cfg['node'], due_turn=turn + cfg['duration'],
                 scale_ppm=int(scale_ppm), consumed=consumed_stores, workers_assigned=workers_assigned,
                 labor_factor=labor_factor, cond_factor=cond_factor)
        note('recipe_state', 'recipes', 'Снимок состояния рецептурного производства',
             turn=turn, snapshot=self._state_dict())

    # --- Снимок и восстановление ---

    def _state_dict(self):
        return {
            'batches': [dict(b) for b in sorted(self.batches, key=lambda row: row['id'])],
            'condition': {k: round(self.condition[k], 6) for k in sorted(self.condition)},
            'serial': self.serial, 'consumed': dict(sorted(self.consumed.items())),
            'cooldown': dict(sorted(self.cooldown.items())),
            'total_out': dict(sorted(self.total_out.items())),
        }

    def _set_state(self, state):
        self.batches = [dict(b) for b in state['batches']]
        self.condition = dict(state['condition'])
        self.serial = state['serial']
        self.consumed = dict(state['consumed'])
        self.sim.production.consumed_inputs = self.consumed
        self.cooldown = dict(state['cooldown'])
        self.total_out = dict(state['total_out'])

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {
            'batches', 'condition', 'serial', 'consumed', 'cooldown', 'total_out',
        }, 'Некорректный снимок recipes')
        last = None
        consumed_sum, out_sum = {}, {}
        for record in journal:
            rows = [e['snapshot'] for e in record['entries'] if e['kind'] == 'recipe_state']
            require(rows, 'Отсутствует recipe_state за завершённый ход')
            for e in record['entries']:
                self._accumulate(e, consumed_sum, out_sum)
            for snap in rows:
                self._check_state(snap)
            last = rows[-1]
            require(record['state'].get('recipes') == last, 'Снимок recipes в итоге хода расходится с recipe_state')
        for e in planning:
            self._accumulate(e, consumed_sum, out_sum)
            if e['kind'] == 'recipe_state':
                self._check_state(e['snapshot'])
                last = e['snapshot']
        if last is None:
            last = self._state_dict()
            consumed_sum, out_sum = dict(last['consumed']), dict(last['total_out'])
        require(state == last and dict(last['consumed']) == dict(sorted(consumed_sum.items()))
                and dict(last['total_out']) == dict(sorted(out_sum.items())),
                'Снимок recipes или суммы ресурсов расходятся с журналом')
        self._set_state(last)

    def _accumulate(self, e, consumed_sum, out_sum):
        if e['kind'] == 'recipe_started':
            for store_key, qty in e['consumed'].items():
                res = self.sim.stores[store_key].resource
                consumed_sum[res] = consumed_sum.get(res, 0) + qty
        elif e['kind'] == 'recipe_output':
            res = self.sim.stores[e['subject']].resource
            out_sum[res] = out_sum.get(res, 0) + e['amount']

    def _check_state(self, snap):
        require(isinstance(snap, dict) and set(snap) == {
            'batches', 'condition', 'serial', 'consumed', 'cooldown', 'total_out',
        }, 'Неверный набор полей recipe_state')
        require(set(snap['condition']) == set(self.recipes) and integer(snap['serial']),
                'Неверный condition или serial в recipe_state')
        ids = set()
        for b in snap['batches']:
            require(isinstance(b, dict) and b['recipe'] in self.recipes and b['id'] not in ids
                    and integer(b['due_turn'], 1) and integer(b['scale_ppm'], 1) and b['scale_ppm'] <= 1_000_000
                    and integer(b['workers_assigned']) and integer(b['workers_required'])
                    and isinstance(b['skill_used'], dict),
                    'Неверная партия в recipe_state')
            ids.add(b['id'])
        require(all(integer(v) for v in snap['consumed'].values())
                and all(integer(v) for v in snap['total_out'].values()),
                'Неверные суммы ресурсов в recipe_state')

    def visible(self, actor):
        places = self.sim.map['places'] if self.sim.map is not None else {}
        result = {}
        for rid, cfg in sorted(self.recipes.items()):
            node = cfg['node']
            owner = places.get(node, {}).get('owner')
            holder = self.sim.units.node_holder(node) if self.sim.units is not None else owner
            if actor not in (owner, holder, self.sim.stores[cfg['outputs'][0]['store']].owner):
                continue
            result[rid] = {
                'node': node, 'condition': round(self.condition[rid], 6),
                'active': sum(1 for b in self.batches if b['recipe'] == rid),
                'workers': cfg['workers'],
            }
        return result


def sim_labor_claim(sim, cfg, b_node):
    if cfg['workers'] <= 0 or sim.labor is None:
        return {}
    return sim.labor.claim_workers(b_node, cfg['workers'], cfg['skill'])


def sim_labor_factor(sim, assigned, required):
    if sim.labor is not None:
        return sim.labor.labor_factor(assigned, required)
    return 1.0 if required <= 0 else round(min(1.0, assigned / required), 6)
