"""Динамика войны, цели, мирные требования, передача суверенитета и обязательства (этап 15).

Правила задаются только параметрами сценария `war_dynamics` и шаблонами `diplomatic_templates`.
Внутреннее состояние модуля ведётся событиями `WD_EVENTS` и восстанавливается реплеем журнала.
"""

from collections import Counter, deque
from copy import deepcopy
import json
from dataclasses import replace

from world_simulation.core.model import integer, require
from world_simulation.forces.battles import OCCUPATION
from world_simulation.forces.prisoners import take_counts
from world_simulation.politics.wars import WarEvent

DEMAND_CLASSES = frozenset({
    'white_peace', 'return_captured', 'territory_swap', 'control_transfer', 'sovereignty_transfer',
    'reparations', 'tribute', 'prisoner_exchange', 'zone_limit', 'partial_capitulation',
    'full_capitulation',
})
DEFAULT_WEIGHTS = {'goals': 25.0, 'territory': 25.0, 'losses': 20.0, 'economy': 20.0, 'support': 10.0}
DEFAULT_BANDS = [
    {'min_leverage': 30.0, 'label': 'strong', 'accept_min_score': 8.0,
     'demands': sorted(DEMAND_CLASSES)},
    {'min_leverage': 0.0, 'label': 'balanced', 'accept_min_score': -8.0,
     'demands': ['white_peace', 'return_captured', 'territory_swap', 'control_transfer',
                 'reparations', 'prisoner_exchange', 'zone_limit', 'partial_capitulation']},
    {'min_leverage': -100000.0, 'label': 'weakened', 'accept_min_score': -60.0,
     'demands': ['white_peace', 'return_captured', 'prisoner_exchange']},
]
DEFAULT_PEACE = {
    'node_value': 12.0, 'control_value': 4.0, 'money_value': 0.4, 'zone_penalty': 12.0,
    'cap_partial_penalty': 25.0, 'cap_full_penalty': 70.0, 'white_peace_bonus': 6.0,
    'auto_respond_sides': [],
}
DEFAULT_ENFORCEMENT = {
    'grace_turns': 1, 'fine': 15, 'missing_fine_rate': 0.0, 'trust_hit': 12.0,
    'reliability_hit': 10.0, 'prestige_hit': 6.0, 'guarantors': {}, 'guarantors_field': 'guarantors',
    'war_right': True, 'war_right_turns': 6, 'auto_war': False, 'auto_cure': False,
    'zone_field': 'zone_nodes', 'restricted_field': 'restricted_side', 'protected_field': 'protected_side',
    'victim': None, 'restricted_side': None, 'allowed_nodes': None,
}

WD_EVENTS = frozenset({
    'wd_metrics', 'wd_leverage', 'wd_goal', 'wd_activated', 'wd_episode', 'wd_zone_active',
    'wd_war_right', 'wd_capitulation', 'wd_inst_queue', 'wd_inst_applied',
})

SPECIAL_FIELDS = frozenset({
    'transfer_nodes', 'control_nodes', 'zone_nodes', 'exit_org', 'capitulation_by', 'prisoner_count',
})


def clamp(v, lo=-1.0, hi=1.0):
    return max(lo, min(hi, v))


def node_holder(sim, node):
    if sim.units is not None:
        return sim.units.node_holder(node)
    if sim.contacts is not None:
        return sim.contacts.node_holder(node)
    return sim.map['places'][node].get('owner') if sim.map is not None else None


