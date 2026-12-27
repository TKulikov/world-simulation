"""Этап 16: оперативное управление кампанией (многошаговый план, осады, снабжение, переговоры)."""

from copy import deepcopy
import json
from types import SimpleNamespace
import unittest

from world_simulation.core.command import stage_category
from world_simulation.core.simulation import Simulation
from world_simulation.strategy.campaign import CampaignAgent, stage_budget_category
from world_simulation.strategy.plans import Context, Paused, parse_plan
from world_simulation.strategy.providers import HumanAgent, configure_strategy
from world_simulation.strategy.replay import ReplayAgent
from tests.support import ROOT, scenario


PROF = {'provider': 'campaign', 'fallback': 'campaign'}
CAMPAIGN_FILE = 'campaign_ops'


def make_sim(data, fallback='campaign'):
    sim = Simulation(data)
    configure_strategy(sim, {'provider': 'campaign', 'fallback': fallback}, False, lambda row: None)
    return sim


def military_scen():
    data = scenario(CAMPAIGN_FILE)
    data['campaign'].pop('negotiation', None)
    data['campaign']['split_min_head'] = 100
    data['campaign']['escort_convoys'] = False
    data['fortifications'].pop('перевал_а', None)
    return data


def entries(sim, kind=None):
    rows = [e for row in sim.journal for e in row['entries']]
    return [e for e in rows if kind is None or e['kind'] == kind]


def proposals(sim, actor=None):
    return [r['proposal'] for r in sim.strategy.records.values()
            if r.get('proposal') and (actor is None or r['proposal']['actor'] == actor)]


def clean_neg_scen(thresholds, min_interval=50, initiator='alpha'):
    data = scenario(CAMPAIGN_FILE)
    tpl = data['diplomatic_templates']['мир_камп']
    tpl['fields'].pop('payment_from', None)
    tpl['fields'].pop('payment_to', None)
    tpl['defaults'].pop('payment_from', None)
    tpl['defaults'].pop('payment_to', None)
    am = data['diplomacy']['action_map']
    am['dp_propose']['params'] = {}
    am['dp_counter']['params'] = {}
    for actor in ('alpha', 'beta'):
        data['actors'][actor]['actions'][0]['amount'] = 120
        data['actors'][actor]['actions'][1]['amount'] = 120
    for band in data['war_dynamics']['bands']:
        band['accept_min_score'] = 0.0
    nego = data['campaign']['negotiation']
    nego.update({
        'money_flow': 'self_pays', 'base_amount': 80, 'leverage_factor': 0.0,
        'amount_min': 5, 'amount_max': 120, 'thresholds': thresholds, 'min_interval': min_interval,
    })
    if initiator is None:
        nego.pop('initiator', None)
    else:
        nego['initiator'] = initiator
    nego['weights']['money_value'] = 1.0
    nego['weights']['kind_bonus'] = {'white_peace': 30.0}
    return data


