"""Встроенное управление кампанией по целям войны и доставленным донесениям, без внешнего API."""

from collections import deque
import json

from world_simulation.strategy.plans import PlanError, Reply, decision_template, parse_plan, MAX_STAGES
from world_simulation.core.model import integer, require


def goal_node_ids(goal):
    if goal.get('node') is not None:
        return [goal['node']]
    if goal.get('settlement') is not None:
        return [goal['settlement']]
    return list(goal.get('nodes', []))


def bfs_distances(graph, start, blocked):
    distances = {start: 0}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for neighbor in sorted(graph.get(node, ())):
            if neighbor not in distances and (neighbor not in blocked or neighbor == start):
                distances[neighbor] = distances[node] + 1
                queue.append(neighbor)
    return distances


def next_step_toward(graph, start, target):
    if start == target:
        return None
    parent = {start: None}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for neighbor in sorted(graph.get(node, ())):
            if neighbor not in parent:
                parent[neighbor] = node
                if neighbor == target:
                    current = target
                    while parent[current] != start:
                        current = parent[current]
                    return current
                queue.append(neighbor)
    return None


def make_graph(edges):
    graph = {}
    for left, right in edges:
        graph.setdefault(left, set()).add(right)
        graph.setdefault(right, set()).add(left)
    return graph



CAMPAIGN_DEFAULTS = {
    'assault_ratio': 1.25, 'siege_ratio': 0.7, 'bypass_ratio': 0.5, 'uncertainty_weight': 0.4,
    'reserve_hops': 1, 'reserve_weight': 0.5, 'front_per_unit': 1.0, 'fort_factor': 0.03,
    'unknown_enemy_mid': 25.0, 'unknown_enemy_high_mult': 1.8,
    'pre_supply': True, 'pre_supply_factor': 4.0, 'escort_convoys': True,
    'split_min_head': 40, 'merge_max_head': 14, 'fortify': True, 'max_steps': 6,
    'context_units': 12, 'context_intel': 12, 'context_edges': 36, 'rest_fatigue': 60, 'return_supply_factor': 3.0, 'covert_ops': False,
}
CAMPAIGN_KEYS = set(CAMPAIGN_DEFAULTS) | {'negotiation'}
NEGO_KEYS = {
    'template', 'propose_action', 'sign_action', 'reject_action', 'counter_action',
    'amount_field', 'amount_min', 'amount_max', 'base_amount', 'leverage_factor',
    'money_flow', 'initiator', 'term_kind', 'min_interval', 'weights', 'thresholds',
}
DIPLOMACY_CATEGORIES = {
    'propose_accord', 'sign_accord', 'reject_accord', 'leave_accord', 'offer_service',
    'accept_service', 'decline_service', 'end_service', 'join_coalition', 'leave_coalition',
    'declare_war', 'treaty', 'request', 'ultimatum', 'diplomacy',
}
DONE_STATUS_OPS = {
    'defend', 'deploy_park', 'use_park', 'merge', 'split', 'besiege', 'prepare_siege',
    'action', 'hold', 'repair_fort', 'build_fort', 'restore_settlement', 'pursue', 'escort',
}
CONFLICT_OPS = ('attack', 'besiege', 'prepare_siege')


def _num(value):
    return type(value) in (int, float)


def _json_clone(obj):
    return json.loads(json.dumps(obj, ensure_ascii=False))


def validate_campaign_rules(data, scenario):
    """Чистая проверка блока сценария campaign. Возвращает нормализованный словарь правил."""
    require(isinstance(data, dict) and set(data) <= CAMPAIGN_KEYS, 'campaign: неизвестные поля блока')
    cfg = {**CAMPAIGN_DEFAULTS, **data}
    for k in ('assault_ratio', 'siege_ratio', 'bypass_ratio', 'uncertainty_weight', 'front_per_unit',
              'fort_factor', 'pre_supply_factor', 'reserve_weight', 'unknown_enemy_high_mult', 'rest_fatigue', 'return_supply_factor'):
        require(_num(cfg[k]) and cfg[k] >= 0 and round(cfg[k], 4) == cfg[k], f'campaign.{k}: неотрицательное число')
    require(cfg['assault_ratio'] > 0 and cfg['front_per_unit'] > 0 and cfg['unknown_enemy_high_mult'] >= 1,
            'campaign: assault_ratio/front_per_unit > 0, unknown_enemy_high_mult >= 1')
    require(_num(cfg['unknown_enemy_mid']) and cfg['unknown_enemy_mid'] >= 1, 'campaign.unknown_enemy_mid: >= 1')
    require(integer(cfg['reserve_hops']), 'campaign.reserve_hops: целое >= 0')
    require(integer(cfg['split_min_head'], 1) and integer(cfg['merge_max_head'], 1), 'campaign: пределы численности')
    require(all(integer(cfg[k], 1) for k in ('context_units', 'context_intel', 'context_edges')),
            'campaign.context_*: целые >= 1')
    require(integer(cfg['max_steps'], 1) and cfg['max_steps'] <= MAX_STAGES, f'campaign.max_steps: 1..{MAX_STAGES}')
    for k in ('pre_supply', 'escort_convoys', 'fortify', 'covert_ops'):
        require(type(cfg[k]) is bool, f'campaign.{k}: булево')

    neg = cfg.get('negotiation')
    if neg is not None:
        require(isinstance(neg, dict) and set(neg) <= NEGO_KEYS and 'template' in neg,
                'campaign.negotiation: неверные или отсутствующие поля')
        templates = dict(scenario.get('diplomatic_templates') or {})
        templates.update((scenario.get('diplomacy') or {}).get('templates') or {})
        require(neg['template'] in templates, 'campaign.negotiation.template: шаблон из diplomatic_templates')
        tfields = templates[neg['template']].get('fields', {})
        actor_actions = [a for row in (scenario.get('actors') or {}).values() for a in row.get('actions', [])]
        by_id = {}
        for a in actor_actions:
            by_id.setdefault(a.get('id'), []).append(a)
        for k in ('propose_action', 'sign_action', 'reject_action', 'counter_action'):
            if neg.get(k) is not None:
                require(isinstance(neg[k], str) and neg[k] in by_id
                        and all(a.get('kind') == 'diplomacy' for a in by_id[neg[k]]),
                        f'campaign.negotiation.{k}: нужно действие kind diplomacy в actors')
        af = neg.get('amount_field', 'payment_amount')
        require(isinstance(af, str) and af in tfields and tfields[af].get('type') in ('int', 'num'),
                'campaign.negotiation.amount_field: поле шаблона типа int/num')
        spec = tfields[af]
        amin = neg.get('amount_min', max(1, spec.get('min', 1)))
        amax = neg.get('amount_max', spec.get('max', 100))
        require(_num(amin) and _num(amax) and 1 <= amin <= amax and amax <= spec.get('max', amax),
                'campaign.negotiation.amount_min/max: 1 <= min <= max в пределах поля шаблона')
        base = neg.get('base_amount', (amin + amax) / 2)
        require(_num(base) and amin <= base <= amax, 'campaign.negotiation.base_amount: в пределах min..max')
        require(_num(neg.get('leverage_factor', 0.5)) and neg.get('leverage_factor', 0.5) >= 0,
                'campaign.negotiation.leverage_factor: >= 0')
        require(neg.get('money_flow', 'opponent_pays') in ('opponent_pays', 'self_pays'),
                'campaign.negotiation.money_flow: opponent_pays или self_pays')
        require(neg.get('initiator') is None or isinstance(neg.get('initiator'), str),
                'campaign.negotiation.initiator: строка или null')
        require(neg.get('term_kind') is None or isinstance(neg.get('term_kind'), str),
                'campaign.negotiation.term_kind: строка или null')
        require(integer(neg.get('min_interval', 6), 1), 'campaign.negotiation.min_interval: целое >= 1')
        weights = neg.get('weights', {})
        require(isinstance(weights, dict)
                and set(weights) <= {'node_value', 'control_value', 'money_value', 'zone_penalty', 'kind_bonus'},
                'campaign.negotiation.weights: неверные ключи весов')
        for wk, wv in weights.items():
            if wk != 'kind_bonus':
                require(_num(wv) and wv >= 0, f'campaign.negotiation.weights.{wk}: число >= 0')
            else:
                require(isinstance(wv, dict) and all(isinstance(k, str) and _num(v) for k, v in wv.items()),
                        'campaign.negotiation.weights.kind_bonus: словарь чисел')
        clean_neg = {
            'template': neg['template'], 'amount_field': af,
            'amount_min': amin, 'amount_max': amax, 'base_amount': base,
            'leverage_factor': float(neg.get('leverage_factor', 0.5)),
            'money_flow': neg.get('money_flow', 'opponent_pays'),
            'min_interval': neg.get('min_interval', 6),
            **{k: neg[k] for k in ('propose_action', 'sign_action', 'reject_action', 'counter_action',
                                   'initiator', 'term_kind') if neg.get(k) is not None},
        }
        if weights:
            clean_neg['weights'] = _json_clone(weights)
        thresholds = neg.get('thresholds')
        if thresholds is not None:
            require(isinstance(thresholds, dict) and all(
                isinstance(k, str) and _num(v) for k, v in thresholds.items()),
                'campaign.negotiation.thresholds: словарь чисел по акторам')
            clean_neg['thresholds'] = {k: float(v) for k, v in sorted(thresholds.items())}
        cfg['negotiation'] = clean_neg
    else:
        cfg.pop('negotiation', None)
    return cfg


