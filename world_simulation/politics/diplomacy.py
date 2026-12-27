"""Дипломатия и международное право: доверие/престиж (12.1), шаблонные договоры в рантайме (12.2),
признание границ и претензии (12.3), санкции и эмбарго (12.4).

Модуль ведёт состояние строго через события `_emit` -> `_apply_event`, а `restore` воспроизводит
все события журнала (и `planning` при паузе) с начального состояния и сверяет итоговый снимок.
"""

from copy import deepcopy
import json
import random

from world_simulation.core.model import integer, require

DIP_EVENTS = frozenset({
    'dip_talk_new', 'dip_talk_status', 'dip_sign', 'dip_owner_transfer', 'dip_pay', 'dip_pay_miss',
    'dip_offense', 'dip_metrics', 'dip_recognition', 'dip_sanction', 'dip_sanction_lift', 'dip_bloc',
})
MAX_TRUST = 100.0


def clamp(v, lo=-100.0, hi=100.0):
    return max(lo, min(hi, round(v, 4)))


class Diplomacy:
    def __init__(self, sim, data, templates_top=None):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'templates', 'limits', 'relations', 'claims', 'basis_weights', 'recognized',
            'sanctions', 'commands', 'action_map',
        }, 'diplomacy: неизвестные поля блока')
        raw_tpl = {**(templates_top or {}), **data.get('templates', {})}
        require(isinstance(raw_tpl, dict) and not (set(templates_top or {}) & set(data.get('templates', {}))),
                'diplomatic_templates: повторяющиеся ключи шаблонов')
        self.templates = self._parse_templates(raw_tpl)

        limits = data.get('limits', {})
        require(isinstance(limits, dict) and set(limits) <= {'max_open_per_actor', 'context_limit', 'context_bytes'},
                'diplomacy.limits: неверные поля')
        self.max_open = limits.get('max_open_per_actor', 4)
        self.context_limit = limits.get('context_limit', 12)
        self.context_bytes = limits.get('context_bytes', 2200)
        require(integer(self.max_open, 1) and integer(self.context_limit, 1) and integer(self.context_bytes, 200),
                'diplomacy.limits: положительные целые')

        rel = data.get('relations', {})
        require(isinstance(rel, dict) and set(rel) <= {
            'initial_trust', 'trust', 'prestige_init', 'prestige', 'reliability_init', 'reliability',
            'weights', 'memory', 'credit_spread',
        }, 'diplomacy.relations: неверные поля')
        self.initial_trust_val = float(rel.get('initial_trust', 50.0))
        weights = rel.get('weights', {})
        w_def = {
            'fulfill': 5.0, 'breach': -14.0, 'trade': 1.5, 'trade_cap': 4.0, 'aid': 6.0,
            'war': -1.5, 'common_enemy': 1.0, 'cultural': 1.0, 'gift': 1.0, 'trust_recovery': 0.5,
            'guarantee_break': 18.0, 'payment_default': 12.0,
        }
        weights_full = {**w_def, **weights}
        require(isinstance(weights, dict) and set(weights_full) == set(w_def)
                and all(type(v) in (int, float) for v in weights_full.values()),
                'diplomacy.relations.weights: неверные веса')
        self.weights = weights_full
        mem = rel.get('memory', {})
        require(isinstance(mem, dict) and set(mem) <= {'decay_turns', 'permanent_tags'}
                and integer(mem.get('decay_turns', 20), 1) and isinstance(mem.get('permanent_tags', []), list),
                'diplomacy.relations.memory: неверные поля')
        self.decay_turns = mem.get('decay_turns', 20)
        self.permanent_tags = set(mem.get('permanent_tags', ['oath_breach', 'guarantee_break']))
        spread = rel.get('credit_spread', 0.6)
        require(type(spread) in (int, float) and spread >= 0, 'diplomacy.relations.credit_spread: >= 0')
        self.credit_spread = float(spread)

        self._trust_init = {}
        self._prestige_init = {}
        self._reliability_init = {}
        actors = sorted(sim.council.resources)
        for a in actors:
            self._trust_init[a] = {}
            for b in actors:
                if a == b:
                    continue
                base = rel.get('trust', {}).get(a, {}).get(b, self.initial_trust_val)
                self._trust_init[a][b] = clamp(float(base))
            self._prestige_init[a] = float(rel.get('prestige', {}).get(a, rel.get('prestige_init', 50.0)))
            self._reliability_init[a] = float(rel.get('reliability', {}).get(a, rel.get('reliability_init', 60.0)))
        for a in actors:
            for b, tv in self._trust_init[a].items():
                require(-100 <= tv <= 100, 'diplomacy.relations.trust: -100..100')
            require(0 <= self._prestige_init[a] <= 100 and 0 <= self._reliability_init[a] <= 100,
                    'diplomacy.relations: prestige/reliability в 0..100')

        self._claims_init = {}
        claims = data.get('claims', [])
        require(isinstance(claims, list), 'diplomacy.claims: список')
        seen_claims = set()
        for c in claims:
            require(isinstance(c, dict) and set(c) <= {'id', 'claimant', 'node', 'since', 'basis', 'weight'}
                    and isinstance(c.get('id'), str) and c['id'] not in seen_claims
                    and c.get('claimant') in actors and c.get('node') in sim.nodes
                    and integer(c.get('since', 1), 1) and isinstance(c.get('basis'), str) and c['basis']
                    and type(c.get('weight', 1.0)) in (int, float) and c.get('weight', 1.0) >= 0,
                    'diplomacy.claims: неверная запись претензии')
            seen_claims.add(c['id'])
            self._claims_init[c['id']] = {
                'claimant': c['claimant'], 'node': c['node'], 'since': c.get('since', 1),
                'basis': c['basis'], 'weight': float(c.get('weight', 1.0)),
            }
        self.basis_weights = data.get('basis_weights', {})
        require(isinstance(self.basis_weights, dict)
                and all(isinstance(k, str) and type(v) in (int, float) and v >= 0 for k, v in self.basis_weights.items()),
                'diplomacy.basis_weights: веса строковых оснований')

        rec_in = data.get('recognized', {})
        require(isinstance(rec_in, dict) and set(rec_in) <= set(sim.nodes)
                and all(isinstance(m, dict) and all(a in actors and type(v) is bool for a, v in m.items())
                        for m in rec_in.values()),
                'diplomacy.recognized: {узел: {актор: bool}}')
        self._recognitions_init = {}
        for node in sim.nodes:
            self._recognitions_init[node] = {a: True for a in actors}
            self._recognitions_init[node].update(rec_in.get(node, {}))

        san = data.get('sanctions', {})
        require(isinstance(san, dict) and set(san) <= {
            'mandates', 'enforcement', 'enforcement_threshold', 'smuggling', 'trade_bloc',
            'goods_by_offer_kind', 'initial',
        }, 'diplomacy.sanctions: неверные поля')
        mandates = san.get('mandates', {})
        require(isinstance(mandates, dict) and all(a in actors and isinstance(lst, list) for a, lst in mandates.items()),
                'diplomacy.sanctions.mandates: списки разрешённых видов санкций по акторам')
        enf = san.get('enforcement', {})
        require(isinstance(enf, dict) and all(n in sim.nodes and type(v) in (int, float) and 0 <= v <= 1
                                             for n, v in enf.items())
                and type(san.get('enforcement_threshold', 0.5)) in (int, float),
                'diplomacy.sanctions.enforcement: значения 0..1 по узлам')
        smug = san.get('smuggling', {})
        require(isinstance(smug, dict) and set(smug) <= {'allowed', 'intercept_chance'}
                and type(smug.get('allowed', False)) is bool
                and type(smug.get('intercept_chance', 0.5)) in (int, float) and 0 <= smug.get('intercept_chance', 0.5) <= 1,
                'diplomacy.sanctions.smuggling: неверные поля')
        bloc = san.get('trade_bloc', {})
        require(isinstance(bloc, dict) and set(bloc) <= {'members', 'stores'}
                and isinstance(bloc.get('members', []), list) and all(m in actors for m in bloc.get('members', []))
                and isinstance(bloc.get('stores', []), list) and all(s in sim.stores for s in bloc.get('stores', [])),
                'diplomacy.sanctions.trade_bloc: неверные поля')
        self.san_cfg = {
            'mandates': {k: sorted(v) for k, v in mandates.items()}, 'enforcement': {k: float(v) for k, v in enf.items()},
            'threshold': float(san.get('enforcement_threshold', 0.5)), 'smuggling': dict(smug),
            'bloc_members_init': list(bloc.get('members', [])), 'bloc_stores': list(bloc.get('stores', [])),
        }
        self._initial_sanctions = []
        for s in san.get('initial', []):
            self._validate_sanction_row(s, actors)
            self._initial_sanctions.append({
                'sid': s['id'], 'by': s['by'], 'target': s['target'], 'kind': s['kind'],
                'goods': sorted(set(s.get('goods', []))), 'rate': s.get('rate', 0.0),
                'since': s.get('since', 0), 'until': s.get('until') if 'until' in s else (
                    (s.get('since', 0) + s['duration'] - 1) if s.get('duration') else None),
            })
        # Проверим until валидацией ключа ниже
        self._initial_sanctions = []
        for s in san.get('initial', []):
            row = self._normalize_san(s['id'], s)
            self._initial_sanctions.append(row)
        self._initial_san_serial = len(self._initial_sanctions)

        self.commands = data.get('commands', [])
        require(isinstance(self.commands, list), 'diplomacy.commands: список команд хода')
        self.action_map = data.get('action_map', {})
        require(isinstance(self.action_map, dict) and all(isinstance(v, dict) for v in self.action_map.values()),
                'diplomacy.action_map: объект команд по id действия')

        self._base_council_relations = deepcopy(sim.council.relations) if sim.council is not None else {}
        self.owners = {}
        self._initial_owners = {n: sim.map['places'][n].get('owner') for n in sim.nodes} if sim.map else {}
        self._reset_state()

    def _reset_state(self):
        self.serial = 0
        self.talks = {}
        self.trust_base = {a: dict(row) for a, row in self._trust_init.items()}
        self.offenses = []
        self.prestige = dict(self._prestige_init)
        self.reliability = dict(self._reliability_init)
        self.paid_totals = {}
        self.missed_totals = {}
        self.claims = deepcopy(self._claims_init)
        self.recognitions = deepcopy(self._recognitions_init)
        self.san_serial = self._initial_san_serial
        self.sanctions = {}
        for row in self._initial_sanctions:
            self.sanctions[row['sid']] = deepcopy(row)
        self.bloc_members = sorted(set(self.san_cfg['bloc_members_init']))
        self.owners = dict(self._initial_owners)

    def _normalize_san(self, sid, s):
        goods = sorted(set(s.get('goods', [])))
        since = s.get('since', 0)
        until = s.get('until')
        if until is None and s.get('duration'):
            until = since + s['duration'] - 1
        return {'sid': sid, 'by': s['by'], 'target': s['target'], 'kind': s['kind'],
                'goods': goods, 'rate': s.get('rate', 0.0), 'since': since, 'until': until, 'status': 'active'}

    # --- Валидация шаблонов и параметров договора (12.2) ---

    def _parse_templates(self, raw):
        require(isinstance(raw, dict), 'diplomatic_templates: объект')
        out = {}
        for tkey, row in sorted(raw.items()):
            require(isinstance(tkey, str) and tkey and isinstance(row, dict) and set(row) <= {
                'allowed_parties', 'min_parties', 'purpose', 'fields', 'defaults', 'role_fields',
                'mandate_cost', 'duration_default', 'lift_sanctions', 'war', 'description',
            }, f'diplomatic_templates.{tkey}: неверные поля шаблона')
            ap = row.get('allowed_parties')
            actors = set(self.sim.council.resources)
            require(ap is None or (isinstance(ap, list) and len(ap) >= 2 and all(a in actors for a in ap)),
                    f'diplomatic_templates.{tkey}.allowed_parties: акторы сценария')
            purpose = row.get('purpose', 'general')
            require(isinstance(purpose, str) and purpose in (
                'general', 'trade', 'defense', 'truce', 'peace', 'non_aggression', 'guarantee', 'lift_sanctions',
            ), f'diplomatic_templates.{tkey}.purpose: недопустимая цель')
            fields = row.get('fields', {})
            require(isinstance(fields, dict) and fields, f'diplomatic_templates.{tkey}: нужны поля fields')
            clean_fields = {}
            for fname, spec in fields.items():
                require(isinstance(fname, str) and fname and isinstance(spec, dict), f'поле {fname}: объект спецификации')
                ftype = spec.get('type')
                clean = {'type': ftype}
                if ftype == 'int':
                    mn, mx = spec.get('min'), spec.get('max')
                    require(type(mn) is int and type(mx) is int and 0 <= mn <= mx,
                            f'{tkey}.{fname}: min/max для int >= 0')
                    clean.update(min=mn, max=mx)
                elif ftype == 'num':
                    mn, mx = spec.get('min'), spec.get('max')
                    require(type(mn) in (int, float) and type(mx) in (int, float) and mn <= mx,
                            f'{tkey}.{fname}: min <= max для num')
                    clean.update(min=mn, max=mx)
                elif ftype == 'choice':
                    opts = spec.get('options')
                    require(isinstance(opts, list) and opts and all(isinstance(o, str) and o for o in opts),
                            f'{tkey}.{fname}: непустые options для choice')
                    clean.update(options=list(opts))
                elif ftype == 'subset':
                    opts = spec.get('options')
                    mn_i, mx_i = spec.get('min_items', 0), spec.get('max_items', len(opts) if isinstance(opts, list) else 0)
                    require(isinstance(opts, list) and opts and all(isinstance(o, str) and o for o in opts)
                            and integer(mn_i) and integer(mx_i, mn_i) and mx_i <= len(opts),
                            f'{tkey}.{fname}: неверные subset границы')
                    clean.update(options=list(opts), min_items=mn_i, max_items=mx_i)
                elif ftype == 'bool':
                    clean = {'type': 'bool'}
                elif ftype == 'party':
                    clean = {'type': 'party'}
                elif ftype == 'text':
                    clean = {'type': 'text'}
                else:
                    raise ValueError(f'{tkey}.{fname}: неизвестный тип поля {ftype}')
                clean_fields[fname] = clean
            defaults = row.get('defaults', {})
            require(isinstance(defaults, dict) and set(defaults) <= set(clean_fields),
                    f'{tkey}.defaults: ключи только из fields')
            role_fields = row.get('role_fields', {})
            require(isinstance(role_fields, dict) and all(isinstance(v, str) and v in clean_fields for v in role_fields.values()),
                    f'{tkey}.role_fields: значения должны быть полями fields')
            mc = row.get('mandate_cost', {})
            require(isinstance(mc, dict) and all(isinstance(r, str) and r and integer(v, 1) for r, v in mc.items()),
                    f'{tkey}.mandate_cost: неверные расходы мандата')
            dd = row.get('duration_default', 5)
            require(integer(dd, 1), f'{tkey}.duration_default: >= 1')
            if 'war' in row:
                require(isinstance(row['war'], str) and row['war'] in self.sim.wars.rules,
                        f'{tkey}.war: война из wars')
            out[tkey] = {
                'allowed_parties': list(ap) if ap is not None else None,
                'min_parties': row.get('min_parties', 2), 'purpose': purpose, 'fields': clean_fields,
                'defaults': deepcopy(defaults), 'role_fields': dict(role_fields), 'mandate_cost': dict(sorted(mc.items())),
                'duration_default': dd, 'lift_sanctions': row.get('lift_sanctions', False) or purpose == 'lift_sanctions',
                'war': row.get('war'), 'description': row.get('description', ''),
            }
            require(integer(out[tkey]['min_parties'], 2), f'{tkey}.min_parties: >= 2')
        return out

    def validate_params(self, template_key, parties, params):
        """Чистая проверка параметров шаблона. Возвращает (merged_params или None, причина или None)."""
        t = self.templates.get(template_key)
        if t is None:
            return None, 'unknown_template'
        actors = set(self.sim.council.resources)
        if (not isinstance(parties, list) or len(set(parties)) != len(parties) or len(parties) < t['min_parties']
                or any(a not in actors for a in parties)):
            return None, 'parties'
        if t['allowed_parties'] is not None and any(a not in t['allowed_parties'] for a in parties):
            return None, 'party_not_allowed'
        if not isinstance(params, dict) or any(k not in t['fields'] for k in params):
            return None, 'unknown_field'
        merged = {**t['defaults'], **params}
        if set(merged) != set(t['fields']):
            return None, 'missing_field'
        for fname, value in merged.items():
            spec = t['fields'][fname]
            ft = spec['type']
            if ft == 'int':
                if type(value) is not int or not (spec['min'] <= value <= spec['max']):
                    return None, f'range:{fname}'
            elif ft == 'num':
                if type(value) not in (int, float) or not (spec['min'] <= value <= spec['max']):
                    return None, f'range:{fname}'
            elif ft == 'bool':
                if type(value) is not bool:
                    return None, f'type:{fname}'
            elif ft == 'choice':
                if value not in spec['options']:
                    return None, f'choice:{fname}'
            elif ft == 'party':
                if value not in parties:
                    return None, f'party:{fname}'
            elif ft == 'text':
                if not isinstance(value, str) or not value:
                    return None, f'text:{fname}'
            elif ft == 'subset':
                if (not isinstance(value, list) or len(set(value)) != len(value)
                        or any(v not in spec['options'] for v in value)
                        or not (spec['min_items'] <= len(value) <= spec['max_items'])):
                    return None, f'subset:{fname}'
        return merged, None

    def _role(self, t, role, default_name=None):
        rf = t['role_fields']
        if role in rf:
            return rf[role]
        cand = default_name or role
        return cand if cand in t['fields'] else None

    # --- Событийное ядро состояния ---

    def _emit(self, event_kind, subject, text, **fields):
        self.sim.note(event_kind, subject, text, **fields)
        entry = {'kind': event_kind, 'subject': subject, 'text': text, **fields}
        self._apply_event(entry)

    def _apply_event(self, e):
        kind = e['kind']
        if kind == 'dip_talk_new':
            row = {
                'uid': e['uid'], 'template': e['template'], 'proposer': e['proposer'],
                'parties': list(e['parties']), 'params': deepcopy(e['params']),
                'counter_to': e['counter_to'], 'origin': e['origin'], 'offered_turn': e['offered_turn'],
                'status': 'pending', 'signatures': ({e['proposer']: e['offered_turn']} if e['proposer'] in e['parties'] else {}),
                'starts_turn': None, 'expires_turn': None,
            }
            if e['counter_to'] and e['counter_to'] in self.talks:
                self.talks[e['counter_to']]['status'] = 'countered'
            for other in self.talks.values():
                if (other['status'] == 'pending' and other['template'] == row['template']
                        and set(other['parties']) == set(row['parties']) and other['uid'] != row['uid']
                        and other['proposer'] == row['proposer']):
                    other['status'] = 'replaced'
            self.talks[row['uid']] = row
            self.serial = max(self.serial, e['serial'])
        elif kind == 'dip_talk_status':
            if e['uid'] in self.talks:
                self.talks[e['uid']]['status'] = e['status']
        elif kind == 'dip_sign':
            t = self.talks.get(e['uid'])
            if t is not None and t['status'] == 'pending' and e['actor'] in t['parties']:
                t['signatures'][e['actor']] = e['sign_turn']
                if set(t['signatures']) == set(t['parties']):
                    t['status'] = 'active'
                    t['starts_turn'] = e['starts_turn']
                    t['expires_turn'] = e['expires_turn']
        elif kind == 'dip_owner_transfer':
            self.owners[e['node']] = e['to_owner']
        elif kind == 'dip_pay':
            self.paid_totals[e['talk_id']] = self.paid_totals.get(e['talk_id'], 0) + e['amount']
        elif kind == 'dip_pay_miss':
            self.missed_totals[e['talk_id']] = self.missed_totals.get(e['talk_id'], 0) + 1
        elif kind == 'dip_offense':
            off = deepcopy(e['offense'])
            self.offenses.append(off)
            self.reliability[off['a']] = clamp(self.reliability.get(off['a'], 60.0) - off.get('rel_hit', 0.0), 0.0, 100.0)
        elif kind == 'dip_metrics':
            for k, dv in e.get('trust_deltas', {}).items():
                a, b = k.split('|', 1)
                self.trust_base[a][b] = clamp(self.trust_base[a][b] + dv)
            for a, dv in e.get('prestige_deltas', {}).items():
                self.prestige[a] = clamp(self.prestige.get(a, 50.0) + dv, 0.0, 100.0)
            for a, dv in e.get('reliability_deltas', {}).items():
                self.reliability[a] = clamp(self.reliability.get(a, 60.0) + dv, 0.0, 100.0)
        elif kind == 'dip_recognition':
            self.recognitions.setdefault(e['node'], {})[e['actor']] = bool(e['recognized'])
        elif kind == 'dip_sanction':
            row = {k: deepcopy(e[k]) for k in ('sid', 'by', 'target', 'goods', 'rate', 'since', 'until')}
            row['kind'] = e['sanction_kind']
            row['status'] = 'active'
            self.san_serial = max(self.san_serial, e.get('san_serial', self.san_serial))
            self.sanctions[row['sid']] = row
            if row['kind'] == 'bloc_exclusion' and row['target'] in self.bloc_members:
                self.bloc_members = [m for m in self.bloc_members if m != row['target']]
        elif kind == 'dip_sanction_lift':
            if e['sid'] in self.sanctions:
                self.sanctions[e['sid']]['status'] = 'lifted'
        elif kind == 'dip_bloc':
            if e['member_in']:
                if e['member'] not in self.bloc_members:
                    self.bloc_members = sorted(self.bloc_members + [e['member']])
            elif e['member'] in self.bloc_members:
                self.bloc_members = [m for m in self.bloc_members if m != e['member']]

    # --- Отношения, доверие, престиж, память о проступках (12.1) ---

    def _offense_remaining(self, off, turn):
        if off.get('permanent') or off['tag'] in self.permanent_tags:
            return off['amount']
        return max(0.0, off['amount'] * (1.0 - (turn - off['born_turn']) / self.decay_turns))

    def trust(self, a, b, turn=None):
        turn = self.sim.turn if turn is None else turn
        if a == b or a not in self.trust_base or b not in self.trust_base.get(a, {}):
            return None
        burden = sum(self._offense_remaining(o, turn) for o in self.offenses if o['a'] == a and o['b'] == b)
        return clamp(self.trust_base[a][b] - burden)

    def _add_offense(self, a, b, amount, tag, note_emit=True):
        permanent = tag in self.permanent_tags
        amount_eff = amount if amount != 0 else self.weights.get(tag, self.weights['breach']) * -1
        rel_hit = max(0.0, abs(amount_eff) * (1.2 if permanent else 0.5))
        off = {
            'id': f'off{len(self.offenses) + 1}', 'a': a, 'b': b, 'amount': round(abs(amount_eff), 4),
            'tag': tag, 'born_turn': self.sim.turn, 'permanent': permanent, 'rel_hit': round(rel_hit, 4),
        }
        self._emit('dip_offense', a, 'Нарушение доверия или гарантийной обязанности',
                   offense=off)

    def credit_cost_factor(self, debtor):
        rel = self.reliability.get(debtor, 60.0)
        pr = self.prestige.get(debtor, 50.0)
        factor = 1.0 + max(0.0, 60.0 - rel) / 100.0 * self.credit_spread
        factor *= 1.0 - max(0.0, pr - 50.0) / 100.0 * (self.credit_spread * 0.4)
        return round(max(0.5, min(3.0, factor)), 4)

    def credit_limit_factor(self, owner):
        pr = self.prestige.get(owner, 50.0)
        return round(max(0.3, min(1.5, 0.7 + 0.006 * pr)), 4)

    def guarantor_ready(self, guarantor, protected):
        return self.trust(guarantor, protected) >= 40.0 and self.reliability.get(guarantor, 60.0) >= 35.0

    def _sync_derived_relations(self):
        council = self.sim.council
        if council is None:
            return
        for a, row in self._base_council_relations.items():
            if a not in council.relations:
                continue
            for b, prof in row.items():
                if a != b and isinstance(prof, dict) and b in self.trust_base.get(a, {}):
                    tval = int(round(self.trust(a, b)))
                    council.relations[a].setdefault(b, {})['diplomacy'] = tval

    # --- Рантайм-договоры (12.2) ---

    def _thread_open_count(self, actor):
        return sum(1 for t in self.talks.values() if t['status'] == 'pending' and actor in t['parties'])

    def propose(self, template_key, proposer, parties, params, counter_to=None, origin='runtime'):
        """Создаёт предложение договора на лету в диапазонах шаблона. При отказе возвращает (None, reason) без побочных эффектов."""
        merged, err = self.validate_params(template_key, parties, params)
        if err is not None:
            return None, err
        if proposer not in self.sim.council.resources:
            return None, 'unknown_proposer'
        if proposer not in parties and origin != 'mediation':
            return None, 'proposer_not_in_parties'
        if counter_to is not None:
            old = self.talks.get(counter_to)
            if old is None or old['status'] != 'pending' or proposer not in old['parties'] or proposer == old['proposer']:
                return None, 'counter_target'
            if old['offered_turn'] >= self.sim.turn and old['proposer'] == proposer:
                return None, 'counter_target'
        open_for_actor = self._thread_open_count(proposer)
        if counter_to is not None and self.talks[counter_to]['status'] == 'pending' and proposer in self.talks[counter_to]['parties']:
            open_for_actor -= 1
        if open_for_actor >= self.max_open:
            return None, 'limit'
        mc = self.templates[template_key]['mandate_cost']
        if mc:
            pool = self.sim.council.resources[proposer]
            retained = self.sim.council.retained.get(proposer, {})
            if any(pool.get(r, 0) - retained.get(r, 0) < v for r, v in mc.items()):
                return None, 'mandate_cost'
        # Всё проверено — побочных отказов больше не будет
        for r, amount in mc.items():
            pool[r] -= amount
            self.sim.council.net_production[r] = self.sim.council.net_production.get(r, 0) - amount
        new_serial = self.serial + 1
        uid = f'{template_key}#{proposer}#{new_serial}'
        self._emit('dip_talk_new', uid, 'Предложение договора сформировано по шаблону',
                   uid=uid, template=template_key, proposer=proposer, parties=sorted(parties) if isinstance(parties, list) else list(parties),
                   params=merged, counter_to=counter_to, origin=origin, offered_turn=self.sim.turn,
                   serial=new_serial)
        return uid, None

    def counter(self, talk_id, proposer, params, origin='runtime'):
        t = self.talks.get(talk_id)
        if t is None:
            return None, 'unknown_talk'
        return self.propose(t['template'], proposer, list(t['parties']), params, counter_to=talk_id, origin=origin)

    def withdraw_talk(self, talk_id, actor):
        t = self.talks.get(talk_id)
        if t is None or t['status'] != 'pending' or actor != t['proposer']:
            return False
        self._emit('dip_talk_status', talk_id, 'Предложение отозвано автором', uid=talk_id, status='withdrawn')
        return True

    def sign_talk(self, talk_id, actor):
        t = self.talks.get(talk_id)
        if t is None or t['status'] != 'pending' or actor not in t['parties'] or actor in t['signatures']:
            return False
        if actor != t['proposer'] and t['offered_turn'] >= self.sim.turn and t['origin'] != 'schedule_ready':
            # Ответ доступен начиная со следующего хода после доставки, как в Accords
            return False
        tdef = self.templates[t['template']]
        dfield = self._role(tdef, 'duration')
        duration = int(t['params'].get(dfield, tdef['duration_default'])) if dfield else tdef['duration_default']
        starts_turn = self.sim.turn + 1
        expires_turn = starts_turn + duration - 1
        self._emit('dip_sign', talk_id, 'Подпись под условиями договора', uid=talk_id, actor=actor,
                   sign_turn=self.sim.turn, starts_turn=starts_turn, expires_turn=expires_turn)
        if t['status'] == 'active':
            self._activate_treaty(t, tdef)
        return True

    def reject_talk(self, talk_id, actor):
        t = self.talks.get(talk_id)
        if t is None or t['status'] != 'pending' or actor not in t['parties'] or actor == t['proposer']:
            return False
        self._emit('dip_talk_status', talk_id, 'Условия договора отклонены стороной', uid=talk_id, status='rejected')
        return True

    def _activate_treaty(self, t, tdef):
        params = t['params']
        owner_f = self._role(tdef, 'owner_nodes')
        owner_to_f = self._role(tdef, 'owner_to')
        nodes_to_transfer = params.get(owner_f, []) if owner_f else []
        target_owner = params.get(owner_to_f) if owner_to_f else t['proposer']
        if target_owner not in t['parties']:
            target_owner = t['proposer']
        for node in nodes_to_transfer:
            prev_owner = self.owners.get(node)
            if prev_owner is not None and prev_owner != target_owner and self.sim.map is not None:
                self._emit('dip_owner_transfer', node, 'Передача владения узлом по договору',
                           node=node, from_owner=prev_owner, to_owner=target_owner, talk_id=t['uid'])
                self.sim.map['places'][node]['owner'] = target_owner
        if tdef['lift_sanctions']:
            for sid, srow in sorted(self.sanctions.items()):
                if srow['status'] != 'active':
                    continue
                if srow['by'] in t['parties'] and srow['target'] in t['parties']:
                    self._emit('dip_sanction_lift', sid, 'Санкции сняты вступившим в силу договором',
                               sid=sid, reason=f'treaty:{t["uid"]}')
        self._emit('dip_metrics', t['uid'], 'Договор вступил в силу: рост престижа сторон',
                   prestige_deltas={a: 2.0 for a in t['parties']})

    def active_talks(self, purpose=None, turn=None):
        turn = self.sim.turn if turn is None else turn
        result = []
        for uid, t in sorted(self.talks.items()):
            if t['status'] == 'active' and t['starts_turn'] is not None and t['starts_turn'] <= turn:
                if t['expires_turn'] is not None and turn > t['expires_turn']:
                    continue
                if purpose is None or self.templates[t['template']]['purpose'] == purpose:
                    result.append(t)
        return result

    def protections(self, turn):
        result = {}
        for t in self.active_talks(turn=turn):
            tdef = self.templates[t['template']]
            purpose = tdef['purpose']
            if purpose not in ('peace', 'truce'):
                continue
            war = tdef['war']
            if war is None and len(t['parties']) >= 2:
                war = self.sim.wars.between(t['parties'][0], t['parties'][1]) if self.sim.wars.enabled else None
            if war and war in self.sim.wars.rules:
                end_turn = t['expires_turn'] if purpose == 'truce' else (t['expires_turn'] or turn + 100000)
                result.setdefault(war, {})[t['uid']] = (purpose, end_turn)
        return result

    # --- Санкции и эмбарго (12.4) ---

    SANCTION_KINDS = ('trade_ban_all', 'trade_ban_goods', 'export_tariff', 'import_tariff',
                      'asset_freeze', 'bloc_exclusion')

    def _validate_sanction_row(self, s, actors):
        require(isinstance(s, dict) and set(s) <= {
            'id', 'by', 'target', 'kind', 'goods', 'rate', 'duration', 'since', 'until',
        } and isinstance(s.get('id'), str) and s['id'] and s.get('by') in actors and s.get('target') in actors
                and s['by'] != s['target'] and s.get('kind') in self.SANCTION_KINDS
                and isinstance(s.get('goods', []), list)
                and type(s.get('rate', 0.0)) in (int, float) and s.get('rate', 0.0) >= 0
                and (s.get('duration') is None or integer(s['duration'], 1))
                and (s.get('until') is None or integer(s['until'], 1)),
                f'diplomacy.sanctions.initial: неверная запись санкций {s}')

    def impose_sanction(self, by, target, kind, goods=None, rate=0.0, duration=None, since=None):
        goods = sorted(set(goods or []))
        base_row = {'id': 'probe', 'by': by, 'target': target, 'kind': kind, 'goods': goods, 'rate': rate, 'duration': duration}
        self._validate_sanction_row(base_row, list(self.sim.council.resources))
        allowed = self.san_cfg['mandates'].get(by)
        if allowed is not None and kind not in allowed:
            return None, 'mandate'
        for existing in self.sanctions.values():
            if (existing['status'] == 'active' and existing['by'] == by and existing['target'] == target
                    and existing['kind'] == kind and existing['goods'] == goods):
                return existing['sid'], None
        new_serial = self.san_serial + 1
        sid = f'san{new_serial}'
        norm = self._normalize_san(sid, {'by': by, 'target': target, 'kind': kind, 'goods': goods,
                                         'rate': rate, 'duration': duration, 'since': self.sim.turn if since is None else since})
        self._emit('dip_sanction', by, 'Введены экономические санкции', sid=sid, by=by, target=target,
                   sanction_kind=kind, goods=goods, rate=rate, since=norm['since'], until=norm['until'], san_serial=new_serial)
        return sid, None

    def lift_sanctions_between(self, a, b, reason='diplomacy'):
        lifted = 0
        for sid, row in sorted(list(self.sanctions.items())):
            if row['status'] == 'active' and ((row['by'] == a and row['target'] == b)
                                              or (row['by'] == b and row['target'] == a)):
                self._emit('dip_sanction_lift', sid, 'Санкции сняты дипломатическим решением',
                           sid=sid, reason=reason)
                lifted += 1
        return lifted

    def _enforcement(self, node):
        return self.san_cfg['enforcement'].get(node, 1.0)

    def _active_sanctions(self, turn=None):
        turn = self.sim.turn if turn is None else turn
        return [r for r in self.sanctions.values() if r['status'] == 'active' and (r['until'] is None or turn <= r['until'])]

    def _has_trade_ban_between(self, buyer, seller_owner, resource, source_node):
        # Проверяем санкции стороны buyer против seller_owner и наоборот (эмбарго покупателя/продавца)
        for r in self._active_sanctions():
            pair_hit = ((r['by'] == buyer and r['target'] == seller_owner)
                        or (r['by'] == seller_owner and r['target'] == buyer))
            if not pair_hit:
                continue
            if r['kind'] == 'trade_ban_all' or (r['kind'] == 'trade_ban_goods' and resource in r['goods']):
                enf = self._enforcement(source_node)
                if enf >= self.san_cfg['threshold']:
                    return 'ban'
                smug = self.san_cfg['smuggling']
                if smug.get('allowed', False):
                    return 'smuggle'
                return 'ban'
        return None

    def can_trade(self, buyer, offer_key, offer):
        sim = self.sim
        store = sim.stores[offer.source]
        seller_owner = store.owner
        if buyer not in sim.wallets:
            return False
        # Исключение для товаров активного торгового договора между этими сторонами
        goods_exempt = False
        for t in self.active_talks('trade'):
            if buyer in t['parties'] and seller_owner in t['parties']:
                gf = self._role(self.templates[t['template']], 'goods')
                goods_list = t['params'].get(gf, []) if gf else []
                if store.resource in goods_list:
                    goods_exempt = True
        ban = self._has_trade_ban_between(buyer, seller_owner, store.resource, store.node)
        if ban == 'ban' and not goods_exempt:
            return False
        if offer.source in self.san_cfg['bloc_stores'] and self.san_cfg['bloc_members_init'] and buyer not in self.bloc_members and buyer != seller_owner:
            return False
        return True

    def trade_extra_cost(self, offer_key, buyer, price=None):
        sim = self.sim
        offer = sim.offers[offer_key]
        store = sim.stores[offer.source]
        seller_owner = store.owner
        if price is None:
            price = sim.trade.price_of(offer_key)
        extra = 0
        for r in self._active_sanctions():
            # Экспортная пошлина: seller платит или покупатель при расчёте через цену — взимаем с покупателя в казну наложившего
            pair = ((r['by'] == buyer and r['target'] == seller_owner) or (r['by'] == seller_owner and r['target'] == buyer))
            if not pair:
                continue
            if r['kind'] in ('export_tariff', 'import_tariff'):
                if r['goods'] and store.resource not in r['goods']:
                    continue
                extra += int(round(price * r['rate']))
        # Преференции торгового договора: активный договор снимает санкционные пошлины по перечисленным товарам
        for t in self.active_talks('trade'):
            if buyer in t['parties'] and seller_owner in t['parties']:
                gf = self._role(self.templates[t['template']], 'goods')
                goods_list = t['params'].get(gf, []) if gf else []
                if store.resource in goods_list:
                    return 0
        return max(0, extra)

    def settle_trade_extra(self, offer_key, buyer, extra):
        if extra <= 0:
            return
        sim = self.sim
        offer = sim.offers[offer_key]
        seller_owner = sim.stores[offer.source].owner
        receiver = None
        for r in sorted(self._active_sanctions(), key=lambda x: x['sid']):
            if r['kind'] in ('export_tariff', 'import_tariff') and ((r['by'] == buyer and r['target'] == seller_owner)
                                                                   or (r['by'] == seller_owner and r['target'] == buyer)):
                receiver = r['by']
                break
        if receiver is None or receiver not in sim.wallets or receiver == buyer:
            return
        pay = min(extra, max(0, sim.wallets[buyer]))
        if pay > 0:
            sim.wallets[buyer] -= pay
            sim.wallets[receiver] += pay
            sim.note('diplomacy_tariff', buyer, 'Уплата санкционной пошлины в казну инициатора меры',
                     offer=offer_key, payer=buyer, receiver=receiver, amount=pay)

    def smuggling_intercepted(self, booking_or_caravan_key, offer_key, buyer):
        sim = self.sim
        offer = sim.offers[offer_key]
        store = sim.stores[offer.source]
        ban = self._has_trade_ban_between(buyer, store.owner, store.resource, store.node)
        if ban != 'smuggle':
            return False
        smug = self.san_cfg['smuggling']
        if not smug.get('allowed', False):
            return True
        rng = random.Random(f'{sim.scenario.get("seed", 0)}|smuggle|{sim.turn}|{booking_or_caravan_key}|{offer_key}')
        roll = rng.random()
        intercepted = roll < smug.get('intercept_chance', 0.5)
        return intercepted

    def credit_frozen(self, owner, creditor=None):
        for r in self._active_sanctions():
            if r['kind'] == 'asset_freeze' and r['target'] == owner:
                if creditor is None or r['by'] == creditor or r['by'] == owner:
                    return True
        return False

    def local_support_adjust(self, side, node, val):
        # Влияние признанности границ на локальную поддержку (захват против обороны)
        delta = self.support_standing_delta(side, [node])
        base = 50 if val is None else val
        return max(0, min(100, int(round(base + delta))))

    # --- Признание границ и претензии (12.3) ---

    def recognize(self, actor, node, recognized=True):
        require(actor in self.sim.council.resources and node in self.sim.nodes, 'recognize: актор или узел вне сценария')
        self._emit('dip_recognition', node, 'Изменено признание суверенитета и границ узла',
                   node=node, actor=actor, recognized=bool(recognized))

    def claim_weight(self, claim):
        return float(claim['weight']) * float(self.basis_weights.get(claim['basis'], 1.0))

    def node_standing(self, node, perspective):
        owner = self.owners.get(node)
        rec_row = self.recognitions.get(node, {})
        rec_share = sum(1 for a, ok in rec_row.items() if a != owner and ok) / max(1, len(rec_row) - 1)
        claims_for = [c for c in self.claims.values() if c['node'] == node and c['claimant'] == perspective]
        claims_owner = [c for c in self.claims.values() if c['node'] == node and c['claimant'] == owner]
        claim_for_w = sum(self.claim_weight(c) for c in claims_for)
        claim_owner_w = sum(self.claim_weight(c) for c in claims_owner)
        return {'owner': owner, 'owner_is_perspective': owner == perspective, 'recognized_share': round(rec_share, 4),
                'claim_for_weight': round(claim_for_w, 4), 'claim_owner_weight': round(claim_owner_w, 4),
                'disputed': claim_for_w > 0 and owner != perspective}

    def support_standing_delta(self, side, nodes):
        if not nodes:
            return 0.0
        deltas = []
        for node in nodes:
            st = self.node_standing(node, side)
            if st['owner_is_perspective']:
                deltas.append(10.0)
            elif st['recognized_share'] >= 0.5:
                # Узел с признанной большинством границей противника: захват снижает поддержку даже при наличии претензии
                deltas.append(-10.0 + min(4.0, st['claim_for_weight'] * 0.5))
            elif st['claim_for_weight'] > 0:
                deltas.append(min(12.0, 3.0 + st['claim_for_weight'] * 1.5))
            else:
                deltas.append(-2.0)
        return sum(deltas) / len(deltas)

    def war_standing_nodes(self, war_key):
        sim = self.sim
        rule = sim.wars.rules[war_key]
        goals = getattr(rule, 'goals', None) or {}
        nodes = []
        for item in goals.values() if isinstance(goals, dict) else goals:
            n = item.get('node') if isinstance(item, dict) else None
            if n in self.owners:
                nodes.append(n)
        if nodes:
            return sorted(set(nodes))
        # Иначе узлы из претензий сторон войны
        parties = set(rule.parties)
        return sorted({c['node'] for c in self.claims.values() if c['claimant'] in parties and c['node'] in self.owners})

    def war_justification(self, perspective, war_key):
        """Оценка оправданности войны для стороны/третьей стороны: положительная — защита права, отрицательная — захват."""
        sim = self.sim
        rule = sim.wars.rules[war_key]
        nodes = self.war_standing_nodes(war_key)
        if not nodes:
            return {'score': 0.0, 'stance': 'neutral', 'nodes': []}
        scores = [self.support_standing_delta(perspective, [n]) for n in nodes]
        score = round(sum(scores) / len(scores), 3)
        return {'score': score, 'stance': 'defensive' if score > 3 else ('offensive' if score < -3 else 'neutral'),
                'nodes': nodes}

    # --- Ход и расписание команд ---

    def begin_turn(self, turn, note):
        self._advance_relations(turn)
        self._payments_step(turn, note)
        # Истечение сроков переговоров и активных договоров и санкций
        for uid, t in sorted(self.talks.items()):
            if t['status'] == 'pending' and turn - t['offered_turn'] > 60:
                self._emit('dip_talk_status', uid, 'Срок переговоров истёк', uid=uid, status='expired')
            elif t['status'] == 'active' and t['expires_turn'] is not None and turn > t['expires_turn']:
                self._emit('dip_talk_status', uid, 'Срок договора истёк', uid=uid, status='expired')
        for sid, srow in sorted(self.sanctions.items()):
            if srow['status'] == 'active' and srow['until'] is not None and turn > srow['until']:
                self._emit('dip_sanction_lift', sid, 'Истёк срок действия санкций', sid=sid, reason='expired')
        for cmd in self.commands:
            if cmd.get('turn') == turn:
                self.run_command(cmd, note)
        self._sync_derived_relations()

    def _payments_step(self, turn, note):
        for uid, t in sorted(list(self.talks.items())):
            if t['status'] != 'active' or t['starts_turn'] is None or turn < t['starts_turn']:
                continue
            if t['expires_turn'] is not None and turn > t['expires_turn']:
                continue
            tdef = self.templates[t['template']]
            amt_f = self._role(tdef, 'payment_amount')
            to_f = self._role(tdef, 'payment_to')
            from_f = self._role(tdef, 'payment_from')
            if not amt_f:
                continue
            amount = int(t['params'].get(amt_f, 0))
            if amount <= 0:
                continue
            payer = t['params'].get(from_f) if from_f else t['proposer']
            receiver = t['params'].get(to_f) if to_f else next((a for a in t['parties'] if a != payer), None)
            if payer not in self.sim.wallets or receiver not in self.sim.wallets:
                continue
            pay = min(amount, max(0, self.sim.wallets[payer]))
            if pay >= amount and pay > 0:
                self.sim.wallets[payer] -= pay
                self.sim.wallets[receiver] += pay
                self._emit('dip_pay', uid, 'Исполнен платёж по договору', talk_id=uid, payer=payer,
                           receiver=receiver, amount=pay)
                self._emit('dip_metrics', uid, 'Рост репутации надёжности за исполнение платежа',
                           trust_deltas={f'{receiver}|{payer}': 2.0}, prestige_deltas={payer: 1.0},
                           reliability_deltas={payer: 2.0})
            else:
                if pay > 0:
                    self.sim.wallets[payer] -= pay
                    self.sim.wallets[receiver] += pay
                    self._emit('dip_pay', uid, 'Частичный платёж по договору при нехватке казны', talk_id=uid,
                               payer=payer, receiver=receiver, amount=pay)
                self._emit('dip_pay_miss', uid, 'Недоплачен или сорван договорной платёж', talk_id=uid,
                           payer=payer, receiver=receiver, amount=amount - pay)
                self._add_offense(receiver, payer, self.weights['payment_default'], 'payment_default')
                self._emit('dip_metrics', uid, 'Срыв платежа снижает престиж должника',
                           trust_deltas={f'{receiver}|{payer}': self.weights['breach'] * 0.5},
                           prestige_deltas={payer: -3.0}, reliability_deltas={payer: -6.0})

    def end_turn(self, note):
        self._sync_derived_relations()

    def _advance_relations(self, turn):
        sim = self.sim
        w = self.weights
        trust_deltas, prestige_deltas, rel_deltas = {}, {}, {}
        last_entries = sim.journal[-1]['entries'] if sim.journal else []

        pairs = [(a, b) for a in sorted(sim.council.resources) for b in sorted(sim.council.resources) if a != b]
        for a, b in pairs:
            td = 0.0
            reasons = {}
            # Торговля между складами a и b за прошлый ход
            trade_amt = 0
            for e in last_entries:
                if e['kind'] == 'load':
                    c_owner = sim.caravans[e['subject']].owner if e['subject'] in sim.caravans else None
                    origin_store = sim.caravans[e['subject']].origin_store if e['subject'] in sim.caravans else None
                    s_owner = sim.stores[origin_store].owner if origin_store in sim.stores else None
                    if (a == c_owner and b == s_owner) or (a == s_owner and b == c_owner):
                        trade_amt += e.get('amount', 0)
            if trade_amt:
                bonus = min(w['trade_cap'], w['trade'] * (1.0 + trade_amt / 10.0))
                td += bonus
                reasons['trade'] = round(bonus, 3)
            # Война и общие враги
            if sim.wars.enabled and sim.wars.between(a, b) and sim.wars.hostile(a, b):
                td += w['war']
                reasons['war'] = w['war']
            else:
                enemies_a = {wk_p for wk, st in (sim.wars.states.items() if sim.wars.enabled else []) if st.status == 'war' for wk_p in sim.wars.rules[wk].parties if wk_p != a and sim.wars.hostile(a, wk_p)}
                enemies_b = {wk_p for wk, st in (sim.wars.states.items() if sim.wars.enabled else []) if st.status == 'war' for wk_p in sim.wars.rules[wk].parties if wk_p != b and sim.wars.hostile(b, wk_p)}
                if enemies_a & enemies_b:
                    td += w['common_enemy']
                    reasons['common_enemy'] = w['common_enemy']
            # Культурная/идеологическая близость из relations канала religion/ideology
            rel_prof = sim.council.relations.get(a, {}).get(b, {})
            ideo = rel_prof.get('religion') if rel_prof.get('religion') is not None else rel_prof.get('ideology')
            if ideo is not None and ideo > 0:
                td += w['cultural'] * (ideo / 100.0)
                reasons['cultural'] = round(w['cultural'] * (ideo / 100.0), 3)
            if td:
                trust_deltas[f'{a}|{b}'] = round(trust_deltas.get(f'{a}|{b}', 0.0) + td, 4)
        # Помощь по договорам поставок (grant) за прошлый ход
        for e in last_entries:
            if e['kind'] == 'actor_report' and e.get('text') == 'grant':
                req = e.get('request', {})
                sender, recip = req.get('sender'), req.get('recipient')
                if sender in self.trust_base and recip in self.trust_base.get(sender, {}):
                    key = f'{recip}|{sender}'
                    trust_deltas[key] = round(trust_deltas.get(key, 0.0) + w['aid'], 4)
        if trust_deltas or prestige_deltas or rel_deltas:
            self._emit('dip_metrics', 'relations', 'Ежехходное обновление доверия и престижа сторон',
                       trust_deltas=trust_deltas, prestige_deltas=prestige_deltas, reliability_deltas=rel_deltas)

    def register_guarantee_trigger(self, guarantor, protected, aggressor, org_label):
        self._add_offense(protected, aggressor, self.weights['breach'] * 0.6, 'collective_guarantee_breach')
        self._emit('dip_metrics', guarantor, 'Объединение подтверждает гарантию в ответ на конфликт',
                   trust_deltas={f'{protected}|{guarantor}': 4.0}, prestige_deltas={guarantor: 2.0})

    def gift(self, sender, receiver, amount):
        if (sender not in self.sim.wallets or receiver not in self.sim.wallets or not integer(amount, 1)
                or self.sim.wallets.get(sender, 0) < amount):
            self.sim.note('diplomacy_refused', sender, 'Дипломатический подарок невозможен: нехватка средств или сторона',
                          reason='gift_funds', receiver=receiver, amount=amount if isinstance(amount, int) else 0)
            return False
        self.sim.wallets[sender] -= amount
        self.sim.wallets[receiver] += amount
        delta = self.weights['gift'] * max(1.0, amount / 5.0)
        self._emit('dip_metrics', sender, 'Дипломатический подарок улучшает отношения',
                   trust_deltas={f'{receiver}|{sender}': round(delta, 4)}, prestige_deltas={sender: 1.0})
        self.sim.note('diplomacy_gift', sender, 'Подарок передан стороне', sender=sender, receiver=receiver, amount=amount)
        return True

    def _resolve_talk_uid(self, cmd):
        if cmd.get('talk'):
            return cmd['talk']
        tpl = cmd.get('template')
        cands = [t for t in self.talks.values() if t['status'] == 'pending'
                 and (tpl is None or t['template'] == tpl)
                 and (cmd.get('from_proposer') is None or t['proposer'] == cmd['from_proposer'])]
        if not cands:
            return None
        cands.sort(key=lambda t: t['offered_turn'], reverse=True)
        return cands[0]['uid']

    def run_command(self, cmd, note):
        op = cmd.get('op')
        turn = self.sim.turn
        if op == 'propose':
            uid, reason = self.propose(cmd['template'], cmd['proposer'], cmd['parties'], cmd['params'], origin='schedule')
            if uid is None:
                note('diplomacy_refused', cmd['proposer'], 'Предложение договора отклонено без побочных эффектов',
                     reason=reason, template=cmd.get('template'))
            elif cmd.get('auto_sign'):
                for signer in cmd['auto_sign']:
                    # Для авто-подписи в том же расписании следующий ход — здесь только мгновенная подпись если разрешено правилом
                    self._force_sign_now(uid, signer)
        elif op == 'counter':
            uid, reason = self.counter(self._resolve_talk_uid(cmd), cmd['proposer'], cmd['params'], origin='counter_schedule')
            if uid is None:
                note('diplomacy_refused', cmd.get('proposer', ''), 'Встречное предложение отклонено', reason=reason)
        elif op == 'sign':
            self.sign_talk(self._resolve_talk_uid(cmd), cmd['actor'])
        elif op == 'force_sign':
            self._force_sign_now(self._resolve_talk_uid(cmd), cmd['actor'])
        elif op == 'reject':
            self.reject_talk(self._resolve_talk_uid(cmd), cmd['actor'])
        elif op == 'withdraw_talk':
            self.withdraw_talk(self._resolve_talk_uid(cmd), cmd['actor'])
        elif op == 'recognize':
            self.recognize(cmd['actor'], cmd['node'], cmd.get('recognized', True))
        elif op == 'gift':
            self.gift(cmd['sender'], cmd['receiver'], cmd['amount'])
        elif op == 'sanction':
            sid, reason = self.impose_sanction(cmd['by'], cmd['target'], cmd['kind'], cmd.get('goods'),
                                              cmd.get('rate', 0.0), cmd.get('duration'), cmd.get('since'))
            if sid is None:
                note('diplomacy_refused', cmd['by'], 'Введение санкций отклонено из-за отсутствия мандата',
                     reason=reason, sanction_kind=cmd.get('kind'))
        elif op == 'lift_sanctions':
            self.lift_sanctions_between(cmd['a'], cmd['b'], 'command')
        elif op == 'lift_sanction':
            sid = cmd['sid']
            if sid in self.sanctions and self.sanctions[sid]['status'] == 'active':
                self._emit('dip_sanction_lift', sid, 'Санкции сняты решением стороны', sid=sid, reason='command')
        elif op == 'breach_guarantee':
            aggressor, target = cmd['aggressor'], cmd['target']
            for uid, t in self.talks.items():
                if t['status'] == 'active' and target in t['parties'] and aggressor in t['parties'] and aggressor != target:
                    if self.templates[t['template']]['purpose'] in ('non_aggression', 'guarantee', 'defense', 'peace'):
                        self._add_offense(target, aggressor, self.weights['guarantee_break'], 'guarantee_break')
                        self._emit('dip_metrics', aggressor, 'Нарушение гарантийного договора снижает престиж и надёжность',
                                   trust_deltas={f'{target}|{aggressor}': self.weights['breach']},
                                   prestige_deltas={aggressor: -12.0}, reliability_deltas={aggressor: -20.0})
                        self._emit('dip_talk_status', uid, 'Договор разорван из-за нарушения обязательств', uid=uid, status='rejected')
        else:
            raise ValueError(f'diplomacy: неизвестная команда {op}')

    def _resolve_action_markers(self, value, actor, action):
        if isinstance(value, str) and value.startswith('$'):
            if value == '$self':
                return actor
            if value == '$opponent':
                opp = action.target if isinstance(action.target, str) and action.target != actor else None
                if opp is None and self.sim.wars.enabled:
                    for wk in sorted(self.sim.wars.rules):
                        w = self.sim.wars.rules[wk]
                        if actor in w.parties:
                            opp = next((p for p in w.parties if p != actor), None)
                            if opp is not None:
                                break
                return opp
            return value
        if isinstance(value, list):
            return [self._resolve_action_markers(v, actor, action) for v in value]
        if isinstance(value, dict):
            return {k: self._resolve_action_markers(v, actor, action) for k, v in value.items()}
        return value

    def _force_sign_now(self, talk_id, actor):
        """Подпись без задержки доставки — только для явно разрешённого сценарного расписания/мандата."""
        t = self.talks.get(talk_id)
        if t is None or t['status'] != 'pending' or actor not in t['parties'] or actor in t['signatures']:
            return False
        tdef = self.templates[t['template']]
        dfield = self._role(tdef, 'duration')
        duration = int(t['params'].get(dfield, tdef['duration_default'])) if dfield else tdef['duration_default']
        self._emit('dip_sign', talk_id, 'Сторона подтверждает согласие по расписанию', uid=talk_id, actor=actor,
                   sign_turn=self.sim.turn, starts_turn=self.sim.turn, expires_turn=self.sim.turn + duration - 1)
        if t['status'] == 'active':
            self._activate_treaty(t, tdef)
        return True

    def apply_action(self, actor, action):
        cmd = deepcopy(self.action_map.get(action.id, {}))
        if not cmd:
            self.sim.note('diplomacy_refused', actor, 'Для дипломатического действия нет команды action_map',
                          reason='no_action_map', action_id=action.id)
            return False
        if '$' in json.dumps(cmd, ensure_ascii=False):
            cmd = self._resolve_action_markers(cmd, actor, action)
        amount_field = cmd.pop('amount_field', None)
        if isinstance(amount_field, str) and amount_field:
            cmd.setdefault('params', {})[amount_field] = int(action.amount)
        cmd.setdefault('turn', self.sim.turn)
        cmd.setdefault('proposer', actor)
        before = json.dumps(self._state_dict(), sort_keys=True)
        mark = len(self.sim.current)
        self.run_command(cmd, self.sim.note)
        after = json.dumps(self._state_dict(), sort_keys=True)
        refused = any(e['kind'] == 'diplomacy_refused' for e in self.sim.current[mark:])
        if refused and before == after:
            return False
        return True

    # --- Контекст, снимок и восстановление ---

    def visible(self, actor):
        talks = []
        for uid, t in sorted(self.talks.items(), reverse=True):
            if actor not in t['parties']:
                continue
            if t['status'] == 'pending' and actor != t['proposer'] and t['offered_turn'] >= self.sim.turn:
                continue
            talks.append({
                'uid': uid, 'template': t['template'], 'proposer': t['proposer'],
                'parties': list(t['parties']), 'status': t['status'],
                'params': deepcopy(t['params']), 'offered_turn': t['offered_turn'],
                'signatures': {a: d for a, d in t['signatures'].items() if a == actor or d < self.sim.turn},
            })
            if len(talks) >= self.context_limit:
                break
        section = {
            'talks': talks, 'context_truncated': len(self.talks) > len(talks),
            'trust_known': {other: self.trust(actor, other) for other in sorted(self.trust_base.get(actor, {}))},
            'prestige': {actor: round(self.prestige.get(actor, 50.0), 4)},
            'reliability': {actor: round(self.reliability.get(actor, 60.0), 4)},
        }
        # Ограничение размера секции по байтам
        while len(json.dumps(section, ensure_ascii=False).encode()) > self.context_bytes and section['talks']:
            section['talks'].pop()
            section['context_truncated'] = True
        return section

    def _state_dict(self):
        return {
            'serial': self.serial,
            'talks': deepcopy(self.talks),
            'trust_base': {a: dict(row) for a, row in sorted(self.trust_base.items())},
            'offenses': deepcopy(self.offenses),
            'prestige': {a: round(v, 4) for a, v in sorted(self.prestige.items())},
            'reliability': {a: round(v, 4) for a, v in sorted(self.reliability.items())},
            'paid_totals': {k: v for k, v in sorted(self.paid_totals.items())},
            'missed_totals': {k: v for k, v in sorted(self.missed_totals.items())},
            'claims': deepcopy(self.claims),
            'recognitions': deepcopy(self.recognitions),
            'sanctions': deepcopy(self.sanctions),
            'san_serial': self.san_serial,
            'bloc_members': sorted(self.bloc_members),
            'owners': {n: self.owners[n] for n in sorted(self.owners)},
        }

    def snapshot(self):
        return self._state_dict()

    def restore_map(self, journal, planning):
        owners = dict(self._initial_owners)
        my_nodes = set()
        for batch in [r['entries'] for r in journal] + [planning]:
            for e in batch:
                if e['kind'] == 'dip_owner_transfer':
                    my_nodes.add(e['node'])
                    owners[e['node']] = e['to_owner']
        if self.sim.map is not None:
            for node in my_nodes:
                self.sim.map['places'][node]['owner'] = owners[node]

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and 'talks' in state, 'Некорректный снимок diplomacy')
        self._reset_state()
        batches = [r['entries'] for r in journal] + [planning]
        for entries in batches:
            for e in entries:
                if e['kind'] in DIP_EVENTS:
                    self._validate_entry(e)
                    self._apply_event(e)
        rebuilt = self._state_dict()
        require(state == rebuilt, 'Состояние diplomacy не совпадает с журнальными событиями')
        self._sync_derived_relations()
        # Восстанавливаем map.places из owners (до settlements.restore уже выполнен restore_map, но на всякий случай синхронизируем)
        if self.sim.map is not None:
            for node, owner in self.owners.items():
                if node in self.sim.map['places']:
                    self.sim.map['places'][node]['owner'] = owner

    def _validate_entry(self, e):
        kind = e['kind']
        if kind == 'dip_talk_new':
            require(isinstance(e.get('uid'), str) and e.get('template') in self.templates
                    and isinstance(e.get('parties'), list) and isinstance(e.get('params'), dict)
                    and integer(e.get('offered_turn'), 1) and integer(e.get('serial'), 1),
                    'Неверное событие dip_talk_new')
        elif kind in ('dip_talk_status',):
            require(isinstance(e.get('uid'), str) and isinstance(e.get('status'), str), 'Неверный dip_talk_status')
        elif kind == 'dip_owner_transfer':
            require(e.get('node') in self._initial_owners and isinstance(e.get('to_owner'), str), 'Неверный dip_owner_transfer')
        elif kind == 'dip_offense':
            require(isinstance(e.get('offense'), dict) and e['offense'].get('a') in self._trust_init,
                    'Неверное событие проступка в дипломатии')
        elif kind == 'dip_sanction':
            require(isinstance(e.get('sid'), str) and e.get('sanction_kind') in self.SANCTION_KINDS, 'Неверное событие санкции')