class CampaignOpsPlanningTest(unittest.TestCase):
    def test_multi_step_plan_budget_after_earliest_and_parallel(self):
        data = military_scen()
        data['command']['budget'] = {
            'limit': 3, 'categories': {'military': 2, 'diplomacy': 1},
            'costs': {'military': 1, 'diplomacy': 1},
        }
        data['command']['parallel'] = True
        sim = make_sim(data)
        sim.run(14)

        props = proposals(sim)
        self.assertTrue(props)
        multi = [p for p in props if len(p['steps']) >= 2]
        self.assertTrue(multi, 'ожидаются многошаговые планы')
        linked = [p for p in multi if any(s['after'] for s in p['steps'])]
        self.assertTrue(linked, 'ожидаются этапы с графом after')
        self.assertTrue(any(any(s['earliest'] > p['review_turn'] - 4 for s in p['steps']) for p in multi))

        rules = data['command']['budget']
        for p in multi:
            units = [s['args']['unit'] for s in p['steps'] if 'unit' in s['args']]
            self.assertEqual(len(units), len(set(units)), 'в плане не должно быть двух этапов одного отряда')
            by_cat = {}
            total = 0
            for s in p['steps']:
                cat = stage_budget_category(s['op'], s['args'], {})
                cost = rules['costs'].get(cat, 1)
                by_cat[cat] = by_cat.get(cat, 0) + cost
                total += cost
            self.assertLessEqual(total, rules['limit'])
            for cat, limit in rules['categories'].items():
                self.assertLessEqual(by_cat.get(cat, 0), limit)

        parallel_turns = {}
        for row in sim.journal:
            for e in row['entries']:
                if e['kind'] == 'actor_stage' and e.get('status') != 'failed':
                    parallel_turns.setdefault((row['turn'], e['subject']), []).append(e['stage'])
        self.assertTrue(any(len(v) >= 2 for v in parallel_turns.values()),
                        'при parallel=True в ход должны уходить несколько совместимых этапов')
        blocked = [e for e in entries(sim, 'actor_blocked') if 'бюджет' in e['text'].lower() or 'дело' in e['text'].lower()]
        self.assertEqual(blocked, [])
        self.assertFalse([r for r in sim.strategy.records.values() if 'invalid' in r or 'error' in r])
        self.assertTrue(sim.balance_ok())

    def test_engine_stage_category_matches_planner_mirror(self):
        data = military_scen()
        sim = make_sim(data)
        sim.run(2)
        for actor in ('alpha', 'beta'):
            actions_view = {a.id: {'kind': a.kind} for a in sim.council.actions[actor]}
            for p in proposals(sim, actor):
                for s in p['steps']:
                    st = SimpleNamespace(op=s['op'], args=s['args'])
                    self.assertEqual(stage_budget_category(s['op'], s['args'], actions_view),
                                     stage_category(sim, actor, st))

    def test_assault_weak_garrison_vs_besiege_or_bypass_strong_same_seed(self):
        def run_branch(enemy_head):
            data = military_scen()
            data['seed'] = 42
            for u in ('a_second', 'a_fort', 'b_res', 'b_uz'):
                data['units'].pop(u)
                data['formations'].pop(u)
            data['formations']['a_main']['troops'] = {'пехота': 70}
            data['formations']['a_main']['branch_limits'] = {'пехота': 70}
            data['units']['a_main']['readiness'] = 7
            data['formations']['b_gar']['troops'] = {'пехота': enemy_head}
            data['formations']['b_gar']['branch_limits'] = {'пехота': enemy_head}
            data['units']['b_gar']['readiness'] = round(enemy_head / 10, 1)
            data['campaign']['assault_ratio'] = 1.4
            data['campaign']['bypass_ratio'] = 0.6
            data['campaign']['unknown_enemy_mid'] = 8 if enemy_head < 20 else 120
            sim = make_sim(data)
            sim.run(10)
            return sim

        weak = run_branch(8)
        weak_attacks = [e for e in entries(weak, 'actor_stage')
                        if e['subject'] == 'alpha' and e['operation'] == 'attack']
        self.assertTrue(weak_attacks)
        self.assertEqual(weak.units.node_holder('цель'), 'alpha')
        self.assertTrue(weak.balance_ok())

        strong = run_branch(160)
        strong_attack_target = [st for p in proposals(strong, 'alpha') for st in p['steps']
                                if st['op'] == 'attack' and st['args'].get('node') == 'цель']
        self.assertEqual(strong_attack_target, [])
        strong_decision_ops = [s['op'] for p in proposals(strong, 'alpha')[:4] for s in p['steps']]
        self.assertTrue(any(op in ('besiege', 'move', 'action', 'defend') for op in strong_decision_ops))
        self.assertTrue(strong.balance_ok())

    def controlled_ctx(self, data, unit_overrides, intel_override, cfg_patch=None):
        sim = make_sim(data)
        sim.step()
        base = sim.strategy.briefing.context('alpha', [], None, 'проверка')
        body = json.loads(base.json)
        tpl_unit = next(iter(body['units'].values()))
        units = {}
        for key, spec in unit_overrides.items():
            row = dict(tpl_unit)
            row.update(spec)
            units[key] = row
        body['units'] = units
        body['campaign']['intel'] = intel_override
        if cfg_patch:
            body['campaign']['config'].update(cfg_patch)
        body['operations']['move'] = ('unit', 'node')
        body['operations']['attack'] = ('unit', 'node', 'opponent')
        body['operations']['besiege'] = ('unit', 'node', 'opponent')
        body['operations']['defend'] = ('unit', 'node')
        body['fortifications'] = {}
        return Context('alpha', base.turn, base.snapshot, json.dumps(body, ensure_ascii=False))

    def test_small_unit_refuses_frontal_attack_against_much_larger(self):
        data = military_scen()
        intel = {'цель': {'holder': 'beta', 'observed': 2, 'reliability': 90,
                          'sides': {'beta': {'mid': 120, 'low': 114, 'high': 126, 'units': 1}},
                          'width': None, 'defense_bonus': 0, 'siege_reduction': 0}}
        ctx = self.controlled_ctx(data, {
            'a_small': {'node': 'перевал_а', 'headcount': 10, 'combat': 1, 'readiness': 1, 'effective_readiness': 1,
                        'reserve': 20, 'upkeep': 1, 'speed': 2, 'target': None, 'fatigue': 0,
                        'edges': [['перевал_а', 'цель'], ['перевал_а', 'боковой'], ['перевал_а', 'долина_а']],
                        'conflict_targets': {'цель': ['beta']}},
        }, intel)
        reply = CampaignAgent().decide(ctx)
        plan = parse_plan(reply.proposal, ctx)
        ops_by_unit = {s.args['unit']: s.op for s in plan.steps if 'unit' in s.args}
        self.assertNotEqual(ops_by_unit.get('a_small'), 'attack')
        self.assertNotEqual(ops_by_unit.get('a_small'), 'besiege')
        self.assertIn(ops_by_unit.get('a_small'), ('move', 'action', 'defend'))

    def test_uncertainty_weight_and_width_change_threshold_choice(self):
        data = military_scen()
        base_unit = {
            'node': 'перевал_а', 'headcount': 70, 'combat': 7, 'readiness': 7, 'effective_readiness': 7,
            'reserve': 30, 'upkeep': 4, 'speed': 2, 'target': None, 'fatigue': 0,
            'edges': [['перевал_а', 'цель'], ['перевал_а', 'боковой']],
            'conflict_targets': {'цель': ['beta']},
        }
        intel = {'цель': {'holder': 'beta', 'observed': 2, 'reliability': 80,
                          'sides': {'beta': {'mid': 20, 'low': 18, 'high': 22, 'units': 1}},
                          'width': 500, 'defense_bonus': 4, 'siege_reduction': 2}}
        agent = CampaignAgent()

        def ops_for(intel_patch, cfg_patch):
            i = {**intel['цель'], **intel_patch}
            ctx = self.controlled_ctx(data, {'a_main': dict(base_unit)}, {'цель': i}, cfg_patch)
            plan = parse_plan(agent.decide(ctx).proposal, ctx)
            return [(s.op, s.args.get('node')) for s in plan.steps]

        wide = ops_for({'width': 500}, {'assault_ratio': 1.3, 'bypass_ratio': 0.5})
        narrow = ops_for({'width': 8}, {'assault_ratio': 1.3, 'bypass_ratio': 0.5})
        self.assertIn(('attack', 'цель'), wide)
        self.assertNotIn(('attack', 'цель'), narrow)

        spread = {'sides': {'beta': {'mid': 45, 'low': 20, 'high': 70, 'units': 1}}, 'width': 500}
        sure = ops_for(spread, {'uncertainty_weight': 0.0, 'assault_ratio': 1.3, 'bypass_ratio': 0.5})
        unsure = ops_for(spread, {'uncertainty_weight': 1.5, 'assault_ratio': 1.3, 'bypass_ratio': 0.5})
        self.assertIn(('attack', 'цель'), sure)
        self.assertNotIn(('attack', 'цель'), unsure)