def stage_budget_category(op, args, actions_view):
    """Точное зеркало core.command.stage_category для учёта бюджета 13.1 в планировщике."""
    if op == 'action':
        kind = (actions_view.get(args.get('action')) or {}).get('kind', '')
        if kind in DIPLOMACY_CATEGORIES:
            return 'diplomacy'
        if kind in ('issue_group_order', 'group_order'):
            return 'military'
        return 'economy' if kind == 'produce' else 'military'
    if op in ('grant', 'decline'):
        return 'diplomacy'
    if op in ('offer', 'survey'):
        return 'military'
    return 'general' if op == 'wait' else 'military'


class PlanBudget:
    """Проверка OrderBudget (13.1) для этапов одного владельца в текущем ходу."""

    def __init__(self, rules):
        self.rules = rules
        self.assigned = False
        self.used = {}

    def can_fit(self, category):
        if not self.rules:
            return not self.assigned
        limits = self.rules.get('categories', {})
        limit = self.rules.get('limit')
        cost = self.rules.get('costs', {}).get(category, 1)
        if limit is not None and sum(self.used.values()) + cost > limit:
            return False
        if category in limits and self.used.get(category, 0) + cost > limits[category]:
            return False
        return True

    def commit(self, category):
        self.assigned = True
        if self.rules:
            cost = self.rules.get('costs', {}).get(category, 1)
            self.used[category] = self.used.get(category, 0) + cost


def next_step_excluding(graph, start, target, avoid):
    """Следующий узел к target по графу, не заходя в avoid (кроме start)."""
    blocked = set(avoid) - {start}
    dist = bfs_distances(graph, target, blocked)
    if start not in dist:
        return None
    for n in sorted(graph.get(start, ())):
        if n not in blocked and dist.get(n) == dist[start] - 1:
            return n
    return None



class CampaignAgent:
    """Детерминированный контроллер кампании: оперативный план, оценка сил, осады, снабжение и переговоры."""

    def decide(self, context):
        view = json.loads(context.json)
        if 'campaign' in view:
            return self._decide_multi(context, view)
        return self._decide_legacy(context, view)

