"""Универсальные проекты строительства инфраструктуры с простоем при недофинансировании и разрушением."""

from dataclasses import replace

from world_simulation.core.graph import distance_graph
from world_simulation.core.model import integer, require


RESULT_KEYS = frozenset({'edge_cost', 'edge_cost_delta', 'capacity_limit', 'open_edge',
                         'store_issue_delta', 'grant_tag'})


class Infrastructure:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'templates', 'demolish'}
                and isinstance(data.get('templates'), dict) and data['templates']
                and isinstance(data.get('demolish', []), list), 'infrastructure: нужны templates и необязательный demolish')
        self.templates = {}
        self.demolish = sorted(data.get('demolish', []), key=lambda r: (r['turn'], r['target']))
        seen_demo = set()
        for row in self.demolish:
            require(isinstance(row, dict) and set(row) <= {'turn', 'target', 'reason'}
                    and integer(row.get('turn'), 1) and row.get('target') in (set(sim.nodes) | set(sim.edges))
                    and (row.get('reason') is None or isinstance(row['reason'], str) and row['reason'])
                    and (row['turn'], row['target']) not in seen_demo,
                    'infrastructure.demolish: некорректная или повторная запись')
            seen_demo.add((row['turn'], row['target']))

        self.base_edge_cost = {key: edge.cost for key, edge in sim.edges.items()}
        self.base_capacity_limits = dict(getattr(sim.capacity, 'limits', {}) or {})
        self.base_store_issue = {key: store.issue_per_turn for key, store in sim.stores.items()}
        for tid, row in data['templates'].items():
            self._validate_template(tid, row)
            self.templates[tid] = row
        for key, row in (sim.council.actions.items() if sim.council is not None else ()):
            for action in row:
                if action.kind != 'infrastructure':
                    continue
                t = self.templates.get(action.resource)
                require(t is not None and action.cost == t.get('cost', {})
                        and ('authorities' not in t or key in t['authorities']),
                        f'{action.id}: действие строительства не совпадает с шаблоном или мандатом')

        self.serial = 0
        self.projects = {}
        self.node_tags = {}
        for row in data['templates'].values():
            if row.get('initially_closed'):
                target = row['target']
                sim.closed.add(target)

    def _validate_template(self, tid, row):
        allowed = {'scope', 'target', 'cost', 'cost_per_turn', 'duration', 'workers', 'authorities',
                   'result', 'initially_closed'}
        require(isinstance(tid, str) and tid and isinstance(row, dict)
                and set(row) <= allowed and {'scope', 'duration', 'result'} <= row.keys(),
                f'{tid}: неверные поля шаблона инфраструктуры')
        scope = row['scope']
        require(scope in ('edge', 'node') and integer(row['duration'], 1)
                and (row.get('workers') is None or integer(row['workers'], 1))
                and type(row.get('initially_closed', False)) is bool,
                f'{tid}: неверный scope, duration или workers')
        if 'target' in row and row['target'] is not None:
            self._require_target(scope, row['target'], tid)
        if scope != 'edge' and row.get('initially_closed'):
            raise ValueError(f'{tid}: initially_closed допустимо только для scope edge')
        if scope != 'edge' and row.get('result', {}).keys() & {'edge_cost', 'edge_cost_delta', 'open_edge', 'capacity_limit'}:
            raise ValueError(f'{tid}: результат для ребра требует scope edge')
        require('authorities' not in row or isinstance(row['authorities'], list) and row['authorities']
                and all(isinstance(a, str) for a in row['authorities']), f'{tid}: неверные authorities')
        if 'authorities' in row:
            known = set(self.sim.council.resources) if self.sim.council is not None else set(self.sim.wallets)
            require(set(row['authorities']) <= known, f'{tid}: неизвестные authorities')
        for field in ('cost', 'cost_per_turn'):
            val = row.get(field, {})
            require(isinstance(val, dict) and all(isinstance(r, str) and r and integer(v, 1) for r, v in val.items()),
                    f'{tid}: неверный {field}')
            if val:
                require(self.sim.council is not None, f'{tid}: платный проект требует council')
        result = row['result']
        require(isinstance(result, dict) and result and set(result) <= RESULT_KEYS,
                f'{tid}: пустой или неизвестный результат проекта')
        if 'edge_cost' in result:
            require(scope == 'edge' and integer(result['edge_cost'], 1), f'{tid}: edge_cost >= 1')
        if 'edge_cost_delta' in result:
            require(scope == 'edge' and integer(result['edge_cost_delta']) and result['edge_cost_delta'] != 0,
                    f'{tid}: edge_cost_delta не должно быть 0')
        if 'capacity_limit' in result:
            require(scope == 'edge' and integer(result['capacity_limit'], 1)
                    and self.sim.capacity is not None, f'{tid}: capacity_limit требует road_capacity')
        if 'open_edge' in result:
            require(scope == 'edge' and result['open_edge'] is True, f'{tid}: open_edge — только true для рёбер')
        if 'store_issue_delta' in result:
            require(scope == 'node' and integer(result['store_issue_delta']) and result['store_issue_delta'] != 0,
                    f'{tid}: store_issue_delta требуется целое != 0 для узла')
        if 'grant_tag' in result:
            require(isinstance(result['grant_tag'], str) and result['grant_tag'], f'{tid}: grant_tag непустая строка')

    def _require_target(self, scope, target, label):
        pool = self.sim.edges if scope == 'edge' else self.sim.nodes
        require(isinstance(target, str) and target in pool, f'{label}: неизвестная цель {target} для scope {scope}')

    def _resolve_target(self, tid, action_target):
        t = self.templates[tid]
        fixed = t.get('target')
        if fixed is not None and action_target is not None and fixed != action_target:
            return 'Цель проекта не совпадает с шаблоном', None
        target = fixed if fixed is not None else action_target
        if not isinstance(target, str):
            return 'Не задана цель проекта', None
        try:
            self._require_target(t['scope'], target, tid)
        except ValueError:
            return 'Неизвестная цель проекта', None
        return None, target

    def unavailable(self, actor, action):
        if action.kind != 'infrastructure':
            return None
        return self._check_start(actor, action.resource, action.target, action.cost)

    def _check_start(self, actor, tid, target, cost):
        t = self.templates.get(tid)
        if t is None:
            return 'Неизвестный шаблон инфраструктуры'
        if 'authorities' in t and actor not in t['authorities']:
            return 'Актор не входит в уполномоченных на этот проект'
        reason, resolved = self._resolve_target(tid, target)
        if reason is not None:
            return reason
        if dict(cost) != dict(t.get('cost', {})):
            return 'Начальная стоимость не совпадает с шаблоном'
        if self.sim.council is not None:
            pool = self.sim.council.resources.get(actor, {})
            if any(r not in pool for r in t.get('cost_per_turn', {})):
                return 'Ресурс финансирования отсутствует в пуле актора'
        for p in self.projects.values():
            if p['target'] == resolved and p['status'] == 'active':
                return 'На этом объекте уже идёт строительство'
        return None

    def apply_action(self, actor, action):
        reason = self._check_start(actor, action.resource, action.target, action.cost)
        if reason is not None:
            self.sim.note('infrastructure_blocked', action.resource, reason, project=action.resource,
                          actor=actor, target=action.target)
            return False
        self.start_project(actor, action.resource, action.target, self.sim.note)
        return True

    def start_project(self, actor, tid, target, note):
        reason = self._check_start(actor, tid, target, self.templates[tid].get('cost', {})) if tid in self.templates else 'Нет шаблона'
        if reason is not None:
            if note is not None:
                note('infrastructure_blocked', tid, reason, project=tid, actor=actor, target=target)
            return False
        _, resolved = self._resolve_target(tid, target)
        self.serial += 1
        pid = f'{tid}@{resolved}@{self.serial}'
        t = self.templates[tid]
        project = {
            'id': pid, 'template': tid, 'target': resolved, 'scope': t['scope'], 'owner': actor,
            'done': 0, 'duration': t['duration'], 'workers': t.get('workers', 1),
            'status': 'active', 'started': self.sim.turn,
        }
        self.projects[pid] = project
        if note is not None:
            note('infrastructure_started', pid, 'Начат проект строительства инфраструктуры',
                 project=pid, template=tid, target=resolved, scope=t['scope'], owner=actor,
                 duration=t['duration'], workers=project['workers'])
        return True

    def _can_fund(self, project, t):
        cost = t.get('cost_per_turn', {})
        if not cost:
            return True
        council = self.sim.council
        pool = council.resources[project['owner']]
        return all(pool.get(r, 0) - council.retained.get(project['owner'], {}).get(r, 0) >= amount
                   for r, amount in cost.items())

    def advance_turn(self, turn, note):
        for row in self.demolish:
            if row['turn'] == turn:
                self.damage_target(row['target'], note, row.get('reason') or 'event')
        if not self.projects:
            return
        council = self.sim.council
        for pid in sorted(self.projects):
            project = self.projects[pid]
            if project['status'] != 'active':
                continue
            t = self.templates[project['template']]
            if not self._can_fund(project, t):
                note('infrastructure_paused', pid, 'Строительство приостановлено до финансирования',
                     project=pid, target=project['target'], reason='funding', done=project['done'])
                continue
            for resource, amount in t.get('cost_per_turn', {}).items():
                pool = council.resources[project['owner']]
                pool[resource] -= amount
                council.net_production[resource] = council.net_production.get(resource, 0) - amount
            project['done'] += 1
            paid = dict(t.get('cost_per_turn', {}))
            note('infrastructure_progress', pid, 'Выполнена очередная часть проекта',
                 project=pid, target=project['target'], done=project['done'], duration=project['duration'],
                 paid=paid)
            if project['done'] >= project['duration']:
                project['status'] = 'done'
                for other in self.projects.values():
                    if other['id'] != pid and other['target'] == project['target'] and other['status'] == 'done':
                        other['status'] = 'superseded'
                self._recompute_derived()
                self._apply_open(project)
                note('infrastructure_completed', pid, 'Проект инфраструктуры завершён',
                     project=pid, template=project['template'], target=project['target'],
                     done=project['done'], duration=project['duration'])

    def _apply_open(self, project):
        if self.templates[project['template']]['result'].get('open_edge'):
            self.sim.closed.discard(project['target'])

    def _recompute_derived(self):
        sim = self.sim
        current_done = {}
        for p in sorted(self.projects.values(), key=lambda row: row['id']):
            if p['status'] == 'done':
                current_done[p['target']] = p
        for edge_key, base_cost in self.base_edge_cost.items():
            sim.edges[edge_key] = replace(sim.edges[edge_key], cost=base_cost)
        if sim.capacity is not None:
            sim.capacity.limits = dict(self.base_capacity_limits)
        for key, base_issue in self.base_store_issue.items():
            sim.stores[key].issue_per_turn = base_issue
        tags = {}
        for target, project in sorted(current_done.items()):
            result = self.templates[project['template']]['result']
            if project['scope'] == 'edge':
                new_cost = self.base_edge_cost[target]
                if 'edge_cost' in result:
                    new_cost = result['edge_cost']
                elif 'edge_cost_delta' in result:
                    new_cost = max(1, new_cost + result['edge_cost_delta'])
                sim.edges[target] = replace(sim.edges[target], cost=new_cost)
                if 'capacity_limit' in result and sim.capacity is not None and target in sim.capacity.limits:
                    old_limit = sim.capacity.limits[target]
                    floor = max(old_limit.unit, old_limit.caravan, old_limit.reinforcement)
                    sim.capacity.limits[target] = replace(old_limit, limit=max(floor, result['capacity_limit']))
            else:
                if 'store_issue_delta' in result:
                    for key, store in sim.stores.items():
                        if store.node == target:
                            store.issue_per_turn = max(0, store.issue_per_turn + result['store_issue_delta'])
                if 'grant_tag' in result:
                    tags.setdefault(target, [])
                    if result['grant_tag'] not in tags[target]:
                        tags[target].append(result['grant_tag'])
        self.node_tags = {k: sorted(v) for k, v in tags.items()}
        if sim.units is not None:
            sim.units.graph = distance_graph((edge.nodes, edge.cost) for edge in sim.edges.values())
            sim.units.distances.clear()

    def damage_target(self, target, note=None, reason='damage'):
        changed = False
        closed_back = set()
        for pid in sorted(self.projects):
            p = self.projects[pid]
            if p['target'] != target or p['status'] in ('destroyed', 'superseded'):
                continue
            if p['status'] == 'done' and self.templates[p['template']]['result'].get('open_edge'):
                closed_back.add(target)
            p['status'] = 'destroyed'
            changed = True
            if note is not None:
                note('infrastructure_destroyed', pid, 'Объект инфраструктуры разрушен', project=pid,
                     template=p['template'], target=target, reason=reason, done=p['done'])
        if changed:
            for edge in closed_back:
                self.sim.closed.add(edge)
            self._recompute_derived()
        return changed

    def visible(self, actor):
        return {pid: dict(p) for pid, p in sorted(self.projects.items()) if p['owner'] == actor}

    def summary(self):
        return {'projects': {pid: dict(p) for pid, p in sorted(self.projects.items())},
                'node_tags': {k: list(v) for k, v in sorted(self.node_tags.items())}}

    def snapshot(self):
        return {'serial': self.serial, **self.summary()}

    def restore(self, state, journal, turn):
        require(isinstance(state, dict) and set(state) == {'serial', 'projects', 'node_tags'}
                and isinstance(state['projects'], dict) and isinstance(state['node_tags'], dict)
                and integer(state['serial']),
                'Некорректный снимок инфраструктуры')
        projects = {}
        serial = 0
        for record in journal:
            t_num = record['turn']
            for entry in record['entries']:
                kind = entry['kind']
                if kind == 'infrastructure_started':
                    pid = entry['subject']
                    require(isinstance(pid, str) and pid not in projects
                            and entry.get('project') == pid and entry.get('template') in self.templates,
                            'Некорректное начало проекта в журнале')
                    serial += 1
                    projects[pid] = {
                        'id': pid, 'template': entry['template'], 'target': entry['target'],
                        'scope': entry['scope'], 'owner': entry['owner'], 'done': 0,
                        'duration': entry['duration'], 'workers': entry['workers'],
                        'status': 'active', 'started': t_num,
                    }
                elif kind == 'infrastructure_progress':
                    pid = entry.get('project')
                    require(pid in projects and projects[pid]['status'] == 'active'
                            and projects[pid]['done'] + 1 == entry.get('done'),
                            'Некорректный прогресс проекта в журнале')
                    projects[pid]['done'] = entry['done']
                elif kind == 'infrastructure_completed':
                    pid = entry.get('project')
                    require(pid in projects and projects[pid]['status'] == 'active'
                            and projects[pid]['done'] == projects[pid]['duration'] == entry.get('done'),
                            'Некорректное завершение проекта в журнале')
                    projects[pid]['status'] = 'done'
                    for other in projects.values():
                        if other['id'] != pid and other['target'] == projects[pid]['target'] and other['status'] == 'done':
                            other['status'] = 'superseded'
                elif kind == 'infrastructure_destroyed':
                    pid = entry.get('project')
                    require(pid in projects and projects[pid]['status'] != 'destroyed',
                            'Некорректное разрушение проекта в журнале')
                    projects[pid]['status'] = 'destroyed'
        require(state['serial'] == serial and state['projects'] == projects,
                'Сохранённые проекты инфраструктуры расходятся с журналом')
        self.serial = serial
        self.projects = projects
        self._recompute_derived()
        require(self.node_tags == state['node_tags'], 'Метки инфраструктуры расходятся с журналом')