class CampaignOpsSiegeSupplyTest(unittest.TestCase):
    def chain_scen(self):
        s = military_scen()
        for u in ('a_second', 'a_fort', 'b_res', 'b_uz'):
            s['units'].pop(u)
            s['formations'].pop(u)
        s['wars']['война_аб']['goals'] = {'g_target': {'side': 'alpha', 'node': 'цель', 'state': 'control', 'hold': 1}}
        s['formations']['b_gar']['troops'] = {'пехота': 20}
        s['formations']['b_gar']['branch_limits'] = {'пехота': 20}
        s['units']['b_gar']['readiness'] = 2
        s['formations']['a_main']['troops'] = {'пехота': 50}
        s['formations']['a_main']['branch_limits'] = {'пехота': 50}
        s['units']['a_main']['readiness'] = 5
        s['units']['a_main']['reserve'] = 40
        s['depots']['d_p']['stock'] = 400
        s['depots']['d_p']['field_issue_per_turn'] = 30
        s['campaign']['assault_ratio'] = 2.5
        s['campaign']['bypass_ratio'] = 0.6
        s['campaign']['max_steps'] = 4
        s['campaign']['rest_fatigue'] = 90
        s['reconnaissance']['reliability']['patrol'] = 80
        return s

    def test_besiege_prepare_siege_attack_capture_chain_and_resume(self):
        s = self.chain_scen()
        sim = make_sim(s)
        sim.run(6)
        self.assertEqual(sim.units.node_holder('цель'), 'alpha')
        mid_doc = sim.save()
        mid = Simulation.restore(mid_doc)
        configure_strategy(mid, PROF, False, lambda row: None)
        mid.run(8)
        sim.run(8)
        self.assertEqual(mid.save(), sim.save())

        kinds = [e['kind'] for row in sim.journal for e in row['entries']]
        alpha_ops = [e['operation'] for e in entries(sim, 'actor_stage') if e['subject'] == 'alpha']
        self.assertIn('siege_started', kinds)
        self.assertIn('siege_prepared', kinds)
        self.assertIn('besiege', alpha_ops)
        self.assertIn('prepare_siege', alpha_ops)
        self.assertIn('attack', alpha_ops)
        self.assertTrue(sim.balance_ok())
        self.assertFalse([r for r in sim.strategy.records.values() if 'invalid' in r or 'error' in r])

    def test_prepared_vs_unprepared_side_same_seed(self):
        def branch(prepared):
            s = military_scen()
            s['seed'] = 42
            for u in ('a_second', 'a_fort', 'b_res', 'b_uz'):
                s['units'].pop(u)
                s['formations'].pop(u)
            s['wars']['война_аб']['goals'] = {'g_target': {'side': 'alpha', 'node': 'цель', 'state': 'control', 'hold': 1}}
            s['formations']['b_gar']['troops'] = {'пехота': 10}
            s['formations']['b_gar']['branch_limits'] = {'пехота': 10}
            s['units']['b_gar']['readiness'] = 1
            s['formations']['a_main']['troops'] = {'пехота': 40}
            s['formations']['a_main']['branch_limits'] = {'пехота': 40}
            s['units']['a_main']['readiness'] = 4
            if prepared:
                s['units']['a_main']['reserve'] = 40
                s['depots']['d_p']['stock'] = 300
                s['depots']['d_p']['field_issue_per_turn'] = 30
                s['campaign']['pre_supply'] = True
            else:
                s['units']['a_main']['reserve'] = 2
                s['depots'] = {}
                s['depot_replenishment'] = {}
                s['campaign']['pre_supply'] = False
            s['campaign']['max_steps'] = 4
            return make_sim(s)

        good, bad = branch(True), branch(False)
        good.run(18)
        bad.run(18)
        self.assertEqual(good.scenario['seed'], bad.scenario['seed'])
        self.assertEqual(good.units.node_holder('цель'), 'alpha')
        self.assertEqual(bad.units.node_holder('цель'), 'beta')
        self.assertEqual(len([e for e in entries(good, 'unit_shortage') if e['subject'].startswith('a_main')]), 0)
        self.assertGreaterEqual(len([e for e in entries(bad, 'unit_shortage') if e['subject'].startswith('a_main')]), 3)
        self.assertTrue(good.balance_ok() and bad.balance_ok())

    def test_pre_supply_resupply_step_before_offensive(self):
        s = military_scen()
        s['units']['a_main']['reserve'] = 8
        s['units']['a_main']['capacity'] = 40
        sim = make_sim(s)
        sim.run(4)
        res_steps = [s for p in proposals(sim, 'alpha') for s in p['steps'] if s['op'] == 'resupply']
        self.assertTrue(res_steps)
        self.assertTrue(any(e['kind'] == 'unit_resupplied' for row in sim.journal for e in row['entries']))
        self.assertTrue(sim.balance_ok())

    def test_pursue_after_enemy_retreat(self):
        s = military_scen()
        s['unit_orders'] = [{'turn': 1, 'authority': 'beta', 'unit': 'b_gar', 'action': 'retreat', 'target': 'глубина'}]
        sim = make_sim(s)
        sim.run(6)
        purs_stages = [e for e in entries(sim, 'actor_stage')
                       if e['operation'] == 'pursue' and e['subject'] == 'alpha']
        self.assertTrue(purs_stages)
        self.assertTrue(all(e['status'] == 'done' for e in purs_stages))
        purs_in_plan = [s for p in proposals(sim, 'alpha') for s in p['steps'] if s['op'] == 'pursue']
        self.assertTrue(purs_in_plan)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_escort_convoy_and_resume_mid_escort(self):
        s = military_scen()
        s['campaign']['escort_convoys'] = True
        s['stores']['s_dest'] = {'owner': 'alpha', 'node': 'перевал_а', 'resource': 'провизия', 'grain': 0, 'minimum': 0, 'issue_per_turn': 0}
        s['caravans']['c_a'] = {
            'owner': 'alpha', 'node': 'долина_а', 'destination': 's_dest', 'supply_nodes': [],
            'permits': {'маршрут_фронт': None}, 'allowed_routes': ['маршрут_фронт'],
            'reserve': 10, 'capacity': 10, 'toll_limit': 0,
        }
        sim = make_sim(s)
        sim.run(1)
        mid = sim.save()
        resumed = Simulation.restore(mid)
        configure_strategy(resumed, PROF, False, lambda row: None)
        resumed.run(4)
        sim.run(4)
        self.assertEqual(resumed.save(), sim.save())
        self.assertTrue([e for e in entries(sim, 'escort_started')])
        self.assertTrue([s for p in proposals(sim, 'alpha') for s in p['steps'] if s['op'] == 'escort'])
        self.assertTrue(sim.balance_ok())

    def test_siege_park_deploy_park_and_use_park(self):
        s = military_scen()
        s['stores']['s_siege'] = {'owner': 'alpha', 'node': 'перевал_а', 'resource': 'siege_supplies', 'grain': 20, 'minimum': 0, 'issue_per_turn': 0}
        s['units']['a_park'] = {'role': 'осадный парк', 'profile': 'поле', 'speed': 1, 'reserve': 20, 'capacity': 20, 'readiness': 2,
                                'routes': ['маршрут_фронт']}
        s['formations']['a_park'] = {'owner': 'alpha', 'node': 'перевал_а', 'control': 1, 'troops': {'пехота': 20}, 'branch_limits': {'пехота': 20}, 'scale': 'ordinary', 'provenance': 'hypothesis'}
        s['siege_parks'] = {'a_park': {'store': 's_siege', 'damage': 4, 'cost': 1, 'deploy_turns': 1}}
        s['wars']['война_аб']['goals'] = {'g_here': {'side': 'alpha', 'node': 'перевал_а', 'state': 'control', 'hold': 10}}
        s['campaign']['assault_ratio'] = 4.0
        s['formations']['b_gar']['troops'] = {'пехота': 25}
        s['formations']['b_gar']['branch_limits'] = {'пехота': 25}
        s['units']['b_gar']['readiness'] = 2.5
        sim = make_sim(s)
        sim.run(10)
        kinds = [e['kind'] for row in sim.journal for e in row['entries']]
        self.assertIn('park_deployed', kinds)
        self.assertIn('park_used', kinds)
        ops = [st['op'] for p in proposals(sim, 'alpha') for st in p['steps']]
        self.assertIn('deploy_park', ops)
        self.assertIn('use_park', ops)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_fort_orders_build_and_repair_and_settlement_restore(self):
        s = military_scen()
        s['fortifications']['перевал_а'] = {
            'level': 0,
            'levels': [{'name': 'вал', 'defense_bonus': 3, 'durability': 12, 'garrison_capacity': 120,
                        'garrison_minimum': 4, 'resistance': 10, 'resistance_by_park': {},
                        'build': {'turns': 1, 'cost': 1, 'workers': 5}}],
            'store': 's_p',
        }
        sim = make_sim(s)
        sim.run(4)
        kinds = [e['kind'] for row in sim.journal for e in row['entries']]
        self.assertIn('fortification_repaired', kinds)
        self.assertIn('fortification_built', kinds)
        ops = [st['op'] for p in proposals(sim, 'alpha') for st in p['steps']]
        self.assertIn('repair_fort', ops)
        self.assertIn('build_fort', ops)

        s2 = military_scen()
        s2['map']['places']['боковой']['owner'] = 'alpha'
        s2['stores']['s_b'] = {'owner': 'alpha', 'node': 'боковой', 'resource': 'провизия', 'grain': 30, 'minimum': 1, 'issue_per_turn': 2}
        s2['settlements']['боковой'] = {
            'store': 's_b', 'population': 8, 'people_per_unit': 4,
            'morale': {'initial': 90, 'crisis_at': 30, 'siege_loss': 5, 'isolation_loss': 2,
                       'civilian_shortage_loss': 10, 'garrison_shortage_loss': 5, 'recovery': 10},
            'aftermath': {'wounded_divisor': 2, 'heal_per_turn': 2, 'refuge_nodes': [],
                          'refuge_per_turn': 0, 'ruin_per_battle': 3, 'rebuild_cost': 1, 'rebuild_amount': 2},
        }
        s2['formations']['a_fort']['node'] = 'боковой'
        s2['formations']['b_res']['node'] = 'глубина'
        s2['formations']['b_res']['troops'] = {'пехота': 6}
        s2['formations']['b_res']['branch_limits'] = {'пехота': 6}
        s2['units']['b_res']['readiness'] = 0.6
        s2['unit_orders'] = [{'turn': 1, 'authority': 'beta', 'unit': 'b_res', 'action': 'attack', 'target': 'боковой', 'opponent': 'alpha'}]
        sim2 = make_sim(s2)
        sim2.run(8)
        self.assertTrue([e for e in entries(sim2, 'settlement_restored')])
        self.assertTrue([st for p in proposals(sim2, 'alpha') for st in p['steps'] if st['op'] == 'restore_settlement'])
        self.assertTrue(sim2.balance_ok())

    def test_hold_during_supply_crisis(self):
        s = military_scen()
        for u in ('a_second', 'a_fort', 'b_res', 'b_uz'):
            s['units'].pop(u)
            s['formations'].pop(u)
        s['formations']['b_gar']['troops'] = {'пехота': 120}
        s['formations']['b_gar']['branch_limits'] = {'пехота': 120}
        s['units']['b_gar']['readiness'] = 12
        s['units']['a_main']['reserve'] = 4
        s['units']['a_main']['capacity'] = 40
        s['depots'] = {}
        s['depot_replenishment'] = {}
        s['supply_crises'] = {'поле': {'decision_after': 2, 'recovery_turns': 2, 'desertion_interval': 1,
                                        'desertion_combat': 0, 'withdraw_to': []}}
        s['campaign']['pre_supply'] = False
        sim = make_sim(s)
        sim.run(6)
        self.assertTrue([e for e in entries(sim, 'unit_supply_hold') if e['subject'] == 'a_main'])
        self.assertTrue([e for e in entries(sim, 'actor_stage')
                         if e['subject'] == 'alpha' and e['operation'] == 'hold' and e['status'] == 'done'])
        self.assertTrue(sim.balance_ok())

    def test_split_and_merge_real_execution_and_byte_resume(self):
        s = military_scen()
        s['campaign']['split_min_head'] = 40
        sim = make_sim(s)
        sim.run(3)
        splits = [e for e in entries(sim, 'formation_split')]
        self.assertTrue(splits)
        self.assertTrue(sim.balance_ok())
        r = Simulation.restore(sim.save())
        configure_strategy(r, PROF, False, lambda row: None)
        r.run(5)
        sim.run(5)
        self.assertEqual(r.save(), sim.save())

        m = military_scen()
        for u in ('a_main', 'a_fort', 'b_res', 'b_uz'):
            m['units'].pop(u)
            m['formations'].pop(u)
        m['formations']['a_second']['troops'] = {'пехота': 10}
        m['formations']['a_second']['branch_limits'] = {'пехота': 10}
        m['units']['a_second']['readiness'] = 1
        m['units']['a_small'] = dict(m['units']['a_second'])
        m['formations']['a_small'] = {**m['formations']['a_second'], 'troops': {'пехота': 10}, 'branch_limits': {'пехота': 10}}
        m['campaign']['merge_max_head'] = 16
        ms = make_sim(m)
        ms.run(5)
        merged = [e for e in entries(ms, 'formation_merged')]
        self.assertTrue(merged)
        self.assertEqual(len([k for k in ms.units.units if ms.units.forms[k].owner == 'alpha']), 1)
        self.assertTrue(ms.balance_ok())
        self.assertEqual(Simulation.restore(ms.save()).save(), ms.save())


