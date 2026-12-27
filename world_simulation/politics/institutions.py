"""Универсальные институты власти: органы и голосования, фракции, легитимность, бунты, права регионов."""

from collections import deque
from copy import deepcopy
import math

from world_simulation.core.goal_overlays import reapply_goal_minima
from world_simulation.core.model import integer, require
from world_simulation.world.demography import allocate

FORMATIONS = ('election', 'appoint', 'inherit', 'rotation')
OPS = {
    '<=': lambda a, b: a <= b, '>=': lambda a, b: a >= b,
    '<': lambda a, b: a < b, '>': lambda a, b: a > b, '==': lambda a, b: a == b,
}
DEFAULT_RIGHTS = ('tax', 'justice', 'levy', 'foreign')
SEVERITY = ('rebellion', 'disobey', 'tax_refusal', 'strike')


def clamp(v, lo=0.0, hi=100.0):
    return max(lo, min(hi, round(v, 4)))


def req_met(req, policies):
    return OPS[req['op']](policies.get(req['dim'], 0), req['value'])


class Institutions:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) == {'polities'}, 'institutions: нужен только блок polities')
        raw_pol = data.get('polities')
        require(isinstance(raw_pol, dict) and raw_pol and sim.council is not None,
                'institutions.polities: требуется непустой объект и actors')
        self.initial_map_owners = ({n: sim.map['places'][n].get('owner') for n in sorted(sim.map['places'])}
                                   if sim.map is not None else {})
        self.polity_cfg = {}
        self.state = {}
        self._base_goals = None
        for actor, row in sorted(raw_pol.items()):
            require(isinstance(row, dict) and actor in sim.council.resources
                    and set(row) <= {
                        'ruler', 'ruler_faction', 'form', 'policies', 'factions', 'organs', 'enact',
                        'vote_threshold', 'pass_bias', 'influence_scale', 'req_score', 'faction_mandate_floor',
                        'proposals', 'stability', 'regimes', 'coup', 'response', 'disorders', 'regions',
                        'admin', 'reforms',
                    }, f'institutions.{actor}: неверные поля политии или ключ вне council')
            self.polity_cfg[actor] = self._parse_polity(actor, row)
        self.owners = dict(self.initial_map_owners)
        for actor in self.polity_cfg:
            self.state[actor] = self._init_state(actor)
        reapply_goal_minima(sim)

    # --- Разбор и валидация конфигурации ---

    def _parse_polity(self, actor, row):
        sim = self.sim
        factions_raw = row.get('factions', {})
        require(isinstance(factions_raw, dict) and factions_raw, f'{actor}: нужны factions')
        factions = {}
        for fkey, fr in sorted(factions_raw.items()):
            require(isinstance(fkey, str) and fkey and isinstance(fr, dict) and set(fr) <= {
                'support', 'influence', 'weights', 'policy_weights', 'war_weight', 'requirements',
            }, f'{actor}.factions.{fkey}: неверные поля фракции')
            support = fr.get('support', 50.0)
            inf = fr.get('influence', 0)
            w = fr.get('weights', {})
            pw = fr.get('policy_weights', {})
            ww = fr.get('war_weight', 0)
            reqs = fr.get('requirements', [])
            require(type(support) in (int, float) and 0 <= support <= 100 and integer(inf)
                    and isinstance(w, dict) and all(isinstance(k, str) and type(v) in (int, float) for k, v in w.items())
                    and isinstance(pw, dict) and all(isinstance(k, str) and type(v) in (int, float) for k, v in pw.items())
                    and type(ww) in (int, float) and isinstance(reqs, list),
                    f'{actor}.factions.{fkey}: неверные числа фракции')
            clean_reqs = []
            for req in reqs:
                require(isinstance(req, dict) and set(req) <= {'dim', 'op', 'value', 'bonus', 'penalty'}
                        and isinstance(req.get('dim'), str) and req.get('op') in OPS
                        and type(req.get('value')) in (int, float)
                        and type(req.get('bonus', 3.0)) in (int, float) and type(req.get('penalty', -4.0)) in (int, float),
                        f'{actor}.factions.{fkey}: неверное требование')
                clean_reqs.append({'dim': req['dim'], 'op': req['op'], 'value': req['value'],
                                   'bonus': float(req.get('bonus', 3.0)), 'penalty': float(req.get('penalty', -4.0))})
            factions[fkey] = {'support': float(support), 'influence': inf,
                              'weights': {k: float(v) for k, v in w.items()},
                              'policy_weights': {k: float(v) for k, v in pw.items()},
                              'war_weight': float(ww), 'requirements': clean_reqs}
        default_ruler_faction = next(iter(sorted(factions)))
        ruler_faction = row.get('ruler_faction', default_ruler_faction)
        require(ruler_faction is None or ruler_faction in factions, f'{actor}.ruler_faction: вне factions')
        ruler = row.get('ruler', actor)
        require(isinstance(ruler, str) and ruler, f'{actor}.ruler: строка')
        form = row.get('form', 'base')
        policies = row.get('policies', {})
        require(isinstance(form, str) and form and isinstance(policies, dict)
                and all(isinstance(k, str) and type(v) in (int, float) for k, v in policies.items()),
                f'{actor}: неверные form/policies')

        regimes_raw = row.get('regimes', {})
        require(isinstance(regimes_raw, dict), f'{actor}.regimes: объект')
        regimes = {}
        for fkey, fr in regimes_raw.items():
            require(isinstance(fkey, str) and fkey and isinstance(fr, dict) and set(fr) <= {'policies', 'legitimacy_base'}
                    and isinstance(fr.get('policies', {}), dict)
                    and all(isinstance(k, str) and type(v) in (int, float) for k, v in fr.get('policies', {}).items()),
                    f'{actor}.regimes.{fkey}: неверный режим')
            regimes[fkey] = {'policies': dict(fr.get('policies', {}))}

        organs_raw = row.get('organs', {})
        require(isinstance(organs_raw, dict) and organs_raw, f'{actor}: нужен хотя бы один орган в organs')
        organs = {}
        for okey, org in sorted(organs_raw.items()):
            require(isinstance(okey, str) and okey and isinstance(org, dict) and set(org) <= {
                'seats', 'formation', 'term_turns', 'holders', 'appoint_faction', 'quorum', 'majority',
                'veto_factions', 'vote_every', 'legislative',
            }, f'{actor}.organs.{okey}: неверные поля органа')
            seats = org.get('seats', 1)
            formation = org.get('formation', 'election')
            term = org.get('term_turns', 4)
            quorum = org.get('quorum', 1)
            majority = org.get('majority', 1)
            veto_f = org.get('veto_factions', [])
            vote_every = org.get('vote_every', 1)
            legislative = org.get('legislative', True)
            holders = org.get('holders')
            require(integer(seats, 1) and formation in FORMATIONS and integer(term, 1)
                    and integer(quorum, 1) and quorum <= seats
                    and (integer(majority, 1) or (type(majority) in (int, float) and 0 < majority < 1))
                    and isinstance(veto_f, list) and all(v in factions for v in veto_f)
                    and integer(vote_every, 1) and type(legislative) is bool
                    and (holders is None or (isinstance(holders, list) and len(holders) == seats
                                             and all(h in factions or h is None for h in holders)))
                    and (org.get('appoint_faction') is None or org['appoint_faction'] in factions),
                    f'{actor}.organs.{okey}: неверные параметры')
            organs[okey] = {
                'seats': seats, 'formation': formation, 'term_turns': term, 'holders': holders,
                'appoint_faction': org.get('appoint_faction') or ruler_faction or default_ruler_faction,
                'quorum': quorum, 'majority': majority, 'veto_factions': sorted(veto_f),
                'vote_every': vote_every, 'legislative': legislative,
            }

        enact = row.get('enact', {})
        require(isinstance(enact, dict) and set(enact) <= {'mode', 'ruler_veto'}
                and enact.get('mode', 'all') in ('all', 'any', 'majority')
                and type(enact.get('ruler_veto', False)) is bool, f'{actor}.enact: неверные правила')
        enact_clean = {'mode': enact.get('mode', 'all'), 'ruler_veto': enact.get('ruler_veto', False)}

        vt = row.get('vote_threshold', 0.0)
        pb = row.get('pass_bias', 0.0)
        isc = row.get('influence_scale', 0.05)
        rs = row.get('req_score', 6.0)
        mmf = row.get('faction_mandate_floor')
        require(all(type(v) in (int, float) for v in (vt, pb, isc, rs))
                and (mmf is None or (type(mmf) in (int, float) and 0 <= mmf <= 100)),
                f'{actor}: неверные пороги голосования/мандата')

        proposals = row.get('proposals', [])
        require(isinstance(proposals, list), f'{actor}.proposals: список')
        seen_pid = set()
        clean_props = []
        for p in proposals:
            require(isinstance(p, dict) and set(p) <= {
                'id', 'vector', 'policy_delta', 'policy_set', 'influence_delta', 'legitimacy_delta',
                'reform', 'align_constitution', 'goal_minimum', 'law_turns', 'propose_on', 'ttl',
                'mandate_turns', 'reform_unrest_drop',
            }, f'{actor}.proposals: неверные поля предложения')
            pid = p.get('id')
            pon = p.get('propose_on', [])
            ttl = p.get('ttl')
            lt = p.get('law_turns')
            require(isinstance(pid, str) and pid and pid not in seen_pid
                    and isinstance(pon, list) and all(integer(t, 1) for t in pon)
                    and isinstance(p.get('vector', {}), dict)
                    and all(isinstance(k, str) and type(v) in (int, float) for k, v in p.get('vector', {}).items())
                    and isinstance(p.get('policy_delta', {}), dict)
                    and all(isinstance(k, str) and type(v) in (int, float) for k, v in p.get('policy_delta', {}).items())
                    and isinstance(p.get('policy_set', {}), dict)
                    and all(isinstance(k, str) and type(v) in (int, float) for k, v in p.get('policy_set', {}).items())
                    and isinstance(p.get('influence_delta', {}), dict)
                    and all(k in factions and integer(v) for k, v in p.get('influence_delta', {}).items())
                    and type(p.get('legitimacy_delta', 0)) in (int, float)
                    and type(p.get('reform', False)) is bool and type(p.get('align_constitution', False)) is bool
                    and isinstance(p.get('goal_minimum', {}), dict)
                    and all(isinstance(k, str) and integer(v) for k, v in p.get('goal_minimum', {}).items())
                    and (lt is None or integer(lt, 1)) and (ttl is None or integer(ttl, 1))
                    and integer(p.get('mandate_turns', 0))
                    and type(p.get('reform_unrest_drop', 20)) in (int, float),
                    f'{actor}.proposals.{pid}: неверные значения')
            seen_pid.add(pid)
            clean_props.append({
                'id': pid, 'vector': dict(p.get('vector', {})), 'policy_delta': dict(p.get('policy_delta', {})),
                'policy_set': dict(p.get('policy_set', {})),
                'influence_delta': dict(p.get('influence_delta', {})),
                'legitimacy_delta': float(p.get('legitimacy_delta', 0)),
                'reform': p.get('reform', False), 'align_constitution': p.get('align_constitution', False),
                'goal_minimum': dict(p.get('goal_minimum', {})), 'law_turns': lt,
                'propose_on': sorted(pon), 'ttl': ttl, 'mandate_turns': p.get('mandate_turns', 0),
                'reform_unrest_drop': float(p.get('reform_unrest_drop', 20)),
            })

        st = row.get('stability', {})
        require(isinstance(st, dict) and set(st) <= {
            'legitimacy', 'obedience', 'legitimacy_policy_weights', 'support_leg_weight',
            'gap_penalty', 'hunger_leg_weight', 'obedience_weight', 'unrest_policy_weights',
            'unrest_hunger_gain', 'unrest_war_gain', 'unrest_decay',
        }, f'{actor}.stability: неверные поля')
        st_clean = {
            'legitimacy': clamp(st.get('legitimacy', 65.0)),
            'obedience': clamp(st.get('obedience', 70.0)),
            'legitimacy_policy_weights': {k: float(v) for k, v in st.get('legitimacy_policy_weights', {}).items()},
            'support_leg_weight': float(st.get('support_leg_weight', 0.05)),
            'justice_relief': float(st.get('justice_relief', 0.3)),
            'gap_penalty': float(st.get('gap_penalty', 4.0)),
            'hunger_leg_weight': float(st.get('hunger_leg_weight', 5.0)),
            'obedience_weight': float(st.get('obedience_weight', 0.1)),
            'unrest_policy_weights': {k: float(v) for k, v in st.get('unrest_policy_weights', {}).items()},
            'unrest_hunger_gain': float(st.get('unrest_hunger_gain', 6.0)),
            'unrest_war_gain': float(st.get('unrest_war_gain', 0.2)),
            'unrest_decay': float(st.get('unrest_decay', 0.5)),
        }
        for k in ('legitimacy_policy_weights', 'unrest_policy_weights'):
            require(all(type(v) in (int, float) for v in st_clean[k].values()), f'{actor}.stability.{k}: числа')

        coup = row.get('coup')
        coup_clean = None
        if coup is not None:
            require(isinstance(coup, dict) and set(coup) <= {
                'at_legitimacy', 'cooldown_turns', 'new_legitimacy', 'form', 'ruler_label', 'legitimate', 'rearm_at',
            } and (coup.get('form') is None or coup['form'] in regimes), f'{actor}.coup: неверные поля')
            coup_clean = {
                'at_legitimacy': float(coup.get('at_legitimacy', 25.0)),
                'cooldown_turns': coup.get('cooldown_turns', 5),
                'new_legitimacy': clamp(coup.get('new_legitimacy', 40.0)),
                'form': coup.get('form'), 'ruler_label': coup.get('ruler_label'),
                'legitimate': coup.get('legitimate', False), 'rearm_at': float(coup.get('rearm_at', 60.0)),
            }
            require(integer(coup_clean['cooldown_turns'], 1), f'{actor}.coup.cooldown_turns: >= 1')

        resp = row.get('response')
        resp_clean = None
        if resp is not None:
            require(isinstance(resp, dict) and set(resp) <= {
                'mode', 'unrest_at', 'legitimacy_at', 'cooldown_turns', 'rearm_unrest', 'reform_unrest_drop',
                'reform_legitimacy_gain', 'reform_policy_delta', 'repress_unrest_drop',
                'repress_legitimacy_loss', 'repress_policy_add', 'repress_obedience_gain',
            } and resp.get('mode', 'none') in ('none', 'compromise', 'repression'), f'{actor}.response: неверные поля')
            resp_clean = {
                'mode': resp.get('mode', 'none'), 'unrest_at': float(resp.get('unrest_at', 60.0)),
                'legitimacy_at': float(resp.get('legitimacy_at', 40.0)),
                'cooldown_turns': resp.get('cooldown_turns', 6),
                'rearm_unrest': float(resp.get('rearm_unrest', resp.get('unrest_at', 60.0) - 10)),
                'reform_unrest_drop': float(resp.get('reform_unrest_drop', 25)),
                'reform_legitimacy_gain': float(resp.get('reform_legitimacy_gain', 10)),
                'reform_policy_delta': {k: float(v) for k, v in resp.get('reform_policy_delta', {}).items()},
                'repress_unrest_drop': float(resp.get('repress_unrest_drop', 30)),
                'repress_legitimacy_loss': float(resp.get('repress_legitimacy_loss', 15)),
                'repress_policy_add': float(resp.get('repress_policy_add', 1)),
                'repress_obedience_gain': float(resp.get('repress_obedience_gain', 5)),
            }
            require(integer(resp_clean['cooldown_turns'], 1), f'{actor}.response.cooldown_turns: >= 1')

        dis = row.get('disorders', {})
        require(isinstance(dis, dict) and set(dis) <= {
            'strike_at', 'tax_refusal_at', 'disobey_at', 'rebellion_at', 'clear_at',
            'strike_output_factor', 'tax_refusal_factor', 'rebellion', 'secede_target',
            'autonomy_relief', 'concession_autonomy', 'post_secede_drop', 'nodes',
        }, f'{actor}.disorders: неверные поля')
        dis_nodes = dis.get('nodes')
        require(dis_nodes is None or (isinstance(dis_nodes, list) and all(n in sim.nodes for n in dis_nodes)),
                f'{actor}.disorders.nodes: узлы карты или null')
        dis_clean = {
            'nodes': list(dis_nodes) if dis_nodes is not None else None,
            'strike_at': float(dis.get('strike_at', 45.0)),
            'tax_refusal_at': float(dis.get('tax_refusal_at', 60.0)),
            'disobey_at': float(dis.get('disobey_at', 65.0)),
            'rebellion_at': float(dis.get('rebellion_at', 85.0)),
            'clear_at': float(dis.get('clear_at', 30.0)),
            'strike_output_factor': float(dis.get('strike_output_factor', 0.4)),
            'tax_refusal_factor': float(dis.get('tax_refusal_factor', 0.25)),
            'rebellion': dis.get('rebellion', 'autonomy'),
            'secede_target': dis.get('secede_target'),
            'autonomy_relief': float(dis.get('autonomy_relief', 40)),
            'concession_autonomy': dis.get('concession_autonomy', 30),
            'post_secede_drop': float(dis.get('post_secede_drop', 50)),
        }
        require(dis_clean['rebellion'] in ('autonomy', 'secede') and integer(dis_clean['concession_autonomy'], 1)
                and all(0 <= dis_clean[k] <= 100 for k in ('strike_at', 'tax_refusal_at', 'disobey_at', 'rebellion_at', 'clear_at')),
                f'{actor}.disorders: неверные значения')

        regions_raw = row.get('regions', {})
        require(isinstance(regions_raw, dict) and set(regions_raw) <= set(sim.nodes), f'{actor}.regions: узлы карты')
        regions = {}
        allowed_rights = set(DEFAULT_RIGHTS)
        for rkey, rr in regions_raw.items():
            require(isinstance(rr, dict) and set(rr) <= {'autonomy', 'local_actor', 'faction', 'rights'}
                    and integer(rr.get('autonomy', 0)) and rr.get('autonomy', 0) <= 100
                    and isinstance(rr.get('local_actor', rkey), str)
                    and (rr.get('faction') is None or rr['faction'] in factions)
                    and isinstance(rr.get('rights', {}), dict),
                    f'{actor}.regions.{rkey}: неверные права региона')
            rights_in = rr.get('rights', {})
            require(set(rights_in) <= allowed_rights and all(type(v) is bool for v in rights_in.values()),
                    f'{actor}.regions.{rkey}.rights: разрешены tax, justice, levy, foreign (bool)')
            rights = {r: rights_in.get(r, True) for r in DEFAULT_RIGHTS}
            regions[rkey] = {'autonomy': rr.get('autonomy', 0),
                             'local_actor': rr.get('local_actor', rkey),
                             'faction': rr.get('faction'), 'rights': rights}

        admin = row.get('admin', {})
        require(isinstance(admin, dict) and set(admin) <= {
            'center', 'max_distance', 'pool_resource', 'upkeep_per_region', 'reform_min_legitimacy',
            'reform_power', 'autonomy_resist_weight', 'faction_resist_weight', 'distance_power_loss',
        }, f'{actor}.admin: неверные поля')
        center = admin.get('center') or (next(iter(sorted(regions))) if regions else (sim.nodes[0] if sim.nodes else None))
        pool_res = admin.get('pool_resource')
        require(center in sim.nodes and integer(admin.get('max_distance', 3), 1)
                and (pool_res is None or pool_res in sim.council.resources[actor])
                and integer(admin.get('upkeep_per_region', 0)),
                f'{actor}.admin: неверный центр или лимиты')
        admin_clean = {
            'center': center, 'max_distance': admin.get('max_distance', 3),
            'pool_resource': pool_res, 'upkeep_per_region': admin.get('upkeep_per_region', 0),
            'reform_min_legitimacy': float(admin.get('reform_min_legitimacy', 35.0)),
            'reform_power': float(admin.get('reform_power', 50.0)),
            'autonomy_resist_weight': float(admin.get('autonomy_resist_weight', 0.6)),
            'faction_resist_weight': float(admin.get('faction_resist_weight', 0.4)),
            'distance_power_loss': float(admin.get('distance_power_loss', 3.0)),
        }

        reforms = row.get('reforms', [])
        require(isinstance(reforms, list), f'{actor}.reforms: список')
        for rf in reforms:
            require(isinstance(rf, dict) and set(rf) <= {
                'turn', 'node', 'action', 'right', 'value', 'autonomy', 'step', 'viceroy',
            } and integer(rf.get('turn'), 1) and rf.get('node') in regions
                    and rf.get('action') in ('revoke_autonomy', 'set_autonomy', 'appoint_viceroy', 'grant_right', 'revoke_right'),
                    f'{actor}.reforms: неверная реформа')

        return {
            'ruler': ruler, 'ruler_faction': ruler_faction, 'form': form, 'policies': {k: float(v) for k, v in policies.items()},
            'factions': factions, 'organs': organs, 'enact': enact_clean, 'vote_threshold': float(vt),
            'pass_bias': float(pb), 'influence_scale': float(isc), 'req_score': float(rs),
            'faction_mandate_floor': mmf, 'proposals': clean_props, 'stability': st_clean,
            'regimes': regimes, 'coup': coup_clean, 'response': resp_clean, 'disorders': dis_clean,
            'regions': regions, 'admin': admin_clean, 'reforms': reforms,
        }

    # --- Состояние и инициализация ---

    def _holder(self, node):
        if self.sim.units is not None:
            return self.sim.units.node_holder(node)
        return self.initial_map_owners.get(node)

    def _fill_initial_seats(self, org, cfg):
        if org['holders'] is not None:
            return list(org['holders'])
        if org['formation'] in ('appoint', 'inherit'):
            return [org['appoint_faction']] * org['seats']
        if org['formation'] == 'rotation':
            names = sorted(cfg['factions'])
            return [names[i % len(names)] for i in range(org['seats'])]
        alloc = allocate(org['seats'], {f: cfg['factions'][f]['support'] for f in cfg['factions']})
        result = []
        for f in sorted(alloc):
            result.extend([f] * alloc[f])
        return result[:org['seats']]

    def _init_state(self, actor):
        cfg = self.polity_cfg[actor]
        organ_holders = {k: self._fill_initial_seats(org, cfg) for k, org in cfg['organs'].items()}
        nodes_tracked = sorted(set(cfg['regions']) | {n for n in self.sim.nodes if self._holder(n) == actor})
        return {
            'ruler': cfg['ruler'], 'ruler_faction': cfg['ruler_faction'],
            'active_form': cfg['form'], 'constitutional_form': cfg['form'],
            'legitimacy': cfg['stability']['legitimacy'], 'obedience': cfg['stability']['obedience'],
            'policies': dict(cfg['policies']),
            'factions': {f: {'support': row['support'], 'influence': row['influence']}
                         for f, row in cfg['factions'].items()},
            'organs': organ_holders,
            'pending': [], 'active_laws': [], 'mandate_until': 0,
            'unrest': {n: 0.0 for n in nodes_tracked}, 'crises': {},
            'last_coup_turn': -1000, 'last_response_turn': -1000, 'apparatus': 1.0,
            'coup_latched': False, 'response_latched': False,
            'regions': {n: {'autonomy': r['autonomy'], 'rights': dict(r['rights']), 'local_actor': r['local_actor'],
                            'faction': r['faction']} for n, r in cfg['regions'].items()},
        }

    # --- Публичные факторы для других модулей ---

    def output_factor(self, node):
        factor = 1.0
        for pol in self.state.values():
            cr = pol['crises'].get(node)
            if cr and 'strike' in cr['acted']:
                factor *= self._dis_cfg_for_node(node)['strike_output_factor']
        return round(factor, 4)

    def _dis_cfg_for_node(self, node):
        for actor, cfg in self.polity_cfg.items():
            if node in cfg['regions'] or self._holder(node) == actor:
                return cfg['disorders']
        return {'strike_output_factor': 0.4, 'tax_refusal_factor': 0.25}

    def tax_factor(self, node):
        factor = 1.0
        for actor, pol in self.state.items():
            reg = pol['regions'].get(node)
            if reg is not None:
                if reg['rights']['tax']:
                    factor *= 1.0 - 0.8 * (reg['autonomy'] / 100.0)
                cr = pol['crises'].get(node)
                if cr and 'tax_refusal' in cr['acted']:
                    factor *= self.polity_cfg[actor]['disorders']['tax_refusal_factor']
        return max(0.0, min(1.0, round(factor, 4)))

    def unit_refuses_order(self, key, order, note):
        sim = self.sim
        if sim.units is None or key not in sim.units.forms:
            return False
        node = sim.units.forms[key].node
        action = order.action
        for actor, pol in self.state.items():
            cr = pol['crises'].get(node)
            if (cr and 'disobey' in cr['acted'] and order.authority == actor
                    and action not in ('retreat', 'surrender', 'surrender_unit', 'stop', 'rest')):
                note('unit_disobedient', key, 'Гарнизон отказывается повиноваться дальнему центру',
                     unit=key, node=node, order=action, reason='garrison_disobedience')
                return True
            reg = pol['regions'].get(node)
            if (action == 'reinforce' and reg is not None and not reg['rights']['levy']
                    and order.authority == actor and order.authority != reg['local_actor']):
                note('unit_disobedient', key, 'Местный набор ограничен правом автономного региона на набор',
                     unit=key, node=node, order=action, reason='levy_right')
                return True
        return False

    def foreign_policy_owner(self, polity, node):
        pol = self.state.get(polity)
        if pol is None:
            return polity
        reg = pol['regions'].get(node)
        if reg is not None and reg['rights']['foreign']:
            return reg['local_actor']
        return polity

    def goal_minima_by_actor(self):
        result = {}
        for actor, pol in self.state.items():
            if actor not in self.sim.council.resources:
                continue
            mapping = {}
            for law in pol['active_laws']:
                for res, val in law['goal_minimum'].items():
                    mapping[res] = max(mapping.get(res, val), val)
            if mapping:
                result[actor] = mapping
        return result

    # --- Голоса фракций и решения ---

    def faction_score(self, polity, fkey, item, after_policies=None):
        pol = self.state[polity]
        cfg = self.polity_cfg[polity]
        fcfg = cfg['factions'][fkey]
        fstate = pol['factions'][fkey]
        score = sum(fcfg['weights'].get(d, 0.0) * v for d, v in item['vector'].items())
        score += fstate['influence'] * cfg['influence_scale'] + cfg['pass_bias']
        before = pol['policies'] if after_policies is None else after_policies
        for req in fcfg['requirements']:
            before_ok = req_met(req, pol['policies'])
            after_ok = req_met(req, before)
            if not after_ok:
                score -= cfg['req_score']
            elif not before_ok and after_ok:
                score += cfg['req_score']
        return round(score, 4)

    def _proposal_vote(self, polity, fkey, item):
        pol = self.state[polity]
        after = self._hypothetical_policies(pol['policies'], item)
        score = self.faction_score(polity, fkey, item, after)
        return score >= self.polity_cfg[polity]['vote_threshold']

    @staticmethod
    def _hypothetical_policies(policies, item):
        after = dict(policies)
        for k, dv in item['policy_delta'].items():
            after[k] = round(after.get(k, 0.0) + dv, 4)
        for k, val in item['policy_set'].items():
            after[k] = round(val, 4)
        return after

    def _form_seats(self, actor, okey, turn, initial=False):
        cfg = self.polity_cfg[actor]
        org = cfg['organs'][okey]
        pol = self.state[actor]
        formation = org['formation']
        if formation == 'election':
            weights = {f: pol['factions'][f]['support'] for f in cfg['factions']}
            alloc = allocate(org['seats'], weights)
            seats = []
            for f in sorted(alloc):
                seats.extend([f] * alloc[f])
            return seats[:org['seats']]
        if formation == 'rotation':
            names = sorted(cfg['factions'])
            shift = (turn // org['term_turns']) % len(names)
            return [names[(shift + i) % len(names)] for i in range(org['seats'])]
        appoint = org['appoint_faction'] if formation == 'appoint' else (
            pol['ruler_faction'] or org['appoint_faction'])
        return [appoint] * org['seats']

    def _refill_organ(self, actor, okey, turn, reason, note):
        pol = self.state[actor]
        seats = self._form_seats(actor, okey, turn)
        old = list(pol['organs'][okey])
        if seats != old:
            pol['organs'][okey] = seats
            note('organ_reformed', okey, 'Изменился состав органа власти',
                 organ=okey, polity=actor, previous=old, holders=list(seats), reason=reason, form=pol['active_form'])

    # --- Основная фаза хода (begin_turn, до выдачи и приказов) ---

    def advance(self, turn, note):
        self._sync_map_state()
        for actor, cfg in sorted(self.polity_cfg.items()):
            pol = self.state[actor]
            # Административный аппарат и его оплата
            self._advance_admin(actor, turn, note)

            # Порог утраты мандата фракции и плановое переформирование органов
            floor = cfg['faction_mandate_floor']
            for okey, org in sorted(cfg['organs'].items()):
                if floor is not None:
                    lost_factions = {f for f in cfg['factions'] if pol['factions'][f]['support'] < floor}
                    cur = pol['organs'][okey]
                    if lost_factions and any(h in lost_factions for h in cur):
                        pol['organs'][okey] = [None if h in lost_factions else h for h in cur]
                        note('mandate_lost', okey, 'Фракции утратили мандат в органе власти',
                             organ=okey, polity=actor, factions=sorted(lost_factions), support_threshold=floor)
                        self._refill_organ(actor, okey, turn, 'mandate_lost', note)
                if turn > 1 and turn % org['term_turns'] == 0:
                    self._refill_organ(actor, okey, turn, 'term_rotation', note)

            # Голосования органов по очереди предложений
            self._propose_scheduled(actor, turn)
            for okey, org in sorted(cfg['organs'].items()):
                if turn % org['vote_every'] != 0:
                    continue
                results = {}
                for item in sorted(pol['pending'], key=lambda i: (i['proposed_turn'], i['uid'])):
                    if okey in item['votes']:
                        continue
                    yes, no = 0, 0
                    veto_hit = False
                    for holder in pol['organs'][okey]:
                        if holder is None:
                            continue
                        vote_yes = self._proposal_vote(actor, holder, item)
                        if vote_yes:
                            yes += 1
                        else:
                            no += 1
                            if holder in org['veto_factions']:
                                veto_hit = True
                    turnout = yes + no
                    quorum_ok = turnout >= org['quorum']
                    maj = org['majority']
                    needed = maj if type(maj) is int else max(1, math.ceil(maj * turnout))
                    passed = quorum_ok and yes >= needed and not veto_hit
                    results[item['uid']] = {'pid': item['pid'], 'yes': yes, 'no': no,
                                            'vacant': org['seats'] - turnout, 'pass': passed, 'veto': veto_hit}
                    item['votes'][okey] = results[item['uid']]
                if results:
                    note('organ_vote', okey, 'Голосование органа власти по повестке', organ=okey,
                         polity=actor, results=results)

            # Разрешение предложений, у которых есть голоса всех законодательных органов, и срок жизни
            self._resolve_proposals(actor, turn, note)
            self._update_factions_and_stability(actor, turn, note)
            self._disorders_step(actor, turn, note)
            self._coup_step(actor, turn, note)
            self._response_step(actor, turn, note)

            # Применённые реформы автономии/прав из сценарного расписания
            for rf in cfg['reforms']:
                if rf['turn'] == turn:
                    self.reform_region(actor, rf, note)

        wd = getattr(self.sim, 'war_dynamics', None)
        if wd is not None:
            wd.institutions_step(self, note)
        gen = getattr(self.sim, 'generations', None)
        if gen is not None:
            gen.institutions_step(turn, note)
        reapply_goal_minima(self.sim)
        note('institutions_state', 'institutions', 'Снимок институтов власти на начало хода',
             turn=turn, snapshot=self._state_dict())

    def _propose_scheduled(self, actor, turn):
        pol = self.state[actor]
        for p in self.polity_cfg[actor]['proposals']:
            if turn not in p['propose_on']:
                continue
            uid = f'{p["id"]}@{turn}'
            if any(i['uid'] == uid for i in pol['pending']):
                continue
            item = {k: deepcopy(p[k]) for k in (
                'id', 'vector', 'policy_delta', 'policy_set', 'influence_delta', 'legitimacy_delta',
                'reform', 'align_constitution', 'goal_minimum', 'law_turns', 'ttl', 'mandate_turns', 'reform_unrest_drop',
            )}
            item.update({'uid': uid, 'pid': p['id'], 'proposed_turn': turn, 'votes': {}})
            pol['pending'].append(item)

    def _resolve_proposals(self, actor, turn, note):
        cfg = self.polity_cfg[actor]
        pol = self.state[actor]
        leg_organs = sorted(k for k, o in cfg['organs'].items() if o['legislative']) or sorted(cfg['organs'])
        remaining = []
        for item in sorted(pol['pending'], key=lambda i: (i['proposed_turn'], i['uid'])):
            if item['ttl'] is not None and turn - item['proposed_turn'] > item['ttl']:
                note('institution_law', item['uid'], 'Предложение утратило силу по сроку обсуждения',
                     uid=item['uid'], proposal=item['pid'], polity=actor, outcome='expired')
                continue
            votes = item['votes']
            if all(o in votes for o in leg_organs):
                mode = cfg['enact']['mode']
                passed_count = sum(1 for o in leg_organs if votes[o]['pass'])
                if mode == 'all':
                    ok = passed_count == len(leg_organs)
                elif mode == 'any':
                    ok = passed_count >= 1
                else:
                    ok = passed_count * 2 > len(leg_organs)
                ruler_vetoed = False
                if ok and cfg['enact']['ruler_veto'] and pol['ruler_faction'] is not None:
                    after = self._hypothetical_policies(pol['policies'], item)
                    score = self.faction_score(actor, pol['ruler_faction'], item, after)
                    ruler_vetoed = score < cfg['vote_threshold']
                    if ruler_vetoed:
                        ok = False
                if ok:
                    for k, dv in item['policy_delta'].items():
                        pol['policies'][k] = round(pol['policies'].get(k, 0.0) + dv, 4)
                    for k, val in item['policy_set'].items():
                        pol['policies'][k] = round(val, 4)
                    for f, di in item['influence_delta'].items():
                        pol['factions'][f]['influence'] = max(0, pol['factions'][f]['influence'] + di)
                    pol['legitimacy'] = clamp(pol['legitimacy'] + item['legitimacy_delta'])
                    if item['reform'] or item['align_constitution']:
                        pol['constitutional_form'] = pol['active_form']
                    if item['reform']:
                        for n in pol['unrest']:
                            pol['unrest'][n] = clamp(pol['unrest'][n] - item['reform_unrest_drop'])
                    if item['mandate_turns'] > 0:
                        pol['mandate_until'] = max(pol['mandate_until'], turn + item['mandate_turns'])
                    if item['goal_minimum']:
                        pol['active_laws'].append({
                            'uid': item['uid'], 'goal_minimum': dict(item['goal_minimum']),
                            'until': turn + item['law_turns'] if item['law_turns'] else None,
                        })
                    note('institution_law', item['uid'], 'Закон принят институтами власти',
                         uid=item['uid'], proposal=item['pid'], polity=actor, outcome='enacted',
                         votes=votes, policies=dict(pol['policies']))
                else:
                    note('institution_law', item['uid'], 'Предложение отклонено институтами власти',
                         uid=item['uid'], proposal=item['pid'], polity=actor, outcome='rejected',
                         ruler_veto=ruler_vetoed, votes=votes)
                continue
            remaining.append(item)
        pol['pending'] = remaining
        still_active = []
        for law in pol['active_laws']:
            if law['until'] is not None and law['until'] <= turn:
                note('law_expired', law['uid'], 'Истёк срок действия закона-цели', uid=law['uid'], polity=actor)
            else:
                still_active.append(law)
        pol['active_laws'] = still_active

    def _war_losses_last_turn(self, actor):
        sim = self.sim
        if not sim.journal or sim.units is None:
            return 0
        total = 0
        for e in sim.journal[-1]['entries']:
            if e['kind'] in ('battle', 'contact') and e.get('troop_losses'):
                for ukey, lost in e['troop_losses'].items():
                    form = sim.units.forms.get(ukey)
                    if form is not None and form.owner == actor:
                        total += sum(lost.values())
        return total

    def _advance_admin(self, actor, turn, note):
        cfg = self.polity_cfg[actor]
        adm = cfg['admin']
        pol = self.state[actor]
        res = adm['pool_resource']
        per = adm['upkeep_per_region']
        due = per * len(pol['regions'])
        pol['apparatus'] = 1.0
        if res and per and due > 0:
            pool = self.sim.council.resources[actor]
            retained = self.sim.council.retained.get(actor, {})
            pay = min(due, max(0, pool.get(res, 0) - retained.get(res, 0)))
            pool[res] = pool.get(res, 0) - pay
            self.sim.council.net_production[res] = self.sim.council.net_production.get(res, 0) - pay
            pol['apparatus'] = round(pay / due, 4)
            note('institution_admin_upkeep', actor, 'Оплата содержания управленческого аппарата',
                 polity=actor, resource=res, due=due, paid=pay, factor=pol['apparatus'])

    def _update_factions_and_stability(self, actor, turn, note):
        cfg = self.polity_cfg[actor]
        st_cfg = cfg['stability']
        pol = self.state[actor]
        war_losses = self._war_losses_last_turn(actor)
        supports = []
        for fkey in sorted(cfg['factions']):
            fcfg = cfg['factions'][fkey]
            fs = pol['factions'][fkey]
            pol_part = sum(coef * pol['policies'].get(k, 0.0) for k, coef in fcfg['policy_weights'].items())
            req_part = sum(r['bonus'] if req_met(r, pol['policies']) else r['penalty'] for r in fcfg['requirements'])
            war_part = fcfg['war_weight'] * war_losses
            delta = round(pol_part + req_part + war_part, 4)
            old = fs['support']
            fs['support'] = clamp(old + delta)
            supports.append(fs['support'])
            if abs(fs['support'] - old) > 1e-9:
                note('institution_faction', fkey, 'Изменилась поддержка политической фракции',
                     faction=fkey, polity=actor, before=old, support=fs['support'],
                     delta=round(fs['support'] - old, 4), policy_part=round(pol_part, 4),
                     req_part=round(req_part, 4), war_part=round(war_part, 4))

        avg_support = sum(supports) / max(1, len(supports))
        nodes_now = sorted(set(pol['unrest']) | {n for n in self.sim.nodes if self._holder(n) == actor and n in cfg['regions']})
        for n in nodes_now:
            pol['unrest'].setdefault(n, 0.0)

        avg_hunger = 0.0
        for n, u in list(pol['unrest'].items()):
            up_part = sum(coef * pol['policies'].get(k, 0.0) for k, coef in st_cfg['unrest_policy_weights'].items())
            hunger_ratio = 0.0
            if self.sim.settlements is not None and n in self.sim.settlements.sites:
                st = self.sim.settlements.states[n]
                site = self.sim.settlements.sites[n]
                pop = max(1, st.population(site))
                hunger_ratio = st.unserved / pop
            avg_hunger += hunger_ratio
            gain_mult = 1.0
            reg = pol['regions'].get(n)
            if reg is not None and reg['rights']['justice']:
                gain_mult = 1.0 - st_cfg['justice_relief']
            delta_u = up_part * gain_mult + hunger_ratio * st_cfg['unrest_hunger_gain'] + war_losses * st_cfg['unrest_war_gain'] - st_cfg['unrest_decay']
            pol['unrest'][n] = clamp(u + delta_u)

        prev_leg = pol['legitimacy']
        leg_delta = sum(coef * pol['policies'].get(k, 0.0) for k, coef in st_cfg['legitimacy_policy_weights'].items())
        leg_delta += (avg_support - 50.0) * st_cfg['support_leg_weight']
        soc = getattr(self.sim, 'society', None)
        if soc is not None:
            leg_delta += soc.legitimacy_contrib(actor)
        if pol['active_form'] != pol['constitutional_form']:
            leg_delta -= st_cfg['gap_penalty']
        n_count = max(1, len(pol['unrest']))
        leg_delta -= (avg_hunger / n_count) * st_cfg['hunger_leg_weight']
        pol['legitimacy'] = clamp(prev_leg + leg_delta)
        avg_unrest = sum(pol['unrest'].values()) / max(1, len(pol['unrest']))
        pol['obedience'] = clamp(pol['obedience'] + (pol['legitimacy'] - 50.0) * 0.02 - avg_unrest * st_cfg['obedience_weight'])
        note('institution_stability', actor, 'Показатели легитимности и недовольства политии',
             polity=actor, legitimacy=pol['legitimacy'], obedience=pol['obedience'],
             avg_unrest=round(avg_unrest, 4), avg_support=round(avg_support, 4),
             practice_gap=pol['active_form'] != pol['constitutional_form'])

    def _disorders_step(self, actor, turn, note):
        cfg = self.polity_cfg[actor]
        dis = cfg['disorders']
        pol = self.state[actor]
        target_nodes = sorted(pol['unrest']) if dis['nodes'] is None else [n for n in dis['nodes'] if n in pol['unrest']]
        for n in target_nodes:
            u = pol['unrest'][n]
            if n in pol['crises'] and u < dis['clear_at']:
                del pol['crises'][n]
                note('institution_crisis', n, 'Локальный кризис и беспорядки завершились', node=n,
                     polity=actor, phase='resolved', unrest=u)
                continue
            if n not in pol['crises'] and u < dis['strike_at']:
                continue
            cr = pol['crises'].setdefault(n, {'acted': [], 'rebellion_resolved': False})
            checks = [
                ('rebellion', dis['rebellion_at']),
                ('disobey', dis['disobey_at']),
                ('tax_refusal', dis['tax_refusal_at']),
                ('strike', dis['strike_at']),
            ]
            for name, thresh in checks:
                if u >= thresh and name not in cr['acted']:
                    cr['acted'].append(name)
                    note('institution_disorder', n, f'Событие локального недовольства: {name}',
                         node=n, polity=actor, disorder=name, unrest=u, threshold=thresh)
            if 'rebellion' in cr['acted'] and not cr.get('rebellion_resolved'):
                cr['rebellion_resolved'] = True
                self._apply_rebellion(actor, n, turn, note)

    def _apply_rebellion(self, actor, node, turn, note):
        cfg = self.polity_cfg[actor]
        dis = cfg['disorders']
        pol = self.state[actor]
        if dis['rebellion'] == 'secede' and node in self.owners:
            target = dis['secede_target'] or self._find_neighbor_owner(node, self.owners[node])
            valid_targets = set(self.sim.wallets) | set(self.owners.values())
            if target and target != self.owners[node] and target in valid_targets:
                previous_owner = self.owners[node]
                u_old = pol['unrest'][node]
                if self.sim.map is not None and node in self.sim.map['places']:
                    self.sim.map['places'][node]['owner'] = target
                self.owners[node] = target
                pol['unrest'][node] = clamp(pol['unrest'][node] - dis['post_secede_drop'])
                note('institution_secession', node, 'Восставшее поселение перешло к соседней власти',
                     node=node, from_owner=previous_owner, to_owner=target, polity=actor, unrest_before=u_old)
                note('institution_rebellion', node, 'Бунт привёл к смене принадлежности территории без переноса складов',
                     node=node, polity=actor, outcome='secede', target=target)
                return
        # Компромиссная автономия местного центра
        reg = pol['regions'].setdefault(node, {'autonomy': 0, 'rights': {r: True for r in DEFAULT_RIGHTS}, 'local_actor': node, 'faction': None})
        reg['autonomy'] = min(100, reg['autonomy'] + dis['concession_autonomy'])
        pol['unrest'][node] = clamp(pol['unrest'][node] - dis['autonomy_relief'])
        pol['legitimacy'] = clamp(pol['legitimacy'] + 5)
        note('institution_rebellion', node, 'Бунт завершился предоставлением местной автономии',
             node=node, polity=actor, outcome='autonomy', autonomy=reg['autonomy'], unrest=pol['unrest'][node])

    def _find_neighbor_owner(self, node, exclude):
        if self.sim.map is None:
            return None
        cands = set()
        for ekey, edge in self.sim.edges.items():
            if node in edge.nodes:
                for nb in edge.nodes:
                    if nb != node and self.owners.get(nb) not in (None, exclude):
                        cands.add(self.owners[nb])
        return min(cands) if cands else None

    def _coup_step(self, actor, turn, note):
        cfg = self.polity_cfg[actor]
        coup = cfg['coup']
        if coup is None:
            return
        pol = self.state[actor]
        if pol['coup_latched']:
            if pol['legitimacy'] >= coup['rearm_at']:
                pol['coup_latched'] = False
            else:
                return
        if pol['legitimacy'] > coup['at_legitimacy'] or turn - pol['last_coup_turn'] < coup['cooldown_turns']:
            return
        fkeys = [f for f in cfg['factions'] if f != pol['ruler_faction']] or sorted(cfg['factions'])
        winner = min(fkeys, key=lambda f: (-(pol['factions'][f]['support'] + pol['factions'][f]['influence']), f))
        old_ruler, old_form = pol['ruler'], pol['active_form']
        pol['ruler_faction'] = winner
        pol['ruler'] = coup['ruler_label'] or f'{winner}__ruler'
        if coup['form'] is not None:
            pol['active_form'] = coup['form']
        if coup['legitimate']:
            pol['constitutional_form'] = pol['active_form']
        if pol['active_form'] in cfg['regimes']:
            for k, v in cfg['regimes'][pol['active_form']]['policies'].items():
                pol['policies'][k] = round(v, 4)
        pol['legitimacy'] = coup['new_legitimacy']
        pol['last_coup_turn'] = turn
        pol['coup_latched'] = True
        for okey, org in cfg['organs'].items():
            if org['formation'] in ('appoint', 'inherit'):
                pol['organs'][okey] = [winner if org['formation'] == 'appoint' else org['appoint_faction']] * org['seats']
        note('institution_coup', actor, 'Переворот заменил правящего актора и состав власти',
             polity=actor, previous_ruler=old_ruler, ruler=pol['ruler'], ruler_faction=winner,
             previous_form=old_form, form=pol['active_form'], constitutional_form=pol['constitutional_form'],
             legitimacy=pol['legitimacy'])

    def _response_step(self, actor, turn, note):
        cfg = self.polity_cfg[actor]
        resp = cfg['response']
        if resp is None or resp['mode'] == 'none':
            return
        pol = self.state[actor]
        avg_unrest = sum(pol['unrest'].values()) / max(1, len(pol['unrest']))
        if pol['response_latched']:
            if avg_unrest < resp['rearm_unrest']:
                pol['response_latched'] = False
            else:
                return
        if turn - pol['last_response_turn'] < resp['cooldown_turns']:
            return
        if not (avg_unrest >= resp['unrest_at'] or pol['legitimacy'] <= resp['legitimacy_at']):
            return
        pol['last_response_turn'] = turn
        pol['response_latched'] = True
        if resp['mode'] == 'compromise':
            for n in pol['unrest']:
                pol['unrest'][n] = clamp(pol['unrest'][n] - resp['reform_unrest_drop'])
            pol['legitimacy'] = clamp(pol['legitimacy'] + resp['reform_legitimacy_gain'])
            for k, dv in resp['reform_policy_delta'].items():
                pol['policies'][k] = round(pol['policies'].get(k, 0.0) + dv, 4)
            pol['constitutional_form'] = pol['active_form']
            note('institution_response', actor, 'Власть выбрала компромиссную реформу',
                 polity=actor, mode='compromise', legitimacy=pol['legitimacy'], avg_unrest=round(avg_unrest, 4))
        else:
            for n in pol['unrest']:
                pol['unrest'][n] = clamp(pol['unrest'][n] - resp['repress_unrest_drop'])
            pol['legitimacy'] = clamp(pol['legitimacy'] - resp['repress_legitimacy_loss'])
            pol['obedience'] = clamp(pol['obedience'] + resp['repress_obedience_gain'])
            pol['policies']['repression'] = round(pol['policies'].get('repression', 0.0) + resp['repress_policy_add'], 4)
            note('institution_response', actor, 'Власть подавила беспорядки принуждением',
                 polity=actor, mode='repression', legitimacy=pol['legitimacy'], obedience=pol['obedience'])

    # --- Реформы автономии и прав регионов (10.4) ---

    def _distance(self, start, goal):
        if start == goal:
            return 0
        adj = {}
        for ekey, edge in self.sim.edges.items():
            if ekey in self.sim.closed:
                continue
            a, b = edge.nodes
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
        queue = deque([(start, 0)])
        seen = {start}
        while queue:
            cur, d = queue.popleft()
            for nb in sorted(adj.get(cur, ())):
                if nb == goal:
                    return d + 1
                if nb not in seen:
                    seen.add(nb)
                    queue.append((nb, d + 1))
        return None

    def reform_region(self, actor, row, note=None):
        """Центральная реформа в регионе. При отказе не меняет состояние (только событие отказа)."""
        note = note or self.sim.note
        pol = self.state.get(actor)
        cfg = self.polity_cfg.get(actor)
        if pol is None or cfg is None:
            raise ValueError('Неизвестная полития реформы')
        node = row.get('node')
        action = row.get('action')
        reg = pol['regions'].get(node)
        turn = self.sim.turn

        reason = None
        if reg is None or node not in self.polity_cfg[actor]['regions']:
            reason = 'unknown_region'
        elif self._holder(node) != actor:
            reason = 'holder'
        elif not (pol['legitimacy'] >= cfg['admin']['reform_min_legitimacy'] or pol['mandate_until'] >= turn):
            reason = 'mandate'
        else:
            dist = self._distance(cfg['admin']['center'], node)
            reach = cfg['admin']['max_distance'] * pol['apparatus']
            if dist is None or dist > reach + 1e-9:
                reason = 'distance'
            else:
                fkey = reg['faction']
                f_sup = pol['factions'][fkey]['support'] if fkey in pol['factions'] else 50.0
                resistance = (cfg['admin']['autonomy_resist_weight'] * reg['autonomy']
                              + cfg['admin']['faction_resist_weight'] * f_sup)
                power = cfg['admin']['reform_power'] + 0.5 * pol['legitimacy'] - cfg['admin']['distance_power_loss'] * dist
                if resistance > power:
                    reason = 'resistance'

        if reason is not None:
            note('institution_reform_refused', node or actor, 'Центральная реформа отклонена без изменения прав',
                 polity=actor, node=node, action=action, reason=reason)
            return False

        before = {'autonomy': reg['autonomy'], 'rights': dict(reg['rights']), 'local_actor': reg['local_actor']}
        after = {'autonomy': reg['autonomy'], 'rights': dict(reg['rights']), 'local_actor': reg['local_actor']}
        if action == 'revoke_autonomy':
            step = row.get('step', 30)
            after['autonomy'] = max(0, before['autonomy'] - step)
        elif action == 'set_autonomy':
            val = row.get('autonomy', row.get('value'))
            require(integer(val) and val <= 100, 'set_autonomy: autonomy 0..100')
            after['autonomy'] = val
        elif action == 'appoint_viceroy':
            vic = row.get('viceroy')
            require(isinstance(vic, str) and vic, 'appoint_viceroy: непустой viceroy')
            after['local_actor'] = vic
        elif action in ('grant_right', 'revoke_right'):
            rname = row.get('right')
            require(rname in DEFAULT_RIGHTS, f'Недопустимое право {rname}')
            after['rights'][rname] = action == 'grant_right'
        else:
            raise ValueError(f'Неизвестное действие реформы {action}')

        reg.update(after)
        note('institution_reform', node, 'Принята центральная реформа региональных прав',
             polity=actor, node=node, action=action, before=before, after=after)
        return True

    # --- Синхронизация владения, снимок, восстановление ---

    def _sync_map_state(self):
        if self.sim.map is None:
            return
        for node in self.sim.map['places']:
            self.owners[node] = self.sim.map['places'][node].get('owner')

    def _state_dict(self):
        return {
            'polities': {a: deepcopy(self.state[a]) for a in sorted(self.state)},
            'owners': {n: self.owners[n] for n in sorted(self.owners)},
        }

    def _set_state(self, state):
        self.state = {a: deepcopy(row) for a, row in state['polities'].items()}
        self.owners = dict(state['owners'])
        if self.sim.map is not None:
            for n, owner in self.owners.items():
                if n in self.sim.map['places']:
                    self.sim.map['places'][n]['owner'] = owner

    def snapshot(self):
        return self._state_dict()

    def restore_map(self, journal, planning, saved_inst):
        require(isinstance(saved_inst, dict) and isinstance(saved_inst.get('owners'), dict),
                'Отсутствует owners в снимке institutions')
        owners = dict(self.initial_map_owners)
        chain = dict(self.initial_map_owners)
        secession_nodes = set()
        dip_nodes = set()
        for batch in [r['entries'] for r in journal] + [planning]:
            for e in batch:
                if e['kind'] == 'dip_owner_transfer' and e.get('node') in chain:
                    chain[e['node']] = e['to_owner']
                    dip_nodes.add(e['node'])
                elif e['kind'] == 'institution_secession':
                    node = e['node']
                    require(node in chain and e.get('from_owner') == chain[node]
                            and isinstance(e.get('to_owner'), str),
                            'Неверная цепочка передачи территории в журнале')
                    owners[node] = e['to_owner']
                    chain[node] = e['to_owner']
                    secession_nodes.add(node)
        require(set(saved_inst['owners']) == set(owners)
                and all(owners[n] == saved_inst['owners'][n] for n in secession_nodes - dip_nodes),
                'Владение узлами отделения в снимке расходится с журналом передач')
        if self.sim.map is not None:
            for node in set(owners) | dip_nodes:
                if node in self.sim.map['places']:
                    self.sim.map['places'][node]['owner'] = chain[node]

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {'polities', 'owners'},
                'Некорректный снимок institutions')
        require(set(state['polities']) == set(self.polity_cfg), 'Изменился набор политий в снимке')
        last = None
        for record in journal:
            rows = [e['snapshot'] for e in record['entries'] if e['kind'] == 'institutions_state']
            require(len(rows) == 1, 'Должен быть один institutions_state за завершённый ход')
            self._check_state(rows[0])
            last = rows[0]
            require(record['state'].get('institutions') == last,
                    'Снимок institutions в итоге хода расходится с institutions_state')
        for e in planning:
            if e['kind'] == 'institutions_state':
                self._check_state(e['snapshot'])
                last = e['snapshot']
        if last is None:
            last = self._state_dict()
        require(state == last, 'Корневой снимок institutions расходится с журналом')
        self._set_state(last)
        reapply_goal_minima(self.sim)

    def _check_state(self, state):
        require(set(state['owners']) == set(self.owners), 'Неверный список владений owners')
        for actor, pol in state['polities'].items():
            cfg = self.polity_cfg[actor]
            require(0 <= pol['legitimacy'] <= 100 and 0 <= pol['obedience'] <= 100
                    and set(pol['factions']) == set(cfg['factions'])
                    and set(pol['organs']) == set(cfg['organs'])
                    and isinstance(pol['pending'], list) and isinstance(pol['active_laws'], list),
                    'Неверные поля состояния политии в institutions_state')
            for okey, seats in pol['organs'].items():
                require(isinstance(seats, list) and len(seats) == cfg['organs'][okey]['seats']
                        and all(h in cfg['factions'] or h is None for h in seats),
                        'Неверный состав мест органа в institutions_state')
            for fkey, fs in pol['factions'].items():
                require(0 <= fs['support'] <= 100 and integer(fs['influence']), 'Неверная фракция в institutions_state')
            for n, u in pol['unrest'].items():
                require(0 <= u <= 100 and isinstance(pol['crises'].get(n, {'acted': []})['acted'], list),
                        'Неверный уровень недовольства в institutions_state')
            for n, reg in pol['regions'].items():
                require(integer(reg['autonomy']) and reg['autonomy'] <= 100
                        and set(reg['rights']) == set(DEFAULT_RIGHTS)
                        and all(type(v) is bool for v in reg['rights'].values()),
                        'Неверные права региона в institutions_state')

    def visible(self, actor):
        result = {}
        for polity, pol in self.state.items():
            if polity != actor:
                continue
            result[polity] = {
                'ruler': pol['ruler'], 'ruler_faction': pol['ruler_faction'],
                'form': pol['active_form'], 'constitutional_form': pol['constitutional_form'],
                'legitimacy': pol['legitimacy'], 'obedience': pol['obedience'],
                'policies': dict(pol['policies']),
                'factions': {f: dict(row) for f, row in pol['factions'].items()},
                'organs': {k: list(v) for k, v in pol['organs'].items()},
                'unrest': dict(pol['unrest']), 'regions': deepcopy(pol['regions']),
            }
        return result
