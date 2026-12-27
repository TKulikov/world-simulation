"""Общество: группы населения и отношения (11.1), каналы распространения (11.2), политики обращения (11.3)."""

from collections import deque

from world_simulation.core.model import integer, require
from world_simulation.world.demography import allocate


def clamp(v, lo=-100.0, hi=100.0):
    return max(lo, min(hi, round(v, 4)))


def move_share(shares, amount_ppm, into_group):
    """Переносит до amount_ppm промилле доли из прочих групп в into_group, сохраняя сумму 1 000 000."""
    amount_ppm = max(0, int(amount_ppm))
    others = [g for g in sorted(shares) if g != into_group and shares[g] > 0]
    total_other = sum(shares[g] for g in others)
    moved_total = min(amount_ppm, total_other)
    if moved_total <= 0:
        return 0
    alloc = allocate(moved_total, {g: shares[g] for g in others})
    # allocate на весах остатков гарантирует сумму moved_total, но отдельные доли могут превысить долю группы — выравниваем
    moved = 0
    left = moved_total
    for g in others:
        take = min(shares[g], alloc.get(g, 0), left)
        shares[g] -= take
        left -= take
        moved += take
    for g in others:
        if left <= 0:
            break
        extra = min(shares[g], left)
        shares[g] -= extra
        left -= extra
        moved += extra
    shares[into_group] = shares.get(into_group, 0) + moved
    return moved