class CampaignDiplomacyTest(unittest.TestCase):
    def test_propose_counter_peace_dialogue_without_schedule(self):
        data = clean_neg_scen({'alpha': -10, 'beta': 5}, min_interval=20)
        self.assertNotIn('commands', data['diplomacy'])
        sim = make_sim(data)
        sim.run(14)

        new_talks = [e for e in entries(sim, 'dip_talk_new')]
        first = next(e for e in new_talks if e['proposer'] == 'alpha')
        counter = next(e for e in new_talks if e.get('counter_to') == first['uid'] and e['proposer'] == 'beta')
        self.assertTrue(any(e.get('uid') == counter['uid'] for e in entries(sim, 'dip_sign')))
        self.assertEqual(sim.wars.states['война_аб'].status, 'peace')
        self.assertTrue(sim.diplomacy.active_talks('peace'))
        self.assertTrue(sim.balance_ok())

    def test_propose_counter_reject_continues_war_same_seed(self):
        data = clean_neg_scen({'alpha': 30, 'beta': 0}, min_interval=50)
        data['seed'] = 42
        sim = make_sim(data)
        sim.run(14)

        new_talks = [e for e in entries(sim, 'dip_talk_new')]
        first = next(e for e in new_talks if e['proposer'] == 'alpha')
        counter = next(e for e in new_talks if e.get('counter_to') == first['uid'] and e['proposer'] == 'beta')
        rejected = [e for e in entries(sim, 'dip_talk_status')
                    if e.get('uid') == counter['uid'] and e.get('status') == 'rejected']
        self.assertTrue(rejected)
        self.assertEqual(sim.wars.states['война_аб'].status, 'war')
        self.assertFalse([e for e in entries(sim, 'war_status') if e.get('status') == 'peace'])
        self.assertTrue(sim.balance_ok())

    def test_beta_can_initiate_dialogue(self):
        data = clean_neg_scen({'alpha': 5, 'beta': -10}, min_interval=20, initiator='beta')
        sim = make_sim(data)
        sim.run(4)
        new_talks = [e for e in entries(sim, 'dip_talk_new')]
        self.assertTrue(any(e['proposer'] == 'beta' for e in new_talks))

    def test_negotiation_resume_replay_and_context_budget_byte_identical(self):
        for th, mi in [({'alpha': -10, 'beta': 5}, 20), ({'alpha': 30, 'beta': 0}, 50)]:
            data = clean_neg_scen(th, min_interval=mi)
            sim = make_sim(data)
            sim.run(6)
            doc = sim.save()
            resumed = Simulation.restore(doc)
            configure_strategy(resumed, PROF, False, lambda row: None)
            resumed.run(8)
            sim.run(8)
            self.assertEqual(resumed.save(), sim.save())
            self.assertLessEqual(sim.summary()['strategy']['context_bytes']['max'], 7800)

            replay = Simulation(data)
            configure_strategy(replay, PROF, False, lambda row: None)
            replay.strategy.agents = {a: ReplayAgent(sim.strategy.records.values()) for a in data['actors']}
            replay.run(14)
            self.assertEqual(replay.save(), sim.save())

    def test_leverage_costs_support_supply_and_weights_affect_negotiation(self):
        data = clean_neg_scen({'alpha': 0, 'beta': 0})
        sim = make_sim(data)
        sim.run(2)
        ctx = sim.strategy.briefing.context('alpha', [], None, 'проверка')
        agent = CampaignAgent()
        cfg_prop = deepcopy(data['campaign'])
        cfg_prop['negotiation']['money_flow'] = 'opponent_pays'
        cfg_prop['negotiation']['leverage_factor'] = 1.0

        def view_for(leverage=0.0, talks=(), wc_own=0.0, support=80, peace_support=20, reserve=30, upkeep=5):
            return {
                'actor': 'alpha',
                'diplomacy': {'talks': list(talks)},
                'operations': {'offer': ('action', 'amount'), 'action': ('action',)},
                'actions': {
                    'dp_propose': {'amount': 120, 'kind': 'diplomacy'},
                    'dp_counter': {'amount': 120, 'kind': 'diplomacy'},
                    'dp_sign': {'amount': 10, 'kind': 'diplomacy'},
                    'dp_reject': {'amount': 10, 'kind': 'diplomacy'},
                },
                'action_limits_now': {'dp_propose': None, 'dp_counter': None, 'dp_sign': None, 'dp_reject': None},
                'wars': {'война_аб': {'status': 'war', 'parties': ['alpha', 'beta']}},
                'war_dynamics': {'wars': {'война_аб': {'leverage': leverage, 'demands': ['white_peace'], 'accept_min_score': 0.0}}},
                'war_cost': {'война_аб': {'own': wc_own, 'threshold': 30}},
                'war_support': {'s1': {'support': support, 'peace_support': peace_support}},
                'units': {'u1': {'reserve': reserve, 'upkeep': upkeep}},
                'campaign': {'node_owners': {'цель': 'beta'}, 'config': data['campaign']},
            }

        cands0 = agent._diplomacy_candidates(view_for(leverage=0.0), ctx, cfg_prop)
        cands_hi = agent._diplomacy_candidates(view_for(leverage=60.0), ctx, cfg_prop)
        self.assertEqual(cands0[0]['op'], 'offer')
        self.assertLess(cands0[0]['args']['amount'], cands_hi[0]['args']['amount'])

        nego_in = deepcopy(data['campaign']['negotiation'])
        nego_in['money_flow'] = 'self_pays'
        nego_in['weights'] = {'money_value': 1.0, 'kind_bonus': {'white_peace': 30.0}}
        nego_in['thresholds'] = {}
        talk = {'uid': 't1', 'template': nego_in['template'], 'proposer': 'beta', 'parties': ['alpha', 'beta'],
                'status': 'pending', 'offered_turn': 1,
                'params': {'payment_amount': 34, 'term_kind': 'white_peace', 'duration': 40}}
        cfg_in = {'negotiation': nego_in}
        c_normal = agent._diplomacy_candidates(view_for(talks=[talk], support=80, peace_support=20), ctx, cfg_in)
        c_tired = agent._diplomacy_candidates(view_for(talks=[talk], support=10, peace_support=20), ctx, cfg_in)
        self.assertTrue(c_normal)
        self.assertNotEqual(c_normal[0]['args'].get('action'), 'dp_sign')
        self.assertEqual(c_tired[0]['args'].get('action'), 'dp_sign')

        c_costly = agent._diplomacy_candidates(view_for(talks=[talk], wc_own=90.0), ctx, cfg_in)
        self.assertEqual(c_costly[0]['args'].get('action'), 'dp_sign')
        c_starving = agent._diplomacy_candidates(view_for(talks=[talk], reserve=0, upkeep=5), ctx, cfg_in)
        self.assertEqual(c_starving[0]['args'].get('action'), 'dp_sign')

        base_nego = {'amount_field': 'payment_amount', 'money_flow': 'self_pays', 'node_owners': {'цель': 'alpha'},
                     'weights': {'node_value': 10, 'kind_bonus': {'white_peace': 0}}}
        params = {'payment_amount': 0, 'transfer_nodes': ['цель'], 'new_owner': 'beta', 'term_kind': 'white_peace'}
        s_low = agent._peace_score(params, 'alpha', base_nego)
        high_nego = {**base_nego, 'weights': {'node_value': 50, 'kind_bonus': {'white_peace': 0}}}
        s_high = agent._peace_score(params, 'alpha', high_nego)
        self.assertLess(s_high, s_low)

    def test_demand_class_mismatch_blocks_proposal(self):
        data = clean_neg_scen({'alpha': 0}, min_interval=1)
        data['campaign']['negotiation']['term_kind'] = 'reparations'
        for band in data['war_dynamics']['bands']:
            band['demands'] = ['white_peace']
        sim = make_sim(data)
        sim.run(3)
        self.assertFalse([e for e in entries(sim, 'dip_talk_new')])


