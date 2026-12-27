"""Многоэтапный бой, среды конфликта, базы, производство отрядов, очередь эффектов и флаги свойств (этап 17).

Все правила и названия сред задаются в JSON-блоке `warfare`. Без блока движок работает по прежним правилам.
Внутреннее состояние модуля воспроизводится реплеем событий `WF_EVENTS` из журнала и `planning`.
"""

from collections import Counter, deque
from copy import deepcopy
from dataclasses import replace
import json

from world_simulation.core.model import COMBAT_SCALE, combat_points, combat_value, integer, require
from world_simulation.forces.battles import OCCUPATION
from world_simulation.forces.prisoners import take_counts
from world_simulation.forces.records import Unit
from world_simulation.forces.encounters import Formation

WF_EVENTS = frozenset({
    'bf_battle', 'bf_mods', 'bf_queue', 'bf_orders', 'bf_projects', 'bf_ferry', 'bf_bases', 'bf_eng_done',
})
STAGES = ('pre_move', 'pre_battle', 'post_battle')
TRAITS = ('food', 'morale', 'desertion', 'disease', 'aging', 'heal', 'repair')
MOD_STACKING = ('sum', 'max', 'replace', 'none')
INTERCEPT_TIERS = ('rout', 'pushback', 'stop', 'drain')

DEFAULT_COMBAT = {
    'enabled': False, 'stages_per_turn': 1, 'multi_turn': True, 'max_stages': 8,
    'attrition_per_stage': 0.08, 'winner_loss_base': 0.18, 'winner_loss_min': 0.02,
    'winner_loss_max': 0.30, 'loser_loss_base': 0.28, 'loser_loss_max': 0.55,
    'overmatch_exp': 1.0, 'draw_loss_base': 0.22, 'rout_ratio': 0.4,
    'retreat_before_rout': True, 'retreat_readiness_loss': 1.5, 'stage_readiness_loss': 0.3,
    'auto_reserve': False, 'reserve_trigger_ratio': 0.8, 'auto_reserve_count': 2,
    'auto_retreat': False, 'retreat_side_ratio': 0.3,
    'prisoner_share': 0.1, 'encircled_prisoner_share': 0.4, 'encircled_loss_bonus': 0.12,
}

DEFAULT_OUTCOMES = {
    'drain_ratio': 0.0, 'drain_loss': 0.15,
    'stop_ratio': 1.0, 'stop_loss': 0.25,
    'pushback_ratio': 1.5, 'pushback_loss': 0.35,
    'rout_ratio': 2.5, 'rout_loss': 0.55, 'rout_troop_loss': 0.0,
}


