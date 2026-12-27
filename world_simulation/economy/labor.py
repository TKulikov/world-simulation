"""Занятость трудоспособного населения по отраслям, приоритеты распределения и квалификация."""

from world_simulation.core.model import integer, require
from world_simulation.world.demography import allocate

RESERVED_SECTORS = ('military', 'training', 'production', 'construction')


class Labor:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'workers', 'alpha', 'priority', 'skills', 'sector_workers', 'training',
        }, 'labor: неизвестные поля блока')
        require(sim.council is not None, 'labor требует блок actors (council) для оплаты обучения')
        self.workers_cfg = data.get('workers', {})
        require(isinstance(self.workers_cfg, dict) and set(self.workers_cfg) <= set(sim.nodes)
                and all(integer(v) for v in self.workers_cfg.values()),
                'labor.workers: целые неотрицательные числа для узлов карты')
        alpha = data.get('alpha', 1.0)
        require(type(alpha) in (int, float) and 0 <= alpha <= 2, 'labor.alpha: число в пределах 0..2')
        self.alpha = float(alpha)

        self.skills = {}
        raw_skills = data.get('skills', {})
        require(isinstance(raw_skills, dict), 'labor.skills: ожидается объект уровней квалификации')
        allowed_skill = {'rank', 'share', 'train_turns', 'train_cost'}
        for level, row in raw_skills.items():
            require(isinstance(level, str) and level and isinstance(row, dict)
                    and set(row) <= allowed_skill, f'labor.skills.{level}: неверные поля')
            rank = row.get('rank', 0)
            require(integer(rank), f'labor.skills.{level}.rank: целое >= 0')
            share = row.get('share', 0)
            require(type(share) in (int, float) and 0 <= share <= 1, f'labor.skills.{level}.share: 0..1')
            tt = row.get('train_turns')
            require(tt is None or integer(tt, 1), f'labor.skills.{level}.train_turns: >= 1')
            tc = row.get('train_cost', {})
            require(isinstance(tc, dict) and all(isinstance(r, str) and r and integer(v) for r, v in tc.items()),
                    f'labor.skills.{level}.train_cost: неверные суммы')
            self.skills[level] = {
                'rank': rank, 'share': float(share), 'train_turns': tt,
                'train_cost': dict(sorted(tc.items())),
            }
        self.skill_levels = sorted(self.skills, key=lambda l: (self.skills[l]['rank'], l))
        ranks = [self.skills[l]['rank'] for l in self.skill_levels]
        require(len(set(ranks)) == len(ranks), 'labor.skills: rank уровней должны быть уникальны')
        if self.skills:
            require(sum(row['share'] for row in self.skills.values()) > 0,
                    'labor.skills: сумма начальных долей share должна быть > 0')
            norm = sum(row['share'] for row in self.skills.values())
            self.initial_shares = {l: self.skills[l]['share'] / norm for l in self.skill_levels}
        else:
            self.initial_shares = {}

        self.priority = data.get('priority', ['military', 'sector', 'training', 'construction', 'production'])
        require(isinstance(self.priority, list) and all(isinstance(s, str) and s for s in self.priority)
                and len(set(self.priority)) == len(self.priority),
                'labor.priority: список уникальных имён отраслей')
        self.sector_workers = data.get('sector_workers', {})
        require(isinstance(self.sector_workers, dict) and set(self.sector_workers) <= set(sim.nodes),
                'labor.sector_workers: ключи должны быть узлами карты')
        for node, row in self.sector_workers.items():
            require(isinstance(row, dict) and all(isinstance(k, str) and k and not k.startswith('_')
                                                 and k not in RESERVED_SECTORS and integer(v)
                                                 for k, v in row.items()),
                    f'labor.sector_workers.{node}: только пользовательские секторы с целым >= 0')

        self.training_cfg = data.get('training', [])
        require(isinstance(self.training_cfg, list), 'labor.training: ожидается список программ')
        seen_prog = set()
        self.training_programs = []
        for prog in self.training_cfg:
            require(isinstance(prog, dict) and set(prog) <= {
                'id', 'node', 'skill', 'from_skill', 'payer', 'size', 'interval', 'starts',
            }, 'labor.training: неизвестные поля программы')
            pid = prog.get('id')
            node = prog.get('node')
            skill = prog.get('skill')
            src = prog.get('from_skill')
            payer = prog.get('payer')
            size = prog.get('size', 2)
            interval = prog.get('interval', 5)
            starts = prog.get('starts', 1)
            require(isinstance(pid, str) and pid and pid not in seen_prog and node in sim.nodes
                    and skill in self.skills and self.skills[skill]['train_turns'] is not None
                    and (src is None or (src in self.skills and self.skills[src]['rank'] < self.skills[skill]['rank']))
                    and payer in sim.council.resources and integer(size, 1)
                    and integer(interval, 1) and integer(starts, 1),
                    'labor.training: некорректная программа обучения')
            seen_prog.add(pid)
            self.training_programs.append({
                'id': pid, 'node': node, 'skill': skill, 'from_skill': src, 'payer': payer,
                'size': size, 'interval': interval, 'starts': starts,
            })

        self.skill_stock = {}
        self.training_batches = []
        self.serial = 0
        for node in sim.nodes:
            self.skill_stock[node] = allocate(self.pool(node), self.initial_shares) if self.skills else {}

    # --- Пул и занятость ---

    def pool(self, node):
        dem = getattr(self.sim, 'demography', None)
        if dem is not None:
            return max(0, int(dem.working_people(node)))
        return self.workers_cfg.get(node, 0)

    def active_recipe_batches(self, node):
        rec = getattr(self.sim, 'recipes', None)
        if rec is None:
            return []
        return [b for b in rec.batches if b['node'] == node]

    def military_used(self, node):
        mob = getattr(self.sim, 'mobilization', None)
        total = 0
        if mob is not None:
            total += mob.workers.get(node, 0)
            forms = self.sim.units.forms if self.sim.units is not None else {}
            for ukey, rows in mob.cohorts.items():
                if ukey in forms and forms[ukey].node == node:
                    total += sum(r['people'] for r in rows)
        return total

    def free_in_skill(self, node, level):
        base = self.skill_stock[node].get(level, 0)
        used = sum(b['skill_used'].get(level, 0) for b in self.active_recipe_batches(node))
        trained = sum(t['count'] for t in self.training_batches if t['node'] == node and t['from_skill'] == level)
        return max(0, base - used - trained)

    def _sector_order(self, node):
        known = list(self.priority)
        extra = {s for s in self.sector_workers.get(node, {}) if s not in known}
        return sorted(set(known) | extra, key=lambda s: (
            known.index(s) if s in known else len(known), s))

    def sector_demands(self, node):
        demands = {
            'military': self.military_used(node),
            'training': sum(t['count'] for t in self.training_batches if t['node'] == node),
            'production': sum(b['workers_assigned'] for b in self.active_recipe_batches(node)),
            'construction': self._construction_demand(node),
        }
        for sector, count in self.sector_workers.get(node, {}).items():
            demands[sector] = count
        return {k: v for k, v in demands.items() if v > 0}

    def _construction_demand(self, node):
        infra = getattr(self.sim, 'infrastructure', None)
        if infra is None:
            return 0
        return sum(p['workers'] for p in infra.projects.values()
                   if p['status'] == 'active' and p['scope'] == 'node' and p['target'] == node)

    def sector_assignments(self, node):
        """Распределение пула по отраслям в порядке приоритета (целые, сумма <= pool)."""
        rem = self.pool(node)
        assigned = {}
        demands = self.sector_demands(node)
        for sector in self._sector_order(node):
            need = demands.get(sector, 0)
            got = min(need, rem)
            if got:
                assigned[sector] = got
            rem -= got
        return assigned

    def sector_summary(self, node):
        demands = self.sector_demands(node)
        assigned = self.sector_assignments(node)
        return {'pool': self.pool(node), 'demand': demands, 'assigned': assigned,
                'free': self.pool(node) - sum(assigned.values())}

    def free_for_new(self, node, sector):
        """Свободный резерв для нового набора в отрасль sector с учётом приоритетов."""
        pool = self.pool(node)
        rem = pool
        demands = self.sector_demands(node)
        order = self._sector_order(node)
        for s in order:
            if s == sector:
                own = min(demands.get(s, 0), rem)
                return max(0, rem - own)
            need = demands.get(s, 0)
            rem -= min(need, rem)
        return max(0, rem)

    def claim_workers(self, node, workers_required, skill=None):
        """Распределить работников заявленной квалификации по существующим резервам (чистый расчёт)."""
        if workers_required <= 0:
            return {}
        req_rank = self.skills[skill]['rank'] if skill is not None and skill in self.skills else 0
        budget = min(workers_required, self.free_for_new(node, 'production'))
        if budget <= 0:
            return {}
        levels = [l for l in self.skill_levels if self.skills[l]['rank'] >= req_rank]
        result = {}
        left = budget
        for lvl in levels:
            avail = self.free_in_skill(node, lvl)
            take = min(left, avail)
            if take > 0:
                result[lvl] = take
                left -= take
            if left == 0:
                break
        return result

    def labor_factor(self, assigned, required):
        if required <= 0:
            return 1.0
        ratio = max(0.0, min(1.0, assigned / required))
        return round(ratio ** self.alpha, 6)

    # --- Ход и обучение ---

    def _sync_pool(self):
        for node in self.sim.nodes:
            if self.skills:
                weights = self.skill_stock[node] if sum(self.skill_stock[node].values()) > 0 else self.initial_shares
                self.skill_stock[node] = allocate(self.pool(node), weights)

    def _payer_pool(self, payer):
        return self.sim.council.resources.get(payer, {})

    def begin_turn(self, turn, note):
        self._sync_pool()
        remaining = []
        for batch in sorted(self.training_batches, key=lambda b: b['id']):
            if batch['due_turn'] <= turn:
                node, src, dst = batch['node'], batch['from_skill'], batch['skill']
                moved = min(batch['count'], self.skill_stock[node].get(src, 0))
                self.skill_stock[node][src] = self.skill_stock[node].get(src, 0) - moved
                self.skill_stock[node][dst] = self.skill_stock[node].get(dst, 0) + moved
                note('labor_trained', node, 'Завершено обучение квалификации работников',
                     training_id=batch['id'], node=node, skill=dst, from_skill=src,
                     planned=batch['count'], count=moved)
            else:
                remaining.append(batch)
        self.training_batches = remaining
        for prog in self.training_programs:
            if turn < prog['starts'] or (turn - prog['starts']) % prog['interval'] != 0:
                continue
            node, dst = prog['node'], prog['skill']
            levels = ([prog['from_skill']] if prog['from_skill'] else self.skill_levels)
            src = next((l for l in levels
                        if self.skills[l]['rank'] < self.skills[dst]['rank'] and self.free_in_skill(node, l) > 0),
                       None)
            if src is None:
                note('labor_training_blocked', node, 'Нет свободных работников исходной квалификации для обучения',
                     program=prog['id'], node=node, skill=dst, reason='workers')
                continue
            n = min(prog['size'], self.free_in_skill(node, src))
            cost_spec = self.skills[dst]['train_cost']
            pool = self._payer_pool(prog['payer'])
            retained = self.sim.council.retained.get(prog['payer'], {})
            for r, per in cost_spec.items():
                if per > 0:
                    n = min(n, max(0, pool.get(r, 0) - retained.get(r, 0)) // per)
            if n <= 0:
                note('labor_training_blocked', node, 'Недостаточно ресурсов для оплаты обучения',
                     program=prog['id'], node=node, skill=dst, reason='cost')
                continue
            paid = {}
            for r, per in cost_spec.items():
                amount = per * n
                pool[r] = pool.get(r, 0) - amount
                self.sim.council.net_production[r] = self.sim.council.net_production.get(r, 0) - amount
                paid[r] = amount
            self.serial += 1
            tid = f't{self.serial}'
            tt = self.skills[dst]['train_turns']
            self.training_batches.append({
                'id': tid, 'program': prog['id'], 'node': node, 'from_skill': src,
                'skill': dst, 'count': n, 'start_turn': turn, 'due_turn': turn + tt,
            })
            note('labor_training', node, 'Начато обучение работников повышенной квалификации',
                 training_id=tid, program=prog['id'], node=node, from_skill=src, skill=dst,
                 count=n, cost=paid, due_turn=turn + tt)
        self._sync_pool()
        note('labor_state', 'labor', 'Снимок занятости и квалификации за ход',
             turn=turn, snapshot=self._state_dict())

    def end_turn(self, turn):
        pass

    # --- Снимок и восстановление ---

    def _state_dict(self):
        return {
            'skills': {n: {l: self.skill_stock[n].get(l, 0) for l in self.skill_levels} for n in sorted(self.skill_stock)}
            if self.skills else {},
            'training': [dict(b) for b in sorted(self.training_batches, key=lambda b: b['id'])],
            'serial': self.serial,
        }

    def _set_state(self, state):
        self.skill_stock = {n: dict(row) for n, row in state['skills'].items()}
        self.training_batches = [dict(b) for b in state['training']]
        self.serial = state['serial']

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {'skills', 'training', 'serial'},
                'Некорректный снимок labor')
        nodes_set = set(self.sim.nodes)
        level_set = set(self.skill_levels)
        last = None
        for record in journal:
            rows = [e['snapshot'] for e in record['entries'] if e['kind'] == 'labor_state']
            require(rows, 'Отсутствует labor_state за завершённый ход')
            for snap in rows:
                self._check_state(snap, nodes_set, level_set)
            last = rows[-1]
            require(record['state'].get('labor') == last, 'Снимок labor в итоге хода расходится с labor_state')
        for e in planning:
            if e['kind'] == 'labor_state':
                self._check_state(e['snapshot'], nodes_set, level_set)
                last = e['snapshot']
        if last is None:
            last = self._state_dict()
        require(state == last, 'Корневой снимок labor расходится с журналом')
        self._set_state(last)

    def _check_state(self, snap, nodes_set, level_set):
        require(isinstance(snap, dict) and set(snap) == {'skills', 'training', 'serial'},
                'Неверные поля снимка labor_state')
        require(integer(snap['serial']), 'Неверный serial в labor_state')
        require(isinstance(snap['skills'], dict) and set(snap['skills']) <= nodes_set,
                'Узлы вне карты в labor_state')
        for node, row in snap['skills'].items():
            require(isinstance(row, dict) and set(row) == level_set
                    and all(integer(v) for v in row.values()), 'Неверные когорты квалификации')
        ids = set()
        for b in snap['training']:
            require(isinstance(b, dict) and isinstance(b.get('id'), str) and b['id'] not in ids
                    and b.get('node') in nodes_set and b.get('from_skill') in level_set
                    and b.get('skill') in level_set and integer(b.get('count'), 1)
                    and integer(b.get('due_turn'), 1), 'Неверная запись обучения в labor_state')
            ids.add(b['id'])
        require(bool(snap['skills']) == bool(self.skills), 'Несоответствие skills блоку labor')

    def visible(self, actor):
        places = self.sim.map['places'] if self.sim.map is not None else {}
        result = {}
        for node in self.sim.nodes:
            owner = places.get(node, {}).get('owner')
            holder = self.sim.units.node_holder(node) if self.sim.units is not None else owner
            if actor not in (owner, holder):
                continue
            result[node] = self.sector_summary(node)
            result[node]['skills'] = dict(self.skill_stock[node])
            result[node]['training'] = sum(t['count'] for t in self.training_batches if t['node'] == node)
        return result