class WarDynamics:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'leverage', 'bands', 'peace', 'demand_templates', 'goals', 'enforcement',
            'capitulation', 'negotiation', 'commands', 'context_bytes', 'action_map',
        }, 'war_dynamics: неизвестные поля блока')
        require(isinstance(data.get('action_map', {}), dict)
                and all(isinstance(v, dict) for v in data.get('action_map', {}).values()),
                'war_dynamics.action_map: объект команд')
        require(sim.council is not None and sim.wars.enabled and sim.diplomacy is not None,
                'war_dynamics требует акторов council, wars и diplomacy')
        self.actors = sorted(sim.council.resources)
        self.context_bytes = data.get('context_bytes', 3200)
        require(integer(self.context_bytes, 400), 'war_dynamics.context_bytes: целое >= 400')

        lev = data.get('leverage', {})
        require(isinstance(lev, dict) and set(lev) <= {'key_nodes', 'key_nodes_by_side', 'weights'},
                'war_dynamics.leverage: неверные поля')
        self.key_nodes = list(lev.get('key_nodes', []))
        self.key_nodes_by_side = {k: list(v) for k, v in lev.get('key_nodes_by_side', {}).items()}
        for node in self.key_nodes + [n for row in self.key_nodes_by_side.values() for n in row]:
            require(node in sim.nodes, f'war_dynamics.leverage: неизвестный узел {node}')
        w_in = lev.get('weights', {})
        require(isinstance(w_in, dict) and set(w_in) <= set(DEFAULT_WEIGHTS),
                'war_dynamics.leverage.weights: неверные компоненты')
        self.weights = {**DEFAULT_WEIGHTS, **{k: float(v) for k, v in w_in.items()}}
        require(all(type(v) in (int, float) and v >= 0 for v in self.weights.values()),
                'war_dynamics.leverage.weights: неотрицательные числа')

        raw_bands = data.get('bands', DEFAULT_BANDS)
        require(isinstance(raw_bands, list) and raw_bands, 'war_dynamics.bands: непустой список')
        self.bands = []
        for row in raw_bands:
            require(isinstance(row, dict) and set(row) <= {'min_leverage', 'label', 'accept_min_score', 'demands'}
                    and type(row.get('min_leverage')) in (int, float)
                    and type(row.get('accept_min_score')) in (int, float)
                    and isinstance(row.get('demands'), list)
                    and all(d in DEMAND_CLASSES for d in row['demands']),
                    'war_dynamics.bands: неверная строка диапазона')
            label = row.get('label', f"band_{row['min_leverage']}")
            require(isinstance(label, str) and label, 'war_dynamics.bands: label строка')
            self.bands.append({
                'min_leverage': float(row['min_leverage']), 'label': label,
                'accept_min_score': float(row['accept_min_score']),
                'demands': sorted(set(row['demands'])),
            })
        self.bands.sort(key=lambda b: -b['min_leverage'])

        peace = data.get('peace', {})
        require(isinstance(peace, dict) and set(peace) <= set(DEFAULT_PEACE),
                'war_dynamics.peace: неизвестные поля')
        self.peace = {**DEFAULT_PEACE, **peace}
        for k in ('node_value', 'control_value', 'money_value', 'zone_penalty',
                  'cap_partial_penalty', 'cap_full_penalty'):
            require(type(self.peace[k]) in (int, float) and self.peace[k] >= 0, f'war_dynamics.peace.{k}: >= 0')
        require(type(self.peace['white_peace_bonus']) in (int, float)
                and isinstance(self.peace['auto_respond_sides'], list)
                and all(a in self.actors for a in self.peace['auto_respond_sides']),
                'war_dynamics.peace: неверный auto_respond_sides или bonus')

        dt = data.get('demand_templates', {})
        require(isinstance(dt, dict) and all(k in sim.diplomacy.templates for k in dt),
                'war_dynamics.demand_templates: неизвестный шаблон')
        self.demand_templates = {}
        for tkey, row in dt.items():
            require(isinstance(row, dict) and set(row) <= {'kind_field', 'capitulation_party_field'},
                    f'demand_templates.{tkey}: неверные поля')
            kf = row.get('kind_field', 'term_kind')
            require(isinstance(kf, str), f'demand_templates.{tkey}.kind_field: строка')
            cpf = row.get('capitulation_party_field', 'capitulation_by')
            self.demand_templates[tkey] = {'kind_field': kf, 'capitulation_party_field': cpf}
        self.tracked_templates = set(self.demand_templates)
        for tkey, tdef in sim.diplomacy.templates.items():
            if (tdef['purpose'] in ('peace', 'truce')
                    or set(tdef['fields']) & SPECIAL_FIELDS):
                self.tracked_templates.add(tkey)

        enf = data.get('enforcement', {})
        require(isinstance(enf, dict) and set(enf) <= set(DEFAULT_ENFORCEMENT) | {'templates', 'accords'},
                'war_dynamics.enforcement: неизвестные поля')
        self.enf_default = self._clean_enf({k: v for k, v in enf.items()
                                           if k in DEFAULT_ENFORCEMENT}, enf)
        self.enf_templates = {k: self._clean_enf(v, enf, base=self.enf_default)
                              for k, v in enf.get('templates', {}).items()}
        self.enf_accords = {k: self._clean_enf(v, enf, base=self.enf_default)
                            for k, v in enf.get('accords', {}).items()}
        require(all(k in sim.allegiances.accords.terms for k in self.enf_accords),
                'war_dynamics.enforcement.accords: неизвестное соглашение')
        require(all(k in sim.diplomacy.templates for k in self.enf_templates),
                'war_dynamics.enforcement.templates: неизвестный шаблон')

        goals = data.get('goals', {})
        require(isinstance(goals, dict), 'war_dynamics.goals: объект')
        self.goals = {}
        for gid, row in sorted(goals.items()):
            self.goals[gid] = self._validate_goal(gid, row)

        cap = data.get('capitulation', {})
        require(isinstance(cap, dict) and set(cap) <= {'policies', 'crisis'}, 'war_dynamics.capitulation: поля')
        policies = cap.get('policies', {})
        require(isinstance(policies, dict) and all(a in self.actors for a in policies),
                'war_dynamics.capitulation.policies: ключи — стороны сценария')
        self.capitulation_cfg = {}
        for side, row in policies.items():
            require(isinstance(row, dict) and set(row) <= {
                'key_nodes', 'key_nodes_share', 'population_share', 'max_treasury', 'no_combat_units',
                'mode', 'unlock', 'legitimacy_delta', 'unrest_delta', 'trigger_coup',
            }, f'capitulation.{side}: неверные поля')
            nodes = list(row.get('key_nodes', self.key_nodes))
            require(all(n in sim.nodes for n in nodes), f'capitulation.{side}: неизвестные узлы')
            mode = row.get('mode', 'all')
            unlock = row.get('unlock', 'full_capitulation')
            require(mode in ('all', 'any') and unlock in ('partial_capitulation', 'full_capitulation'),
                    f'capitulation.{side}: mode/unlock')
            checks = [k for k in ('key_nodes_share', 'population_share', 'max_treasury', 'no_combat_units') if k in row]
            require(checks, f'capitulation.{side}: нужен хотя бы один порог')
            for pk in ('key_nodes_share', 'population_share'):
                if pk in row:
                    require(type(row[pk]) in (int, float) and 0 <= row[pk] <= 1, f'capitulation.{side}.{pk}: 0..1')
            if 'population_share' in row:
                require(bool(sim.settlements.sites), f'capitulation.{side}.population_share: нужны settlements')
            if 'max_treasury' in row:
                require(type(row['max_treasury']) in (int, float) and row['max_treasury'] >= 0,
                        f'capitulation.{side}.max_treasury: >= 0')
            self.capitulation_cfg[side] = {
                'key_nodes': nodes, 'checks': checks, 'mode': mode, 'unlock': unlock,
                **{k: row[k] for k in checks},
                'legitimacy_delta': float(row.get('legitimacy_delta', 0.0)),
                'unrest_delta': float(row.get('unrest_delta', 0.0)),
                'trigger_coup': bool(row.get('trigger_coup', False)),
            }
        self._initial_pop_by_owner = self._population_by_owner()

        neg = data.get('negotiation', {})
        require(isinstance(neg, dict) and set(neg) <= {'proposals'}, 'war_dynamics.negotiation: поля')
        self.proposals = list(neg.get('proposals', []))
        require(isinstance(self.proposals, list) and all(isinstance(p, dict) for p in self.proposals),
                'war_dynamics.negotiation.proposals: список объектов')
        for p in self.proposals:
            require(integer(p.get('turn'), 1) and isinstance(p.get('template'), str)
                    and isinstance(p.get('proposer'), str) and isinstance(p.get('parties'), list)
                    and isinstance(p.get('params', {}), dict) and isinstance(p.get('auto_sign', []), list),
                    'war_dynamics.negotiation.proposals: неверная запись')

        self.commands = list(data.get('commands', []))
        require(isinstance(self.commands, list) and all(
            isinstance(c, dict) and integer(c.get('turn'), 1) and isinstance(c.get('op'), str)
            for c in self.commands), 'war_dynamics.commands: записи с turn и op')

        self.initial_map_owners = ({n: sim.map['places'][n].get('owner') for n in sim.nodes}
                                   if sim.map is not None else {})
        self._reset_state()

    def _clean_enf(self, row, full, base=None):
        require(isinstance(row, dict), 'war_dynamics.enforcement: строка политики должна быть объектом')
        cfg = dict(base) if base is not None else {k: deepcopy(v) for k, v in DEFAULT_ENFORCEMENT.items()}
        allowed = set(DEFAULT_ENFORCEMENT)
        require(set(row) <= allowed, f'war_dynamics.enforcement: неизвестные поля {sorted(set(row) - allowed)}')
        cfg.update({k: deepcopy(v) for k, v in row.items()})
        require(integer(cfg['grace_turns']) and integer(cfg['fine']) and cfg['fine'] >= 0
                and integer(cfg['war_right_turns'], 1)
                and type(cfg['missing_fine_rate']) in (int, float) and cfg['missing_fine_rate'] >= 0
                and isinstance(cfg['guarantors'], dict)
                and all(isinstance(v, list) and all(g in self.actors for g in v)
                        for v in cfg['guarantors'].values())
                and isinstance(cfg['guarantors_field'], str)
                and (cfg['victim'] is None or cfg['victim'] in self.actors)
                and (cfg['restricted_side'] is None or cfg['restricted_side'] in self.actors)
                and (cfg['allowed_nodes'] is None or (isinstance(cfg['allowed_nodes'], list)
                    and all(n in self.sim.nodes for n in cfg['allowed_nodes']))),
                'war_dynamics.enforcement: неверные числовые параметры')
        return cfg

    def _validate_goal(self, gid, row):
        require(isinstance(gid, str) and gid and isinstance(row, dict), 'war_dynamics.goals: запись объекта')
        gkind = row.get('kind')
        common = {'kind', 'war', 'side', 'hold', 'deadline'}
        extra = {
            'obligation': {'template', 'purpose', 'amount_min', 'payer', 'payee'},
            'degrade': {'target', 'metric', 'threshold'},
            'survive': {'until_turn', 'min_nodes'},
        }
        require(gkind in extra and set(row) <= common | extra[gkind],
                f'war_dynamics.goals.{gid}: неверный kind или поля')
        war = row.get('war')
        require(isinstance(war, str) and war in self.sim.wars.rules
                and row.get('side') in self.sim.wars.rules[war].parties,
                f'war_dynamics.goals.{gid}: war и side из wars')
        hold = row.get('hold', 1)
        require(integer(hold, 1) and (row.get('deadline') is None or integer(row['deadline'], 1)),
                f'war_dynamics.goals.{gid}: hold/deadline')
        clean = {'kind': gkind, 'war': war, 'side': row['side'], 'hold': hold, 'deadline': row.get('deadline')}
        if gkind == 'obligation':
            tpl, purp = row.get('template'), row.get('purpose')
            require((tpl is None) != (purp is None), f'{gid}: нужен ровно один из template/purpose')
            if tpl is not None:
                require(tpl in self.sim.diplomacy.templates, f'{gid}: неизвестный template')
                clean['template'] = tpl
            else:
                clean['purpose'] = purp
            for pk in ('payer', 'payee'):
                if row.get(pk) is not None:
                    require(row[pk] in self.actors, f'{gid}.{pk}: актор сценария')
                    clean[pk] = row[pk]
            if row.get('amount_min') is not None:
                require(type(row['amount_min']) in (int, float) and row['amount_min'] >= 0,
                        f'{gid}.amount_min: >= 0')
                clean['amount_min'] = row['amount_min']
        elif gkind == 'degrade':
            target, metric = row.get('target'), row.get('metric')
            require(target in self.actors and metric in ('combat', 'troops', 'production')
                    and type(row.get('threshold')) in (int, float) and row['threshold'] >= 0,
                    f'{gid}: неверные target/metric/threshold')
            if metric in ('combat', 'troops'):
                require(self.sim.units is not None, f'{gid}: metric {metric} требует units')
            if metric == 'production':
                require(bool(self.sim.production.sites), f'{gid}: metric production требует production_sites')
            clean.update(target=target, metric=metric, threshold=row['threshold'])
        elif gkind == 'survive':
            until = row.get('until_turn')
            require(integer(until, 1), f'{gid}.until_turn: целое >= 1')
            mn = row.get('min_nodes', 1)
            require(integer(mn, 1), f'{gid}.min_nodes: целое >= 1')
            clean.update(until_turn=until, min_nodes=mn)
        return clean

    def _population_by_owner(self):
        result = {}
        for node, site in self.sim.settlements.sites.items():
            owner = self.sim.map['places'][node].get('owner') if self.sim.map is not None else None
            result[owner] = result.get(owner, 0) + site.population
        return result

    # --- Событийное состояние ---

    def _reset_state(self):
        self.leverage = {}
        self.losses = {a: 0 for a in self.actors}
        self.prisoners_held = {a: 0 for a in self.actors}
        self.goal_progress = {gid: {'streak': 0, 'satisfied': False, 'achieved': None} for gid in self.goals}
        self.activated = []
        self.episodes = {}
        self.zone_active = {}
        self.war_rights = {}
        self.capitulation = {}
        self.capitulated = {}
        self.pending_inst_ops = []

    def _emit(self, event_kind, subject, text, **fields):
        self.sim.note(event_kind, subject, text, **fields)
        self._apply_event({'kind': event_kind, 'subject': subject, 'text': text, **fields})

    def _apply_event(self, e):
        kind = e['kind']
        if kind == 'wd_metrics':
            for s, d in e['losses_delta'].items():
                self.losses[s] = self.losses.get(s, 0) + d
            self.prisoners_held = dict(e['prisoners_held'])
        elif kind == 'wd_leverage':
            self.leverage.setdefault(e['war'], {})[e['side']] = {
                'leverage': e['leverage'], 'components': deepcopy(e['components']),
                'band': e['band'], 'demands': list(e['demands']),
                'accept_min_score': e['accept_min_score'], 'details': deepcopy(e['details']),
            }
        elif kind == 'wd_goal':
            self.goal_progress[e['goal']] = {
                'streak': e['streak'], 'satisfied': bool(e['satisfied']), 'achieved': e['achieved'],
            }
        elif kind == 'wd_activated':
            if e['uid'] not in self.activated:
                self.activated.append(e['uid'])
            if e.get('capitulated_side') is not None:
                self.capitulated[e['capitulated_side']] = True
        elif kind == 'wd_episode':
            self.episodes[e['row']['id']] = deepcopy(e['row'])
        elif kind == 'wd_zone_active':
            self.zone_active = dict(e['active'])
        elif kind == 'wd_war_right':
            self.war_rights.setdefault(e['holder'], {})[e['against']] = {
                'until': e['until'], 'used': bool(e['used']),
            }
        elif kind == 'wd_capitulation':
            self.capitulation[e['side']] = {
                'open': bool(e['open']), 'unlock': e['unlock'], 'reasons': list(e['reasons']),
            }
        elif kind == 'wd_inst_queue':
            self.pending_inst_ops.extend(deepcopy(e['ops']))
        elif kind == 'wd_inst_applied':
            self.pending_inst_ops = []

    # --- Политика отложенных воздействий на institutions (10.3) ---

    def institutions_step(self, inst, note):
        if not self.pending_inst_ops:
            return
        ops = deepcopy(self.pending_inst_ops)
        for op in ops:
            actor = op.get('actor')
            if actor not in inst.state or actor not in inst.polity_cfg:
                continue
            pol = inst.state[actor]
            pol['legitimacy'] = round(max(0.0, min(100.0, pol['legitimacy'] + op.get('legitimacy_delta', 0.0))), 4)
            if op.get('unrest_delta'):
                for n in list(pol['unrest']):
                    pol['unrest'][n] = round(max(0.0, min(100.0, pol['unrest'][n] + op['unrest_delta'])), 4)
            for rc in op.get('region_changes', []):
                reg = pol['regions'].get(rc['node'])
                if reg is None:
                    continue
                if rc.get('local_actor') is not None:
                    reg['local_actor'] = rc['local_actor']
                if rc.get('autonomy') is not None:
                    reg['autonomy'] = max(0, min(100, int(rc['autonomy'])))
            if op.get('trigger_coup'):
                inst._coup_step(actor, self.sim.turn, note)
        self._emit('wd_inst_applied', 'institutions', 'Применены отложенные последствия войны для власти')

    def _queue_inst_ops(self, ops):
        valid = []
        inst = self.sim.institutions
        if inst is None:
            return
        for op in ops:
            if op['actor'] in inst.state and op['actor'] in inst.polity_cfg:
                valid.append(op)
        if valid:
            self._emit('wd_inst_queue', 'institutions', 'Очередь политических последствий войны', ops=valid)

    # --- 15.1 Leverage и мирные требования ---

    def _band_for(self, value):
        for band in self.bands:
            if value >= band['min_leverage'] - 1e-9:
                return band
        return self.bands[-1]

    def _war_for_parties(self, parties, template_key=None):
        if template_key is not None:
            wk = self.sim.diplomacy.templates[template_key].get('war')
            if wk is not None:
                return wk
        pairs = []
        for i, a in enumerate(parties):
            for b in parties[i + 1:]:
                wk = self.sim.wars.between(a, b)
                if wk is not None:
                    pairs.append(wk)
        pairs = sorted(set(pairs))
        for wk in pairs:
            if self.sim.wars.states[wk].status == 'war':
                return wk
        return pairs[0] if pairs else None

    def _goal_progress_counts(self, war_key, side):
        sim = self.sim
        met, total = 0, 0
        if sim.war_goals is not None:
            for (wk, gid), goal in sim.war_goals.rules.items():
                if wk == war_key and goal.side == side:
                    total += 1
                    p = sim.war_goals.states[(wk, gid)]
                    if p.satisfied or p.achieved is not None:
                        met += 1
        for gid, goal in self.goals.items():
            if goal['war'] == war_key and goal['side'] == side:
                total += 1
                p = self.goal_progress[gid]
                if p['satisfied'] or p['achieved'] is not None:
                    met += 1
        return met, total

    def _supply_ratio(self, side):
        sim = self.sim
        if sim.units is None:
            return 1.0
        ratios = []
        for key, form in sim.units.forms.items():
            if form.owner == side and form.combat > 0:
                u = sim.units.units.get(key)
                readiness = u.readiness if u is not None else form.combat
                ratios.append(min(1.0, max(0.0, readiness / form.combat)))
        return sum(ratios) / len(ratios) if ratios else 0.0

    def _production_capacity(self, side):
        sim = self.sim
        total = 0
        for sk, site in sim.production.sites.items():
            store = sim.stores[sk]
            if store.owner == side and node_holder(sim, store.node) in (None, side):
                total += site.amount
        return total

    def _compute_leverage(self, war_key, side, opp):
        sim = self.sim
        w = self.weights
        own_met, own_tot = self._goal_progress_counts(war_key, side)
        opp_met, opp_tot = self._goal_progress_counts(war_key, opp)
        comp_goals = round(w['goals'] * (own_met - opp_met) / max(1, own_tot + opp_tot), 3)
        own_g = own_met / max(1, own_tot)
        opp_g = opp_met / max(1, opp_tot)

        kn = self.key_nodes_by_side.get(side, self.key_nodes)
        kn_own = sum(1 for n in kn if node_holder(sim, n) == side)
        kn_opp = sum(1 for n in kn if node_holder(sim, n) == opp)
        key_diff = (kn_own - kn_opp) / len(kn) if kn else 0.0
        if sim.map is not None:
            own_t = sum(1 for p in sim.map['places'].values() if p.get('owner') == side)
            opp_t = sum(1 for p in sim.map['places'].values() if p.get('owner') == opp)
            terr_diff = (own_t - opp_t) / max(1, len(sim.map['places']))
        else:
            own_t, opp_t, terr_diff = 0, 0, 0.0
        comp_terr = round(w['territory'] * clamp(0.6 * key_diff + 0.4 * terr_diff), 3)

        la, lb = self.losses.get(side, 0), self.losses.get(opp, 0)
        loss_ratio = (lb - la) / max(1.0, la + lb) if (la or lb) else 0.0
        pa, pb = self.prisoners_held.get(side, 0), self.prisoners_held.get(opp, 0)
        pris_ratio = (pa - pb) / max(1.0, pa + pb)
        comp_losses = round(w['losses'] * (0.7 * loss_ratio + 0.3 * pris_ratio), 3)

        res_a = sim.wallets.get(side, 0)
        res_b = sim.wallets.get(opp, 0)
        econ_ratio = (res_a - res_b) / max(1.0, res_a + res_b)
        sa, sb = self._supply_ratio(side), self._supply_ratio(opp)
        comp_econ = round(w['economy'] * clamp(0.5 * econ_ratio + 0.5 * (sa - sb)), 3)

        ws_val = None
        if sim.war_support is not None:
            ws_val = sim.war_support.support_for(side)
            sup_raw = (ws_val - 50.0) / 50.0 if ws_val is not None else 0.0
        elif sim.institutions is not None and side in sim.institutions.state:
            ws_val = sim.institutions.state[side]['legitimacy']
            sup_raw = (ws_val - 50.0) / 50.0
        else:
            sup_raw = 0.0
        comp_sup = round(w['support'] * clamp(sup_raw), 3)

        components = {'goals': comp_goals, 'territory': comp_terr, 'losses': comp_losses,
                      'economy': comp_econ, 'support': comp_sup}
        total = round(sum(components.values()), 3)
        band = self._band_for(total)
        demands = list(band['demands'])
        if 'full_capitulation' in demands and not self.capitulation.get(opp, {}).get('open', False):
            demands = [d for d in demands if d != 'full_capitulation']
        row = {
            'leverage': total, 'band': band['label'], 'components': components,
            'demands': demands, 'accept_min_score': band['accept_min_score'],
            'details': {
                'own_goal_share': round(own_g, 4), 'opp_goal_share': round(opp_g, 4),
                'key_nodes_own': kn_own, 'key_nodes_opp': kn_opp, 'key_nodes_total': len(kn),
                'owned_own': own_t, 'owned_opp': opp_t,
                'losses_own': la, 'losses_opp': lb, 'prisoners_held_own': pa, 'prisoners_held_opp': pb,
                'wallet': res_a, 'wallet_opp': res_b, 'supply_own': round(sa, 4), 'supply_opp': round(sb, 4),
                'war_support': ws_val,
            },
        }
        return row

    def demand_kind(self, t):
        tkey = t['template']
        p = t['params']
        if tkey in self.demand_templates:
            kf = self.demand_templates[tkey]['kind_field']
            if kf in p and isinstance(p[kf], str):
                return p[kf]
        if 'term_kind' in p and isinstance(p['term_kind'], str):
            return p['term_kind']
        tdef = self.sim.diplomacy.templates[tkey]
        if tdef['purpose'] == 'peace' and not self._param_get(p, ('transfer_nodes', tdef_role(self, tdef, 'owner_nodes'))) \
                and not self._param_get(p, ('control_nodes',)) and not self._param_get(p, ('payment_amount', 'reparations')):
            return 'white_peace'
        if 'transfer_nodes' in p and p['transfer_nodes']:
            return 'sovereignty_transfer'
        if self._param_get(p, (tdef_role(self, tdef, 'owner_nodes'),)) and p.get('zone_nodes'):
            return 'territory_swap'
        return 'white_peace'

    @staticmethod
    def _param_get(p, names):
        for n in names:
            if n in p:
                return p[n]
        return None

    def can_propose(self, proposer, template_key, parties, params):
        merged, err = self.sim.diplomacy.validate_params(template_key, parties, params)
        if err is not None:
            return False, err, None
        tdef = self.sim.diplomacy.templates[template_key]
        t_fake = {'template': template_key, 'params': merged, 'proposer': proposer, 'parties': parties}
        kind = self.demand_kind(t_fake)
        tcfg = self.demand_templates.get(template_key)
        is_gated = tcfg is not None or (tdef['purpose'] in ('peace', 'truce') and kind in DEMAND_CLASSES)
        if is_gated and kind not in DEMAND_CLASSES:
            return False, 'unknown_demand_class', kind
        war_key = self._war_for_parties(parties, template_key)
        lev_row = self.leverage.get(war_key, {}).get(proposer) if war_key else None
        if is_gated:
            if kind == 'full_capitulation':
                cpf = self.demand_templates.get(template_key, {}).get('capitulation_party_field', 'capitulation_by')
                cap_by = merged.get(cpf)
                if not isinstance(cap_by, str) or cap_by == proposer or not self.capitulation.get(cap_by, {}).get('open'):
                    return False, 'capitulation_not_open', kind
            allowed = lev_row['demands'] if lev_row is not None else self._band_for(0.0)['demands']
            if kind not in allowed:
                return False, 'demand_above_leverage', kind
        return True, None, kind

    def do_propose(self, proposer, template_key, parties, params, auto_sign=(), origin='war_dynamics'):
        ok, reason, kind = self.can_propose(proposer, template_key, parties, params)
        if not ok:
            self.sim.note('wd_peace_refused', proposer, 'Условия мира отклонены по позиции leverage или шаблону',
                          reason=reason, template=template_key, term_kind=kind or '')
            return None
        uid, err = self.sim.diplomacy.propose(template_key, proposer, parties, params, origin=origin)
        if uid is None:
            self.sim.note('wd_peace_refused', proposer, 'Шаблон договора отклонил параметры мира',
                          reason=err, template=template_key, term_kind=kind or '')
            return None
        for signer in auto_sign:
            self.sim.diplomacy._force_sign_now(uid, signer)
        return uid

    def peace_score(self, t, side):
        sim = self.sim
        cfg = self.peace
        tdef = sim.diplomacy.templates[t['template']]
        p = t['params']
        parties = t['parties']
        score = 0.0
        owner_pairs = [(tdef_role(self, tdef, 'owner_nodes'), tdef_role(self, tdef, 'owner_to')),
                       ('transfer_nodes', 'new_owner')]
        for nf, tof in owner_pairs:
            if not nf or nf not in p or not p[nf]:
                continue
            target_owner = p.get(tof) if tof and tof in p else t['proposer']
            for n in p[nf]:
                cur = sim.map['places'][n].get('owner') if sim.map is not None else None
                if cur == side and target_owner != side:
                    score -= cfg['node_value']
                elif target_owner == side and cur != side:
                    score += cfg['node_value']
        cnf = 'control_nodes' if 'control_nodes' in p else None
        if cnf:
            target = p.get('control_to', t['proposer'])
            for n in p[cnf]:
                cur = node_holder(sim, n)
                if cur == side and target != side:
                    score -= cfg['control_value']
                elif target == side and cur != side:
                    score += cfg['control_value']
        if 'zone_nodes' in p and p['zone_nodes']:
            rs = p.get('restricted_side')
            if rs == side:
                score -= cfg['zone_penalty']
            elif rs in parties:
                score += cfg['zone_penalty']
        amt_f = tdef_role(self, tdef, 'payment_amount')
        if amt_f is None:
            for cand in ('payment_amount', 'reparations'):
                if cand in p:
                    amt_f = cand
                    break
        if amt_f:
            amount = p.get(amt_f, 0)
            from_f, to_f = tdef_role(self, tdef, 'payment_from'), tdef_role(self, tdef, 'payment_to')
            payer = p.get(from_f) if from_f and from_f in p else p.get('payment_from', t['proposer'])
            payee = p.get(to_f) if to_f and to_f in p else p.get('payment_to')
            if payee is None or payee not in parties:
                payee = next((a for a in parties if a != payer), None)
            if amount > 0:
                if payer == side:
                    score -= amount * cfg['money_value']
                elif payee == side:
                    score += amount * cfg['money_value']
        kind = self.demand_kind(t)
        if kind in ('partial_capitulation', 'full_capitulation'):
            cpf = self.demand_templates.get(t['template'], {}).get('capitulation_party_field', 'capitulation_by')
            cap_by = p.get(cpf)
            pen = cfg['cap_partial_penalty'] if kind == 'partial_capitulation' else cfg['cap_full_penalty']
            if cap_by == side or (cap_by is None and side != t['proposer']):
                score -= pen
            elif cap_by is not None or side != t['proposer']:
                score += pen
        elif kind == 'white_peace':
            score += cfg['white_peace_bonus']
        elif kind == 'prisoner_exchange':
            score += 3.0
        return round(score, 3)

    def peace_stance(self, t, side):
        war_key = self._war_for_parties(t['parties'], t['template'])
        lev_row = self.leverage.get(war_key, {}).get(side) if war_key else None
        if lev_row is None:
            band = self._band_for(0.0)
            lev_val, threshold, lev_band = 0.0, band['accept_min_score'], band['label']
        else:
            lev_val, threshold, lev_band = lev_row['leverage'], lev_row['accept_min_score'], lev_row['band']
        score = self.peace_score(t, side)
        return {'accept': score >= threshold - 1e-9, 'score': score, 'threshold': threshold,
                'leverage': lev_val, 'band': lev_band, 'term_kind': self.demand_kind(t)}

    # --- 15.3 Зоны: поиск разрешённого узла и отвод ---

    def _nearest_allowed(self, start, z_nodes, allowed_nodes=None):
        sim = self.sim
        allowed_set = set(allowed_nodes) if allowed_nodes is not None else None
        if start not in z_nodes and (allowed_set is None or start in allowed_set):
            return start
        adj = {n: set() for n in sim.nodes}
        for ek, edge in sim.edges.items():
            if ek in sim.closed:
                continue
            a, b = edge.nodes
            adj[a].add(b)
            adj[b].add(a)
        q = deque([start])
        seen = {start}
        while q:
            cur = q.popleft()
            for nxt in sorted(adj.get(cur, ())):
                if nxt in seen:
                    continue
                if nxt not in z_nodes and (allowed_set is None or nxt in allowed_set):
                    return nxt
                seen.add(nxt)
                q.append(nxt)
        outside = sorted(n for n in sim.nodes if n not in z_nodes and (allowed_set is None or n in allowed_set))
        return outside[0] if outside else start

    def _zone_withdraw_initial(self, t, policy):
        sim = self.sim
        if sim.units is None or sim.contacts is None:
            return
        p = t['params']
        zf = policy['zone_field']
        rf = policy['restricted_field']
        z_nodes = set(p.get(zf, [])) if zf in p else set()
        r_side = p.get(rf) if rf in p else policy.get('restricted_side')
        if not z_nodes or r_side is None:
            return
        allowed_nodes = p.get('allowed_zone_nodes') if 'allowed_zone_nodes' in p else policy.get('allowed_nodes')
        units = sim.units
        for ukey in sorted(units.forms):
            form = units.forms[ukey]
            unit = units.units.get(ukey)
            if form.owner != r_side or ukey in units.retreats.active:
                continue
            in_zone = form.node in z_nodes
            heading_zone = unit is not None and (
                (unit.target is not None and unit.target in z_nodes)
                or ukey in units.marches and any(n in z_nodes for n in units.marches[ukey].path[1:]))
            if not in_zone and not heading_zone:
                continue
            dest = self._nearest_allowed(form.node, z_nodes, allowed_nodes)
            if in_zone or heading_zone:
                if unit is not None:
                    units.stop(unit)
                units.marches.pop(ukey, None)
                units.battles.cancel(ukey)
                units.sieges.cancel(ukey, self.sim.note)
                units.contacts.vacate(ukey, self.sim.note)
                if units.field_battle is not None:
                    units.field_battle.clear_defend(ukey)
                if form.node != dest:
                    units.forms[ukey] = replace(form, node=dest)
                sim.note('unit_move', ukey, 'Отвод войск из зоны по шаблону договора',
                         node=dest, reason='accord_withdraw', accord=t['uid'])

    def _restricted_in_zone(self, r_side, z_nodes):
        sim = self.sim
        result = []
        if sim.units is None:
            return result
        for ukey, form in sorted(sim.units.forms.items()):
            if form.owner == r_side and form.node in z_nodes and ukey not in sim.units.retreats.active:
                if not form.troops or sum(form.troops.values()) > 0:
                    result.append(ukey)
        return result

    # --- Активация договоров и пункты 15.2 / 15.3 / 15.4 ---

    def _exchange_prisoners(self, war_key, owner, count, uid):
        sim = self.sim
        prisoners = sim.units.retreats.prisoners
        held = prisoners.held.get((war_key, owner))
        if not held or count <= 0 or sim.wars.states[war_key].status == 'peace':
            return 0
        troops, remaining = take_counts(held, count)
        if remaining:
            prisoners.held[(war_key, owner)] = Counter(remaining)
        else:
            del prisoners.held[(war_key, owner)]
        reserves = {}
        for kind, value in troops.items():
            resource = sim.units.troops.return_to_reserve(sim.council, owner, kind, value)
            if resource:
                reserves[resource] = reserves.get(resource, 0) + value
        people = sum(troops.values())
        sim.note('wd_prisoners_returned', owner, 'Пленные возвращены по условиям договора',
                 war=war_key, troops=troops, people=people, reserves=dict(sorted(reserves.items())),
                 demobilized=people - sum(reserves.values()), treaty=uid)
        return people

    def _zone_policy(self, t):
        tkey = t['template']
        if tkey in self.enf_templates:
            pol = self.enf_templates[tkey]
        else:
            pol = self.enf_default
        p = t['params']
        if pol['zone_field'] not in p or pol['restricted_field'] not in p:
            return None
        return pol

    def _apply_consequences(self, ep, policy, is_zone):
        sim = self.sim
        offender, victim = ep['offender'], ep['victim']
        fine = int(policy['fine']) + int(round(policy['missing_fine_rate'] * ep.get('missing', 0)))
        fine_paid = min(fine, max(0, sim.wallets.get(offender, 0)))
        if fine_paid > 0 and offender in sim.wallets and victim in sim.wallets:
            sim.wallets[offender] -= fine_paid
            sim.wallets[victim] += fine_paid
        trust_hit = float(policy['trust_hit'])
        rel_hit = float(policy['reliability_hit'])
        pres_hit = float(policy['prestige_hit'])
        td = {f'{victim}|{offender}': -round(trust_hit, 3)} if trust_hit else {}
        rd = {offender: -round(rel_hit, 3)} if rel_hit else {}
        pd = {offender: -round(pres_hit, 3)} if pres_hit else {}
        if td or rd or pd:
            sim.diplomacy._emit('dip_metrics', ep['id'], 'Штраф и репутационные последствия нарушения договора',
                                trust_deltas=td, reliability_deltas=rd, prestige_deltas=pd)
        gset = set(policy['guarantors'].get(victim, [])) | set(ep.get('guarantors', []))
        gset.discard(victim)
        gset.discard(offender)
        guarantors = sorted(gset)
        if guarantors:
            sim.note('wd_guarantee_call', victim, 'Обращение к гарантам по факту нарушения',
                     ep_id=ep['id'], guarantors=guarantors, offender=offender)
            for guar in guarantors:
                sim.diplomacy.register_guarantee_trigger(guar, victim, offender, 'war_dynamics')
        ep['punished'] = True
        ep['fine'] = fine
        ep['fine_paid'] = fine_paid
        ep['penalty_turn'] = sim.turn
        sim.note('wd_penalty_applied', offender, 'Применены последствия эпизода нарушения (один раз на эпизод)',
                 ep_id=ep['id'], victim=victim, fine=fine, fine_paid=fine_paid, ep_kind=ep['ep_kind'])
        self._emit('wd_episode', ep['id'], 'Применены последствия эпизода нарушения один раз', row=ep)
        if policy['war_right']:
            until = sim.turn + policy['war_right_turns']
            self._emit('wd_war_right', victim, 'Пострадавшая сторона получает право перейти к войне',
                       holder=victim, against=offender, until=until, used=False)
            if policy['auto_war']:
                self.use_war_right(victim, offender, 'obligation_breach_auto')

    def use_war_right(self, holder, against, cause='right_to_war'):
        sim = self.sim
        row = self.war_rights.get(holder, {}).get(against)
        if row is None or row['used'] or sim.turn > row['until']:
            sim.note('wd_war_right_refused', holder, 'Право перехода к войне недоступно или истекло',
                     against=against, reason='no_war_right')
            return False
        wk = sim.wars.between(holder, against)
        if wk is None:
            return False
        self._emit('wd_war_right', holder, 'Использовано право перейти к состоянию войны',
                   holder=holder, against=against, until=row['until'], used=True)
        self._schedule_war_between(holder, against, wk, cause)
        return True

    def start_war_between(self, first, second, cause='breach_war', key=None):
        """Новая или существующая пара войны переходит к войне с соблюдением restore_wars."""
        sim = self.sim
        wk = sim.wars.between(first, second)
        if wk is None:
            k = key or f'war:{first}:{second}'
            if sim.wars.between(first, second) is not None:
                return False
            ok, reason = sim.wars.add_pair(k, [first, second], 'war', sim.turn)
            if not ok:
                sim.note('wd_join_refused', first, 'Открытие новой войны отклонено wars',
                         target=second, reason=reason, war=k)
                return False
            sim.note('war_opened', k, 'Открыта новая пара войны',
                     war=k, parties=[first, second], initial='war', origin='start_war', cause=cause)
            return True
        self._schedule_war_between(first, second, wk, cause)
        return True

    def _schedule_war_between(self, first, second, wk, cause):
        sim = self.sim
        eff = sim.turn + 1
        for uid, t in sorted(sim.diplomacy.talks.items()):
            if t['status'] != 'active':
                continue
            tdef = sim.diplomacy.templates[t['template']]
            if tdef['purpose'] not in ('peace', 'truce'):
                continue
            if first in t['parties'] and second in t['parties']:
                twar = tdef.get('war') or sim.wars.between(t['parties'][0], t['parties'][1])
                if twar == wk:
                    sim.diplomacy._emit('dip_talk_status', uid, 'Мирное соглашение разорвано из-за нарушения',
                                        uid=uid, status='breached')
        sim.wars.events.append(WarEvent(turn=eff, war=wk, status='war', cause=cause))
        sim.note('wd_war_calendar', wk, 'Запланирован переход к состоянию войны',
                 effective=eff, war=wk, status='war', cause=cause)

    def _apply_sovereignty_clause(self, t):
        sim = self.sim
        p = t['params']
        uid = t['uid']
        changed = False
        if 'transfer_nodes' in p and p['transfer_nodes']:
            new_owner = p.get('new_owner', t['proposer'])
            nodes = sorted(p['transfer_nodes'])
            for node in nodes:
                prev = sim.map['places'][node].get('owner')
                if prev != new_owner:
                    sim.diplomacy._emit('dip_owner_transfer', node, 'Передача владения узлом по мирному договору',
                                        node=node, from_owner=prev, to_owner=new_owner, talk_id=uid)
                    sim.map['places'][node]['owner'] = new_owner
                    changed = True
            military_rule = p.get('military_rule', 'keep')
            if military_rule == 'transfer' and sim.contacts is not None:
                for node in nodes:
                    sim.contacts.claims.setdefault(node, {})[OCCUPATION] = new_owner
                    sim.note('occupation_control', node, 'Передача военного контроля по договору мира',
                             accord=uid, holder=new_owner, recipients=list(t['parties']))
            store_rule = p.get('store_rule', 'keep')
            moved = []
            if store_rule in ('share', 'transfer'):
                share = float(p.get('store_share', 0.5))
                for sk in sorted(sim.stores):
                    src = sim.stores[sk]
                    if src.node not in nodes or src.owner == new_owner or src.grain <= 0:
                        continue
                    dst_key = next((dk for dk in sorted(sim.stores)
                                    if dk != sk and sim.stores[dk].owner == new_owner
                                    and sim.stores[dk].resource == src.resource), None)
                    if dst_key is None:
                        continue
                    amt = src.grain if store_rule == 'transfer' else int(src.grain * share)
                    if amt > 0:
                        src.grain -= amt
                        sim.stores[dst_key].grain += amt
                        moved.append({'from': sk, 'to': dst_key, 'amount': amt, 'resource': src.resource})
                sim.note('wd_store_terms', uid, 'Перераспределение запасов складов по правилу договора',
                         store_rule=store_rule, transfers=moved)
            depot_rule = p.get('depot_rule', 'keep')
            if depot_rule in ('share_access', 'transfer'):
                protected = sim.allegiances.services.owners
                for dk in sorted(sim.depots):
                    depot = sim.depots[dk]
                    if depot.node not in nodes or dk in protected:
                        continue
                    if depot_rule == 'transfer':
                        depot.owner = new_owner
                    if new_owner not in depot.authorized:
                        depot.authorized.append(new_owner)
                    sim.note('wd_depot_terms', uid, 'Пересмотр владельца и допуска профильного склада',
                             depot=dk, owner=depot.owner, authorized=list(depot.authorized), depot_rule=depot_rule)
            route_rule = p.get('route_rule', 'keep')
            if route_rule in ('grant', 'open', 'transfer'):
                if 'transfer_routes' in p:
                    rkeys = sorted(p['transfer_routes'])
                else:
                    node_set = set(nodes)
                    rkeys = sorted(rk for rk, r in sim.routes.items()
                                   if node_set & {n for ek in r.edges for n in sim.edges[ek].nodes})
                for rk in rkeys:
                    route = sim.routes[rk]
                    auth = list(route.authorized) if route.authorized is not None else None
                    if route_rule == 'grant' and auth is not None and new_owner not in auth:
                        auth.append(new_owner)
                    elif route_rule == 'open':
                        auth = None
                    authority = new_owner if route_rule == 'transfer' else route.authority
                    if route_rule == 'transfer' and auth is not None and new_owner not in auth:
                        auth.append(new_owner)
                    if authority != route.authority or auth != route.authorized:
                        sim.routes[rk] = replace(route, authority=authority, authorized=auth)
                        sim.note('wd_route_terms', uid, 'Пересмотр прав маршрута по договору мира',
                                 route=rk, authority=authority, authorized=auth, route_rule=route_rule)
            offer_rule = p.get('offer_rule', 'keep')
            if offer_rule in ('grant', 'open'):
                for ok in sorted(sim.offers):
                    offer = sim.offers[ok]
                    if sim.stores[offer.source].node not in nodes:
                        continue
                    if offer_rule == 'open':
                        val = None
                    else:
                        if offer.authorized is None or new_owner in offer.authorized:
                            continue
                        val = [*offer.authorized, new_owner]
                    if val != offer.authorized:
                        sim.offers[ok] = replace(offer, authorized=val)
                        sim.note('wd_offer_terms', uid, 'Пересмотр допуска покупателей к предложению',
                                 offer=ok, authorized=val)
            local_obl = p.get('local_obligations', 'keep')
            civil_to = p.get('civil_to')
            if civil_to == 'keep':
                civil_to = None
            if (local_obl == 'reset' or civil_to is not None) and sim.institutions is not None:
                inst = sim.institutions
                ops = []
                for polity, pcfg in sorted(inst.polity_cfg.items()):
                    rc_list = []
                    for node in nodes:
                        if node in pcfg['regions'] and node in inst.state[polity]['regions']:
                            rc_list.append({
                                'node': node,
                                'local_actor': civil_to or (new_owner if local_obl == 'reset' else None),
                                'autonomy': 0 if local_obl == 'reset' else None,
                            })
                    if rc_list:
                        ops.append({'actor': polity, 'region_changes': rc_list})
                self._queue_inst_ops(ops)
            sim.note('wd_sovereignty', uid, 'Исполнен пункт передачи суверенитета/владения',
                     nodes=nodes, new_owner=new_owner, military_rule=military_rule,
                     store_rule=store_rule, depot_rule=depot_rule, route_rule=route_rule,
                     local_obligations=local_obl, recipients=list(t['parties']))

        if 'control_nodes' in p and p['control_nodes'] and sim.contacts is not None:
            target = p.get('control_to', t['proposer'])
            for node in sorted(p['control_nodes']):
                sim.contacts.claims.setdefault(node, {})[OCCUPATION] = target
                sim.note('occupation_control', node, 'Передача военного контроля без смены владельца',
                         accord=uid, holder=target, recipients=list(t['parties']))
            changed = True
        return changed

    def process_activations(self):
        sim = self.sim
        processed = False
        for uid, t in sorted(sim.diplomacy.talks.items()):
            if t['status'] != 'active' or uid in self.activated or t['template'] not in self.tracked_templates:
                continue
            p = t['params']
            kind = self.demand_kind(t)
            cap_side = None
            if kind in ('partial_capitulation', 'full_capitulation'):
                cpf = self.demand_templates.get(t['template'], {}).get('capitulation_party_field', 'capitulation_by')
                if isinstance(p.get(cpf), str):
                    cap_side = p[cpf]
            self._apply_sovereignty_clause(t)
            pol = self._zone_policy(t)
            if pol is not None:
                self._zone_withdraw_initial(t, pol)
            if 'prisoner_count' in p and p.get('prisoner_count', 0) > 0 and sim.units is not None:
                ex_owner = p.get('exchange_owner')
                if isinstance(ex_owner, str):
                    for wk, war in sorted(sim.wars.rules.items()):
                        if ex_owner in war.parties and any(a in war.parties for a in t['parties'] if a != ex_owner):
                            self._exchange_prisoners(wk, ex_owner, p['prisoner_count'], uid)
            if p.get('exit_org') is not None and sim.unions is not None:
                org = p['exit_org']
                exited, failed = [], []
                members = p.get('exit_members') or list(t['parties'])
                for m in sorted(members):
                    if m not in sim.unions.members.get(org, []):
                        continue
                    ok, reason = sim.unions.leave_org(org, m)
                    (exited if ok else failed).append(m if ok else f'{m}:{reason}')
                sim.note('wd_separate_peace', uid, 'Отдельный мир: выход подписавших из общего соглашения',
                         org=org, exited=sorted(exited), failed=sorted(failed), parties=list(t['parties']),
                         recipients=list(t['parties']))
            self._emit('wd_activated', uid, 'Применены условия вступившего в силу договора динамики войны',
                       uid=uid, term_kind=kind, capitulated_side=cap_side)
            processed = True
        if processed and sim.settlements.sites:
            sim.settlements.sync_control()
        return processed

    # --- 15.3 Постоянные обязательства и дефолты ---

    def _treaty_policy(self, t):
        return self.enf_templates.get(t['template'], self.enf_default)

    def _track_payment_defaults(self):
        sim = self.sim
        turn = sim.turn
        entries = sim.current
        for e in entries:
            if e['kind'] == 'dip_pay':
                uid, payer = e['talk_id'], e['payer']
                ep_id = f'dip:{uid}:{payer}'
                ep = self.episodes.get(ep_id)
                if ep is not None and not ep['punished']:
                    pay = e['amount']
                    ep = deepcopy(ep)
                    ep['paid'] = ep.get('paid', 0) + pay
                    ep['missing'] = max(0, ep.get('missing', 0) - pay)
                    if ep['missing'] == 0 and turn <= ep['grace_until']:
                        ep['cured'] = True
                        ep['punished'] = True
                    self._emit('wd_episode', ep_id, 'Учтён платёж по эпизоду дефолта', row=ep)

        for e in list(entries):
            if e['kind'] == 'obligation_default':
                if e['accord'] not in self.enf_accords:
                    continue
                pkey = e['payment']
                ep_id = f'acc:{pkey}'
                if ep_id in self.episodes:
                    continue
                pol = self.enf_accords.get(e['accord'], self.enf_default)
                term = sim.allegiances.accords.terms[e['accord']]
                p_rule = term.payments[e['index']]
                payer, payee = p_rule['payer'], p_rule['payee']
                guarantors = sorted({g for g, prot in term.guarantees if prot == payee})
                ep = {
                    'id': ep_id, 'ep_kind': 'payment', 'offender': payer, 'victim': payee,
                    'missing': e['missing'], 'paid': 0, 'started': turn, 'due_turn': e['due_turn'],
                    'grace_until': turn + pol['grace_turns'], 'punished': False, 'cured': False, 'active': True,
                    'parties': list(term.parties), 'guarantors': guarantors, 'fine': 0, 'fine_paid': 0,
                    'source': e['accord'],
                }
                self._emit('wd_episode', ep_id, 'Открыт эпизод нарушения срока выплаты', row=ep)
            elif e['kind'] == 'dip_pay_miss':
                t = sim.diplomacy.talks.get(e['talk_id'])
                if t is None or t['template'] not in self.enf_templates:
                    continue
                ep_id = f"dip:{e['talk_id']}:{e['payer']}"
                if ep_id in self.episodes:
                    continue
                pol = self._treaty_policy(t)
                victim = e['receiver']
                ep = {
                    'id': ep_id, 'ep_kind': 'payment', 'offender': e['payer'], 'victim': victim,
                    'missing': e['amount'], 'paid': 0, 'started': turn, 'due_turn': turn,
                    'grace_until': turn + pol['grace_turns'], 'punished': False, 'cured': False, 'active': True,
                    'parties': list(t['parties']), 'guarantors': [], 'fine': 0, 'fine_paid': 0,
                    'source': t['template'],
                }
                self._emit('wd_episode', ep_id, 'Открыт эпизод дефолта договорного платежа', row=ep)

        for ep_id in sorted(self.episodes):
            ep0 = self.episodes[ep_id]
            if ep0['ep_kind'] != 'payment' or ep0['punished'] or turn < ep0['grace_until']:
                continue
            ep = deepcopy(ep0)
            if ep['missing'] <= 0:
                ep['cured'] = True
                ep['punished'] = True
                self._emit('wd_episode', ep_id, 'Эпизод дефолта погашен без штрафа', row=ep)
                continue
            pol = self._policy_for_episode(ep)
            if pol['auto_cure'] and sim.wallets.get(ep['offender'], 0) >= ep['missing']:
                pay = ep['missing']
                sim.wallets[ep['offender']] -= pay
                sim.wallets[ep['victim']] += pay
                ep['paid'] = ep.get('paid', 0) + pay
                ep['missing'] = 0
                ep['cured'] = True
                ep['punished'] = True
                self._emit('wd_episode', ep_id, 'Казна должника погасила остаток в льготный срок', row=ep)
                continue
            self._apply_consequences(ep, pol, is_zone=False)

    def _policy_for_episode(self, ep):
        if ep['id'].startswith('acc:') and ep.get('source') in self.enf_accords:
            return self.enf_accords[ep['source']]
        return self.enf_templates.get(ep.get('source'), self.enf_default)

    def _enforce_zones(self):
        sim = self.sim
        turn = sim.turn
        active_map = dict(self.zone_active)
        seen_keys = set()
        for uid, t in sorted(sim.diplomacy.talks.items()):
            if t['status'] != 'active' or uid not in self.activated:
                continue
            pol = self._zone_policy(t)
            if pol is None:
                continue
            p = t['params']
            z_nodes = set(p.get(pol['zone_field'], []))
            r_side = p.get(pol['restricted_field'])
            if not z_nodes or not isinstance(r_side, str):
                continue
            seen_keys.add(f'{uid}|{r_side}')
            victim = p.get(pol['protected_field']) if pol['protected_field'] in p else None
            if not isinstance(victim, str):
                victim = pol.get('victim') or next((a for a in sorted(t['parties']) if a != r_side), r_side)
            inside = self._restricted_in_zone(r_side, z_nodes)
            zkey = f'{uid}|{r_side}'
            if inside:
                if zkey not in active_map:
                    ep_id = f'zone:{uid}:{r_side}:{turn}'
                    gf = pol.get('guarantors_field', 'guarantors')
                    guars = list(p.get(gf, [])) if gf in p and isinstance(p.get(gf), list) else []
                    ep = {
                        'id': ep_id, 'ep_kind': 'zone', 'offender': r_side, 'victim': victim,
                        'missing': 0, 'paid': 0, 'started': turn, 'due_turn': turn,
                        'grace_until': turn + pol['grace_turns'], 'punished': False, 'cured': False,
                        'active': True, 'units': len(inside), 'parties': list(t['parties']),
                        'guarantors': guars, 'fine': 0, 'fine_paid': 0, 'source': t['template'],
                    }
                    active_map[zkey] = ep_id
                    self._emit('wd_episode', ep_id, 'Нарушено присутствие войск в разграничительной зоне', row=ep)
                    if pol['grace_turns'] == 0:
                        self._apply_consequences(ep, pol, is_zone=True)
                else:
                    ep = deepcopy(self.episodes[active_map[zkey]])
                    if ep['active'] is False:
                        ep['active'] = True
                    if ep['units'] != len(inside):
                        ep['units'] = len(inside)
                    if not ep['punished'] and turn >= ep['grace_until']:
                        self._apply_consequences(ep, pol, is_zone=True)
                    elif ep != self.episodes[ep['id']]:
                        self._emit('wd_episode', ep['id'], 'Обновлена сводка присутствия в зоне', row=ep)
            elif zkey in active_map:
                ep = deepcopy(self.episodes[active_map.pop(zkey)])
                if ep['active']:
                    ep['active'] = False
                    self._emit('wd_episode', ep['id'], 'Нарушение зоны прекращено', row=ep)
        for zkey in sorted(set(active_map) - seen_keys):
            ep = deepcopy(self.episodes[active_map.pop(zkey)])
            if ep['active']:
                ep['active'] = False
                self._emit('wd_episode', ep['id'], 'Эпизод зоны закрыт по завершении договора', row=ep)
        if active_map != self.zone_active:
            self._emit('wd_zone_active', 'zones', 'Обновлён реестр активных эпизодов зон', active=active_map)

    # --- Цели этапа 15.1 ---

    def _goal_condition(self, goal):
        sim = self.sim
        gkind = goal['kind']
        if gkind == 'obligation':
            amount_f = None
            for uid, t in sorted(sim.diplomacy.talks.items()):
                if t['status'] != 'active':
                    continue
                tdef = sim.diplomacy.templates[t['template']]
                if goal.get('template') is not None and t['template'] != goal['template']:
                    continue
                if goal.get('purpose') is not None and tdef['purpose'] != goal['purpose']:
                    continue
                if goal['side'] not in t['parties']:
                    continue
                if goal.get('amount_min') is not None:
                    af = tdef_role(self, tdef, 'payment_amount') or 'payment_amount'
                    amt = t['params'].get(af, 0)
                    if amt < goal['amount_min']:
                        continue
                pf = tdef_role(self, tdef, 'payment_from') or 'payment_from'
                tf = tdef_role(self, tdef, 'payment_to') or 'payment_to'
                if goal.get('payer') is not None and t['params'].get(pf, t['proposer']) != goal['payer']:
                    continue
                if goal.get('payee') is not None and t['params'].get(tf) != goal['payee']:
                    continue
                return True
            return False
        if gkind == 'degrade':
            target = goal['target']
            metric = goal['metric']
            if metric == 'combat':
                val = sum(f.combat for f in sim.units.forms.values() if f.owner == target)
            elif metric == 'troops':
                val = sum(sum(f.troops.values()) for f in sim.units.forms.values()
                          if f.owner == target and f.troops)
            else:
                val = self._production_capacity(target)
            return val <= goal['threshold']
        side = goal['side']
        alive = side not in self.capitulated
        if sim.map is not None:
            owned = sum(1 for p in sim.map['places'].values() if p.get('owner') == side)
            held = sum(1 for n in sim.nodes if node_holder(sim, n) == side)
            alive = alive and max(owned, held) >= goal['min_nodes']
        return sim.turn <= goal['until_turn'] and alive

    def _advance_goals(self):
        sim = self.sim
        turn = sim.turn
        for gid, goal in sorted(self.goals.items()):
            war_status = sim.wars.states[goal['war']].status
            met = self._goal_condition(goal)
            old = self.goal_progress[gid]
            streak, achieved = old['streak'], old['achieved']
            if goal['kind'] == 'survive':
                if met and turn >= goal['until_turn'] and achieved is None:
                    achieved = turn
                streak = old['streak'] + 1 if met else 0
            elif goal['kind'] == 'obligation':
                streak = old['streak'] + 1 if met else 0
                if (streak >= goal['hold'] and achieved is None
                        and (goal['deadline'] is None or turn <= goal['deadline'])):
                    achieved = turn
            else:
                if war_status == 'war':
                    streak = old['streak'] + 1 if met else 0
                    if (streak >= goal['hold'] and achieved is None
                            and (goal['deadline'] is None or turn <= goal['deadline'])):
                        achieved = turn
                elif war_status == 'peace':
                    streak = 0
            self._emit('wd_goal', gid, 'Учтён прогресс расширенной цели войны',
                       goal=gid, war=goal['war'], side=goal['side'], goal_kind=goal['kind'],
                       streak=streak, hold=goal['hold'], satisfied=bool(met), achieved=achieved,
                       war_status=war_status)
            if old['achieved'] is None and achieved is not None:
                sim.note('wd_goal_achieved', gid, 'Достигнута расширенная цель войны',
                         goal=gid, war=goal['war'], side=goal['side'], goal_kind=goal['kind'], turn=turn)

    # --- 15.4 Порог капитуляции ---

    def _capitulation_check(self):
        sim = self.sim
        turn = sim.turn
        for side, cfg in sorted(self.capitulation_cfg.items()):
            if self.capitulation.get(side, {}).get('open'):
                continue
            at_war = [wk for wk, st in sim.wars.states.items()
                      if st.status == 'war' and side in sim.wars.rules[wk].parties]
            if not at_war:
                continue
            flags = {}
            if 'key_nodes_share' in cfg['checks']:
                kn = cfg['key_nodes']
                lost = sum(1 for n in kn if node_holder(sim, n) != side)
                share = lost / len(kn) if kn else 0.0
                flags['key_nodes_share'] = round(share, 4)
            if 'population_share' in cfg['checks']:
                cur_pop = 0
                for node, site in sim.settlements.sites.items():
                    owner = sim.map['places'][node].get('owner') if sim.map is not None else None
                    if owner == side:
                        cur_pop += site.population
                base = self._initial_pop_by_owner.get(side, 0)
                flags['population_share'] = round(cur_pop / max(1, base), 4)
            if 'max_treasury' in cfg['checks']:
                flags['max_treasury'] = sim.wallets.get(side, 0)
            if 'no_combat_units' in cfg['checks']:
                combat_ok = False
                if sim.units is not None:
                    for ukey, form in sim.units.forms.items():
                        if form.owner != side:
                            continue
                        head = sum(form.troops.values()) if form.troops else 0
                        u = sim.units.units.get(ukey)
                        if (head > 0 if form.troops is not None else form.combat > 0) and (u is None or u.readiness > 0):
                            combat_ok = True
                            break
                flags['no_combat_units'] = not combat_ok
            verdicts = []
            if 'key_nodes_share' in flags:
                verdicts.append(flags['key_nodes_share'] >= cfg['key_nodes_share'] - 1e-9)
            if 'population_share' in flags:
                verdicts.append(flags['population_share'] <= cfg['population_share'] + 1e-9)
            if 'max_treasury' in flags:
                verdicts.append(flags['max_treasury'] <= cfg['max_treasury'])
            if 'no_combat_units' in flags:
                verdicts.append(flags['no_combat_units'])
            triggered = (all(verdicts) if cfg['mode'] == 'all' else any(verdicts))
            if triggered:
                self._emit('wd_capitulation', side, 'Достигнут порог капитуляции стороны',
                           side=side, open=True, unlock=cfg['unlock'], reasons=sorted(flags))
                if cfg['legitimacy_delta'] or cfg['unrest_delta'] or cfg['trigger_coup']:
                    self._queue_inst_ops([{
                        'actor': side, 'legitimacy_delta': cfg['legitimacy_delta'],
                        'unrest_delta': cfg['unrest_delta'], 'trigger_coup': cfg['trigger_coup'],
                    }])

    # --- Расписание и команды ---

    def _run_command(self, cmd):
        sim = self.sim
        op = cmd['op']
        if op == 'propose':
            self.do_propose(cmd['proposer'], cmd['template'], cmd['parties'], cmd.get('params', {}),
                            auto_sign=cmd.get('auto_sign', ()))
        elif op == 'respond':
            uid = cmd.get('talk')
            t = sim.diplomacy.talks.get(uid) if uid else None
            if t is None:
                cands = [x for x in sim.diplomacy.talks.values()
                         if x['status'] == 'pending' and x['template'] == cmd.get('template')]
                cands.sort(key=lambda x: x['uid'])
                t = cands[-1] if cands else None
            actor = cmd.get('actor')
            if t is not None and actor is not None:
                stance = self.peace_stance(t, actor)
                sim.note('wd_peace_decision', actor, 'Оценка мирных условий стороной по leverage',
                         uid=t['uid'], side=actor, accept=stance['accept'], score=stance['score'],
                         threshold=stance['threshold'], leverage=stance['leverage'], band=stance['band'],
                         term_kind=stance['term_kind'], recipients=[actor])
                if stance['accept']:
                    sim.diplomacy.sign_talk(t['uid'], actor)
                else:
                    sim.diplomacy.reject_talk(t['uid'], actor)
        elif op == 'force_sign':
            sim.diplomacy._force_sign_now(self._resolve_uid(cmd), cmd['actor'])
        elif op == 'join_war':
            self.join_war(cmd['side'], cmd['against'], origin=cmd.get('origin', 'decision'),
                          key=cmd.get('key'), ally=cmd.get('ally'), org=cmd.get('org'))
        elif op == 'use_war_right':
            self.use_war_right(cmd['holder'], cmd['against'], cmd.get('cause', 'right_to_war'))
        elif op == 'start_war':
            self.start_war_between(cmd['first'], cmd['second'], cmd.get('cause', 'war_decision'),
                                   key=cmd.get('key'))
        else:
            raise ValueError(f'war_dynamics: неизвестная команда {op}')

    def _resolve_uid(self, cmd):
        if cmd.get('talk'):
            return cmd['talk']
        cands = sorted(uid for uid, t in self.sim.diplomacy.talks.items() if t['status'] == 'pending')
        return cands[-1] if cands else ''

    def join_war(self, side, against, origin='decision', key=None, ally=None, org=None):
        sim = self.sim
        if side not in self.actors or against not in self.actors or side == against:
            sim.note('wd_join_refused', side, 'Некорректные стороны для присоединения к войне',
                     target=against, reason='parties')
            return False
        if sim.wars.between(side, against) is not None:
            sim.note('wd_join_refused', side, 'Пара сторон уже присутствует в wars',
                     target=against, reason='pair_exists')
            return False
        cause = origin
        if origin == 'treaty':
            linked = False
            for t in sim.diplomacy.active_talks(purpose='defense'):
                if side in t['parties']:
                    for other in t['parties']:
                        if other != side and sim.wars.hostile(other, against):
                            linked = True
                            ally = ally or other
            if not linked:
                sim.note('wd_join_refused', side, 'Присоединение требует действующего оборонного договора',
                         target=against, reason='no_defense_treaty')
                return False
        elif origin == 'union':
            members = sim.unions.members.get(org, []) if sim.unions is not None and org else []
            has_ally = any(m != side and m != against and sim.wars.hostile(m, against) for m in members)
            if side not in members or not has_ally:
                sim.note('wd_join_refused', side, 'Присоединение требует членства союзника в объединении',
                         target=against, reason='union_rule', org=org)
                return False
        elif origin != 'decision':
            return False
        k = key or f'war:{side}:{against}'
        ok, reason = sim.wars.add_pair(k, [side, against], 'war', sim.turn)
        if not ok:
            sim.note('wd_join_refused', side, 'wars отклонил создание новой пары войны',
                     target=against, reason=reason, war=k)
            return False
        sim.note('war_opened', k, 'Третья сторона присоединилась к войне (новая пара)',
                 war=k, parties=[side, against], initial='war', origin=origin, cause=cause)
        return True

    # --- Жизненный цикл хода ---

    def begin_turn(self, turn, note):
        sim = self.sim
        losses_delta = {a: 0 for a in self.actors}
        if sim.journal:
            last_entries = sim.journal[-1]['entries']
            for e in last_entries:
                if e['kind'] in ('battle', 'contact') and e.get('troop_losses'):
                    counted = set()
                    for side, ulist in e.get('sides', {}).items():
                        if side in losses_delta:
                            for u in ulist:
                                counted.add(u)
                                losses_delta[side] += sum(e['troop_losses'].get(u, {}).values())
                    for u, cnt in e['troop_losses'].items():
                        if u not in counted and sim.units is not None and u in sim.units.forms:
                            owner = sim.units.forms[u].owner
                            if owner in losses_delta:
                                losses_delta[owner] += sum(cnt.values())
        held_map = {a: 0 for a in self.actors}
        if sim.units is not None:
            for (wk, owner), counts in sim.units.retreats.prisoners.held.items():
                if wk in sim.wars.rules:
                    captor = next((s for s in sim.wars.rules[wk].parties if s != owner), None)
                    if captor in held_map:
                        held_map[captor] += sum(counts.values())
        self._emit('wd_metrics', 'leverage', 'Обновлены накопленные потери и пленные сторон',
                   losses_delta=losses_delta, prisoners_held=held_map)

        for wk, war in sorted(sim.wars.rules.items()):
            for side in sorted(war.parties):
                opp = next(p for p in war.parties if p != side)
                row = self._compute_leverage(wk, side, opp)
                self._emit('wd_leverage', side, 'Рассчитан военно-политический вес стороны',
                           war=wk, side=side, leverage=row['leverage'], components=row['components'],
                           band=row['band'], demands=row['demands'],
                           accept_min_score=row['accept_min_score'], details=row['details'])

        self._capitulation_check()

        for cmd in self.commands:
            if cmd['turn'] == turn:
                self._run_command(cmd)
        for p in self.proposals:
            if p['turn'] == turn:
                self.do_propose(p['proposer'], p['template'], p['parties'], p.get('params', {}),
                                auto_sign=p.get('auto_sign', ()))
        self.process_activations()

        auto_sides = set(self.peace['auto_respond_sides'])
        if auto_sides:
            for uid, t in sorted(list(sim.diplomacy.talks.items())):
                if (t['status'] != 'pending' or t['offered_turn'] >= turn
                        or t['template'] not in self.tracked_templates):
                    continue
                tdef = sim.diplomacy.templates[t['template']]
                if tdef['purpose'] not in ('peace', 'truce') and t['template'] not in self.demand_templates:
                    continue
                for side in sorted(auto_sides):
                    if (side in t['parties'] and side != t['proposer'] and side not in t['signatures']
                            and t['status'] == 'pending'):
                        stance = self.peace_stance(t, side)
                        sim.note('wd_peace_decision', side, 'Автоматическая оценка мирного предложения по leverage',
                                 uid=uid, side=side, accept=stance['accept'], score=stance['score'],
                                 threshold=stance['threshold'], leverage=stance['leverage'],
                                 band=stance['band'], term_kind=stance['term_kind'], recipients=[side])
                        if stance['accept']:
                            sim.diplomacy.sign_talk(uid, side)
                        else:
                            sim.diplomacy.reject_talk(uid, side)
            self.process_activations()

        self._track_payment_defaults()

    def advance_turn(self, note):
        self.process_activations()
        self._enforce_zones()
        self._advance_goals()

    def run_command(self, cmd):
        self._run_command(cmd)

    def apply_action(self, actor, action):
        mapping = self.sim.scenario.get('war_dynamics', {}).get('action_map', {})
        cmd = deepcopy(mapping.get(action.id, {}))
        if not cmd:
            self.sim.note('wd_action_refused', actor, 'Для действия динамики войны нет команды action_map',
                          reason='no_action_map', action_id=action.id)
            return False
        cmd.setdefault('actor', actor)
        cmd.setdefault('proposer', actor)
        before = len(self.sim.current)
        self._run_command(cmd)
        new_entries = self.sim.current[before:]
        refused = any(e['kind'] in ('wd_peace_refused', 'wd_join_refused', 'wd_war_right_refused')
                      for e in new_entries)
        if refused:
            self.sim.note('wd_action_refused', actor, 'Действие динамики войны отклонено без исполнения',
                          action_id=action.id, reason='refused')
            return False
        return True

    # --- Видимость, evidence, снимок, восстановление ---

    def visible(self, actor):
        wars_out = {}
        for wk, sides in sorted(self.leverage.items()):
            if actor not in sides:
                continue
            row = sides[actor]
            wars_out[wk] = {
                'leverage': row['leverage'], 'components': dict(row['components']),
                'band': row['band'], 'demands': list(row['demands']),
                'accept_min_score': row['accept_min_score'],
            }
        goals_out = {}
        for gid, goal in sorted(self.goals.items()):
            if goal['side'] != actor:
                continue
            p = self.goal_progress[gid]
            goals_out[gid] = {**deepcopy(goal), **deepcopy(p), 'status': self._goal_status(gid)}
        ep_out = []
        for ep_id, ep in sorted(self.episodes.items()):
            guars = ep.get('guarantors', [])
            if actor in (ep['offender'], ep['victim']) or actor in guars:
                row = deepcopy(ep)
                ep_out.append(row)
        ep_out = ep_out[-12:]
        rights = {against: dict(row) for against, row in self.war_rights.get(actor, {}).items()}
        sec = {
            'wars': wars_out, 'goals': goals_out, 'episodes': ep_out,
            'war_rights': rights,
            'capitulation': deepcopy(self.capitulation.get(actor, {'open': False})),
        }
        while len(json.dumps(sec, ensure_ascii=False).encode('utf-8')) > self.context_bytes:
            if sec['episodes']:
                sec['episodes'].pop(0)
            elif sec['goals']:
                sec['goals'].pop(next(iter(sec['goals'])))
            else:
                break
        return sec

    def _goal_status(self, gid):
        goal, p = self.goals[gid], self.goal_progress[gid]
        if p['achieved'] is not None:
            return 'achieved'
        if goal['kind'] == 'survive' and (goal['side'] in self.capitulated or self.sim.turn > goal['until_turn']):
            return 'failed'
        if goal.get('deadline') is not None and self.sim.turn > goal['deadline']:
            return 'expired'
        return 'open'

    def summary(self):
        return {
            'leverage': {wk: {s: {'leverage': r['leverage'], 'band': r['band'], 'components': dict(r['components'])}
                              for s, r in sorted(sides.items())}
                         for wk, sides in sorted(self.leverage.items())},
            'goals': {gid: {**deepcopy(self.goal_progress[gid]), 'status': self._goal_status(gid)}
                      for gid in sorted(self.goals)},
            'episodes': {k: deepcopy(row)
                         for k, row in sorted(self.episodes.items())},
            'capitulation': deepcopy(self.capitulation),
            'capitulated': sorted(self.capitulated),
        }

    def evidence(self, actor):
        from world_simulation.core.journal_index import get_journal_index
        for rec_turn, _, entry in get_journal_index(self.sim).for_kinds(
                ('wd_goal_achieved', 'wd_peace_decision'), ordered=True):
            delivered = rec_turn + 1
            if delivered > self.sim.turn:
                continue
            if entry['kind'] == 'wd_goal_achieved' and entry.get('side') == actor:
                yield {**entry, 'id': f"wd_goal/{rec_turn}/{entry['goal']}",
                       'turn': delivered, 'observed': rec_turn, 'source': 'расширенная цель войны'}
            elif entry['kind'] == 'wd_peace_decision' and entry.get('side') == actor:
                yield {**entry, 'id': f"wd_peace/{rec_turn}/{entry.get('uid', '')}",
                       'turn': delivered, 'observed': rec_turn, 'source': 'решение по мирным условиям'}

    def _state_dict(self):
        return {
            'leverage': {wk: {s: deepcopy(r) for s, r in sorted(sides.items())}
                         for wk, sides in sorted(self.leverage.items())},
            'losses': {a: self.losses.get(a, 0) for a in self.actors},
            'prisoners_held': {a: self.prisoners_held.get(a, 0) for a in self.actors},
            'goal_progress': {g: dict(self.goal_progress[g]) for g in sorted(self.goal_progress)},
            'activated': sorted(self.activated),
            'episodes': {k: deepcopy(self.episodes[k]) for k in sorted(self.episodes)},
            'zone_active': dict(sorted(self.zone_active.items())),
            'war_rights': {h: {a: dict(r) for a, r in sorted(row.items())}
                           for h, row in sorted(self.war_rights.items())},
            'capitulation': {s: deepcopy(self.capitulation[s]) for s in sorted(self.capitulation)},
            'capitulated': dict(sorted(self.capitulated.items())),
            'pending_inst_ops': deepcopy(self.pending_inst_ops),
        }

    def snapshot(self):
        return self._state_dict()

    def _validate_entry(self, e):
        kind = e['kind']
        if kind == 'wd_metrics':
            require(isinstance(e.get('losses_delta'), dict) and isinstance(e.get('prisoners_held'), dict),
                    'Неверное событие wd_metrics')
        elif kind == 'wd_leverage':
            require(isinstance(e.get('war'), str) and isinstance(e.get('side'), str)
                    and type(e.get('leverage')) in (int, float) and isinstance(e.get('components'), dict)
                    and isinstance(e.get('demands'), list),
                    'Неверное событие wd_leverage')
        elif kind == 'wd_goal':
            require(e.get('goal') in self.goals and integer(e.get('streak'))
                    and type(e.get('satisfied')) is bool
                    and (e.get('achieved') is None or integer(e['achieved'], 1)),
                    'Неверное событие wd_goal')
        elif kind == 'wd_activated':
            require(isinstance(e.get('uid'), str), 'Неверное событие wd_activated')
        elif kind == 'wd_episode':
            require(isinstance(e.get('row'), dict) and isinstance(e['row'].get('id'), str)
                    and e['row'].get('ep_kind') in ('payment', 'zone')
                    and type(e['row'].get('punished')) is bool,
                    'Неверное событие wd_episode')
        elif kind == 'wd_zone_active':
            require(isinstance(e.get('active'), dict), 'Неверное событие wd_zone_active')
        elif kind == 'wd_war_right':
            require(e.get('holder') in self.actors and e.get('against') in self.actors
                    and integer(e.get('until'), 1) and type(e.get('used')) is bool,
                    'Неверное событие wd_war_right')
        elif kind == 'wd_capitulation':
            require(e.get('side') in self.actors and type(e.get('open')) is bool
                    and e.get('unlock') in ('partial_capitulation', 'full_capitulation'),
                    'Неверное событие wd_capitulation')
        elif kind == 'wd_inst_queue':
            require(isinstance(e.get('ops'), list), 'Неверное событие wd_inst_queue')

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == set(self._state_dict().keys()),
                'Некорректный снимок war_dynamics')
        self._reset_state()
        for batch in [r['entries'] for r in journal] + [planning]:
            for e in batch:
                if e['kind'] in WD_EVENTS:
                    self._validate_entry(e)
                    self._apply_event(e)
        require(self._state_dict() == state, 'Снимок war_dynamics расходится с журналом событий')

        sim = self.sim
        for batch in [r['entries'] for r in journal] + [planning]:
            for e in batch:
                if e['kind'] == 'wd_route_terms' and e.get('route') in sim.routes:
                    route = sim.routes[e['route']]
                    auth = e.get('authorized')
                    require(isinstance(e.get('authority'), str)
                            and (auth is None or isinstance(auth, list)), 'Неверное событие wd_route_terms')
                    sim.routes[e['route']] = replace(route, authority=e['authority'],
                                                     authorized=list(auth) if auth is not None else None)
                elif e['kind'] == 'wd_offer_terms' and e.get('offer') in sim.offers:
                    offer = sim.offers[e['offer']]
                    auth = e.get('authorized')
                    require(auth is None or isinstance(auth, list), 'Неверное событие wd_offer_terms')
                    sim.offers[e['offer']] = replace(offer, authorized=list(auth) if auth is not None else None)
        if sim.map is not None:
            chain = dict(self.initial_map_owners)
            touched = set()
            for batch in [r['entries'] for r in journal] + [planning]:
                for e in batch:
                    if e['kind'] == 'dip_owner_transfer' and e.get('node') in chain:
                        chain[e['node']] = e['to_owner']
                        touched.add(e['node'])
                    elif e['kind'] == 'institution_secession' and e.get('node') in chain:
                        chain[e['node']] = e['to_owner']
                        touched.add(e['node'])
            for n in touched:
                sim.map['places'][n]['owner'] = chain[n]


def tdef_role(wd, tdef, role):
    rf = tdef.get('role_fields', {})
    if role in rf:
        return rf[role]
    return role if role in tdef.get('fields', {}) else None