# --- Многошаговый оперативный контроллер (блок сценария campaign) ---

    @staticmethod
    def _unit_eff(u):
        head = u.get('headcount', u.get('capacity', 0)) or 0
        combat = max(0.1, u.get('combat', 1.0) or 1.0)
        eff_r = u.get('effective_readiness', u.get('readiness', combat))
        readiness_ratio = max(0.1, min(1.3, (eff_r if eff_r is not None else combat) / combat))
        if 'effective_readiness' in u:
            fatigue_mult = 1.0
        else:
            fatigue = min(100.0, max(0.0, u.get('fatigue', 0) or 0))
            fatigue_mult = max(0.3, 1.0 - fatigue / 100.0)
        morale = u.get('morale')
        morale_mult = 1.0 if morale is None else max(0.3, min(1.3, morale / 60.0))
        return head * readiness_ratio * fatigue_mult * morale_mult

    @staticmethod
    def _peace_score(params, actor, nego):
        w = {'node_value': 12.0, 'control_value': 4.0, 'money_value': 0.5, 'zone_penalty': 10.0}
        w.update(nego.get('weights') or {})
        flow = nego['money_flow']
        score = 0.0
        node_owners = nego.get('node_owners') or {}
        for nf, tof in (('transfer_nodes', 'new_owner'), ('owner_nodes', 'owner_to')):
            if nf in params:
                to_owner = params.get(tof)
                for n in params.get(nf) or []:
                    cur = node_owners.get(n)
                    if cur == actor and to_owner != actor:
                        score -= w['node_value']
                    elif to_owner == actor and cur != actor:
                        score += w['node_value']
        if 'control_nodes' in params:
            target = params.get('control_to')
            for n in params.get('control_nodes') or []:
                if node_owners.get(n) == actor and target != actor:
                    score -= w['control_value']
                elif target == actor:
                    score += w['control_value']
        if params.get('zone_nodes'):
            rs = params.get('restricted_side')
            if rs == actor:
                score -= w['zone_penalty']
            elif rs:
                score += w['zone_penalty']
        amt = params.get(nego['amount_field'], 0) or 0
        pf, pt = params.get('payment_from'), params.get('payment_to')
        if pf in (actor,) or pt in (actor,):
            if pt == actor and pf != actor:
                score += amt * w['money_value']
            elif pf == actor and pt != actor:
                score -= amt * w['money_value']
        elif flow == 'opponent_pays':
            score += amt * w['money_value']
        else:
            score -= amt * w['money_value']
        kb = w.get('kind_bonus', {'white_peace': 6.0})
        if 'term_kind' in params:
            score += kb.get(params['term_kind'], 0.0)
        return round(score, 3)

    def _diplomacy_candidates(self, view, context, cfg):
        nego = cfg.get('negotiation')
        if nego is None or view.get('diplomacy') is None:
            return []
        actor = view['actor']
        nego_full = dict(nego)
        nego_full['node_owners'] = view['campaign']['node_owners']
        talks = view['diplomacy'].get('talks', [])
        tpl = nego['template']
        actions = view.get('actions', {})
        limits_now = view.get('action_limits_now', {})
        ops = view.get('operations', {})
        turn = context.turn

        wars = view.get('wars', {})
        active_war_keys = [wk for wk, w in wars.items() if w.get('status') == 'war' and actor in w.get('parties', ())]
        wk_own = active_war_keys[0] if active_war_keys else next(iter(wars), None)
        wd_rows = view.get('war_dynamics', {}).get('wars', {})
        wd_row = wd_rows.get(wk_own, {}) if wk_own else {}
        leverage = wd_row.get('leverage', 0.0) or 0.0
        demands = wd_row.get('demands') or []
        threshold = float(wd_row.get('accept_min_score', 0.0)) + float((nego.get('thresholds') or {}).get(actor, 0.0))

        wc_row = (view.get('war_cost') or {}).get(wk_own, {}) if wk_own else {}
        if wc_row and wc_row.get('threshold', 0) > 0 and wc_row.get('own', 0) > 0:
            threshold -= min(25.0, wc_row['own'] / max(1.0, wc_row['threshold']) * 5.0)
        ws_rows = view.get('war_support') or {}
        if any(isinstance(r, dict) and r.get('support', 100) <= r.get('peace_support', 0) for r in ws_rows.values()):
            threshold -= 10.0
        own_units = [u for u in (view.get('units') or {}).values() if u.get('owner', actor) == actor]
        if own_units:
            sup_ratio = sum(min(1.0, (u.get('reserve', 0) or 0) / max(1.0, (u.get('upkeep', 1) or 1) * 3))
                            for u in own_units) / len(own_units)
            threshold -= (1.0 - sup_ratio) * 12.0

        amount_field = nego['amount_field']
        amin = max(1, int(nego['amount_min']))
        amax = int(nego['amount_max'])
        action_amts = [int(actions[a]['amount']) for a in (nego.get('propose_action'), nego.get('counter_action'))
                       if a and a in actions and actions[a].get('amount') is not None]
        if action_amts:
            amax = min(amax, min(action_amts))
        if amax < amin:
            return []

        incoming = [t for t in talks if t['template'] == tpl and t.get('status') == 'pending'
                    and actor in t.get('parties', []) and t.get('proposer') != actor]
        if incoming:
            incoming.sort(key=lambda t: (t['offered_turn'], t['uid']))
            t = incoming[-1]
            params = t['params']
            score = self._peace_score(params, actor, nego_full)
            sign_aid = nego.get('sign_action')
            if (score >= threshold - 1e-9 and sign_aid and sign_aid in actions and 'action' in ops
                    and limits_now.get(sign_aid) is None):
                return [{'op': 'action', 'args': {'action': sign_aid},
                         'reason': f'выгодный мир: оценка {score} при пороге {round(threshold, 2)}',
                         'objective': 'подписать мирное соглашение'}]
            cnt_aid = nego.get('counter_action')
            if cnt_aid and cnt_aid in actions and 'offer' in ops and limits_now.get(cnt_aid) is None:
                cur_amt = params.get(amount_field, amin)
                best_amt, best_dist = None, None
                for cand_amt in range(amin, amax + 1):
                    trial = dict(params)
                    trial[amount_field] = cand_amt
                    s2 = self._peace_score(trial, actor, nego_full)
                    if s2 >= threshold - 1e-9:
                        d = abs(cand_amt - cur_amt)
                        if best_dist is None or d < best_dist:
                            best_dist, best_amt = d, cand_amt
                if best_amt is not None and best_amt != cur_amt:
                    return [{'op': 'offer', 'args': {'action': cnt_aid, 'amount': int(best_amt)},
                             'reason': f'встречные условия мира: контрсумма {best_amt} при исходной оценке {score}',
                             'objective': 'предложить приемлемый контрвариант мира'}]
            rej_aid = nego.get('reject_action')
            if rej_aid and rej_aid in actions and 'action' in ops and limits_now.get(rej_aid) is None:
                return [{'op': 'action', 'args': {'action': rej_aid},
                         'reason': f'отклонить невыгодные условия мира: оценка {score} ниже порога {round(threshold, 2)}',
                         'objective': 'отклонить неприемлемый мир и продолжить войну'}]
            return []

        initiator = nego.get('initiator')
        if initiator is not None and initiator != actor:
            return []
        if not active_war_keys:
            return []
        if any(t['template'] == tpl and t.get('status') in ('pending', 'active') for t in talks):
            return []
        term_kind = nego.get('term_kind')
        if term_kind and demands and term_kind not in demands:
            return []
        own_last_offers = [t['offered_turn'] for t in talks
                           if t.get('proposer') == actor and t['template'] == tpl and t.get('offered_turn') is not None]
        if own_last_offers and turn - max(own_last_offers) < nego.get('min_interval', 6):
            return []
        prop_aid = nego.get('propose_action')
        if not prop_aid or prop_aid not in actions or 'offer' not in ops or limits_now.get(prop_aid) is not None:
            return []
        base = nego['base_amount']
        lf = nego.get('leverage_factor', 0.5)
        if nego['money_flow'] == 'opponent_pays':
            amt = base + lf * max(0.0, leverage)
        else:
            amt = base - lf * max(0.0, leverage)
        amt_int = max(amin, min(amax, int(round(amt))))
        return [{'op': 'offer', 'args': {'action': prop_aid, 'amount': amt_int},
                 'reason': f'мирные требования по позиции leverage {round(leverage, 1)}: сумма {amt_int}',
                 'objective': 'предложить свои условия мира'}]

    def _decide_multi(self, context, view):
        actor = context.actor
        cfg = {**CAMPAIGN_DEFAULTS, **view['campaign']['config']}
        operations = view.get('operations', {})
        units = view.get('units', {})
        wars = view.get('wars', {})
        map_edges = view.get('map_edges', {})
        closed_pairs = {frozenset(map_edges[n]) for n in view.get('closed_edges', []) if n in map_edges}

        goal_nodes = []
        achieved_wars = set()
        for war_key, war in sorted(wars.items()):
            for _, goal in sorted(war.get('goals', {}).items()):
                if goal.get('side') != actor:
                    continue
                if goal.get('status') == 'achieved':
                    achieved_wars.add(war_key)
                else:
                    goal_nodes.extend(goal_node_ids(goal))
        goal_nodes = sorted(set(goal_nodes))
        help_nodes = sorted({u['node'] for _, u in units.items()
                            if u.get('withdrawal') or u.get('supply_crisis') or u.get('morale_crisis')})

        previous = view.get('previous') or {}
        proposal_prev = previous.get('proposal') or {}
        statuses_prev = previous.get('status') or {}
        failed_targets = {(s['args'].get('unit'), s['args'].get('node'))
                          for s in proposal_prev.get('steps', [])
                          if statuses_prev.get(s['id']) == 'failed' and s['op'] in ('attack', 'besiege')}
        failed_moves = set()
        if context.turn - (previous.get('turn', 0) if isinstance(previous, dict) else 0) <= 2:
            failed_moves = {(s['args'].get('unit'), s['args'].get('node'))
                            for s in proposal_prev.get('steps', [])
                            if statuses_prev.get(s['id']) == 'failed' and s['op'] == 'move'}
        last_unit, last_op = None, None
        if proposal_prev.get('steps'):
            ls = proposal_prev['steps'][-1]
            last_unit, last_op = ls['args'].get('unit'), ls['op']

        def unit_rank(key):
            return (key == last_unit, key)

        graph_full = make_graph(map_edges.values())
        route_edge_lists = [list(pair) for pair in map_edges.values()]
        raw = []

        def add(op, args, reason, objective, link_done=False):
            raw.append({'op': op, 'args': args, 'reason': reason, 'objective': objective, 'link_done': link_done})

        for aid, a in sorted(view.get('actions', {}).items()):
            kind = a.get('kind')
            if kind in ('offer_service', 'accept_service') and 'action' in operations and view.get('action_limits_now', {}).get(aid) is None:
                add('action', {'action': aid}, f'оформление договора службы или подчинения {a.get("resource", aid)}',
                    'заключить действующий контракт обязательств')
            elif cfg.get('covert_ops') and kind == 'covert' and 'action' in operations and view.get('action_limits_now', {}).get(aid) is None:
                add('action', {'action': aid}, f'тайная операция агентуры {a.get("resource", aid)}',
                    'выполнить скрытую операцию доступного агента')

        prev_turn = previous.get('turn', 0) if isinstance(previous, dict) else 0
        prev_steps = proposal_prev.get('steps', [])
        recent_split_units = {s['args'].get('unit') for s in prev_steps if s['op'] == 'split'
                              and context.turn - prev_turn < 6}

        for key, unit in sorted(units.items()):
            besiegers = unit.get('besiegers') or []
            if ('surrender' in operations and unit.get('target') is None
                    and unit.get('morale_crisis') and unit['node'] in (view.get('settlements') or {})
                    and len(besiegers) == 1
                    and (unit.get('readiness', 0) <= 0 or unit.get('missed_streak', 0) >= 2)):
                add('surrender', {'unit': key, 'opponent': besiegers[0]},
                    'капитуляция гарнизона при кризисе морали в осаждённом поселении', 'сохранить жизни гарнизона')
                continue
            withdrawal = unit.get('withdrawal')
            if (withdrawal and withdrawal.get('exits') and unit.get('target') is None and 'retreat' in operations):
                add('retreat', {'unit': key, 'node': withdrawal['exits'][0]},
                    'выход отряда из окружения до разгрома', 'сохранить боеспособный отряд')
            if ('hold' in operations and unit.get('target') is None
                    and (unit.get('supply_crisis') or unit.get('morale_crisis') or 'pocket' in unit)):
                add('hold', {'unit': key}, 'удержание позиции при кризисе снабжения или окружения', 'переждать кризис на месте')
            if ('rest' in operations and unit.get('target') is None
                    and not unit.get('supply_crisis') and not unit.get('morale_crisis')
                    and (unit.get('fatigue', 0) or 0) >= cfg['rest_fatigue']
                    and unit.get('reserve', 0) >= unit.get('upkeep', 1) and not unit.get('siege_blockading')):
                add('rest', {'unit': key},
                    f'отдых при усталости {unit.get("fatigue")} для восстановления боеспособности', 'снизить усталость отряда')

        supply_nodes_set = set(view['campaign'].get('supply_nodes') or ())
        if ('move' in operations and supply_nodes_set and cfg.get('return_supply_factor', 3.0) > 0):
            g_ret = make_graph([pair for pair in map_edges.values()
                                if frozenset(pair) not in closed_pairs])
            for key in sorted(units, key=unit_rank):
                unit = units[key]
                upkeep_u = max(1, unit.get('upkeep', 1))
                if (unit.get('reserve', 0) < cfg.get('return_supply_factor', 3.0) * upkeep_u
                        and unit.get('reserve', 0) >= upkeep_u
                        and unit['node'] not in supply_nodes_set and unit.get('target') is None
                        and unit.get('speed', 0) > 0 and not unit.get('siege_blockading')):
                    dmap = bfs_distances(g_ret, unit['node'], set())
                    near_depots = sorted(supply_nodes_set, key=lambda dn: (dmap.get(dn, 999), dn))
                    for dn in near_depots[:3]:
                        hop = next_step_toward(g_ret, unit['node'], dn)
                        if hop is not None and hop != unit['node'] and hop not in (unit.get('restricted_entry') or ()):
                            add('move', {'unit': key, 'node': hop},
                                f'низкий запас {unit.get("reserve")} — возврат к снабжению через {hop} к депо {dn}',
                                'подойти к передовому депо для пополнения запасов')
                            break

        threshold_mult = cfg['pre_supply_factor'] if cfg['pre_supply'] else 2.0
        if 'resupply' in operations:
            for key in sorted(units, key=unit_rank):
                unit = units[key]
                depots = unit.get('field_issue_per_turn') or {}
                if (unit.get('reserve', 0) < threshold_mult * unit.get('upkeep', 1) and depots and unit.get('target') is None
                        and not unit.get('siege_blockading') and 'assault' not in unit):
                    depot = sorted(depots)[0]
                    add('resupply', {'unit': key, 'depot': depot},
                        f'опережающее пополнение запасов отряда до порога {round(threshold_mult, 1)} ходов содержания',
                        'запасти снабжение перед наступлением или осадой')

        nego_cands = self._diplomacy_candidates(view, context, cfg)

        legacy_accord_cands = []
        ws_view = view.get('war_support', {})
        tired_wars = {wk for wk, row in ws_view.items() if row.get('support', 100) <= row.get('peace_support', 0)}
        costly_wars = {wk for wk, row in (view.get('war_cost') or {}).items()
                       if row.get('own', 0) >= row.get('threshold', float('inf'))}
        for accord_key, terms in sorted(view.get('diplomatic_accords', {}).items()):
            war_key = terms.get('peace') or terms.get('truce')
            if war_key not in achieved_wars and war_key not in costly_wars and war_key not in tired_wars:
                continue
            if wars.get(war_key, {}).get('status') != 'war':
                continue
            for aid, action in sorted(view.get('actions', {}).items()):
                if (action.get('kind') in ('propose_accord', 'sign_accord') and action.get('resource') == accord_key
                        and view.get('action_limits_now', {}).get(aid) is None and 'action' in operations):
                    legacy_accord_cands.append({'op': 'action', 'args': {'action': aid},
                                                'reason': f'усталость или цена войны {war_key} — переговоры по соглашению',
                                                'objective': 'заключить мирное соглашение'})
                    break

        for key in sorted(units, key=unit_rank):
            unit = units[key]
            if ('pursue' in operations and unit.get('pursuit_targets') and unit.get('target') is None
                    and unit.get('readiness', 0) > 0):
                pnode = sorted(unit['pursuit_targets'])[0]
                add('pursue', {'unit': key, 'node': pnode, 'opponent': unit['pursuit_targets'][pnode][0]},
                    f'преследование отступающего противника у {pnode}', 'дожать отходящие силы врага')
            if ('prepare_siege' in operations and 'prepare_siege' in unit.get('siege_orders', ())
                    and unit.get('siege_target') and unit.get('target') is None):
                st = unit['siege_target']
                add('prepare_siege', {'unit': key, 'node': st},
                    f'подготовка осадных работ против {st} до штурма', 'снизить сопротивление укреплённого узла')
            if 'park_orders' in unit and unit.get('target') is None:
                po = unit['park_orders']
                pt = unit.get('park_targets', {})
                if 'use_park' in po and pt.get('use_park'):
                    add('use_park', {'unit': key, 'node': pt['use_park'][0]},
                        'применение развёрнутого осадного парка по узлу', 'обстрел и подавление обороны')
                elif 'deploy_park' in po and pt.get('deploy_park'):
                    add('deploy_park', {'unit': key, 'node': pt['deploy_park'][0]},
                        'развёртывание осадного парка для усиления осады', 'подготовить осадную артиллерию')
            if cfg['fortify'] and unit.get('target') is None:
                for fo in sorted(unit.get('fort_orders', ())):
                    if fo in ('repair_fort', 'build_fort') and fo in operations and unit['node'] in (view.get('fortifications') or {}):
                        add(fo, {'unit': key, 'node': unit['node']},
                            'фортификационные работы для укрепления позиции', 'усилить оборону своего узла')
                        break
            for so in sorted(unit.get('settlement_orders', ())):
                if so in operations and unit.get('target') is None and unit['node'] in (view.get('settlements') or {}):
                    add(so, {'unit': key, 'node': unit['node']},
                        'восстановление поселения после боёв или блокады', 'восстановить поселение')
                    break

        intel = view['campaign'].get('intel', {})
        planned_off_units = {c['args'].get('unit') for c in raw if c['op'] in CONFLICT_OPS}
        ws_offense_min = {wk: row.get('offense_min', 0) for wk, row in ws_view.items() if isinstance(row, dict)}

        for key in sorted(units, key=unit_rank):
            unit = units[key]
            targets = unit.get('conflict_targets') or {}
            if (not targets or unit.get('target') is not None or unit.get('readiness', 0) <= 0
                    or unit.get('morale_state') == 'broken' or 'assault' in unit
                    or unit.get('reserve', 0) < unit.get('upkeep', 1)
                    or (unit.get('sick', 0) or 0) > (unit.get('headcount', 0) or 0)
                    or (unit.get('disease_risk', 0) or 0) >= 0.12):
                continue
            pool = {n: s for n, s in targets.items() if (key, n) not in failed_targets and n != unit['node']}
            pool = {n: [opp for opp in sides if not any(
                war_key in ws_view and ws_view[war_key].get('support', 100) < ws_offense_min.get(war_key, 0)
                for war_key, wrow in wars.items()
                if unit.get('owner', actor) in wrow.get('parties', ()) and opp in wrow.get('parties', ()))]
                for n, sides in pool.items()}
            pool = {n: sides for n, sides in pool.items() if sides}
            if not pool:
                continue
            node = next((g for g in goal_nodes if g in pool), sorted(pool)[0])
            opponent = sorted(pool[node])[0]

            own_eff = self._unit_eff(unit)
            if cfg['reserve_hops'] > 0:
                d_from_unit = bfs_distances(graph_full, unit['node'], set())
                d_from_target = bfs_distances(graph_full, node, set())
                for ok, ou in units.items():
                    if ok == key or ok in planned_off_units:
                        continue
                    if ou.get('owner', actor) != unit.get('owner', actor) or ou.get('readiness', 0) <= 0:
                        continue
                    near = min(d_from_unit.get(ou['node'], 99), d_from_target.get(ou['node'], 99))
                    if near <= cfg['reserve_hops'] and ou.get('target') is None:
                        own_eff += cfg['reserve_weight'] * self._unit_eff(ou)

            irow = intel.get(node) or {}
            sides_est = irow.get('sides') or {}
            hostile_sides = [opp for opp in pool[node] if opp != unit.get('owner', actor)]
            est_side_rows = [sides_est[s] for s in hostile_sides if s in sides_est]
            eff_def = irow.get('defense_bonus', 0) or 0
            if unit.get('siege_prepared'):
                eff_def = max(0.0, eff_def - (irow.get('siege_reduction', 0) or 0))
            fort_mult = 1.0 + eff_def * cfg['fort_factor']
            if est_side_rows:
                e_mid = sum(r['mid'] for r in est_side_rows) * fort_mult
                e_low = sum(r['low'] for r in est_side_rows) * fort_mult
                e_high = sum(r['high'] for r in est_side_rows) * fort_mult
            else:
                e_mid = cfg['unknown_enemy_mid'] * fort_mult
                e_low = e_mid * 0.6
                e_high = e_mid * cfg['unknown_enemy_high_mult']
            width = irow.get('width')
            if width is not None and width > 0:
                own_eff = min(own_eff, width)
            ratio = own_eff / max(1.0, e_mid)
            unc = max(0.0, (e_high - e_low) / max(1.0, e_mid))
            score_ratio = ratio - cfg['uncertainty_weight'] * unc

            can_attack_op = 'attack' in operations and opponent in targets.get(node, ())
            storm_threshold = cfg['assault_ratio'] * (0.8 if unit.get('siege_prepared') else 1.0)
            if can_attack_op and score_ratio >= storm_threshold:
                add('attack', {'unit': key, 'node': node, 'opponent': opponent},
                    f'штурм слабого гарнизона: сила {round(score_ratio, 2)} выше порога {cfg["assault_ratio"]}',
                    f'захватить узел {node}', link_done=True)
            elif ('besiege' in operations and score_ratio >= cfg['bypass_ratio'] and 'assault' not in unit
                    and node in targets and opponent in targets[node]):
                add('besiege', {'unit': key, 'node': node, 'opponent': opponent},
                    f'осада сильного/укреплённого узла при отношении сил {round(score_ratio, 2)}',
                    f'довести осаду {node} до подготовки и сдачи', link_done=True)
            else:
                moved = False
                hold_ground = (unit['node'] in (view.get('settlements') or {})
                               or unit['node'] in (view.get('fortifications') or {}))
                if ('move' in operations and unit.get('speed', 0) > 0 and not unit.get('posted')
                        and not hold_ground and unit.get('reserve', 0) >= 2 * max(1, unit.get('upkeep', 1))):
                    local_graph = make_graph([(l, r) for l, r in route_edge_lists
                                              if frozenset((l, r)) not in closed_pairs])
                    blocked_nodes = set(unit.get('restricted_entry') or ()) | {node}
                    alt_goals = [g for g in goal_nodes if g != node and g not in blocked_nodes]
                    if not alt_goals:
                        alt_goals = sorted({n2 for pair in route_edge_lists for n2 in pair if n2 != unit['node'] and n2 not in blocked_nodes})
                    for alt in sorted(alt_goals):
                        hop = next_step_excluding(local_graph, unit['node'], alt, {node})
                        if hop is not None and hop != unit['node'] and hop not in (unit.get('restricted_entry') or ()):
                            add('move', {'unit': key, 'node': hop},
                                f'обход сильного противника при соотношении сил {round(score_ratio, 2)} через {hop} к {alt}',
                                'обойти сильный узел без лобового штурма')
                            moved = True
                            break
                if not moved:
                    scout_aids = [aid for aid, a in sorted(view.get('actions', {}).items())
                                  if a.get('kind') == 'survey' and 'action' in operations
                                  and view.get('action_limits_now', {}).get(aid) is None]
                    if scout_aids:
                        add('action', {'action': scout_aids[0]},
                            f'разведка перед решением: соотношение сил {round(score_ratio, 2)} недостаточно для штурма',
                            'уточнить силы врага перед манёвром')

        for key in sorted(units, key=unit_rank):
            unit = units[key]
            if (cfg['escort_convoys'] and 'escort' in operations and unit.get('escort_targets')
                    and not unit.get('conflict_targets') and unit.get('target') is None
                    and unit.get('speed', 0) > 0 and not unit.get('escort')):
                ckey = sorted(unit['escort_targets'])[0]
                add('escort', {'unit': key, 'node': ckey},
                    f'охрана снабженческого рейса {ckey} для защиты линии снабжения', 'безопасная доставка припасов')

        for key in sorted(units, key=unit_rank):
            unit = units[key]
            if ('split' in operations and unit.get('split_share') and key not in recent_split_units
                    and not unit.get('conflict_targets') and not unit.get('siege_blockading')
                    and (unit.get('headcount', 0) or 0) >= max(cfg['split_min_head'], 40)
                    and unit.get('reserve', 0) >= 3 * max(1, unit.get('upkeep', 1))
                    and (unit.get('readiness', 0) or 0) >= 0.5):
                target_id = f'{key}_s{context.turn}'
                if target_id not in units:
                    add('split', {'unit': key, 'target': target_id, 'share': unit['split_share']},
                        'деление крупного отряда для флангового манёвра', 'создать самостоятельное отделение')
            elif 'merge' in operations and unit.get('merge_targets') and (unit.get('headcount', 0) or 0) <= cfg['merge_max_head']:
                other = unit['merge_targets'][0]
                add('merge', {'unit': key, 'target': other},
                    'объединение мелких отрядов для ударной группировки', 'сформировать ударную единицу')

        if ws_view and 'reinforce' in operations:
            recruit_min = next(iter(ws_view.values())).get('recruit_min', 0)
            for key, unit in sorted(units.items()):
                if not unit.get('recruitment') or unit.get('target') is not None or unit.get('reinforcement'):
                    continue
                vals = [row.get('nodes', {}).get(unit['node'], row.get('support', 100)) for row in ws_view.values()]
                if min(vals) <= recruit_min:
                    continue
                add('reinforce', {'unit': key, 'troop': sorted(unit['recruitment'])[0]},
                    'пополнение отряда в поддерживающем войну узле', 'восстановить численность')
                break

        enemy_intel_nodes = sorted(n for n, r in (view['campaign'].get('intel') or {}).items()
                                   if n != actor and (r.get('sides') or {}))
        priority_targets = sorted(set(help_nodes + goal_nodes + enemy_intel_nodes),
                                  key=lambda n: (0 if n in help_nodes else 1 if n in goal_nodes else 2, n))
        for key in sorted(units, key=unit_rank):
            unit = units[key]
            if (unit.get('target') is not None or unit.get('posted') or unit.get('speed', 0) <= 0
                    or unit.get('reserve', 0) < 2 * unit.get('upkeep', 1) or unit.get('morale_state') == 'broken'
                    or 'assault' in unit or 'withdrawal' in unit or 'move' not in operations
                    or key == last_unit and last_op == 'move'
                    or (unit.get('conflict_targets') and unit['node'] in (view.get('settlements') or {}))
                    or unit.get('siege_blockading')):
                continue
            graph_u = make_graph([(l, r) for l, r in route_edge_lists
                                  if frozenset((l, r)) not in closed_pairs])
            blocked = set(unit.get('restricted_entry', ()))
            for target in priority_targets:
                if target == unit['node'] or target in blocked:
                    continue
                hop = next_step_toward(graph_u, unit['node'], target)
                if hop is None or hop in blocked:
                    continue
                direct_pair = frozenset((unit['node'], target))
                reason = (f'резерв продвигается к {target} по открытой дороге'
                          if direct_pair not in closed_pairs
                          else f'прямой путь к {target} закрыт — обход через {hop}')
                add('move', {'unit': key, 'node': hop}, reason, f'подойти к узлу {target}')
                break

        for key in sorted(units, key=unit_rank):
            unit = units[key]
            if ('defend' in operations and unit.get('target') is None and unit.get('readiness', 0) > 0
                    and not unit.get('withdrawal')):
                add('defend', {'unit': key, 'node': unit['node']},
                    'удержание узла цели' if unit['node'] in goal_nodes else 'оборона текущей позиции',
                    'сохранить контроль позиции', link_done=True)

        actions_view = view.get('actions', {})
        budget = PlanBudget(view['campaign']['command_budget'])
        max_steps = min(MAX_STAGES, cfg['max_steps'])
        steps = []
        used_units = set()
        used_actions = set()
        done_parent_ids = []
        unit_keys_view = set(units)

        def make_proposal(trial_steps, reason):
            p = decision_template(actor, context.turn, context.snapshot)
            p.update(reason=reason, objective='выполнить совместимый оперативный план кампании',
                     review_turn=context.turn + 4, steps=trial_steps)
            return p

        def try_add(cand):
            op, args = cand['op'], cand['args']
            if op == 'wait':
                return False
            if op == 'move' and (args.get('unit'), args.get('node')) in failed_moves:
                return False
            c_units = ({args['unit']} - {None}) if 'unit' in args else set()
            targ = args.get('target')
            if targ in unit_keys_view:
                c_units.add(targ)
            if c_units & used_units:
                return False
            if 'action' in args:
                aid = args['action']
                if aid in used_actions:
                    return False
            cat = stage_budget_category(op, args, actions_view)
            if not budget.can_fit(cat):
                return False
            sid = f's{len(steps) + 1}'
            after = []
            if cand.get('link_done') and done_parent_ids:
                for pid in reversed(done_parent_ids):
                    parent_step = next(st for st in steps if st['id'] == pid)
                    p_units = ({parent_step['args']['unit']} - {None}) if 'unit' in parent_step['args'] else set()
                    if not (p_units & c_units) and pid not in after:
                        after = [pid]
                        break
            earliest = context.turn + 1 if after else context.turn
            trial = list(steps) + [{'id': sid, 'op': op, 'args': args, 'after': after, 'earliest': earliest}]
            reason = 'оперативный план: ' + cand['reason']
            try:
                parse_plan(make_proposal(trial, reason), context)
            except PlanError:
                if after:
                    trial[-1]['after'] = []
                    try:
                        parse_plan(make_proposal(trial, reason), context)
                    except PlanError:
                        return False
                else:
                    return False
            steps.append(trial[-1])
            used_units.update(c_units)
            if 'action' in args:
                used_actions.add(args['action'])
            budget.commit(cat)
            if op in DONE_STATUS_OPS:
                done_parent_ids.append(sid)
            return True

        for cand in nego_cands[:2]:
            try_add(cand)
        for cand in raw:
            try_add(cand)
            if len(steps) >= max_steps:
                break
        for cand in legacy_accord_cands[:1]:
            if len(steps) < max_steps:
                try_add(cand)

        if not steps:
            fallback = make_proposal(
                [{'id': 'wait1', 'op': 'wait', 'args': {}, 'after': [], 'earliest': context.turn}],
                'нет совместимых этапов в бюджете — ожидание')
            return Reply(fallback, {'provider': 'campaign', 'model': 'campaign-operational'})

        first_reason = raw[0]['reason'] if raw else (nego_cands[0]['reason'] if nego_cands else 'готовность и контроль позиций')
        item = make_proposal(steps, f'оперативный план ({len(steps)} шагов): {first_reason}'[:500])
        try:
            parse_plan(item, context)
        except PlanError:
            item = make_proposal(
                [{'id': 's1', 'op': 'wait', 'args': {}, 'after': [], 'earliest': context.turn}],
                'ожидание после проверки совместимости')
        return Reply(item, {'provider': 'campaign', 'model': 'campaign-operational'})

    def _decide_legacy(self, context, view):
        actor = context.actor
        operations = view.get('operations', {})
        units = view.get('units', {})
        wars = view.get('wars', {})
        actions = view.get('actions', {})
        limits_now = view.get('action_limits_now', {})

        goal_nodes = []
        achieved_wars = set()
        for war_key, war in sorted(wars.items()):
            for _, goal in sorted(war.get('goals', {}).items()):
                if goal.get('side') != actor:
                    continue
                if goal.get('status') == 'achieved':
                    achieved_wars.add(war_key)
                else:
                    goal_nodes.extend(goal_node_ids(goal))
        goal_nodes = sorted(set(goal_nodes))

        help_nodes = sorted({u['node'] for _, u in units.items()
                            if u.get('withdrawal') or u.get('supply_crisis') or u.get('morale_crisis')})

        map_edges = view.get('map_edges', {})
        closed_pairs = {frozenset(map_edges[name]) for name in view.get('closed_edges', [])
                        if name in map_edges}
        full_graph = make_graph(map_edges.values())

        failed_targets = set()
        last_unit, last_op = None, None
        previous = view.get('previous') or {}
        proposal = previous.get('proposal') or {}
        statuses = previous.get('status') or {}
        for step in proposal.get('steps', []):
            if statuses.get(step['id']) == 'failed' and step['op'] == 'attack':
                failed_targets.add((step['args'].get('unit'), step['args'].get('node')))
        if proposal.get('steps'):
            last_step = proposal['steps'][-1]
            last_unit, last_op = last_step['args'].get('unit'), last_step['op']

        def unit_order():
            return sorted(units, key=lambda key: (key == last_unit, key))

        candidates = []

        for key, unit in sorted(units.items()):
            withdrawal = unit.get('withdrawal')
            if (withdrawal and withdrawal.get('exits') and unit.get('target') is None
                    and 'retreat' in operations):
                candidates.append(('retreat', {'unit': key, 'node': withdrawal['exits'][0]},
                                   'отряд вынужден выходить из окружения или с проигранной позиции',
                                   'сохранить боеспособный отряд'))

        for key, unit in sorted(units.items()):
            depots = unit.get('field_issue_per_turn') or {}
            if (unit.get('reserve', 0) < 2 * unit.get('upkeep', 1) and depots
                    and unit.get('target') is None and 'resupply' in operations):
                depot = sorted(depots)[0]
                candidates.append(('resupply', {'unit': key, 'depot': depot},
                                   'полевой запас ниже двух ходов содержания', 'пополнить запас отряда'))

        ws_view = view.get('war_support', {})
        tired_wars = {wk for wk, row in ws_view.items()
                      if row.get('support', 100) <= row.get('peace_support', 0)}
        costly_wars = {war_key for war_key, row in view.get('war_cost', {}).items()
                       if row.get('own', 0) >= row.get('threshold', float('inf'))}
        for accord_key, terms in sorted(view.get('diplomatic_accords', {}).items()):
            war_key = terms.get('peace') or terms.get('truce')
            if (war_key not in achieved_wars and war_key not in costly_wars and war_key not in tired_wars) \
                    or wars.get(war_key, {}).get('status') != 'war':
                continue
            for aid, action in sorted(actions.items()):
                if (action.get('kind') in ('propose_accord', 'sign_accord')
                        and action.get('resource') == accord_key and limits_now.get(aid) is None
                        and 'action' in operations):
                    if war_key in tired_wars:
                        reason = f'низкая поддержка войны {war_key} — усталость общества и основание для переговоров'
                    elif war_key in costly_wars:
                        reason = f'высокая цена войны {war_key} — основание для переговоров'
                    else:
                        reason = f'цель по войне {war_key} достигнута — основание для переговоров'
                    candidates.append(('action', {'action': aid}, reason, 'заключить перемирие или мир'))

        hospitals = view.get('hospitals', {})
        for key, unit in sorted(units.items()):
            if unit.get('sick', 0) <= 0 or unit.get('target') is not None or unit.get('headcount', 0) <= 0:
                continue
            if unit['node'] in hospitals and 'rest' in operations and unit.get('field_issue_per_turn'):
                candidates.append(('rest', {'unit': key},
                                   f"у отряда {unit['sick']} больных в госпитале — обеспеченное лечение",
                                   'выздоровление больных'))
            elif 'move' in operations and hospitals and map_edges and unit.get('speed', 0) > 0:
                blocked = set(unit.get('restricted_entry', ()))
                own_pairs = {frozenset(pair) for pair in unit.get('edges', [])}
                open_edges = [(left, right) for left, right in map_edges.values()
                              if frozenset((left, right)) in own_pairs
                              and frozenset((left, right)) not in closed_pairs]
                graph = make_graph(open_edges)
                dists = bfs_distances(graph, unit['node'], blocked)
                goals = [h for h in hospitals if h in dists and h not in blocked]
                if goals:
                    dest = min(goals, key=lambda h: (dists[h], h))
                    hop = next_step_toward(graph, unit['node'], dest)
                    if hop is not None:
                        candidates.append(('move', {'unit': key, 'node': hop},
                                           f"вывод {unit['sick']} больных по пути к госпиталю {dest}",
                                           f'довести отряд до госпиталя в {dest}'))

        for key, unit in sorted(units.items()):
            if (unit.get('disease_risk', 0) >= 0.12 and not unit.get('sick')
                    and unit.get('target') is None and unit.get('speed', 0) > 0
                    and unit.get('reserve', 0) >= unit.get('upkeep', 1)
                    and unit['node'] not in hospitals and 'move' in operations
                    and key != last_unit):
                blocked = set(unit.get('restricted_entry', ()))
                own_pairs = {frozenset(pair) for pair in unit.get('edges', [])}
                hops = sorted({right if left == unit['node'] else left
                               for left, right in map_edges.values()
                               if (frozenset((left, right)) in own_pairs
                                   and frozenset((left, right)) not in closed_pairs
                                   and unit['node'] in (left, right))
                               and (right if left == unit['node'] else left) not in blocked})
                if hops:
                    candidates.append(('move', {'unit': key, 'node': hops[0]},
                                       f"рассредоточение отряда из-за риска болезни {unit['disease_risk']}",
                                       'снизить скученность и заражение отряда'))

        for key in unit_order():
            unit = units[key]
            if (unit.get('morale_state') in ('shaken', 'broken') and unit.get('target') is None
                    and 'rest' in operations and unit.get('field_issue_per_turn')
                    and not unit.get('recovery_remaining')
                    and unit['node'] not in (unit.get('conflict_targets') or {})):
                candidates.append(('rest', {'unit': key},
                                   f"низкий боевой дух ({unit.get('morale')}) — отдых и восстановление духа",
                                   'поднять дух отряда перед ротацией'))

        for key in unit_order():
            unit = units[key]
            failed_here = any(unit_id == key for unit_id, _ in failed_targets)
            if ('rest' in operations and unit.get('target') is None and unit.get('field_issue_per_turn')
                    and not unit.get('recovery_remaining') and unit.get('readiness', 0) > 0
                    and unit['node'] not in (unit.get('conflict_targets') or {})
                    and failed_here):
                candidates.append(('rest', {'unit': key},
                                   'отдых после неисполненного штурма и снятие накопленной усталости спора',
                                   'восстановить положение отряда'))

        for key in unit_order():
            unit = units[key]
            targets = unit.get('conflict_targets', {})
            preserve_exp = view.get('service', {}).get('preserve_experience')
            if (not targets or 'attack' not in operations or unit.get('target') is not None
                    or unit.get('readiness', 0) <= 0 or unit.get('reserve', 0) < unit.get('upkeep', 1)
                    or preserve_exp is not None and unit.get('experience', 0) >= preserve_exp
                    or unit.get('sick', 0) > unit.get('headcount', 0)
                    or unit.get('disease_risk', 0) >= 0.12
                    or key == last_unit and last_op == 'attack'):
                continue
            pool = {node: sides for node, sides in targets.items()
                    if (key, node) not in failed_targets}
            if not pool:
                continue
            owner_side = unit.get('owner', actor)
            low_war_nodes = {}
            for n, sides in pool.items():
                filtered = []
                for opp in sides:
                    war_key = next((wk for wk, wrow in wars.items()
                                    if owner_side in wrow.get('parties', ())
                                    and opp in wrow.get('parties', ())), None)
                    if war_key is not None and war_key in ws_view:
                        row = ws_view[war_key]
                        if row.get('support', 100) < row.get('offense_min', 0):
                            continue
                    filtered.append(opp)
                if filtered:
                    low_war_nodes[n] = filtered
            pool = low_war_nodes
            if not pool:
                continue
            node = next((goal for goal in goal_nodes if goal in pool), sorted(pool)[0])
            opponent = sorted(pool[node])[0]
            candidates.append(('attack', {'unit': key, 'node': node, 'opponent': opponent},
                               f'доставленные сведения указывают противника {opponent} в {node}; цель кампании',
                               'захватить или ослабить сопротивление в узле цели'))

        if ws_view and 'reinforce' in operations:
            recruit_min = next(iter(ws_view.values())).get('recruit_min', 0)
            recruit_cands = []
            for key, unit in sorted(units.items()):
                if (not unit.get('recruitment') or unit.get('target') is not None
                        or unit.get('reinforcement')):
                    continue
                vals = [row.get('nodes', {}).get(unit['node'], row.get('support', 100))
                        for row in ws_view.values()]
                site_s = min(vals) if vals else 100
                if site_s <= recruit_min:
                    continue
                troop = sorted(unit['recruitment'])[0]
                recruit_cands.append((-site_s, key, troop, site_s))
            for _, key, troop, site_s in sorted(recruit_cands):
                candidates.append(('reinforce', {'unit': key, 'troop': troop},
                                   f'набор в узле {units[key]["node"]} с поддержкой войны {site_s}',
                                   'пополнить формирование в поддерживающем войну узле'))

        priority_targets = sorted(set(help_nodes + goal_nodes), key=lambda node: (
            node not in help_nodes, node))
        for key in unit_order():
            unit = units[key]
            if (unit.get('target') is not None or unit.get('posted') or unit.get('speed', 0) <= 0
                    or unit.get('reserve', 0) < unit.get('upkeep', 1)
                    or unit.get('morale_state') == 'broken'
                    or 'assault' in unit or 'withdrawal' in unit or 'move' not in operations
                    or key == last_unit and last_op == 'move'):
                continue
            own_pairs = {frozenset(pair) for pair in unit.get('edges', [])}
            blocked = set(unit.get('restricted_entry', ()))
            open_edges = [(left, right) for left, right in map_edges.values()
                          if frozenset((left, right)) in own_pairs
                          and frozenset((left, right)) not in closed_pairs]
            graph = make_graph(open_edges)
            for target in priority_targets:
                if target == unit['node'] or target in blocked:
                    continue
                hop = next_step_toward(graph, unit['node'], target)
                if hop is None or hop in blocked:
                    continue
                direct_pair = frozenset((unit['node'], target))
                direct_open = direct_pair not in closed_pairs and direct_pair in own_pairs
                reason = (f'резерв продвигается к {target} по открытой дороге' if direct_open
                          else f'прямой путь к {target} закрыт или идёт через чужой узел — обход через {hop}')
                candidates.append(('move', {'unit': key, 'node': hop}, reason,
                                   f'подойти к узлу {target}'))
                break

        for key, unit in sorted(units.items()):
            if 'defend' in operations and unit.get('target') is None and unit.get('readiness', 0) > 0:
                reason = ('удержание узла цели для выполнения условия удержания'
                          if unit['node'] in goal_nodes else 'оборона текущей позиции при недоступных маршрутах')
                candidates.append(('defend', {'unit': key, 'node': unit['node']}, reason,
                                   'сохранить контроль над позицией'))

        for key, unit in sorted(units.items()):
            preserve_exp = view.get('service', {}).get('preserve_experience')
            if (preserve_exp is not None and unit.get('experience', 0) >= preserve_exp
                    and 'cadre' in unit.get('service_orders', ()) and 'cadre' in operations):
                candidates.insert(0, ('cadre', {'unit': key, 'node': unit['node']},
                                      f"сохранение ветеранского ядра ({unit.get('experience')}) кадром у пункта набора",
                                      'обучение новобранцев вместо лобового штурма'))

        candidates.append(('wait', {}, 'нет безопасных доступных приказов в этом ходу', 'сохранить силы и запасы'))

        last_proposal = None
        for index, (op, args, reason, objective) in enumerate(candidates):
            item = decision_template(actor, context.turn, context.snapshot)
            item.update(reason=reason, objective=objective, review_turn=context.turn + 1,
                        evidence=[], steps=[{'id': f'campaign-{index}', 'op': op, 'args': args,
                                'after': [], 'earliest': context.turn}])
            last_proposal = item
            try:
                parse_plan(item, context)
            except PlanError:
                continue
            return Reply(item, {'provider': 'campaign', 'model': 'campaign-rules'})
        return Reply(last_proposal, {'provider': 'campaign', 'model': 'campaign-rules'})