class Warfare:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'combat', 'domains', 'unit_domains', 'bases', 'transport', 'unit_projects',
            'unit_traits', 'effects_queue', 'engagements', 'commands', 'action_map', 'context_bytes',
        }, 'warfare: неизвестные поля блока')
        require(sim.units is not None and sim.contacts is not None,
                'warfare требует units и карту столкновений')
        self.context_bytes = data.get('context_bytes', 3200)
        require(integer(self.context_bytes, 400), 'warfare.context_bytes: целое >= 400')

        cdata = data.get('combat', {})
        require(isinstance(cdata, dict) and set(cdata) <= set(DEFAULT_COMBAT), 'warfare.combat: неверные поля')
        self.combat = {**DEFAULT_COMBAT, **cdata}
        if cdata and 'enabled' not in cdata:
            self.combat['enabled'] = True
        require(type(self.combat['enabled']) is bool and type(self.combat['multi_turn']) is bool
                and type(self.combat['retreat_before_rout']) is bool
                and type(self.combat['auto_reserve']) is bool and type(self.combat['auto_retreat']) is bool
                and integer(self.combat['stages_per_turn'], 1) and integer(self.combat['max_stages'], 1)
                and integer(self.combat['auto_reserve_count'], 1),
                'warfare.combat: неверные булевы или целые параметры')
        for k in ('attrition_per_stage', 'winner_loss_base', 'winner_loss_min', 'winner_loss_max',
                  'loser_loss_base', 'loser_loss_max', 'draw_loss_base', 'prisoner_share',
                  'encircled_prisoner_share', 'encircled_loss_bonus', 'retreat_side_ratio'):
            require(type(self.combat[k]) in (int, float) and 0 <= self.combat[k] <= 1, f'warfare.combat.{k}: 0..1')
        require(self.combat['rout_ratio'] > 0 and self.combat['reserve_trigger_ratio'] >= 0
                and self.combat['overmatch_exp'] > 0
                and type(self.combat['retreat_readiness_loss']) in (int, float)
                and type(self.combat['stage_readiness_loss']) in (int, float)
                and self.combat['retreat_readiness_loss'] >= 0 and self.combat['stage_readiness_loss'] >= 0,
                'warfare.combat: неверные пороги/коэффициенты')

        self.domains = {}
        domains_in = data.get('domains', {})
        require(isinstance(domains_in, dict), 'warfare.domains: объект')
        ukeys = set(sim.units.units)
        for dname, drow in sorted(domains_in.items()):
            allowed_d = {'locomotion', 'edges', 'intercept', 'reach', 'intercept_chance', 'stealth_factor',
                         'stealth', 'stealth_units', 'outcomes', 'supremacy_ratio',
                         'supremacy_intercept_bonus', 'supremacy_enemy_intercept_mult',
                         'supremacy_operation_loss', 'blockade', 'auto_battle', 'units'}
            require(isinstance(dname, str) and dname and isinstance(drow, dict)
                    and set(drow) <= allowed_d, f'warfare.domains.{dname}: неверные поля')
            loc = drow.get('locomotion', 'ground')
            require(loc in ('ground', 'flight', 'naval'), f'domains.{dname}.locomotion: ground/flight/naval')
            edges = drow.get('edges')
            require(edges is None or (isinstance(edges, list) and edges
                    and all(e in sim.edges for e in edges) and len(set(edges)) == len(edges)),
                    f'domains.{dname}.edges: известные рёбра')
            units_list = list(drow.get('units', []))
            require(all(u in ukeys for u in units_list) and len(set(units_list)) == len(units_list),
                    f'domains.{dname}.units: известные отряды')
            ic = drow.get('intercept', False)
            rr = drow.get('reach', 0)
            chance = drow.get('intercept_chance', 0.5)
            sf = drow.get('stealth_factor', 0.5)
            st = drow.get('stealth', 0.0)
            stu = drow.get('stealth_units', {})
            require(type(ic) is bool and integer(rr) and type(chance) in (int, float) and 0 <= chance <= 1
                    and type(sf) in (int, float) and 0 <= sf <= 1 and type(st) in (int, float) and 0 <= st <= 1
                    and isinstance(stu, dict) and all(k in ukeys and type(v) in (int, float) and 0 <= v <= 1
                                                     for k, v in stu.items()),
                    f'domains.{dname}: неверные параметры перехвата')
            o_in = drow.get('outcomes', {})
            require(isinstance(o_in, dict) and set(o_in) <= set(DEFAULT_OUTCOMES),
                    f'domains.{dname}.outcomes: неизвестные поля')
            outcomes = {**DEFAULT_OUTCOMES, **o_in}
            for ok, ov in outcomes.items():
                hi = 20.0 if ok.endswith('ratio') else 1.0
                require(type(ov) in (int, float) and 0 <= ov <= hi, f'domains.{dname}.outcomes.{ok}: диапазон')
            for sk in ('supremacy_ratio',):
                v = drow.get(sk, 1.5)
                require(type(v) in (int, float) and v >= 1.0, f'domains.{dname}.{sk}: >= 1')
            for sk, df in (('supremacy_intercept_bonus', 0.2), ('supremacy_enemy_intercept_mult', 0.5),
                           ('supremacy_operation_loss', 0.0)):
                v = drow.get(sk, df)
                require(type(v) in (int, float) and 0 <= v <= 1, f'domains.{dname}.{sk}: 0..1')
            require(type(drow.get('blockade', False)) is bool and type(drow.get('auto_battle', False)) is bool,
                    f'domains.{dname}: blockade/auto_battle булевы')
            self.domains[dname] = {
                'locomotion': loc, 'edges': list(edges) if edges is not None else None,
                'intercept': ic, 'reach': rr, 'intercept_chance': float(chance),
                'stealth_factor': float(sf), 'stealth': float(st), 'stealth_units': dict(stu),
                'outcomes': outcomes, 'supremacy_ratio': float(drow.get('supremacy_ratio', 1.5)),
                'supremacy_intercept_bonus': float(drow.get('supremacy_intercept_bonus', 0.2)),
                'supremacy_enemy_intercept_mult': float(drow.get('supremacy_enemy_intercept_mult', 0.5)),
                'supremacy_operation_loss': float(drow.get('supremacy_operation_loss', 0.0)),
                'blockade': bool(drow.get('blockade', False)), 'auto_battle': bool(drow.get('auto_battle', False)),
            }

        self.unit_domains_init = {}
        for u, d in data.get('unit_domains', {}).items():
            require(u in ukeys and d in self.domains, f'warfare.unit_domains: неизвестный отряд/среда {u}:{d}')
            self.unit_domains_init[u] = d
        for dname, drow in sorted(domains_in.items()):
            for u in drow.get('units', []):
                self.unit_domains_init[u] = dname

        bases_in = data.get('bases', {})
        require(isinstance(bases_in, dict) and all(isinstance(v, dict) for v in bases_in.values()),
                'warfare.bases: объект по средам')
        self.bases_cfg = {}
        for dk, row in sorted(bases_in.items()):
            require(set(row) <= {'range', 'secure_turns', 'nodes'}
                    and integer(row.get('range', 1)) and integer(row.get('secure_turns', 0))
                    and isinstance(row.get('nodes'), list) and row['nodes']
                    and all(n in sim.nodes for n in row['nodes']),
                    f'warfare.bases.{dk}: неверные параметры')
            if dk == 'naval':
                require(sim.naval is not None, 'warfare.bases.naval требует блок naval')
            self.bases_cfg[dk] = {'range': row.get('range', 1), 'secure_turns': row.get('secure_turns', 0),
                                  'nodes': sorted(set(row['nodes']))}

        tr = data.get('transport', {})
        require(isinstance(tr, dict) and set(tr) <= {
            'passenger_loss_share', 'cargo_loss_share', 'cargo_capture_share',
            'ferry_wear_per_crossing', 'ferry_wear_on_intercept', 'ferry_repair_per_turn', 'ferry_min_factor',
        }, 'warfare.transport: неверные поля')
        self.transport = {
            'passenger_loss_share': 0.3, 'cargo_loss_share': 0.4, 'cargo_capture_share': 0.5,
            'ferry_wear_per_crossing': 0.15, 'ferry_wear_on_intercept': 0.5,
            'ferry_repair_per_turn': 0.25, 'ferry_min_factor': 0.2, **tr,
        }
        for v in self.transport.values():
            require(type(v) in (int, float) and 0 <= v <= 1, 'warfare.transport: значения долей в 0..1')

        ut = data.get('unit_traits')
        self.has_traits = ut is not None
        if ut is not None:
            require(isinstance(ut, dict) and set(ut) <= {'defaults', 'profiles', 'troop_types', 'units', 'food', 'repair'},
                    'warfare.unit_traits: неверные поля')
            self.traits_cfg = {'defaults': {}, 'profiles': {}, 'troop_types': {}, 'units': {},
                               'food': {}, 'repair': {}}
            for section in ('defaults', 'profiles', 'troop_types', 'units'):
                raw_s = ut.get(section, {})
                require(isinstance(raw_s, dict), f'unit_traits.{section}: объект')
                clean_s = {}
                for name, flags in raw_s.items():
                    require(isinstance(name, str) and isinstance(flags, dict)
                            and set(flags) <= set(TRAITS) | {'food_resource'}
                            and all(type(v) is bool for k, v in flags.items() if k in TRAITS)
                            and ('food_resource' not in flags or isinstance(flags['food_resource'], str)),
                            f'unit_traits.{section}.{name}: флаги булевы, food_resource строка')
                    clean_s[name] = dict(flags)
                self.traits_cfg[section] = clean_s
            for sec, universe in (('profiles', {u.profile for u in sim.units.units.values()}),
                                  ('troop_types', set(sim.units.troops.types)),
                                  ('units', ukeys)):
                require(set(self.traits_cfg[sec]) <= universe, f'unit_traits.{sec}: неизвестные ключи')
            food_c = ut.get('food', {})
            require(isinstance(food_c, dict) and set(food_c) <= {'amount', 'shortage_loss'}
                    and integer(food_c.get('amount', 1), 1)
                    and type(food_c.get('shortage_loss', 1.0)) in (int, float)
                    and food_c.get('shortage_loss', 1.0) >= 0, 'unit_traits.food: неверные поля')
            self.traits_cfg['food'] = {'amount': food_c.get('amount', 1),
                                       'shortage_loss': food_c.get('shortage_loss', 1.0)}
            if 'repair' in ut:
                rep_c = ut['repair']
                require(isinstance(rep_c, dict) and set(rep_c) <= {'store', 'pool', 'amount', 'readiness_gain'},
                        'unit_traits.repair: неверные поля')
                require('store' in rep_c or 'pool' in rep_c, 'unit_traits.repair: нужен store или pool ресурс')
                if 'store' in rep_c:
                    require(rep_c['store'] in sim.stores, 'unit_traits.repair.store: известный склад')
                if 'pool' in rep_c:
                    require(rep_c['pool'] in next(iter(sim.council.resources.values()) if sim.council else {}),
                            'unit_traits.repair.pool: ресурс в пуле акторов')
                require(integer(rep_c.get('amount', 1), 1)
                        and type(rep_c.get('readiness_gain', 2.0)) in (int, float) and rep_c.get('readiness_gain', 2.0) >= 0,
                        'unit_traits.repair: amount/readiness_gain')
                self.traits_cfg['repair'] = {'amount': rep_c.get('amount', 1),
                                             'readiness_gain': rep_c.get('readiness_gain', 2.0),
                                             **({'store' if 'store' in rep_c else 'pool':
                                                 rep_c.get('store', rep_c.get('pool'))})}
            else:
                self.traits_cfg['repair'] = {}
        else:
            self.traits_cfg = {'defaults': {}, 'profiles': {}, 'troop_types': {}, 'units': {}, 'food': {}, 'repair': {}}

        up = data.get('unit_projects', {})
        require(isinstance(up, dict) and set(up) <= {'recipes', 'schedule'}, 'warfare.unit_projects: поля')
        self.recipes = {}
        for rk, row in up.get('recipes', {}).items():
            require(isinstance(rk, str) and rk and isinstance(row, dict) and set(row) <= {
                'node', 'owner', 'troops', 'unit_profile', 'role', 'mobility', 'domain',
                'inputs', 'pool_cost', 'duration', 'workers', 'skill', 'routes', 'capacity', 'reserve',
            }, f'unit_projects.recipes.{rk}: неверные поля')
            tr_map = row.get('troops')
            require(isinstance(tr_map, dict) and tr_map
                    and all(k in sim.units.troops.types and integer(v, 1) for k, v in tr_map.items()),
                    f'recipes.{rk}.troops: виды из troop_types и целое число >= 1')
            mob = row.get('mobility', 'ground')
            require(mob in ('ground', 'flight', 'naval'), f'recipes.{rk}.mobility')
            if row.get('domain') is not None:
                require(row['domain'] in self.domains, f'recipes.{rk}.domain: среда из domains')
            inputs = row.get('inputs', [])
            require(isinstance(inputs, list) and all(
                isinstance(i, dict) and set(i) == {'store', 'amount'}
                and i['store'] in sim.stores and integer(i['amount'], 1) for i in inputs), f'recipes.{rk}.inputs')
            pc = row.get('pool_cost', {})
            require(isinstance(pc, dict) and all(isinstance(k, str) and integer(v, 1) for k, v in pc.items()),
                    f'recipes.{rk}.pool_cost')
            require(integer(row.get('duration', 1), 1) and integer(row.get('workers', 0))
                    and (row.get('skill') is None or isinstance(row.get('skill'), str))
                    and isinstance(row.get('routes', []), list)
                    and all(r in sim.routes for r in row.get('routes', []))
                    and integer(row.get('capacity', 10), 1)
                    and integer(row.get('reserve', 0)) and row.get('reserve', 0) <= row.get('capacity', 10),
                    f'recipes.{rk}: неверные числовые поля')
            if row.get('node') is not None:
                require(row['node'] in sim.nodes, f'recipes.{rk}.node: известный узел')
            self.recipes[rk] = {
                'node': row.get('node'), 'owner': row.get('owner'), 'troops': dict(sorted(tr_map.items())),
                'unit_profile': row.get('unit_profile', (next(iter(sim.units.units.values())).profile if sim.units.units else 'гарнизон')),
                'role': row.get('role', 'производственный отряд'), 'mobility': mob,
                'domain': row.get('domain'), 'inputs': [dict(i) for i in inputs],
                'pool_cost': dict(pc), 'duration': row.get('duration', 1), 'workers': row.get('workers', 0),
                'skill': row.get('skill'), 'routes': list(row.get('routes', [])),
                'capacity': row.get('capacity', 10), 'reserve': row.get('reserve', 0),
            }
        self.produce_schedule = list(up.get('schedule', []))
        require(isinstance(self.produce_schedule, list) and all(isinstance(x, dict) for x in self.produce_schedule),
                'unit_projects.schedule: список')

        eq = data.get('effects_queue', {})
        require(isinstance(eq, dict) and set(eq) <= {'stacking', 'effects', 'intents'}, 'warfare.effects_queue: поля')
        self.stacking = dict(eq.get('stacking', {}))
        require(isinstance(self.stacking, dict) and all(v in MOD_STACKING for v in self.stacking.values()),
                'effects_queue.stacking: sum/max/replace/none')
        self.q_effects = {}
        for ek, row in eq.get('effects', {}).items():
            require(isinstance(ek, str) and ek and isinstance(row, dict)
                    and set(row) <= {'target', 'cost', 'cooldown', 'modifiers', 'primitives'},
                    f'effects_queue.effects.{ek}: неверные поля')
            tkind = row.get('target')
            require(tkind in (None, 'unit', 'side', 'node'), f'effects_queue.{ek}.target')
            cost = row.get('cost', {})
            require(isinstance(cost, dict) and all(isinstance(k, str) and integer(v, 1) for k, v in cost.items()),
                    f'effects_queue.{ek}.cost')
            require(integer(row.get('cooldown', 0)) and isinstance(row.get('modifiers', []), list)
                    and isinstance(row.get('primitives', []), list),
                    f'effects_queue.{ek}: cooldown/modifiers/primitives')
            mods = []
            for m in row.get('modifiers', []):
                require(isinstance(m, dict) and set(m) <= {'kind', 'value', 'duration'}
                        and isinstance(m.get('kind'), str) and m['kind']
                        and type(m.get('value')) in (int, float) and m['value'] != 0
                        and integer(m.get('duration'), 1), f'effects_queue.{ek}: модификатор')
                mods.append({'kind': m['kind'], 'value': m['value'], 'duration': m['duration']})
            prims = row.get('primitives', [])
            for pr in prims:
                require(isinstance(pr, dict) and pr.get('op') in (
                    'unit_readiness', 'actor_resource', 'store_loss', 'close_edge', 'open_edge'),
                    f'effects_queue.{ek}: неподдерживаемый примитив')
                op = pr['op']
                if op == 'unit_readiness':
                    require(set(pr) <= {'op', 'delta'} and type(pr.get('delta')) in (int, float) and pr['delta'] != 0,
                            f'effects_queue.{ek}: unit_readiness delta')
                elif op == 'actor_resource':
                    require(set(pr) <= {'op', 'resource', 'delta', 'who'}
                            and isinstance(pr.get('resource'), str) and type(pr.get('delta')) is int and pr['delta'] != 0
                            and pr.get('who', 'caster') in ('caster', 'target'), f'effects_queue.{ek}: actor_resource')
                elif op == 'store_loss':
                    require(set(pr) <= {'op', 'store', 'amount'} and pr.get('store') in sim.stores
                            and integer(pr.get('amount'), 1), f'effects_queue.{ek}: store_loss')
                elif op == 'close_edge':
                    require(set(pr) <= {'op', 'edge', 'duration'} and pr.get('edge') in sim.edges
                            and integer(pr.get('duration'), 1), f'effects_queue.{ek}: close_edge')
                elif op == 'open_edge':
                    require(set(pr) <= {'op', 'edge'} and pr.get('edge') in sim.edges,
                            f'effects_queue.{ek}: open_edge')
            self.q_effects[ek] = {'target': tkind, 'cost': dict(cost), 'cooldown': row.get('cooldown', 0),
                                  'modifiers': mods, 'primitives': prims}

        self.q_intents = list(eq.get('intents', []))
        require(isinstance(self.q_intents, list), 'effects_queue.intents: список')
        for it in self.q_intents:
            require(isinstance(it, dict) and set(it) <= {'turn', 'stage', 'effect', 'actor', 'target', 'source'}
                    and integer(it.get('turn'), 1) and it.get('stage') in STAGES
                    and it.get('effect') in self.q_effects
                    and it.get('actor') in sim.council.resources
                    and (it.get('target') is None or isinstance(it.get('target'), str))
                    and (it.get('source') is None or isinstance(it.get('source'), str)),
                    'effects_queue.intents: неверная запись расписания')

        self.engagements = list(data.get('engagements', []))
        require(isinstance(self.engagements, list), 'warfare.engagements: список')
        for eg in self.engagements:
            require(isinstance(eg, dict) and integer(eg.get('turn'), 1)
                    and ('node' in eg) != ('edge' in eg)
                    and (eg.get('node') in sim.nodes if 'node' in eg else eg.get('edge') in sim.edges)
                    and isinstance(eg.get('side_a'), str) and isinstance(eg.get('side_b'), str)
                    and eg['side_a'] != eg['side_b'] and eg['side_a'] in sim.council.resources
                    and eg['side_b'] in sim.council.resources
                    and (eg.get('domain') is None or eg['domain'] in self.domains)
                    and all(eg.get(k) is None or (isinstance(eg.get(k), list) and all(u in sim.units.units for u in eg[k]))
                            for k in ('units_a', 'units_b')),
                    'warfare.engagements: неверная запись встречи')

        self.commands = list(data.get('commands', []))
        require(isinstance(self.commands, list) and all(
            isinstance(c, dict) and integer(c.get('turn'), 1) and isinstance(c.get('op'), str)
            and c.get('phase', 'begin') in ('begin', 'after_move')
            for c in self.commands), 'warfare.commands: список с turn и op')
        self.action_map = data.get('action_map', {})
        require(isinstance(self.action_map, dict) and all(isinstance(v, dict) for v in self.action_map.values()),
                'warfare.action_map: объект')

        self._in_begin = False
        self._initial_base_ctrl = self._compute_initial_bases()
        self._reset_state()

    # --- Событийное состояние ---

    def _compute_initial_bases(self):
        result = {}
        for nodes_cfg in self.bases_cfg.values():
            for n in nodes_cfg['nodes']:
                sec = nodes_cfg['secure_turns']
                result[n] = {'controller': self._holder(n), 'since': -sec}
        return result

    def _reset_state(self):
        self.battles = {}
        self.mods = []
        self.queue = []
        self.queue_serial = 0
        self.applied_last = {}
        self.q_cooldown = {}
        self.queue_closures = {}
        self.orders_pending = []
        self.projects = {}
        self.project_serial = 0
        self.domain_assign = {}
        self.ferry_wear = {}
        self.base_ctrl = deepcopy(self._initial_base_ctrl)
        self.engagements_done = []

    def _emit(self, event_kind, subject, text, **fields):
        self.sim.note(event_kind, subject, text, **fields)
        self._apply_event({'kind': event_kind, 'subject': subject, 'text': text, **fields})

    def _emit_queue_state(self, subject='queue'):
        self._emit('bf_queue', subject, 'Обновлён реестр очереди намерений эффектов',
                   queue=self.queue, serial=self.queue_serial, applied_last=self.applied_last,
                   cooldowns=self.q_cooldown, closures=self.queue_closures)

    def _emit_mods(self):
        self._emit('bf_mods', 'effects', 'Обновлён список активных модификаторов боя', mods=self.mods)

    def _emit_projects(self):
        self._emit('bf_projects', 'projects', 'Обновлён реестр производственных проектов отрядов',
                   projects=self.projects, serial=self.project_serial, domains=self.domain_assign)

    def _apply_event(self, e):
        kind = e['kind']
        if kind == 'bf_battle':
            if e['row'] is None:
                self.battles.pop(e['id'], None)
            else:
                self.battles[e['id']] = deepcopy(e['row'])
        elif kind == 'bf_mods':
            self.mods = deepcopy(e['mods'])
        elif kind == 'bf_queue':
            self.queue = deepcopy(e['queue'])
            self.queue_serial = e['serial']
            self.applied_last = deepcopy(e['applied_last'])
            self.q_cooldown = deepcopy(e['cooldowns'])
            self.queue_closures = deepcopy(e['closures'])
        elif kind == 'bf_orders':
            self.orders_pending = deepcopy(e['orders'])
        elif kind == 'bf_projects':
            self.projects = deepcopy(e['projects'])
            self.project_serial = e['serial']
            self.domain_assign = deepcopy(e['domains'])
        elif kind == 'bf_ferry':
            self.ferry_wear = dict(e['wear'])
        elif kind == 'bf_bases':
            self.base_ctrl = deepcopy(e['bases'])
        elif kind == 'bf_eng_done':
            self.engagements_done = list(e['done'])

    # --- Утилиты среды, контроля и флагов ---

    def _holder(self, node):
        return self.sim.units.node_holder(node)

    def _key_of_unit_obj(self, unit_obj):
        for k, u in self.sim.units.units.items():
            if u is unit_obj:
                return k
        return None

    def unit_domain(self, key):
        if key in self.domain_assign:
            return self.domain_assign[key]
        if key in self.unit_domains_init:
            return self.unit_domains_init[key]
        u = self.sim.units.units.get(key)
        return u.mobility if u is not None else None

    def unit_trait(self, key, flag):
        if not self.has_traits or flag not in TRAITS:
            return True
        unit = self.sim.units.units.get(key)
        form = self.sim.units.forms.get(key)
        layers = [self.traits_cfg['defaults']]
        if form is not None and form.troops:
            kinds = sorted(form.troops)
            vals = [self.traits_cfg['troop_types'][k][flag] for k in kinds
                    if flag in self.traits_cfg['troop_types'].get(k, {})]
            if vals and all(v == vals[0] for v in vals):
                layers.append({flag: vals[0]})
        if unit is not None and unit.profile in self.traits_cfg['profiles']:
            layers.append(self.traits_cfg['profiles'][unit.profile])
        if key in self.traits_cfg['units']:
            layers.append(self.traits_cfg['units'][key])
        out = True
        for layer in layers:
            if flag in layer:
                out = layer[flag]
        return out

    def _food_resource(self, key):
        layers = [self.traits_cfg['defaults']]
        unit = self.sim.units.units.get(key)
        if unit is not None and unit.profile in self.traits_cfg['profiles']:
            layers.append(self.traits_cfg['profiles'][unit.profile])
        if key in self.traits_cfg['units']:
            layers.append(self.traits_cfg['units'][key])
        out = None
        for layer in layers:
            if 'food_resource' in layer:
                out = layer['food_resource']
        return out

    # --- 17.6 Пища и ремонт ---

    def food_override(self, key):
        if not self.has_traits:
            return False
        return (not self.unit_trait(key, 'food')) or (self._food_resource(key) is not None)

    def consume_food(self, key, unit, note):
        if not self.unit_trait(key, 'food'):
            return
        resource = self._food_resource(key)
        if resource is None:
            return
        form = self.sim.units.forms[key]
        want = self.traits_cfg['food']['amount'] * max(1, unit.upkeep // max(1, unit.upkeep))
        stores = [sk for sk, st in sorted(self.sim.stores.items())
                  if st.node == form.node and st.resource == resource and st.grain > 0]
        got = 0
        used_store = None
        if stores:
            used_store = stores[0]
            got = self.sim.inventory.lose_inventory(used_store, want)
        if got < want:
            loss_pts = combat_points(self.traits_cfg['food']['shortage_loss'])
            unit.readiness = combat_value(max(0, combat_points(unit.readiness) - loss_pts))
            self.sim.note('bf_food_shortage', key, 'Недостаток пищевого ресурса у формирования',
                          node=form.node, food_resource=resource, wanted=want, got=got,
                          readiness=unit.readiness)
        else:
            self.sim.note('bf_food', key, 'Формирование потребило пищевой ресурс', node=form.node,
                          food_resource=resource, amount=got, store=used_store)

    def _tick_repairs(self, note):
        if not self.has_traits or 'repair' not in self.traits_cfg or not self.traits_cfg['repair']:
            return
        rcfg = self.traits_cfg['repair']
        for key in sorted(self.sim.units.units):
            if not self.unit_trait(key, 'repair'):
                continue
            unit = self.sim.units.units[key]
            form = self.sim.units.forms[key]
            if unit.readiness >= form.combat:
                continue
            amount = rcfg['amount']
            paid = False
            if 'pool' in rcfg:
                pool_res = rcfg['pool']
                owner = form.owner
                pool = self.sim.council.resources.get(owner, {})
                if pool.get(pool_res, 0) >= amount:
                    pool[pool_res] -= amount
                    self.sim.council.net_production[pool_res] = self.sim.council.net_production.get(pool_res, 0) - amount
                    paid = True
            else:
                st = self.sim.stores[rcfg['store']]
                if st.grain - self.sim.trade.reserved_stock(rcfg['store']) >= amount:
                    self.sim.inventory.lose_inventory(rcfg['store'], amount)
                    paid = True
            if not paid:
                continue
            before = unit.readiness
            pts = min(combat_points(form.combat), combat_points(before) + combat_points(rcfg['readiness_gain']))
            unit.readiness = combat_value(pts)
            note('bf_repair', key, 'Восстановление формирования ремонтом за ресурс',
                 before=before, readiness=unit.readiness, cost=amount, cost_kind=('pool' if 'pool' in rcfg else 'store'))

    # --- 17.3 Базы по фактическому контролю ---

    def skip_legacy_water_intercept(self):
        return any(dcfg['locomotion'] == 'naval' for dcfg in self.domains.values())

    def handles_naval_bases(self):
        return 'naval' in self.bases_cfg

    def _domain_graph(self, domain_key):
        sim = self.sim
        if domain_key == 'naval' and sim.naval is not None:
            return sim.naval.water_graph
        edges = self.domains.get(domain_key, {}).get('edges') if domain_key in self.domains else None
        graph = {n: set() for n in sim.nodes}
        for ek, edge in sim.edges.items():
            if edges is not None and ek not in edges:
                continue
            a, b = edge.nodes
            graph[a].add(b)
            graph[b].add(a)
        return graph

    def _bfs(self, graph, starts):
        dist = {n: 0 for n in sorted(starts)}
        q = deque(sorted(dist))
        while q:
            cur = q.popleft()
            for nxt in sorted(graph.get(cur, ())):
                if nxt not in dist:
                    dist[nxt] = dist[cur] + 1
                    q.append(nxt)
        return dist

    def _track_bases(self):
        if not self.bases_cfg:
            return
        changed = False
        for dk, cfg in sorted(self.bases_cfg.items()):
            sec = cfg['secure_turns']
            for n in cfg['nodes']:
                h = self._holder(n)
                row = self.base_ctrl.get(n, {'controller': None, 'since': -sec})
                if row['controller'] != h:
                    self.base_ctrl[n] = {'controller': h, 'since': self.sim.turn}
                    changed = True
        if changed:
            self._emit('bf_bases', 'bases', 'Базы изменили контроллер по фактическому удержанию узла', bases=self.base_ctrl)

    def _operational_bases(self, domain_key, side):
        cfg = self.bases_cfg.get(domain_key)
        if cfg is None:
            return []
        turn = self.sim.turn
        return sorted(n for n in cfg['nodes']
                      if self.base_ctrl.get(n, {}).get('controller') == side
                      and turn - self.base_ctrl[n]['since'] >= cfg['secure_turns'])

    def _base_distances(self, domain_key, side):
        cfg = self.bases_cfg[domain_key]
        starts = self._operational_bases(domain_key, side)
        return self._bfs(self._domain_graph(domain_key), starts) if starts else {}

    def naval_edge_ok(self, naval, unit, edge, owner):
        key = self._key_of_unit_obj(unit)
        form = self.sim.units.forms.get(key) if key else None
        side = form.owner if form is not None else owner
        if edge not in naval.water:
            return False
        cfg = self.bases_cfg['naval']
        dist = self._base_distances('naval', side)
        left, right = self.sim.edges[edge].nodes
        rng = cfg['range']
        if dist.get(left, 10 ** 6) > rng or dist.get(right, 10 ** 6) > rng:
            return False
        if unit.target is not None:
            holder = self._holder(unit.target)
            wars = self.sim.wars
            if holder is not None and holder != side and wars.enabled and wars.hostile(side, holder):
                return False
        return True

    def allows_edge(self, unit, edge, owner, live=False):
        if self.edge_blockaded(edge, owner):
            return False
        key = self._key_of_unit_obj(unit)
        d = self.unit_domain(key) if key is not None else None
        if d in self.domains and self.domains[d]['edges'] is not None:
            if edge not in self.domains[d]['edges']:
                return False
        return True

    # --- 17.2 Блокада и паромный износ ---

    def _covers_edge(self, key, edge_key):
        unit = self.sim.units.units[key]
        form = self.sim.units.forms[key]
        if unit.readiness <= 0 or key in self.sim.units.retreats.active:
            return False
        if unit.edge is not None:
            return unit.edge == edge_key
        return form.node in self.sim.edges[edge_key].nodes

    def _is_hostile(self, a, b):
        if a == b:
            return False
        wars = self.sim.wars
        return wars.hostile(a, b) if wars.enabled else True

    def blockade_edges_against(self, node, defender):
        out = set()
        if not self.domains:
            return out
        for dname, dcfg in self.domains.items():
            if not dcfg['blockade']:
                continue
            for key, unit in self.sim.units.units.items():
                if self.unit_domain(key) != dname:
                    continue
                owner = self.sim.units.forms[key].owner
                if not self._is_hostile(owner, defender):
                    continue
                for edge_key, edge in self.sim.edges.items():
                    if node not in edge.nodes:
                        continue
                    if dcfg['edges'] is not None and edge_key not in dcfg['edges']:
                        continue
                    if self._covers_edge(key, edge_key):
                        out.add(edge_key)
        return out

    def edge_blockaded(self, edge_key, owner):
        return bool(self.blockade_edges_against_edge(edge_key, owner))

    def blockade_edges_against_edge(self, edge_key, owner):
        blocked_by = []
        for dname, dcfg in sorted(self.domains.items()):
            if not dcfg['blockade']:
                continue
            for key, unit in sorted(self.sim.units.units.items()):
                if self.unit_domain(key) != dname:
                    continue
                u_owner = self.sim.units.forms[key].owner
                if self._is_hostile(u_owner, owner) and self._covers_edge(key, edge_key):
                    if edge_key in (dcfg['edges'] or [edge_key]):
                        blocked_by.append(key)
        return blocked_by

    def naval_blockade_active(self, node, holder):
        return bool(self.blockade_edges_against(node, holder))

    def has_ferry_wear(self):
        return bool(self.transport)

    def ferry_factor(self, key):
        wear = self.ferry_wear.get(key, 0.0)
        return max(self.transport['ferry_min_factor'], round(1.0 - wear, 6))

    def _ferry_wear_tick(self):
        cfg = self.transport
        changed = False
        wear = dict(self.ferry_wear)
        for key, unit in sorted(self.sim.units.units.items()):
            if unit.mobility != 'naval':
                continue
            cur = wear.get(key, 0.0)
            if cur <= 0 or unit.edge is not None or unit.target is not None:
                continue
            new_w = max(0.0, round(cur - cfg['ferry_repair_per_turn'], 4))
            if new_w != cur:
                wear[key] = new_w
                changed = True
        if changed:
            self._emit('bf_ferry', 'ferry', 'Восстановление перевозочной вместимости паромов', wear=wear)

    def _apply_ferry_wear_delta(self, keys, amount):
        wear = dict(self.ferry_wear)
        for k in keys:
            wear[k] = min(1.0, round(wear.get(k, 0.0) + amount, 4))
        self._emit('bf_ferry', 'ferry', 'Изменён износ перевозочной вместимости паромов', wear=wear)

    def _apply_transport_loss(self, edge_key, captor, victim_side, reason, note, passenger_keys=None):
        sim = self.sim
        units = sim.units
        tcfg = self.transport
        share_p = tcfg['passenger_loss_share']
        pkeys = list(passenger_keys) if passenger_keys is not None else [
            k for k, u in sorted(units.units.items())
            if u.edge == edge_key and u.mobility != 'naval' and units.forms[k].owner == victim_side]
        total_p_lost = 0
        for pk in sorted(pkeys):
            if pk not in units.forms:
                continue
            form = units.forms[pk]
            if form.owner != victim_side or not form.troops:
                continue
            head = sum(form.troops.values())
            n = min(head, int(round(head * share_p)))
            if n <= 0:
                continue
            lost, _ = sim.contacts.lose_people(pk, n)
            total_p_lost += sum(lost.values())
            note('transport_losses', pk, 'Потери людей при потере или перехвате перевозчика',
                 node=form.node, edge=edge_key, captor=captor, owner=victim_side, reason=reason,
                 troop_losses=lost, headcount=sum(units.forms[pk].troops.values()))
        # Груз обозов на ребре: доля теряется, доля переходит каптору
        cargo_rows = []
        res_total_lost, res_total_captured = {}, {}
        for ck, car in sorted(sim.caravans.items()):
            if car.edge != edge_key or car.cargo <= 0 or car.owner == captor:
                continue
            if victim_side is not None and car.owner != victim_side:
                continue
            take = min(car.cargo, int(round(car.cargo * tcfg['cargo_loss_share'])))
            if take <= 0:
                continue
            to_cap = int(take * tcfg['cargo_capture_share'])
            res = sim.stores[car.destination].resource
            dst_key = next((dk for dk, st in sorted(sim.stores.items())
                            if st.owner == captor and st.resource == res), None)
            if dst_key is None:
                to_cap = 0
            lost = take - to_cap
            car.cargo -= take
            if to_cap > 0:
                sim.stores[dst_key].grain += to_cap
            if lost > 0:
                sim.inventory.extra_destroyed[res] = sim.inventory.extra_destroyed.get(res, 0) + lost
            cargo_rows.append({'caravan': ck, 'lost': lost, 'to_captor': to_cap, 'captor_store': dst_key})
        # Износ паромов стороны victim_side у этого ребра
        ferry_keys = [k for k, u in sorted(units.units.items())
                      if u.mobility == 'naval' and units.forms[k].owner == victim_side and self._covers_edge(k, edge_key)]
        if ferry_keys and tcfg['ferry_wear_on_intercept'] > 0:
            self._apply_ferry_wear_delta(ferry_keys, tcfg['ferry_wear_on_intercept'])
        note('bf_transport_loss', edge_key, 'Потери перевозимого груза и людей при перехвате/потере перевозчика',
             captor=captor, victim=victim_side, reason=reason, people_lost=total_p_lost,
             cargo=cargo_rows, ferry_keys=ferry_keys)

    # --- 17.4 Доменный перехват, господство и операции в среде ---

    def _unit_power(self, key):
        u = self.sim.units.units[key]
        return combat_points(u.readiness)

    def _domain_supremacy(self, domain_key):
        powers = {}
        for key, unit in self.sim.units.units.items():
            if self.unit_domain(key) != domain_key:
                continue
            if unit.readiness <= 0 or key in self.sim.units.retreats.active:
                continue
            form = self.sim.units.forms[key]
            if form.troops is not None and not form.troops:
                continue
            powers[form.owner] = powers.get(form.owner, 0) + self._unit_power(key)
        if not powers:
            return {'powers': {}, 'leader': None}
        ranked = sorted(powers.items(), key=lambda kv: (-kv[1], kv[0]))
        top_side, top_val = ranked[0]
        second_val = ranked[1][1] if len(ranked) > 1 else 0
        ratio = self.domains[domain_key]['supremacy_ratio']
        leader = top_side if top_val >= ratio * max(1, second_val) and top_val > 0 else None
        return {'powers': powers, 'leader': leader}

    def _domain_distance(self, domain_key, from_nodes, to_nodes):
        graph = self._domain_graph(domain_key)
        q = deque(sorted(from_nodes))
        dist = {n: 0 for n in sorted(from_nodes)}
        while q:
            cur = q.popleft()
            for nxt in sorted(graph.get(cur, ())):
                if nxt not in dist:
                    dist[nxt] = dist[cur] + 1
                    q.append(nxt)
        return min((dist[t] for t in to_nodes if t in dist), default=None)

    def _intercept_cover(self, interceptor_key, moving_key, moving_edge):
        dcfg = self.domains[self.unit_domain(moving_key)]
        unit_i = self.sim.units.units[interceptor_key]
        form_i = self.sim.units.forms[interceptor_key]
        if moving_edge is not None and unit_i.edge == moving_edge:
            return True
        ipos = {form_i.node}
        if unit_i.edge is not None:
            ipos |= set(self.sim.edges[unit_i.edge].nodes)
        mu = self.sim.units.units[moving_key]
        targets = {mu.target, self.sim.units.forms[moving_key].node}
        if moving_edge is not None:
            targets |= set(self.sim.edges[moving_edge].nodes)
        targets.discard(None)
        d = self._domain_distance(self.unit_domain(moving_key), ipos, targets)
        return d is not None and d <= dcfg['reach']

    def _run_domain_intercepts(self, note):
        sim = self.sim
        units = sim.units
        for dname, dcfg in sorted(self.domains.items()):
            if not dcfg['intercept']:
                continue
            sup = self._domain_supremacy(dname)
            leader = sup['leader']
            for mkey, munit in sorted(list(units.units.items())):
                if (munit.target is None and mkey not in units.movement.moved) or self.unit_domain(mkey) != dname:
                    continue
                if mkey in units.retreats.active or munit.readiness <= 0:
                    continue
                if dcfg['edges'] is not None and munit.edge is not None and munit.edge not in dcfg['edges']:
                    continue
                mowner = units.forms[mkey].owner
                if munit.edge is not None:
                    cands = [k for k in units.units
                             if self.unit_domain(k) == dname and k != mkey
                             and units.forms[k].owner != mowner and self._is_hostile(units.forms[k].owner, mowner)
                             and units.units[k].readiness > 0 and k not in units.retreats.active
                             and self._intercept_cover(k, mkey, munit.edge)]
                else:
                    # Летящий/перемещающийся по среде отряд без ребра: дальность до узла назначения
                    cands = [k for k in units.units
                             if self.unit_domain(k) == dname and k != mkey
                             and units.forms[k].owner != mowner and self._is_hostile(units.forms[k].owner, mowner)
                             and units.units[k].readiness > 0 and k not in units.retreats.active
                             and self._intercept_cover(k, mkey, None)]
                if not cands:
                    continue
                best = sorted(cands, key=lambda k: (-self._unit_power(k), k))[0]
                iunit = units.units[best]
                iowner = units.forms[best].owner
                ratio = self._unit_power(best) / max(1.0, self._unit_power(mkey))
                str_factor = max(0.5, min(1.5, ratio ** 0.5))
                stealth = dcfg['stealth_units'].get(mkey, dcfg['stealth'])
                stealth_mult = max(0.0, 1.0 - stealth * dcfg['stealth_factor'])
                mult = 1.0
                if leader is not None:
                    if iowner == leader:
                        mult *= (1.0 + dcfg['supremacy_intercept_bonus'])
                    elif mowner == leader:
                        mult *= dcfg['supremacy_enemy_intercept_mult']
                chance = max(0.0, min(1.0, dcfg['intercept_chance'] * str_factor * stealth_mult * mult))
                edge_before = munit.edge
                passenger_keys = ([k for k, u in units.units.items()
                                   if k != mkey and u.edge == edge_before and units.forms[k].owner == mowner]
                                  if edge_before is not None else [])
                draw = sim.contacts.rng.random()
                if draw >= chance:
                    note('bf_intercept', mkey, 'Попытка перехвата в среде отбита уклонением',
                         domain=dname, interceptor=best, owner=mowner, captor=iowner,
                         chance=round(chance, 4), outcome='evaded')
                    continue
                ocfg = dcfg['outcomes']
                if ratio >= ocfg['rout_ratio']:
                    tier = 'rout'
                elif ratio >= ocfg['pushback_ratio']:
                    tier = 'pushback'
                elif ratio >= ocfg['stop_ratio']:
                    tier = 'stop'
                else:
                    tier = 'drain'
                loss_frac = ocfg[f'{tier}_loss']
                before_r = units.units[mkey].readiness
                new_pts = max(0, int(round(combat_points(before_r) * (1.0 - loss_frac))))
                units.units[mkey].readiness = combat_value(new_pts)
                moved_to = None
                if tier in ('stop', 'pushback', 'rout'):
                    units.stop(munit)
                    units.marches.pop(mkey, None)
                    units.battles.cancel(mkey)
                if tier in ('pushback', 'rout'):
                    dest = self._safe_neighbor_node(units.forms[mkey].node, mowner, munit)
                    if dest != units.forms[mkey].node:
                        moved_to = dest
                        units.forms[mkey] = replace(units.forms[mkey], node=dest)
                        note('unit_move', mkey, 'Принудительный отход после перехвата в среде',
                             node=dest, reason='intercept_pushback')
                if tier == 'rout' and ocfg['rout_troop_loss'] > 0:
                    form_now = units.forms[mkey]
                    head = sum(form_now.troops.values()) if form_now.troops else 0
                    n = min(head, int(round(head * ocfg['rout_troop_loss'])))
                    if n > 0:
                        lost, _ = sim.contacts.lose_people(mkey, n)
                        note('unit_casualties', mkey, 'Потери личного состава при разгроме перехватом',
                             node=units.forms[mkey].node, troop_losses=lost)
                note('bf_intercept', mkey, 'Перехват движения в среде', domain=dname, interceptor=best,
                     owner=mowner, captor=iowner, outcome=tier, chance=round(chance, 4),
                     readiness_before=before_r, readiness=units.units[mkey].readiness, moved_to=moved_to,
                     edge=edge_before)
                if self.transport and tier in ('stop', 'pushback', 'rout') and edge_before is not None:
                    is_water = (sim.naval is not None and edge_before in sim.naval.water) or dcfg['blockade']
                    if is_water:
                        self._apply_transport_loss(edge_before, iowner, mowner, 'intercept', note,
                                                   passenger_keys=passenger_keys)

            # Доменное преимущество снижает возможности врага совершать операции в среде
            if leader is not None and dcfg['supremacy_operation_loss'] > 0:
                op_loss_pts = combat_points(dcfg['supremacy_operation_loss'])
                changed = False
                for key, u in sorted(units.units.items()):
                    if (self.unit_domain(key) == dname and units.forms[key].owner != leader
                            and (u.target is not None or key in units.movement.moved) and u.readiness > 0):
                        u.readiness = combat_value(max(0, combat_points(u.readiness) - op_loss_pts))
                        changed = True
                if changed:
                    note('bf_supremacy_pressure', dname, 'Доменное преимущество затрудняет операции противника',
                         domain=dname, leader=leader, loss_share=dcfg['supremacy_operation_loss'])

    # --- Вспомогательные безопасные узлы и окружение ---

    def _safe_neighbor_node(self, node, side, unit=None):
        sim = self.sim
        best = None
        for ek, edge in sorted(sim.edges.items()):
            if node not in edge.nodes or ek in sim.closed or sim.road_hazard(ek) is not None:
                continue
            other = edge.nodes[1 - edge.nodes.index(node)]
            if sim.units.sieges.blockade(ek, side, live=True) is not None:
                continue
            if sim.units.entry_restricted(other, side):
                continue
            if unit is not None and sim.mobility is not None and unit.mobility == 'naval' and not (
                    sim.naval is None or ek in sim.naval.water):
                continue
            if best is None or other < best:
                best = other
        return best if best is not None else node

    def _no_retreat_path(self, side, node):
        sim = self.sim
        for ek, edge in sim.edges.items():
            if node not in edge.nodes or ek in sim.closed or sim.road_hazard(ek) is not None:
                continue
            other = edge.nodes[1 - edge.nodes.index(node)]
            if sim.units.sieges.blockade(ek, side, live=True) is not None:
                continue
            holder = self._holder(other)
            if holder in (None, side) or not self._is_hostile(holder, side):
                if not sim.units.entry_restricted(other, side):
                    return False
        return True

    def _withdraw_unit(self, key, dest_node, reason, note):
        units = self.sim.units
        u = units.units[key]
        form = units.forms[key]
        units.stop(u)
        units.marches.pop(key, None)
        units.battles.cancel(key)
        units.sieges.cancel(key, note)
        units.contacts.vacate(key, note)
        old_node = form.node
        loss = combat_points(self.combat['retreat_readiness_loss'])
        u.readiness = combat_value(max(0, combat_points(u.readiness) - loss))
        if old_node != dest_node:
            units.forms[key] = replace(form, node=dest_node)
            note('unit_move', key, 'Отряд отошёл из боя до разгрома', node=dest_node, reason=reason)
        return old_node

    # --- Пленные без нарушения TroopBalance и ресторов плена ---

    def _capture_partial(self, key, war_key, captor, count, note):
        sim = self.sim
        if count <= 0 or war_key not in sim.wars.rules or sim.wars.states[war_key].status != 'war':
            return 0
        units = sim.units
        prisoners = units.retreats.prisoners
        form = units.forms[key]
        if not form.troops:
            return 0
        taken, remaining = take_counts(form.troops, count)
        if not taken:
            return 0
        after = units.troops.with_counts(form, remaining)
        units.set_composition(key, after)
        prisoners.held.setdefault((war_key, form.owner), Counter()).update(taken)
        people = sum(taken.values())
        note('unit_taken_prisoner', key, 'Бойцы взяты в плен на этапе сражения',
             war=war_key, owner=form.owner, captor=captor, node=form.node, reason='battle_capture',
             troops=dict(taken), people=people, branches=units.troops.by_branch(taken))
        return people

    # --- 17.1 Многоэтапный бой ---

    def blocks_legacy_battle(self, node):
        if not self.combat['enabled'] or self.sim.units is None:
            return False
        for b in self.battles.values():
            if b['location_kind'] == 'node' and b['node'] == node:
                return True
        units = self.sim.units
        node_assaults = [k for k, a in units.battles.assaults.items() if a.target == node]
        if not node_assaults or self.sim.scales.is_tactical(node):
            return False
        present_owners = {units.forms[k].owner for k, form in units.forms.items()
                          if form.node == node and k in units.units}
        for k in node_assaults:
            present_owners.add(units.forms[k].owner)
        if len(present_owners) < 2:
            return False
        owners = sorted(present_owners)
        for i, a in enumerate(owners):
            for b in owners[i + 1:]:
                if self._is_hostile(a, b):
                    return True
        return False

    def _domain_units_at(self, side, location_kind, location, domain=None, active_only=True):
        units = self.sim.units
        result = []
        for key, form in units.forms.items():
            if key not in units.units or form.owner != side:
                continue
            u = units.units[key]
            if domain is not None and self.unit_domain(key) != domain:
                continue
            if location_kind == 'node' and form.node != location:
                continue
            if location_kind == 'edge' and u.edge != location:
                continue
            if active_only and (u.readiness <= 0 or key in units.retreats.active or (form.troops is not None and not form.troops)):
                continue
            result.append(key)
        return sorted(result)

    def _start_battle(self, side_a, side_b, location_kind, location, unit_lists, domain=None, tag='engage'):
        bid = f"battle:{location}:{side_a}:{side_b}"
        if bid in self.battles:
            for side in (side_a, side_b):
                have = set(self.battles[bid]['units'][side])
                merged = sorted(have | set(unit_lists.get(side, [])))
                self.battles[bid]['units'][side] = merged
            self._emit('bf_battle', bid, 'В действующий бой добавлены подошедшие формирования',
                       id=bid, row=self.battles[bid])
            return bid
        clean_lists = {side: sorted({u for u in unit_lists.get(side, []) if u in self.sim.units.units})
                       for side in (side_a, side_b)}
        if not clean_lists[side_a] or not clean_lists[side_b]:
            self.sim.note('bf_engage_refused', location, 'Нет боеспособных формирований для начала боя',
                          side_a=side_a, side_b=side_b, location_kind=location_kind)
            return None
        row = {
            'id': bid, 'location_kind': location_kind,
            'node': location if location_kind == 'node' else None,
            'edge': location if location_kind == 'edge' else None,
            'domain': domain, 'sides': [side_a, side_b], 'units': clean_lists,
            'stage': 0, 'started': self.sim.turn, 'tag': tag,
        }
        if location_kind == 'node':
            for u in list(clean_lists[side_a]) + list(clean_lists[side_b]):
                self.sim.units.battles.cancel(u)
            for k, a in list(self.sim.units.battles.assaults.items()):
                if a.target == location:
                    self.sim.units.battles.cancel(k)
        self._emit('bf_battle', bid, 'Начат многоэтапный бой', id=bid, row=row)
        return bid

    def _prune_battle_units(self, b):
        units = self.sim.units
        out = {}
        for side in b['sides']:
            keep = []
            for k in b['units'][side]:
                if k not in units.units:
                    continue
                form, u = units.forms[k], units.units[k]
                if form.owner != side:
                    continue
                if form.troops is not None and not form.troops:
                    continue
                if u.readiness <= 0 or k in units.retreats.active:
                    continue
                if b['location_kind'] == 'node' and (form.node != b['node'] or u.edge is not None):
                    continue
                if b['location_kind'] == 'edge' and u.edge != b['edge']:
                    continue
                keep.append(k)
            out[side] = sorted(set(keep))
        return out

    def _reserves_for_side(self, b, side, occupied):
        units = self.sim.units
        engaged_set = {u for keys in b['units'].values() for u in keys}
        pool = []
        for k, u in sorted(units.units.items()):
            if k in engaged_set or k in occupied or units.forms[k].owner != side:
                continue
            if u.readiness <= 0 or k in units.retreats.active or u.target is not None:
                continue
            if b['location_kind'] == 'node' and units.forms[k].node != b['node']:
                continue
            if b['location_kind'] == 'edge':
                continue
            pool.append(k)
        return pool

    def _side_base_points(self, b, side, active_units):
        units = self.sim.units
        pts = sum(combat_points(units.units[k].readiness) for k in active_units)
        if b['location_kind'] == 'node':
            holder = self._holder(b['node'])
            if holder == side:
                pos, _ = units.battles.position_bonus(b['node'], side, holder, active_units)
                pts += pos
        return max(1, pts)

    def _mods_for_side(self, side, unit_keys, node):
        turn = self.sim.turn
        pts = 0
        by_effect = {}
        for m in self.mods:
            if m['until'] < turn:
                continue
            hit = False
            if m['scope'] == 'side' and m['target_id'] == side:
                hit = True
            elif m['scope'] == 'unit' and m['target_id'] in unit_keys:
                hit = True
            elif m['scope'] == 'node' and node is not None and m['target_id'] == node and m.get('side') in (None, side):
                hit = True
            if hit:
                p = combat_points(m['value'])
                pts += p
                by_effect[m['effect']] = by_effect.get(m['effect'], 0) + p
        return pts, by_effect

    def _apply_orders_for_battle(self, b, occupied, note):
        if not self.orders_pending:
            return
        changed = False
        for order in list(self.orders_pending):
            bid_filter = order.get('battle')
            if bid_filter is not None and bid_filter != b['id']:
                continue
            if bid_filter is None and order.get('node') is not None and order['node'] != b['node']:
                continue
            side = order['side']
            if side not in b['sides']:
                continue
            if order['op'] in ('battle_reserve', 'commit_reserve'):
                reserves = self._reserves_for_side(b, side, occupied)
                if order.get('units'):
                    want = set(order['units'])
                    reserves = [r for r in reserves if r in want]
                limit = order.get('limit', len(reserves))
                chosen = reserves[:limit]
                if chosen:
                    merged = sorted(set(b['units'][side]) | set(chosen))
                    b['units'][side] = merged
                    occupied.update(chosen)
                    note('bf_reserve_committed', b['id'], 'Ввод резерва между этапами боя',
                         battle=b['id'], side=side, units=chosen, stage=b['stage'])
            elif order['op'] in ('battle_retreat', 'retreat_battle'):
                want = order.get('units') or list(b['units'][side])
                moved = []
                for k in sorted(want):
                    if k in b['units'][side] and k in self.sim.units.units:
                        dest = self._safe_neighbor_node(b['node'] or self.sim.units.forms[k].node, side,
                                                        self.sim.units.units[k])
                        self._withdraw_unit(k, dest, 'battle_retreat', note)
                        moved.append(k)
                b['units'][side] = [k for k in b['units'][side] if k not in moved]
                note('bf_withdraw', b['id'], 'Отход отрядов из боя по решению стороны',
                     battle=b['id'], side=side, units=moved, stage=b['stage'])
            self.orders_pending.remove(order)
            changed = True
        if changed:
            self._emit('bf_orders', 'orders', 'Обработаны решения сторон по боям', orders=self.orders_pending)

    def _loss_share(self, side_won, draw, own_eff, enemy_eff, stage_num, encircled):
        c = self.combat
        if draw:
            share = c['draw_loss_base'] * (1.0 + c['attrition_per_stage'] * (stage_num - 1))
        elif side_won:
            ratio = enemy_eff / max(1.0, own_eff)
            share = min(c['winner_loss_max'], max(c['winner_loss_min'],
                                                c['winner_loss_base'] * (ratio ** c['overmatch_exp'])))
        else:
            ratio = enemy_eff / max(1.0, own_eff)
            share = min(c['loser_loss_max'],
                        c['loser_loss_base'] * (ratio ** c['overmatch_exp'])
                        * (1.0 + c['attrition_per_stage'] * (stage_num - 1)))
        if not side_won and not draw and encircled:
            share += c['encircled_loss_bonus']
        return max(0.0, min(0.85, share))

    def _run_one_stage(self, b, occupied, note):
        sim = self.sim
        units = sim.units
        turn = sim.turn
        sides = b['sides']
        sa, sb = sides
        b['units'] = self._prune_battle_units(b)
        if not b['units'][sa] or not b['units'][sb]:
            return self._finish_empty_battle(b, note)

        if self.combat['auto_reserve'] and b['stage'] >= 1:
            for side in (sa, sb):
                other = sb if side == sa else sa
                own_p = self._side_base_points(b, side, b['units'][side])
                opp_p = self._side_base_points(b, other, b['units'][other])
                if own_p < self.combat['reserve_trigger_ratio'] * opp_p:
                    reserves = self._reserves_for_side(b, side, occupied)[:self.combat['auto_reserve_count']]
                    if reserves:
                        b['units'][side] = sorted(set(b['units'][side]) | set(reserves))
                        occupied.update(reserves)
                        note('bf_reserve_committed', b['id'], 'Автоматический ввод резерва по правилу сценария',
                             battle=b['id'], side=side, units=reserves, stage=b['stage'])

        active = b['units']
        base_a = self._side_base_points(b, sa, active[sa])
        base_b = self._side_base_points(b, sb, active[sb])
        mod_a_pts, mod_a_map = self._mods_for_side(sa, active[sa], b['node'])
        mod_b_pts, mod_b_map = self._mods_for_side(sb, active[sb], b['node'])
        eff = {sa: max(1, base_a + mod_a_pts), sb: max(1, base_b + mod_b_pts)}
        rolls, scores, winner = sim.contacts.roll(eff)
        eff_effects = {}
        for side, mp in ((sa, mod_a_map), (sb, mod_b_map)):
            if mp:
                eff_effects[side] = {k: combat_value(v) for k, v in sorted(mp.items())}
        note('battle_factors', b['node'] or b['edge'], 'Вклад факторов этапа боя',
             battle=b['id'], stage=b['stage'] + 1, sides={s: active[s] for s in sides},
             effects=eff_effects, totals={s: combat_value(eff[s]) for s in sides})

        stage_num = b['stage'] + 1
        b['stage'] = stage_num
        no_ret_sa = self._no_retreat_path(sa, b['node']) if b['location_kind'] == 'node' else False
        no_ret_sb = self._no_retreat_path(sb, b['node']) if b['location_kind'] == 'node' else False
        shares = {
            sa: self._loss_share(winner == sa, winner is None, eff[sa], eff[sb], stage_num, no_ret_sa),
            sb: self._loss_share(winner == sb, winner is None, eff[sb], eff[sa], stage_num, no_ret_sb),
        }
        troop_losses, combat_losses, branch_losses = {}, {}, {}
        r_loss = combat_points(self.combat['stage_readiness_loss'])
        for side in sides:
            for k in active[side]:
                form = units.forms[k]
                head = sum(form.troops.values()) if form.troops else 0
                n = min(head, int(round(head * shares[side])))
                if n > 0:
                    lost, clost = sim.contacts.lose_people(k, n)
                    troop_losses[k] = lost
                    combat_losses[k] = clost
                    branch_losses[k] = units.troops.by_branch(lost)
                u = units.units[k]
                u.readiness = combat_value(max(0, combat_points(u.readiness) - r_loss))
                if units.forms[k].troops is not None and not units.forms[k].troops:
                    units.stop(u)
                    units.battles.cancel(k)

        alive = {}
        for side in sides:
            alive[side] = sum(1 for k in active[side]
                              if units.forms[k].troops and sum(units.forms[k].troops.values()) > 0)
        loser = sb if winner == sa else sa if winner == sb else None
        w_eff = eff[winner] if winner is not None else 0
        l_eff = eff[loser] if loser is not None else 0
        routed = (loser is not None and l_eff < self.combat['rout_ratio'] * w_eff)
        decisive = (alive[sa] == 0 or alive[sb] == 0 or routed
                    or not self.combat['multi_turn'] or stage_num >= self.combat['max_stages'])

        prisoners_taken = {}
        war_key = sim.wars.between(sa, sb) if sim.wars.enabled else None
        if war_key is not None and sim.wars.states[war_key].status != 'war':
            war_key = None
        loser_no_ret = (no_ret_sa if loser == sa else no_ret_sb) if loser is not None else False
        if loser is not None and war_key is not None and (routed or loser_no_ret):
            p_share = self.combat['encircled_prisoner_share'] if loser_no_ret else self.combat['prisoner_share']
            captor = sa if loser == sb else sb
            for k in active[loser]:
                head_now = sum(units.forms[k].troops.values()) if units.forms[k].troops else 0
                pn = int(round(head_now * p_share)) if (routed or loser_no_ret) else 0
                if pn > 0:
                    got = self._capture_partial(k, war_key, captor, pn, note)
                    if got:
                        prisoners_taken[k] = got
            loser_open = not loser_no_ret
        else:
            loser_open = True

        note('battle_stage', b['id'], 'Завершён этап многоэтапного боя',
             battle=b['id'], stage=stage_num, node=b['node'], edge=b['edge'],
             sides={s: list(active[s]) for s in sides}, rolls=rolls, winner=winner,
             strength={s: combat_value(eff[s]) for s in sides}, scores=scores,
             troop_losses=troop_losses, combat_losses=combat_losses, branch_losses=branch_losses,
             losses_share={s: round(shares[s], 4) for s in sides}, prisoners=prisoners_taken,
             effects=eff_effects, continuing=not decisive)

        if not decisive:
            b['units'] = self._prune_battle_units(b)
            self._emit('bf_battle', b['id'], 'Сохранено состояние продолжающегося боя', id=b['id'], row=b)
            return False

        final_winner = winner
        if final_winner is None and alive[sa] != alive[sb]:
            final_winner = sa if alive[sa] > alive[sb] else sb
        b['units'] = self._prune_battle_units(b)
        if final_winner is not None and b['location_kind'] == 'node':
            loser_final = sb if final_winner == sa else sa
            for k in list(b['units'][loser_final]):
                dest = self._safe_neighbor_node(b['node'], loser_final, units.units[k])
                if dest != b['node']:
                    self._withdraw_unit(k, dest, 'battle_retreat_after', note)
            sim.contacts.claims.setdefault(b['node'], {})[OCCUPATION] = final_winner
        for side in sides:
            for k in b['units'][side]:
                units.battles.cancel(k)
        self._emit('bf_battle', b['id'], 'Многоэтапный бой завершён', id=b['id'], row=None)
        note('battle_over', b['id'], 'Итог многоэтапного боя',
             battle=b['id'], node=b['node'], edge=b['edge'], winner=final_winner, stages=stage_num,
             retreat_paths_open=loser_open)
        return True

    def _finish_empty_battle(self, b, note):
        sa, sb = b['sides']
        cur = self.battles.get(b['id'], b)
        cur_units = self._prune_battle_units(cur)
        winner = sa if cur_units[sa] else sb if cur_units[sb] else None
        if cur['location_kind'] == 'node' and winner is not None:
            self.sim.contacts.claims.setdefault(cur['node'], {})[OCCUPATION] = winner
        for side in cur['sides']:
            for k in cur_units[side]:
                self.sim.units.battles.cancel(k)
        self._emit('bf_battle', cur['id'], 'Бой завершён выбыванием стороны', id=cur['id'], row=None)
        note('battle_over', cur['id'], 'Бой завершён по составу участников',
             battle=cur['id'], node=cur['node'], edge=cur['edge'], winner=winner,
             stages=cur['stage'], retreat_paths_open=None)
        return True

    def _advance_battle(self, b, occupied, note):
        bid = b['id']
        sa, sb = b['sides']
        for _ in range(self.combat['stages_per_turn']):
            if bid not in self.battles:
                return
            cur = self.battles[bid]
            cur['units'] = self._prune_battle_units(cur)
            if not cur['units'][sa] or not cur['units'][sb]:
                self._finish_empty_battle(cur, note)
                return
            self._apply_orders_for_battle(cur, occupied, note)
            cur['units'] = self._prune_battle_units(cur)
            if not cur['units'][sa] or not cur['units'][sb]:
                self._finish_empty_battle(cur, note)
                return
            if self.combat['auto_retreat'] and cur['stage'] >= 1:
                for side in (sa, sb):
                    other = sb if side == sa else sa
                    own_p = self._side_base_points(cur, side, cur['units'][side])
                    opp_p = self._side_base_points(cur, other, cur['units'][other])
                    if own_p < self.combat['retreat_side_ratio'] * opp_p:
                        for k in list(cur['units'][side]):
                            dest = self._safe_neighbor_node(cur['node'] or self.sim.units.forms[k].node,
                                                            side, self.sim.units.units[k])
                            self._withdraw_unit(k, dest, 'battle_retreat', note)
                        note('bf_withdraw', bid, 'Сценарное правило отхода до разгрома при малом соотношении сил',
                             battle=bid, side=side, stage=cur['stage'])
                        cur['units'] = self._prune_battle_units(cur)
            if not cur['units'][sa] or not cur['units'][sb]:
                self._finish_empty_battle(cur, note)
                return
            done = self._run_one_stage(cur, occupied, note)
            if done:
                return
            self._emit('bf_battle', bid, 'Сохранено промежуточное состояние боя между этапами', id=bid, row=cur)

    # --- Производство новых формирований (17.3) ---

    def can_start_project(self, recipe_key, owner, node=None):
        sim = self.sim
        r = self.recipes.get(recipe_key)
        if r is None:
            return False, 'unknown_recipe'
        owner_final = owner or r['owner']
        node_final = node or r['node'] or (sim.stores[r['inputs'][0]['store']].node if r['inputs'] else None)
        if owner_final not in sim.council.resources or node_final not in sim.nodes:
            return False, 'parties_or_node'
        pool = sim.council.resources[owner_final]
        retained = sim.council.retained.get(owner_final, {})
        for res, amt in r['pool_cost'].items():
            if res not in pool or pool[res] - retained.get(res, 0) < amt:
                return False, 'pool_cost'
        for i in r['inputs']:
            st = sim.stores[i['store']]
            if st.grain - sim.trade.reserved_stock(i['store']) < i['amount']:
                return False, f"store:{i['store']}"
        if r['workers'] > 0 and sim.labor is not None:
            assigned = sim.labor.claim_workers(node_final, r['workers'], r['skill'])
            if sum(assigned.values()) == 0:
                return False, 'labor'
        return True, (owner_final, node_final, r)

    def start_project(self, recipe_key, owner=None, node=None):
        ok, info = self.can_start_project(recipe_key, owner, node)
        if not ok:
            self.sim.note('bf_project_refused', owner or '', 'Производство формирования отклонено до списания ресурсов',
                          recipe=recipe_key, reason=info)
            return None
        owner_f, node_f, r = info
        # Все проверки пройдены — списание один раз при старте проекта
        for res, amt in r['pool_cost'].items():
            sim_pool = self.sim.council.resources[owner_f]
            sim_pool[res] -= amt
            self.sim.council.net_production[res] = self.sim.council.net_production.get(res, 0) - amt
        for i in r['inputs']:
            self.sim.inventory.lose_inventory(i['store'], i['amount'])
        self.project_serial += 1
        pid = f"proj{self.project_serial}:{recipe_key}"
        row = {'id': pid, 'recipe': recipe_key, 'owner': owner_f, 'node': node_f,
               'remaining': r['duration'], 'duration': r['duration']}
        self.projects[pid] = row
        self._emit_projects()
        self.sim.note('bf_project_started', pid, 'Начат производственный цикл формирования',
                      project=pid, recipe=recipe_key, owner=owner_f, node=node_f, duration=r['duration'])
        return pid

    def _create_unit_from_project(self, row, r, note):
        sim = self.sim
        units = sim.units
        new_key = f"u_{row['id']}"
        if new_key in units.units:
            return None
        form = Formation(row['owner'], row['node'], 1, 'ordinary', 'produced', combat=None,
                         troops=dict(r['troops']))
        prepared = units.troops.prepare(new_key, form, saved=False)
        profile = r['unit_profile']
        upkeep = units.supply.upkeep(profile, prepared.troops) if profile in units.supply.rations_per_supply else 1
        unit_obj = Unit(role=r['role'], profile=profile, speed=1, reserve=r['reserve'], capacity=r['capacity'],
                        readiness=prepared.combat, upkeep=upkeep, routes=list(r['routes']), mobility=r['mobility'])
        units.units[new_key] = unit_obj
        units.forms[new_key] = prepared
        units.origin[new_key] = row['owner']
        units.declared_profiles[new_key] = profile
        units.set_composition(new_key, prepared)
        if r['domain'] is not None:
            self.domain_assign[new_key] = r['domain']
        sim.note('unit_produced', new_key, 'Создано новое формирование производством по рецепту',
                 owner=row['owner'], node=row['node'], troops=dict(prepared.troops), people=sum(prepared.troops.values()),
                 troop=sorted(prepared.troops)[0], unit_profile=profile, branch_limits=prepared.branch_limits,
                 recipe=row['recipe'], project=row['id'], mobility=r['mobility'], domain=r['domain'])
        return new_key

    def _advance_projects(self, note):
        if not self.projects:
            return
        projects = dict(self.projects)
        for pid in sorted(list(self.projects)):
            row = dict(projects[pid])
            r = self.recipes[row['recipe']]
            step = 1.0
            if r['workers'] > 0 and self.sim.labor is not None:
                assigned_d = self.sim.labor.claim_workers(row['node'], r['workers'], r['skill'])
                assigned = sum(assigned_d.values())
                if assigned == 0:
                    note('bf_project_stalled', pid, 'Производство приостановлено из-за нехватки работников',
                         project=pid, reason='labor')
                    continue
                step = self.sim.labor.labor_factor(assigned, r['workers'])
            row['remaining'] = round(max(0.0, row['remaining'] - step), 6)
            if row['remaining'] <= 1e-9:
                created = self._create_unit_from_project(row, r, note)
                projects.pop(pid, None)
                note('bf_project_done', pid, 'Производство формирования завершено',
                     project=pid, recipe=row['recipe'], unit=created)
            else:
                projects[pid] = row
        self.projects = projects
        self._emit_projects()

    # --- Очередь намерений эффектов (17.5) ---

    def enqueue_effect(self, effect_key, actor, target, stage, source=None, due_turn=None):
        if effect_key not in self.q_effects or stage not in STAGES:
            self.sim.note('bf_effect_blocked', effect_key, 'Некорректный эффект или стадия очереди намерений',
                          effect=effect_key, actor=actor, target=target, reason='bad_effect_or_stage', stage=stage)
            return None
        self.queue_serial += 1
        uid = f"q{self.queue_serial}"
        intent = {'uid': uid, 'effect': effect_key, 'actor': actor, 'target': target,
                  'stage': stage, 'due_turn': due_turn if due_turn is not None else self.sim.turn,
                  'source': source or effect_key}
        self.queue.append(intent)
        self._emit_queue_state()
        return uid

    def _q_target_id_for_mod(self, intent):
        t = intent['target']
        if t is None:
            return None
        if t in self.sim.council.resources:
            return 'side', t
        if self.sim.units is not None and t in self.sim.units.forms:
            return 'unit', t
        if t in self.sim.nodes:
            return 'node', t
        return None

    def _validate_q_intent(self, intent, turn):
        sim = self.sim
        ek = intent['effect']
        edef = self.q_effects[ek]
        actor, target = intent['actor'], intent['target']
        if actor not in sim.council.resources:
            return 'unknown_actor'
        tk = edef['target']
        if (tk == 'unit' and (target not in sim.units.forms)) or (tk == 'side' and target not in sim.council.resources) \
                or (tk == 'node' and target not in sim.nodes) or (tk is None and target is not None):
            return 'bad_target'
        cd_key = f'{actor}/{ek}'
        last = self.q_cooldown.get(cd_key)
        if last is not None and turn - last < edef['cooldown']:
            return 'cooldown'
        dkey = f"{target}|{intent.get('source') or ek}"
        if self.applied_last.get(dkey) == turn:
            return 'duplicate_target_source'
        for m in edef['modifiers']:
            if self.stacking.get(m['kind'], 'sum') == 'none':
                scope = self._q_target_id_for_mod(intent)
                if scope is None:
                    return 'bad_modifier_target'
                if any(mod['kind'] == m['kind'] and mod['target_id'] == target and mod['until'] >= turn for mod in self.mods):
                    return 'modifier_conflict'
        pool = sim.council.resources[actor]
        retained = sim.council.retained.get(actor, {})
        for res, amt in edef['cost'].items():
            if res not in pool or pool[res] - retained.get(res, 0) < amt:
                return f'cost:{res}'
        deltas = {}
        for pr in edef['primitives']:
            op = pr['op']
            if op == 'unit_readiness' and target not in sim.units.units:
                return 'unit_missing'
            if op == 'actor_resource':
                recip = actor if pr.get('who', 'caster') == 'caster' else target
                if recip not in sim.council.resources or pr['resource'] not in sim.council.resources[recip]:
                    return 'actor_resource_pool'
                pk = (recip, pr['resource'])
                tot = deltas.get(pk, 0) + pr['delta']
                if sim.council.resources[recip][pr['resource']] + tot < 0:
                    return f'actor_resource_short:{pr["resource"]}'
                deltas[pk] = tot
        return None

    def _apply_q_primitives(self, intent, note):
        sim = self.sim
        edef = self.q_effects[intent['effect']]
        out = []
        for pr in edef['primitives']:
            op = pr['op']
            if op == 'unit_readiness':
                u = sim.units.units[intent['target']]
                form = sim.units.forms[intent['target']]
                before = u.readiness
                pts = max(0, min(combat_points(form.combat), combat_points(before) + combat_points(pr['delta'])))
                u.readiness = combat_value(pts)
                out.append({'op': op, 'before': before, 'readiness': u.readiness})
            elif op == 'actor_resource':
                recip = intent['actor'] if pr.get('who', 'caster') == 'caster' else intent['target']
                pool = sim.council.resources[recip]
                pool[pr['resource']] += pr['delta']
                sim.council.net_production[pr['resource']] = sim.council.net_production.get(pr['resource'], 0) + pr['delta']
                out.append({'op': op, 'actor': recip, 'resource': pr['resource'], 'delta': pr['delta']})
            elif op == 'store_loss':
                lost = sim.inventory.lose_inventory(pr['store'], pr['amount'])
                out.append({'op': op, 'store': pr['store'], 'amount': lost})
            elif op == 'close_edge':
                edge = pr['edge']
                until = self.sim.turn + pr['duration'] - 1
                sim.closed.add(edge)
                self.queue_closures[edge] = max(self.queue_closures.get(edge, 0), until)
                out.append({'op': op, 'edge': edge, 'until': self.queue_closures[edge]})
            elif op == 'open_edge':
                edge = pr['edge']
                sim.closed.discard(edge)
                self.queue_closures.pop(edge, None)
                out.append({'op': op, 'edge': edge})
        return out

    def _apply_q_modifiers(self, intent, turn):
        edef = self.q_effects[intent['effect']]
        if not edef['modifiers']:
            return
        scope = self._q_target_id_for_mod(intent)
        if scope is None:
            return
        scope_kind, target_id = scope
        mods = [m for m in self.mods if m['until'] >= turn]
        side_hint = intent['target'] if scope_kind == 'side' else None
        for i, m in enumerate(edef['modifiers']):
            mode = self.stacking.get(m['kind'], 'sum')
            existing = [x for x in mods if x['kind'] == m['kind'] and x['target_id'] == target_id]
            if mode == 'none' and existing:
                continue
            if mode == 'max' and existing:
                best = max(existing, key=lambda x: (abs(x['value']), x['uid']))
                if abs(m['value']) <= abs(best['value']):
                    continue
                mods = [x for x in mods if not (x['kind'] == m['kind'] and x['target_id'] == target_id)]
            elif mode == 'replace' and existing:
                mods = [x for x in mods if not (x['kind'] == m['kind'] and x['target_id'] == target_id)]
            mods.append({
                'uid': f"{intent['uid']}.{i}", 'effect': intent['effect'], 'kind': m['kind'],
                'value': m['value'], 'scope': scope_kind, 'target_id': target_id, 'side': side_hint,
                'until': turn + m['duration'] - 1,
            })
        self.mods = sorted(mods, key=lambda x: x['uid'])

    def _resolve_stage(self, stage, turn, note):
        due = [q for q in self.queue if q['stage'] == stage and q['due_turn'] <= turn]
        if not due:
            return
        due_ids = {q['uid'] for q in due}
        processed = []
        for intent in sorted(due, key=lambda q: q['uid']):
            reason = self._validate_q_intent(intent, turn)
            if reason is not None:
                note('bf_effect_blocked', intent['effect'], 'Намерение эффекта отклонено без списания ресурсов',
                     effect=intent['effect'], actor=intent['actor'], target=intent['target'],
                     reason=reason, stage=stage, uid=intent['uid'])
                continue
            edef = self.q_effects[intent['effect']]
            for res, amt in edef['cost'].items():
                pool = self.sim.council.resources[intent['actor']]
                pool[res] -= amt
                self.sim.council.net_production[res] = self.sim.council.net_production.get(res, 0) - amt
            prims_out = self._apply_q_primitives(intent, note)
            self._apply_q_modifiers(intent, turn)
            self.q_cooldown[f"{intent['actor']}/{intent['effect']}"] = turn
            dkey = f"{intent['target']}|{intent.get('source') or intent['effect']}"
            self.applied_last[dkey] = turn
            processed.append(intent['uid'])
            note('bf_effect_executed', intent['effect'], 'Намерение эффекта исполнено на стадии хода',
                 effect=intent['effect'], actor=intent['actor'], target=intent['target'], stage=stage,
                 uid=intent['uid'], primitives=prims_out, modifiers=edef['modifiers'])
        self.queue = [q for q in self.queue if q['uid'] not in due_ids]
        self.mods = [m for m in self.mods if m['until'] >= turn]
        self._emit_mods()
        self._emit_queue_state()

    def legacy_battle_modifiers(self, sides, node):
        out = {}
        for side, keys in sides.items():
            _, by_eff = self._mods_for_side(side, keys, node)
            if by_eff:
                out[side] = {f"effect:{k}": v for k, v in sorted(by_eff.items())}
        return out

    # --- Ход ---

    def begin_turn(self, turn, note):
        self._in_begin = True
        try:
            # Снятие истёкших закрытий ребер от очереди и истёкших модификаторов
            expired_closures = [e for e, until in self.queue_closures.items() if until < turn]
            if expired_closures:
                closures = dict(self.queue_closures)
                for e in expired_closures:
                    closures.pop(e, None)
                    if self.sim.effects is None or e not in self.sim.effects.effect_closures:
                        self.sim.closed.discard(e)
                    note('effect_expired', e, 'Истёк срок закрытия пути от эффекта очереди', edge=e, until=turn)
                self.queue_closures = closures
                self._emit_queue_state('queue_closures')
            active_mods = [m for m in self.mods if m['until'] >= turn]
            if len(active_mods) != len(self.mods):
                self.mods = active_mods
                self._emit_mods()
            self._track_bases()
            # Намерения расписания попадают в очередь до стадии pre_move
            for it in self.q_intents:
                if it['turn'] == turn:
                    self.enqueue_effect(it['effect'], it['actor'], it.get('target'), it['stage'],
                                        source=it.get('source'), due_turn=turn)
            self._resolve_stage('pre_move', turn, note)
            self._ferry_wear_tick()
            for cmd in self.commands:
                if cmd['turn'] == turn and cmd.get('phase', 'begin') == 'begin':
                    self.run_command(cmd)
            for ps in self.produce_schedule:
                if ps.get('turn') == turn:
                    self.start_project(ps['recipe'], ps.get('owner'), ps.get('node'))
        finally:
            self._in_begin = False

    def after_movement(self, note):
        if self.transport.get('ferry_wear_per_crossing', 0) > 0 and self.sim.naval is not None:
            deltas = {}
            for key, unit in sorted(self.sim.units.units.items()):
                if unit.mobility == 'naval' and unit.edge in self.sim.naval.water and key in self.sim.naval.ferry:
                    deltas[key] = self.transport['ferry_wear_per_crossing']
            if deltas:
                wear = dict(self.ferry_wear)
                for k, dv in deltas.items():
                    wear[k] = min(1.0, round(wear.get(k, 0.0) + dv, 4))
                self._emit('bf_ferry', 'ferry', 'Износ паромов от переправы по водному ребру', wear=wear)
        self._run_domain_intercepts(note)

    def after_contacts(self, turn, note):
        for cmd in self.commands:
            if cmd['turn'] == turn and cmd.get('phase') == 'after_move':
                self.run_command(cmd)
        # Сценарные встречи доменов/узлов
        newly_done = False
        done_set = set(self.engagements_done)
        for idx, eg in enumerate(self.engagements):
            ekey = f"eng{idx}:{eg['turn']}"
            if eg['turn'] != turn or ekey in done_set:
                continue
            lk = 'node' if 'node' in eg else 'edge'
            loc = eg.get('node') or eg.get('edge')
            domain = eg.get('domain')
            ul = {
                eg['side_a']: (list(eg['units_a']) if eg.get('units_a') is not None
                               else self._domain_units_at(eg['side_a'], lk, loc, domain=domain)),
                eg['side_b']: (list(eg['units_b']) if eg.get('units_b') is not None
                               else self._domain_units_at(eg['side_b'], lk, loc, domain=domain)),
            }
            self._start_battle(eg['side_a'], eg['side_b'], lk, loc, ul, domain=domain, tag=ekey)
            done_set.add(ekey)
            newly_done = True
        if newly_done:
            self._emit('bf_eng_done', 'engagements', 'Отмечены начатые сценарные встречи', done=sorted(done_set))

        # Автоматическое обнаружение осадных штурмов при включённом многоэтапном бое
        if self.combat['enabled']:
            assaults = self.sim.units.battles.assaults
            targets = sorted({a.target for a in assaults.values()})
            for node in targets:
                if any(b['location_kind'] == 'node' and b['node'] == node for b in self.battles.values()):
                    continue
                if self.sim.scales.is_tactical(node):
                    continue
                # Найдём пару враждующих владельцев среди присутствующих и штурмующих
                cand_owners = sorted({self.sim.units.forms[k].owner for k, form in self.sim.units.forms.items()
                                      if form.node == node and k in self.sim.units.units} |
                                     {self.sim.units.forms[k].owner for k, a in assaults.items() if a.target == node})
                started = False
                for sa in cand_owners:
                    if started:
                        break
                    attackers = sorted({k for k, a in assaults.items() if a.target == node
                                        and self.sim.units.forms[k].owner == sa
                                        and self.sim.units.forms[k].node == node
                                        and self.sim.units.units[k].readiness > 0
                                        and k not in self.sim.units.retreats.active})
                    if not attackers:
                        continue
                    for sb in cand_owners:
                        if sb == sa or not self._is_hostile(sa, sb):
                            continue
                        holders = self._holder(node)
                        if holders is not None and holders != sb and holders != sa:
                            continue
                        defenders = self._domain_units_at(sb, 'node', node)
                        if defenders:
                            self._start_battle(sa, sb, 'node', node, {sa: attackers, sb: defenders}, tag='assault')
                            started = True
                            break

        # Авто-битвы доменов (например флоты на одном водном ребре)
        for dname, dcfg in sorted(self.domains.items()):
            if not dcfg['auto_battle']:
                continue
            edges_seen = sorted({u.edge for k, u in self.sim.units.units.items()
                                if u.edge is not None and self.unit_domain(k) == dname})
            for ek in edges_seen:
                by_owner = {}
                for k, u in sorted(self.sim.units.units.items()):
                    if u.edge == ek and self.unit_domain(k) == dname and self._covers_edge(k, ek):
                        by_owner.setdefault(self.sim.units.forms[k].owner, []).append(k)
                owners = sorted(by_owner)
                for i, sa in enumerate(owners):
                    for sb in owners[i + 1:]:
                        if self._is_hostile(sa, sb) and not any(
                                b['location_kind'] == 'edge' and b['edge'] == ek
                                and set(b['sides']) == {sa, sb} for b in self.battles.values()):
                            self._start_battle(sa, sb, 'edge', ek, {sa: by_owner[sa], sb: by_owner[sb]},
                                               domain=dname, tag='auto_domain')

        self._resolve_stage('pre_battle', turn, note)
        occupied = set()
        for bid in sorted(list(self.battles.keys())):
            if bid in self.battles:
                self._advance_battle(self.battles[bid], occupied, note)

        self._advance_projects(note)
        self._tick_repairs(note)
        self._resolve_stage('post_battle', turn, note)
        self.mods = [m for m in self.mods if m['until'] >= turn]

    def run_command(self, cmd):
        op = cmd['op']
        if op == 'queue_effect':
            stage = cmd.get('stage', 'pre_battle')
            due = cmd.get('due_turn')
            if due is None and stage == 'pre_move' and not self._in_begin:
                due = self.sim.turn + 1
            uid = self.enqueue_effect(cmd['effect'], cmd['actor'], cmd.get('target'), stage,
                                      source=cmd.get('source'), due_turn=due)
            return uid is not None
        if op == 'produce_unit':
            return self.start_project(cmd['recipe'], cmd.get('owner'), cmd.get('node')) is not None
        if op in ('commit_reserve', 'battle_reserve', 'battle_retreat'):
            row = {k: v for k, v in cmd.items() if k not in ('turn',)}
            row['op'] = 'battle_reserve' if op in ('commit_reserve', 'battle_reserve') else 'battle_retreat'
            if row.get('side') is None or (row.get('battle') is None and row.get('node') is None):
                self.sim.note('bf_order_refused', row.get('side', ''), 'Приказ резерва/отхода без указания боя или узла',
                              reason='missing_battle_or_node')
                return False
            self.orders_pending.append(row)
            self._emit('bf_orders', 'orders', 'Добавлено решение стороны для этапа боя', orders=self.orders_pending)
            return True
        if op == 'cargo_strike':
            node = cmd.get('node')
            captor, victim = cmd.get('captor'), cmd.get('victim')
            if node not in self.sim.nodes or captor not in self.sim.council.resources or victim not in self.sim.council.resources:
                self.sim.note('bf_transport_refused', node or '', 'Некорректные параметры удара по грузу',
                              reason='bad_args')
                return False
            tcfg = self.transport
            rows = []
            for sk, st in sorted(self.sim.stores.items()):
                if st.node != node or st.owner != victim:
                    continue
                if cmd.get('resource') is not None and st.resource != cmd['resource']:
                    continue
                avail = st.grain - self.sim.trade.reserved_stock(sk)
                take = min(avail, int(round(avail * tcfg['cargo_loss_share'])))
                if take <= 0:
                    continue
                to_cap = int(take * tcfg['cargo_capture_share'])
                dst_key = next((dk for dk, d in sorted(self.sim.stores.items())
                                if dk != sk and d.owner == captor and d.resource == st.resource), None)
                if dst_key is None:
                    to_cap = 0
                lost = take - to_cap
                st.grain -= take
                if to_cap > 0:
                    self.sim.stores[dst_key].grain += to_cap
                if lost > 0:
                    self.sim.inventory.extra_destroyed[st.resource] = (
                        self.sim.inventory.extra_destroyed.get(st.resource, 0) + lost)
                rows.append({'store': sk, 'resource': st.resource, 'take': take, 'lost': lost,
                             'to_captor': to_cap, 'dst': dst_key})
            self.sim.note('bf_store_cargo', node, 'Потеря и передача каптору части груза складов',
                          captor=captor, victim=victim, rows=rows)
            return True
        if op == 'transport_strike':
            # Явное сценарное испытание/приказ потери перевозчика и груза на ребре
            edge_key = cmd.get('edge')
            captor = cmd.get('captor')
            victim = cmd.get('victim')
            if edge_key not in self.sim.edges or captor not in self.sim.council.resources or victim not in self.sim.council.resources:
                self.sim.note('bf_transport_refused', edge_key or '', 'Некорректные параметры удара по перевозке',
                              reason='bad_args')
                return False
            self._apply_transport_loss(edge_key, captor, victim, cmd.get('reason', 'convoy_intercept'), self.sim.note)
            return True
        raise ValueError(f'warfare: неизвестная команда {op}')

    def apply_action(self, actor, action):
        cmd = deepcopy(self.action_map.get(action.id, {}))
        if not cmd:
            self.sim.note('bf_action_refused', actor, 'Нет команды action_map для действия warfare',
                          reason='no_action_map', action_id=action.id)
            return False
        cmd.setdefault('actor', actor)
        cmd.setdefault('owner', actor)
        before = len(self.sim.current)
        ok = self.run_command(cmd)
        refused = ok is False or any(e['kind'] in ('bf_project_refused', 'bf_effect_blocked', 'bf_order_refused',
                                                  'bf_transport_refused', 'bf_engage_refused')
                                     for e in self.sim.current[before:])
        if refused:
            self.sim.note('bf_action_refused', actor, 'Действие warfare отклонено', action_id=action.id, reason='refused')
            return False
        return True

    def run_command_public(self, cmd):
        return self.run_command(cmd)

    # --- Видимость и снимок ---

    def visible(self, actor):
        battles = {}
        for bid, b in sorted(self.battles.items()):
            if actor not in b['sides']:
                continue
            other = b['sides'][1] if b['sides'][0] == actor else b['sides'][0]
            battles[bid] = {
                'node': b['node'], 'edge': b['edge'], 'stage': b['stage'], 'domain': b['domain'],
                'own_units': sorted(b['units'][actor]), 'enemy_units_count': len(b['units'][other]),
            }
        projects = {pid: {'recipe': r['recipe'], 'node': r['node'], 'remaining': r['remaining'],
                          'duration': r['duration']}
                    for pid, r in sorted(self.projects.items()) if r['owner'] == actor}
        own_mods = []
        for m in self.mods:
            tid = m['target_id']
            if (m['side'] == actor or tid == actor
                    or (m['scope'] == 'unit' and tid in self.sim.units.forms and self.sim.units.forms[tid].owner == actor)):
                own_mods.append({'kind': m['kind'], 'value': m['value'], 'effect': m['effect'], 'until': m['until']})
        sec = {'battles': battles, 'projects': projects, 'modifiers': own_mods[-20:]}
        while len(json.dumps(sec, ensure_ascii=False).encode('utf-8')) > self.context_bytes and sec['modifiers']:
            sec['modifiers'].pop(0)
        return sec

    def summary(self):
        return {
            'battles': deepcopy(self.battles),
            'projects': deepcopy(self.projects),
            'mods': deepcopy(self.mods),
            'queue': deepcopy(self.queue),
            'ferry_wear': dict(self.ferry_wear),
            'bases': deepcopy(self.base_ctrl),
            'supremacy': {d: self._domain_supremacy(d) for d in sorted(self.domains)},
        }

    def _state_dict(self):
        battles = {}
        for bid, b in sorted(self.battles.items()):
            row = deepcopy(b)
            row['units'] = {s: sorted(row['units'][s]) for s in sorted(row['units'])}
            battles[bid] = row
        projects = {pid: deepcopy(self.projects[pid]) for pid in sorted(self.projects)}
        return {
            'battles': battles,
            'mods': sorted(deepcopy(self.mods), key=lambda m: m['uid']),
            'queue': deepcopy(self.queue),
            'queue_serial': self.queue_serial,
            'applied_last': {k: self.applied_last[k] for k in sorted(self.applied_last)},
            'q_cooldown': {k: self.q_cooldown[k] for k in sorted(self.q_cooldown)},
            'queue_closures': {k: self.queue_closures[k] for k in sorted(self.queue_closures)},
            'orders_pending': deepcopy(self.orders_pending),
            'projects': projects,
            'project_serial': self.project_serial,
            'domain_assign': {k: self.domain_assign[k] for k in sorted(self.domain_assign)},
            'ferry_wear': {k: self.ferry_wear[k] for k in sorted(self.ferry_wear)},
            'base_ctrl': {k: self.base_ctrl[k] for k in sorted(self.base_ctrl)},
            'engagements_done': sorted(self.engagements_done),
        }

    def snapshot(self):
        return self._state_dict()

    def _validate_entry(self, e):
        k = e['kind']
        if k == 'bf_battle':
            require(isinstance(e.get('id'), str) and (e.get('row') is None or isinstance(e.get('row'), dict)),
                    'Неверное событие bf_battle')
        elif k == 'bf_mods':
            require(isinstance(e.get('mods'), list), 'Неверное событие bf_mods')
        elif k == 'bf_queue':
            require(isinstance(e.get('queue'), list) and integer(e.get('serial'))
                    and isinstance(e.get('applied_last'), dict) and isinstance(e.get('cooldowns'), dict)
                    and isinstance(e.get('closures'), dict), 'Неверное событие bf_queue')
        elif k == 'bf_orders':
            require(isinstance(e.get('orders'), list), 'Неверное событие bf_orders')
        elif k == 'bf_projects':
            require(isinstance(e.get('projects'), dict) and integer(e.get('serial'))
                    and isinstance(e.get('domains'), dict), 'Неверное событие bf_projects')
        elif k == 'bf_ferry':
            require(isinstance(e.get('wear'), dict), 'Неверное событие bf_ferry')
        elif k == 'bf_bases':
            require(isinstance(e.get('bases'), dict), 'Неверное событие bf_bases')
        elif k == 'bf_eng_done':
            require(isinstance(e.get('done'), list), 'Неверное событие bf_eng_done')

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == set(self._state_dict().keys()),
                'Некорректный снимок warfare')
        self._reset_state()
        units = self.sim.units
        for record in journal:
            for e in record['entries']:
                if e['kind'] in WF_EVENTS:
                    self._validate_entry(e)
                    self._apply_event(e)
        for e in planning:
            if e['kind'] in WF_EVENTS:
                self._validate_entry(e)
                self._apply_event(e)
        # Произведённые отряды уже загружены в сценарий не будут: добавляем их профили в declared_profiles до units.restore
        for record in journal:
            for e in record['entries']:
                if e['kind'] == 'unit_produced':
                    key = e.get('subject')
                    require(isinstance(key, str) and isinstance(e.get('unit_profile'), str)
                            and isinstance(e.get('owner'), str) and isinstance(e.get('troops'), dict),
                            'Некорректное событие unit_produced в журнале')
                    units.declared_profiles[key] = e['unit_profile']
                    units.origin[key] = e['owner']
        require(self._state_dict() == state, 'Сохранённое состояние warfare расходится с журналом событий')