class CampaignCompatibilityTest(unittest.TestCase):
    def test_fog_of_war_and_foreign_data_hidden_in_context(self):
        data = military_scen()
        data['reconnaissance']['watch_roles'] = ['дозор']
        data['reconnaissance']['watch_units'] = []
        data['units']['a_main']['role'] = 'ударный'
        data['units']['a_fort']['role'] = 'ударный'
        data['formations']['a_second']['node'] = 'долина_а'
        data['units']['b_gar']['role'] = 'гарнизон'
        sim = make_sim(data)
        sim.run(3)
        ctx_alpha = sim.strategy.briefing.context('alpha', [], None, 'проверка')
        body_a = json.loads(ctx_alpha.json)
        self.assertNotIn('узкий', body_a.get('reconnaissance', {}))
        self.assertNotIn('узкий', body_a['campaign']['intel'])
        self.assertNotIn('узкий', {node for u in body_a['units'].values() for node in u.get('conflict_targets', {})})
        self.assertTrue(all(data['formations'][k]['owner'] == 'alpha' for k in body_a['units']))
        ctx_beta = sim.strategy.briefing.context('beta', [], None, 'проверка')
        body_b = json.loads(ctx_beta.json)
        self.assertTrue(all(data['formations'][k]['owner'] == 'beta' for k in body_b['units']))

        fresh = Simulation(scenario(CAMPAIGN_FILE))
        fresh.strategy.configure({'alpha': CampaignAgent(), 'beta': CampaignAgent()}, 'campaign')
        ctx_t0 = fresh.strategy.briefing.context('alpha', [], None, 'проверка')
        self.assertEqual(json.loads(ctx_t0.json)['campaign']['intel'], {})

    def test_campaign_rules_validation_rejects_bad_blocks_without_mutation(self):
        bad_blocks = [
            [],
            {'unknown_key': 1},
            {'max_steps': 0},
            {'assault_ratio': -1},
            {'negotiation': {'template': 'нет_такого'}},
            {'negotiation': {'template': 'мир_камп', 'propose_action': 'нет_действия'}},
            {'negotiation': {'template': 'мир_камп', 'amount_max': 9999}},
            {'negotiation': {'template': 'мир_камп', 'thresholds': 'плохо'}},
        ]
        for block in bad_blocks:
            with self.subTest(block=block):
                data = scenario(CAMPAIGN_FILE)
                data['campaign'] = deepcopy(block)
                before = json.dumps(data, sort_keys=True, ensure_ascii=False)
                with self.assertRaises(ValueError):
                    Simulation(data)
                self.assertEqual(json.dumps(data, sort_keys=True, ensure_ascii=False), before)

        data = scenario(CAMPAIGN_FILE)
        for actor in data['actors'].values():
            actor['actions'].append({'id': 'prod1', 'kind': 'produce', 'resource': 'серебро', 'amount': 1,
                                     'cost': {}, 'duration': 1, 'period': 1, 'starts': 1})
        data['campaign']['negotiation']['propose_action'] = 'prod1'
        before = json.dumps(data, sort_keys=True, ensure_ascii=False)
        with self.assertRaises(ValueError):
            Simulation(data)
        self.assertEqual(json.dumps(data, sort_keys=True, ensure_ascii=False), before)

    def test_legacy_campaign_agent_without_block_keeps_legacy_shape(self):
        self.assertTrue((ROOT / 'profiles/campaign.json').exists())
        data = scenario('war_campaign')
        sim = Simulation(data)
        configure_strategy(sim, {'provider': 'campaign', 'fallback': 'campaign'}, False, lambda row: None)
        sim.run(4)
        self.assertTrue(sim.balance_ok())
        for r in sim.strategy.records.values():
            if r.get('proposal'):
                ctx_body = json.loads(r['context'][-1])
                self.assertNotIn('campaign', ctx_body)
                self.assertLessEqual(len(r['proposal']['steps']), 2)

    def test_human_pause_restore_then_campaign_continue(self):
        data = scenario(CAMPAIGN_FILE)
        sim = Simulation(data)
        sim.strategy.configure({'alpha': HumanAgent(), 'beta': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        doc = sim.save()
        restored = Simulation.restore(doc)
        self.assertEqual(restored.save(), doc)
        restored.strategy.configure({'alpha': CampaignAgent(), 'beta': CampaignAgent()}, 'campaign')
        restored.run(5)
        self.assertTrue(restored.balance_ok())
        self.assertLessEqual(restored.summary()['strategy']['context_bytes']['max'], 7800)


if __name__ == '__main__':
    unittest.main()