class Society:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'groups', 'relations', 'inter', 'nodes', 'hooks', 'war_support_blend', 'occupation_scale',
            'channels', 'policy_templates', 'active_policies', 'policy_changes', 'desertion',
        }, 'society: неизвестные поля блока')
        groups = data.get('groups')
        require(isinstance(groups, list) and groups and all(isinstance(g, str) and g for g in groups)
                and len(set(groups)) == len(groups), 'society.groups: непустой список уникальных строк')
        self.groups = sorted(groups)
        group_set = set(self.groups)

        self.relations = data.get('relations', {})
        require(isinstance(self.relations, dict) and all(g in group_set and isinstance(m, dict)
                                                         and all(isinstance(a, str) and type(v) in (int, float) and -100 <= v <= 100
                                                                 for a, v in m.items())
                                                         for g, m in self.relations.items()),
                'society.relations: матрица отношений групп к акторам (-100..100)')
        self.inter = data.get('inter', {})
        require(isinstance(self.inter, dict) and all(g in group_set and isinstance(m, dict)
                                                     and all(k in group_set and type(v) in (int, float) and -100 <= v <= 100
                                                             for k, v in m.items())
                                                     for g, m in self.inter.items()),
                'society.inter: матрица отношений между группами')

        raw_nodes = data.get('nodes', {})
        require(isinstance(raw_nodes, dict) and set(raw_nodes) <= set(sim.nodes), 'society.nodes: узлы карты')
        self.barrier = {}
        self.initial_ppm = {}
        self.initial_att = {}
        uniform = {g: 1.0 / len(self.groups) for g in self.groups}
        for node in sim.nodes:
            row = raw_nodes.get(node, {})
            require(isinstance(row, dict) and set(row) <= {'shares', 'attitude_shift', 'barrier'},
                    f'society.nodes.{node}: неверные поля')
            sh = row.get('shares', uniform)
            require(isinstance(sh, dict) and sh and set(sh) <= group_set
                    and all(type(v) in (int, float) and v >= 0 for v in sh.values()),
                    f'society.nodes.{node}.shares: веса групп')
            ssum = sum(sh.values())
            require(ssum > 0 and abs(ssum - 1.0) <= 0.02,
                    f'society.nodes.{node}.shares: сумма долей должна быть близка к 1 (±0.02)')
            weights = {g: sh.get(g, 0) for g in self.groups}
            ppm_map = allocate(1_000_000, weights)
            self.initial_ppm[node] = {g: ppm_map.get(g, 0) for g in self.groups}
            att = row.get('attitude_shift', {})
            require(isinstance(att, dict) and set(att) <= group_set
                    and all(type(v) in (int, float) and -100 <= v <= 100 for v in att.values())
                    and type(row.get('barrier', 0)) in (int, float) and 0 <= row.get('barrier', 0) <= 1,
                    f'society.nodes.{node}: attitude_shift/barrier')
            self.initial_att[node] = {g: float(att.get(g, 0.0)) for g in self.groups}
            self.barrier[node] = float(row.get('barrier', 0))

        hooks = data.get('hooks', {})
        require(isinstance(hooks, dict) and set(hooks) <= {'war_support', 'occupation'}
                and all(type(v) is bool for v in hooks.values()), 'society.hooks: булевы флаги')
        self.hook_ws = hooks.get('war_support', True)
        self.hook_occ = hooks.get('occupation', True)
        blend = data.get('war_support_blend', 0.5)
        oscale = data.get('occupation_scale', 4.0)
        require(type(blend) in (int, float) and 0 <= blend <= 1 and type(oscale) in (int, float) and oscale >= 0,
                'society: war_support_blend/occupation_scale')
        self.blend = float(blend)
        self.occ_scale = float(oscale)

        self.channels = self._parse_channels(data.get('channels', {}))
        self.templates = self._parse_templates(data.get('policy_templates', {}))
        init_pol = data.get('active_policies', {})
        require(isinstance(init_pol, dict) and set(init_pol) <= set(sim.council.resources)
                and all(isinstance(v, dict) and set(v) <= {'policy', 'target'} and v.get('policy') in self.templates
                        and self._valid_target(v.get('target', 'all')) for v in init_pol.values()),
                'society.active_policies: неверные начальные политики')
        self.policy_changes = data.get('policy_changes', [])
        require(isinstance(self.policy_changes, list), 'society.policy_changes: список')
        for ch in self.policy_changes:
            require(isinstance(ch, dict) and set(ch) <= {'turn', 'polity', 'policy', 'target'}
                    and integer(ch.get('turn'), 1) and ch.get('polity') in sim.council.resources
                    and (ch.get('policy') is None or ch['policy'] in self.templates)
                    and self._valid_target(ch.get('target', 'all')),
                    'society.policy_changes: неверная запись смены политики')

        des = data.get('desertion')
        require(des is None or (isinstance(des, dict) and set(des) <= {'support_below', 'percent', 'interval'}
                                and type(des.get('support_below', 35)) in (int, float)
                                and integer(des.get('percent', 3), 1) and des.get('percent', 3) <= 100
                                and integer(des.get('interval', 2), 1)),
                'society.desertion: неверные поля')
        self.des_cfg = des

        self.shares = {n: dict(row) for n, row in self.initial_ppm.items()}
        self.att_shift = {n: dict(row) for n, row in self.initial_att.items()}
        self.pressure = {n: 0.0 for n in sim.nodes}
        self.active_pol = {}
        self.reputation = {}
        for polity in sim.council.resources:
            self.reputation[polity] = 50.0
        for polity, row in init_pol.items():
            self.active_pol[polity] = {
                'kind': row['policy'], 'target': row.get('target', 'all'), 'paid_turns': 0,
                'funded': False, 'announced_stage': 0,
            }

    def _valid_target(self, target):
        return target == 'all' or target in self.groups

    def _parse_channels(self, raw):
        require(isinstance(raw, dict), 'society.channels: объект')
        out = {}
        group_set = set(self.groups)
        for cid, row in sorted(raw.items()):
            require(isinstance(cid, str) and cid and isinstance(row, dict) and set(row) <= {
                'mechanic', 'payer', 'target_group', 'source_group', 'nodes', 'holder', 'cost', 'rate',
                'range', 'resistance', 'pressure_gain', 'trust_loss',
            }, f'society.channels.{cid}: неверные поля')
            mech = row.get('mechanic', 'diffusion')
            payer = row.get('payer')
            cost = row.get('cost', {})
            tg = row.get('target_group')
            sg = row.get('source_group', tg)
            nodes = row.get('nodes')
            holder = row.get('holder')
            rate = row.get('rate', 0.01)
            rng = row.get('range', 1)
            res_w = row.get('resistance', {})
            pg = row.get('pressure_gain', 0.15)
            tl = row.get('trust_loss', 2.0)
            require(mech in ('diffusion', 'assimilation', 'attitude') and (payer is None or payer in self.sim.council.resources)
                    and isinstance(cost, dict) and all(isinstance(r, str) and integer(v, 1) for r, v in cost.items())
                    and (not cost or payer is not None)
                    and (tg is None or tg in group_set) and (sg is None or sg in group_set)
                    and (mech != 'assimilation' or tg is not None)
                    and (nodes is None or (isinstance(nodes, list) and all(n in self.sim.nodes for n in nodes)))
                    and (holder is None or holder in self.sim.council.resources)
                    and type(rate) in (int, float) and rate >= 0 and integer(rng) and isinstance(res_w, dict)
                    and set(res_w) <= {'cultural', 'barrier', 'pressure'}
                    and all(type(v) in (int, float) and v >= 0 for v in res_w.values())
                    and type(pg) in (int, float) and pg >= 0 and type(tl) in (int, float) and tl >= 0,
                    f'society.channels.{cid}: неверные параметры')
            out[cid] = {
                'mechanic': mech, 'payer': payer, 'target_group': tg, 'source_group': sg,
                'nodes': list(nodes) if nodes is not None else None, 'holder': holder,
                'cost': dict(sorted(cost.items())), 'rate': float(rate), 'range': rng,
                'resistance': {'cultural': float(res_w.get('cultural', 0.5)), 'barrier': float(res_w.get('barrier', 1.0)),
                               'pressure': float(res_w.get('pressure', 1.0))},
                'pressure_gain': float(pg), 'trust_loss': float(tl),
            }
        return out

    def _parse_templates(self, raw):
        require(isinstance(raw, dict), 'society.policy_templates: объект')
        out = {}
        for key, row in sorted(raw.items()):
            require(isinstance(key, str) and key and isinstance(row, dict) and set(row) <= {
                'cost', 'labor_factor', 'tax_factor', 'migration_push', 'attitude_delta', 'other_attitude_delta',
                'legitimacy_delta', 'reputation_delta', 'support_offset', 'channel_mult', 'warmup_turns',
            }, f'policy_templates.{key}: неверные поля')
            cost = row.get('cost', {})
            cm = row.get('channel_mult', {})
            wt = row.get('warmup_turns', 1)
            nums = {k: row[k] for k in ('labor_factor', 'tax_factor', 'migration_push', 'attitude_delta',
                                        'other_attitude_delta', 'legitimacy_delta', 'reputation_delta',
                                        'support_offset') if k in row}
            require(isinstance(cost, dict) and all(isinstance(r, str) and integer(v, 1) for r, v in cost.items())
                    and all(type(v) in (int, float) for v in nums.values())
                    and isinstance(cm, dict) and all(isinstance(k, str) and type(v) in (int, float) and v >= 0 for k, v in cm.items())
                    and integer(wt, 1) and row.get('labor_factor', 1) > 0 and row.get('tax_factor', 1) > 0,
                    f'policy_templates.{key}: неверные значения')
            out[key] = {
                'cost': dict(sorted(cost.items())), 'labor_factor': float(row.get('labor_factor', 1.0)),
                'tax_factor': float(row.get('tax_factor', 1.0)),
                'migration_push': float(row.get('migration_push', 0.0)),
                'attitude_delta': float(row.get('attitude_delta', 0.0)),
                'other_attitude_delta': float(row.get('other_attitude_delta', 0.0)),
                'legitimacy_delta': float(row.get('legitimacy_delta', 0.0)),
                'reputation_delta': float(row.get('reputation_delta', 0.0)),
                'support_offset': float(row.get('support_offset', 0.0)),
                'channel_mult': {k: float(v) for k, v in cm.items()}, 'warmup_turns': wt,
            }
        return out

    # --- Матрицы и поддержка групп ---

    def _holder(self, node):
        if self.sim.units is not None:
            return self.sim.units.node_holder(node)
        return self.sim.map['places'][node].get('owner') if self.sim.map else None

    def attitude_to(self, node, group, actor):
        rel = self.relations.get(group, {})
        base = rel.get(actor, rel.get('*', 0.0))
        shift = self.att_shift.get(node, {}).get(group, 0.0)
        return clamp(base + shift)

    def cultural_distance(self, g1, g2):
        if g1 == g2:
            return 0.0
        return round((100.0 - self.inter.get(g1, {}).get(g2, 0)) / 200.0, 4)

    def native_support(self, node, actor, apply_policy_offset=True):
        sh = self.shares.get(node, {})
        avg_att = sum(sh.get(g, 0) * self.attitude_to(node, g, actor) for g in self.groups) / 1_000_000.0
        val = (avg_att + 100.0) / 2.0
        if apply_policy_offset and actor is not None:
            pol = self.active_pol.get(actor)
            if pol and pol['funded']:
                t = self.templates[pol['kind']]
                w_target = self._target_weight(pol['target'], node)
                ramp = self._pol_ramp(pol, t)
                val += t['support_offset'] * ramp * (w_target if t['support_offset'] > 0 else 1.0)
        return clamp(val, 0.0, 100.0)

    def rebellion_tendency(self, node, holder):
        sh = self.shares.get(node, {})
        hostile = sum(share for g in self.groups if self.attitude_to(node, g, holder) < 0 for share in [sh.get(g, 0)]) / 1_000_000.0
        inter_neg = 0.0
        for g1 in self.groups:
            for g2 in self.groups:
                if g1 != g2 and self.inter.get(g1, {}).get(g2, 0) < 0:
                    inter_neg += (sh.get(g1, 0) * sh.get(g2, 0) / 1e12) * (-self.inter[g1][g2]) / 100.0
        return round(min(1.0, hostile + inter_neg), 4)

    def war_support_value(self, side, node, base):
        if not self.hook_ws or node not in self.shares:
            return base
        local = self.native_support(node, side)
        if base is None:
            return int(round(local))
        return int(round((1.0 - self.blend) * base + self.blend * local))

    def occupation_shift(self, node, holder):
        if not self.hook_occ or node not in self.shares or holder is None:
            return 0, 0
        local = self.native_support(node, holder)  # 0..100
        ds = int(round((local - 50.0) / 50.0 * self.occ_scale))
        return max(-10, min(10, ds)), max(-10, min(10, -ds))

    # --- Политики обращения: факторы ---

    def _target_weight(self, target, node):
        if target == 'all' or node not in self.shares:
            return 1.0
        return self.shares[node].get(target, 0) / 1_000_000.0

    def _pol_ramp(self, pol, tmpl):
        return min(1.0, pol['paid_turns'] / max(1, tmpl['warmup_turns']))

    def _policy_at_node(self, node):
        holder = self._holder(node)
        if holder is None:
            return None, None, 0.0, 0.0
        pol = self.active_pol.get(holder)
        if pol is None or not pol['funded']:
            return holder, None, 1.0, 0.0
        tmpl = self.templates[pol['kind']]
        ramp = self._pol_ramp(pol, tmpl)
        weight = self._target_weight(pol['target'], node)
        return holder, (tmpl, pol), weight * ramp, ramp

    def labor_policy_factor(self, node):
        _, active, wr, _ = self._policy_at_node(node)
        if active is None:
            return 1.0
        return round(1.0 + (active[0]['labor_factor'] - 1.0) * wr, 4)

    def tax_policy_factor(self, node):
        _, active, wr, _ = self._policy_at_node(node)
        if active is None:
            return 1.0
        return round(1.0 + (active[0]['tax_factor'] - 1.0) * wr, 4)

    def migration_push(self, node):
        _, active, wr, _ = self._policy_at_node(node)
        if active is None:
            return 0.0
        return round(active[0]['migration_push'] * wr, 4)

    def legitimacy_contrib(self, polity):
        pol = self.active_pol.get(polity)
        if pol is None or not pol['funded']:
            return 0.0
        tmpl = self.templates[pol['kind']]
        return round(tmpl['legitimacy_delta'] * self._pol_ramp(pol, tmpl), 4)

    def _channel_policy_mult(self, cid, holder):
        pol = self.active_pol.get(holder)
        if pol is None or not pol['funded']:
            return 1.0
        cm = self.templates[pol['kind']]['channel_mult']
        return cm.get(cid, cm.get('*', 1.0))

    def _channel_nodes(self, ch):
        if ch['nodes'] is not None:
            return list(ch['nodes'])
        if ch['holder'] is not None:
            return sorted(n for n in self.sim.nodes if self._holder(n) == ch['holder'])
        return sorted(self.sim.nodes)

    def _neighbors_within(self, node, rng):
        if rng <= 0:
            return [node]
        seen = {node}
        frontier = {node}
        for _ in range(rng):
            nxt = set()
            for cur in frontier:
                for ekey, edge in self.sim.edges.items():
                    if ekey in self.sim.closed:
                        continue
                    a, b = edge.nodes
                    other = b if a == cur else (a if b == cur else None)
                    if other is not None and other not in seen:
                        seen.add(other)
                        nxt.add(other)
            frontier = nxt
            if not frontier:
                break
        return sorted(seen - {node}) or [node]

    # --- Фаза хода ---

    def begin_turn(self, turn, note):
        sim = self.sim
        # Обновление плановых политик
        for ch in self.policy_changes:
            if ch['turn'] == turn:
                self._set_policy_state(ch['polity'], ch.get('policy'), ch.get('target', 'all'), note, 'scheduled')

        # Финансирование активных политик и ступени применения
        for polity in sorted(sim.council.resources):
            pol = self.active_pol.get(polity)
            if pol is None:
                continue
            tmpl = self.templates[pol['kind']]
            cost = tmpl['cost']
            if self._pay_pool(polity, cost):
                pol['paid_turns'] += 1
                pol['funded'] = True
                ramp = self._pol_ramp(pol, tmpl)
                stage = min(tmpl['warmup_turns'], pol['paid_turns'])
                if stage != pol.get('announced_stage'):
                    pol['announced_stage'] = stage
                    note('society_policy', polity, 'Сменилась стадия применения политики обращения с группами',
                         polity=polity, policy=pol['kind'], target=pol['target'], phase='active',
                         stage=stage, warmup_turns=tmpl['warmup_turns'], ramp=ramp)
                # Влияние на доверие групп и международную репутацию
                for g in self.groups:
                    delta = tmpl['attitude_delta'] if (pol['target'] in ('all', g)) else tmpl['other_attitude_delta']
                    if delta:
                        for node in sim.nodes:
                            self.att_shift[node][g] = clamp(self.att_shift[node][g] + delta * ramp)
                self.reputation[polity] = clamp(self.reputation.get(polity, 50.0) + tmpl['reputation_delta'] * ramp)
            else:
                pol['funded'] = False
                note('society_policy_unpaid', polity, 'Политика обращения приостановлена: не оплачена',
                     polity=polity, policy=pol['kind'], cost=cost)

        # Сосудистое давление ассимиляции медленно остывает без нового давления
        for node in self.pressure:
            self.pressure[node] = round(max(0.0, self.pressure[node] - 0.01), 4)

        # Каналы распространения идей/групп
        for cid, ch in sorted(self.channels.items()):
            nodes = self._channel_nodes(ch)
            if not nodes:
                continue
            if not self._pay_pool(ch['payer'], ch['cost']) if ch['cost'] else False:
                note('society_channel', cid, 'Канал влияния не применён из-за нехватки стоимости', channel=cid,
                     phase='unpaid', cost=ch['cost'])
                continue
            for node in nodes:
                self._apply_channel_node(cid, ch, node, turn, note)

        # Естественное дезертирство уроженцев по доверию групп узла происхождения
        if self.des_cfg is not None and sim.units is not None:
            if turn % self.des_cfg['interval'] == 0:
                self._native_desertion(note)

        note('society_state', 'society', 'Снимок общества и групп на начало хода', turn=turn, snapshot=self._state_dict())

    def _set_policy_state(self, polity, kind, target, note, origin):
        old = self.active_pol.get(polity)
        if kind is None:
            if old is not None:
                del self.active_pol[polity]
                note('society_policy', polity, 'Политика обращения отменена', polity=polity,
                     policy=old['kind'], target=old['target'], phase='stopped', reason=origin)
            return
        if old is not None and old['kind'] == kind and old['target'] == target:
            return
        self.active_pol[polity] = {'kind': kind, 'target': target, 'paid_turns': 0, 'funded': False, 'announced_stage': 0}
        note('society_policy', polity, 'Назначена новая политика обращения с группами', polity=polity,
             policy=kind, target=target, phase='started', previous=old['kind'] if old else None, reason=origin)

    def set_policy(self, polity, kind, target='all'):
        require(polity in self.sim.council.resources and (kind is None or kind in self.templates)
                and self._valid_target(target), 'set_policy: неверные полития/политика/группа')
        self._set_policy_state(polity, kind, target, self.sim.note, 'decision')

    def _pay_pool(self, actor, cost):
        if not cost:
            return True
        if actor is None or self.sim.council is None:
            return False
        pool = self.sim.council.resources.get(actor)
        if pool is None:
            return False
        retained = self.sim.council.retained.get(actor, {})
        if any(pool.get(r, 0) - retained.get(r, 0) < amount for r, amount in cost.items()):
            return False
        for r, amount in cost.items():
            pool[r] -= amount
            self.sim.council.net_production[r] = self.sim.council.net_production.get(r, 0) - amount
        return True

    def _apply_channel_node(self, cid, ch, node, turn, note):
        mech = ch['mechanic']
        polity_holder = self._holder(node)
        pol_mult = self._channel_policy_mult(cid, polity_holder) if polity_holder is not None else 1.0
        if pol_mult <= 0:
            note('society_channel', node, 'Канал заблокирован политикой власти', channel=cid, node=node,
                 mechanic=mech, applied=0, factor=0.0, reason='policy')
            return
        sh = self.shares[node]
        barrier_f = max(0.0, 1.0 - ch['resistance']['barrier'] * self.barrier.get(node, 0.0))

        if mech == 'diffusion':
            src_group = ch['source_group']
            if src_group is None:
                return
            nb = self._neighbors_within(node, max(1, ch['range']))
            presence = sum(self.shares[n].get(src_group, 0) for n in nb) / (len(nb) * 1_000_000.0)
            dist = sum(self.cultural_distance(src_group, g) * (sh.get(g, 0) / 1_000_000.0)
                       for g in self.groups if g != src_group)
            factor = max(0.0, 1.0 - ch['resistance']['cultural'] * dist) * barrier_f * pol_mult
            rate_ppm = int(round(ch['rate'] * presence * factor * 1_000_000))
            moved = move_share(sh, rate_ppm, src_group) if rate_ppm > 0 else 0
            if moved or turn % 5 == 0:
                note('society_channel', node, 'Добровольная диффузия группы по каналу контакта', channel=cid,
                     node=node, mechanic=mech, group=src_group, moved_ppm=moved, presence=round(presence, 6),
                     factor=round(factor, 4), pressure=self.pressure[node])
            return

        if mech == 'assimilation':
            tg = ch['target_group']
            other_w = sum(sh.get(g, 0) for g in self.groups if g != tg)
            if other_w == 0:
                return
            dist = sum(self.cultural_distance(tg, g) * (sh.get(g, 0) / 1_000_000.0)
                       for g in self.groups if g != tg) / max(1.0, other_w / 1_000_000.0)
            press_f = 1.0 / (1.0 + ch['resistance']['pressure'] * self.pressure[node])
            cult_f = max(0.0, 1.0 - ch['resistance']['cultural'] * dist)
            factor = press_f * cult_f * barrier_f * pol_mult
            want_ppm = int(round(ch['rate'] * factor * 1_000_000))
            moved = move_share(sh, want_ppm, tg) if want_ppm > 0 else 0
            self.pressure[node] = round(self.pressure[node] + ch['pressure_gain'], 4)
            # Принудительная ассимиляция снижает доверие остальных групп к власти
            for g in self.groups:
                if g != tg:
                    self.att_shift[node][g] = clamp(self.att_shift[node][g] - ch['trust_loss'])
            note('society_channel', node, 'Принудительная ассимиляция с сопротивлением среды', channel=cid,
                 node=node, mechanic=mech, group=tg, moved_ppm=moved, factor=round(factor, 4),
                 pressure=self.pressure[node], pressure_factor=round(press_f, 4))
            return

        # attitude: канал пропаганды/обучения доверию власти или целевой группе
        target_groups = [ch['target_group']] if ch['target_group'] else self.groups
        att_factor = barrier_f * pol_mult / (1.0 + ch['resistance']['pressure'] * self.pressure[node])
        att_shift_applied = round(ch['rate'] * att_factor, 4)
        for g in target_groups:
            self.att_shift[node][g] = clamp(self.att_shift[node][g] + att_shift_applied)
        note('society_channel', node, 'Канал влияния на отношение групп к власти', channel=cid, node=node,
             mechanic=mech, groups=target_groups, att_delta=att_shift_applied, factor=round(att_factor, 4))

    def _native_desertion(self, note):
        sim = self.sim
        units = sim.units
        forms_meta = sim.scenario.get('formations', {})
        for key in sorted(units.units):
            form = units.forms[key]
            headcount = sum((form.troops or {}).values())
            if headcount <= 0 or form.node not in self.shares:
                continue
            home_node = forms_meta.get(key, {}).get('node', form.node)
            if home_node not in self.shares:
                home_node = form.node
            local = self.native_support(home_node, form.owner)
            if local >= self.des_cfg['support_below']:
                continue
            number = min(headcount, max(1, (headcount * self.des_cfg['percent'] * 100 + 9999) // 10000))
            people, change = units.contacts.lose_people(key, number, desertion=True)
            unit, fobj = units.units[key], units.forms[key]
            note('unit_desertion', key, 'Дезертирство уроженцев регионов с недоверием групп к власти',
                 reason='society_groups', support=int(round(local)), node=fobj.node, owner=fobj.owner,
                 lost=change, troop_losses=people, branch_losses=units.troops.by_branch(people),
                 headcount=sum(fobj.troops.values()), combat=fobj.combat, readiness=unit.readiness)
            if not fobj.troops:
                units.stop(unit)
                units.battles.cancel(key)
                units.marches.pop(key, None)

    # --- Снимок, восстановление, видимость ---

    def _state_dict(self):
        return {
            'shares': {n: {g: self.shares[n][g] for g in self.groups} for n in sorted(self.shares)},
            'att_shift': {n: {g: round(self.att_shift[n][g], 4) for g in self.groups} for n in sorted(self.att_shift)},
            'pressure': {n: round(self.pressure[n], 4) for n in sorted(self.pressure)},
            'policies': {p: dict(sorted(row.items())) for p, row in sorted(self.active_pol.items())},
            'reputation': {p: round(v, 4) for p, v in sorted(self.reputation.items())},
        }

    def _set_state(self, state):
        self.shares = {n: dict(r) for n, r in state['shares'].items()}
        self.att_shift = {n: dict(r) for n, r in state['att_shift'].items()}
        self.pressure = dict(state['pressure'])
        self.active_pol = {p: dict(r) for p, r in state['policies'].items()}
        self.reputation = dict(state['reputation'])

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {
            'shares', 'att_shift', 'pressure', 'policies', 'reputation',
        }, 'Некорректный снимок society')
        last = None
        for record in journal:
            rows = [e['snapshot'] for e in record['entries'] if e['kind'] == 'society_state']
            require(len(rows) == 1, 'Должен быть один society_state за завершённый ход')
            self._check_state(rows[0])
            last = rows[0]
            require(record['state'].get('society') == last, 'Снимок society в итоге хода расходится с society_state')
        for e in planning:
            if e['kind'] == 'society_state':
                self._check_state(e['snapshot'])
                last = e['snapshot']
        if last is None:
            last = self._state_dict()
        require(state == last, 'Корневой снимок society расходится с журналом')
        self._set_state(last)

    def _check_state(self, s):
        group_set = set(self.groups)
        require(set(s['shares']) == set(self.sim.nodes), 'Список узлов shares изменился')
        for n, row in s['shares'].items():
            require(set(row) == group_set and all(integer(v) for v in row.values())
                    and sum(row.values()) == 1_000_000, f'Доли групп {n} не суммируются в 1 000 000')
        for n, row in s['att_shift'].items():
            require(set(row) == group_set and all(-100 <= v <= 100 for v in row.values()),
                    'Неверный сдвиг отношения группы')
        for p, row in s['policies'].items():
            require(row['kind'] in self.templates and integer(row['paid_turns']) and type(row['funded']) is bool,
                    'Неверная активная политика в society_state')

    def visible(self, actor):
        result = {}
        for node in sorted(self.shares):
            holder = self._holder(node)
            owner = self.sim.map['places'][node].get('owner') if self.sim.map else holder
            if actor not in (holder, owner):
                continue
            result[node] = {
                'shares': {g: round(self.shares[node][g] / 1_000_000.0, 4) for g in self.groups},
                'attitude_to_holder': {g: self.attitude_to(node, g, holder) for g in self.groups} if holder else {},
                'pressure': round(self.pressure[node], 4),
            }
        if actor in self.active_pol:
            result['_policy'] = dict(self.active_pol[actor])
            result['_reputation'] = round(self.reputation.get(actor, 50.0), 4)
        return result
