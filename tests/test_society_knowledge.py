"""Этап 11: группы и отношения (11.1), каналы (11.2), политики обращения (11.3), знания (11.4)."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from world_simulation.core.simulation import Simulation
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, configure_strategy
from tests.support import ROOT, scenario


def cfg_base():
    return scenario('society_valley')


def society_cfg(cfg):
    return cfg['society']


def know_cfg(cfg):
    return cfg['knowledge']


def all_events(sim, kind):
    return [e for rec in sim.journal for e in rec['entries'] if e['kind'] == kind]


class GroupRelationTests(unittest.TestCase):
    def test_shares_largest_remainder_exact_sum_and_tolerance(self):
        cfg = cfg_base()
        # Доли с дробным шумом округления (0.333+0.333+0.334 = 1.0, и с лёгким допуском 0.998)
        society_cfg(cfg)['nodes']['долина']['shares'] = {'коренные': 0.332, 'переселенцы': 0.333, 'ремесло': 0.333}
        sim = Simulation(cfg)
        self.assertEqual(sum(sim.society.shares['долина'].values()), 1_000_000)
        sim.run(12)
        for node, row in sim.society.shares.items():
            self.assertEqual(sum(row.values()), 1_000_000, node)

        bad = cfg_base()
        society_cfg(bad)['nodes']['долина']['shares'] = {'коренные': 0.9, 'переселенцы': 0.9, 'ремесло': 0.0}
        snap = deepcopy(bad)
        with self.assertRaises(ValueError):
            Simulation(bad)
        self.assertEqual(bad, snap)

    def test_no_hardcoded_group_tags_in_code_and_custom_tags_work(self):
        for rel in ('world_simulation/world/society.py', 'world_simulation/world/knowledge.py'):
            text = (ROOT / rel).read_text(encoding='utf-8')
            for tag in ('коренные', 'переселенцы', 'ремесло'):
                self.assertNotIn(tag, text)

        cfg = cfg_base()
        s = society_cfg(cfg)
        s['groups'] = ['тег_а', 'тег_б']
        s['relations'] = {'тег_а': {'*': 20}, 'тег_б': {'*': -20}}
        s['inter'] = {'тег_а': {'тег_б': 10}}
        s['nodes'] = {n: {'shares': {'тег_а': 0.5, 'тег_б': 0.5}} for n in cfg['nodes']}
        s['channels'] = {'к1': {'mechanic': 'assimilation', 'target_group': 'тег_а', 'payer': 'alpha',
                                'cost': {'admin': 1}, 'rate': 0.05, 'nodes': ['долина']}}
        s['active_policies'] = {}
        s['policy_changes'] = []
        sim = Simulation(cfg)
        sim.run(5)
        self.assertEqual(sum(sim.society.shares['долина'].values()), 1_000_000)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_local_support_and_war_support_and_occupation_by_composition(self):
        # На настоящем war_support из human_factor: поддержка набора/войны зависит от отношения групп узла
        h = scenario('human_factor')
        h['society'] = {
            'groups': ['группа_л', 'группа_п'],
            'relations': {'группа_л': {'*': 60}, 'группа_п': {'*': -50}},
            'nodes': {'тыл': {'shares': {'группа_л': 0.95, 'группа_п': 0.05}}},
        }
        sim_loyal = Simulation(h)
        val_loyal = sim_loyal.war_support.support_for('west', 'тыл')
        h2 = deepcopy(h)
        h2['society']['relations']['группа_л']['*'] = -60
        sim_host = Simulation(h2)
        val_host = sim_host.war_support.support_for('west', 'тыл')
        self.assertNotEqual(val_loyal, val_host)
        self.assertGreater(val_loyal, val_host)
        sim_host.run(5)
        self.assertTrue(sim_host.balance_ok())
        self.assertEqual(Simulation.restore(sim_host.save()).save(), sim_host.save())

        # Сопротивление оккупанта через occupation_policy в society_valley: разный состав групп -> разный приход поддержки
        sim = Simulation(cfg_base())
        ds_g, dr_g = sim.society.occupation_shift('грань', 'alpha')
        ds_k, dr_k = sim.society.occupation_shift('крепость', 'alpha')
        self.assertNotEqual((ds_g, dr_g), (ds_k, dr_k))
        self.assertEqual(dr_g, -ds_g)
        self.assertEqual(dr_k, -ds_k)
        sim.run(6)
        occ_states = [e['states'] for rec in sim.journal for e in rec['entries'] if e['kind'] == 'occupation_state']
        self.assertTrue(occ_states)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_visibility_only_own_nodes_and_rebellion_tendency(self):
        sim = Simulation(cfg_base())
        sim.run(3)
        va = sim.inspect('alpha', False)['society']
        vb = sim.inspect('beta', False)['society']
        self.assertIn('долина', va)
        self.assertNotIn('сосед', va)
        self.assertIn('сосед', vb)
        self.assertNotIn('долина', vb)
        self.assertGreater(sim.society.rebellion_tendency('грань', 'beta'), 0)


class ChannelDiffusionTests(unittest.TestCase):
    def test_voluntary_diffusion_monotone_and_pressure_zero(self):
        cfg = cfg_base()
        society_cfg(cfg)['channels'].pop('принуд_сдвиг')
        sim = Simulation(cfg)
        init_share = sim.society.shares['долина']['переселенцы']
        vals = [init_share]
        for _ in range(6):
            sim.run(1)
            vals.append(sim.society.shares['долина']['переселенцы'])
            self.assertEqual(sim.society.pressure['долина'], 0.0)
        self.assertEqual(vals, sorted(vals))
        self.assertLess(vals[1], vals[-1])
        self.assertTrue(0 < vals[2] < 1_000_000)
        self.assertTrue(sim.balance_ok())
        # Продолжение со снимка 3-го хода побайтово равно непрерывному прогону (без мгновенного глобального перескока)
        mid = Simulation(cfg)
        mid.run(3)
        restored = Simulation.restore(mid.save())
        self.assertEqual(restored.save(), mid.save())
        restored.run(7)
        ref = Simulation(cfg)
        ref.run(10)
        self.assertEqual(restored.save(), ref.save())

    def test_forced_assimilation_rising_resistance_and_trust_loss(self):
        cfg = cfg_base()
        society_cfg(cfg)['channels'].pop('контакт')
        society_cfg(cfg)['channels']['принуд_сдвиг']['nodes'] = ['долина']
        sim = Simulation(cfg)
        sim.run(12)
        ch_ev = [e for e in all_events(sim, 'society_channel')
                 if e.get('channel') == 'принуд_сдвиг' and e.get('node') == 'долина']
        self.assertGreaterEqual(len(ch_ev), 10)
        self.assertLess(ch_ev[-1]['factor'], ch_ev[0]['factor'] / 2)
        self.assertLess(ch_ev[-1]['moved_ppm'], ch_ev[0]['moved_ppm'])
        self.assertLess(sim.society.att_shift['долина']['коренные'], -15)
        self.assertGreater(sim.society.shares['долина']['переселенцы'], 200_000)
        self.assertEqual(sum(sim.society.shares['долина'].values()), 1_000_000)
        self.assertTrue(sim.council.balance_ok() and sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_channel_unpaid_stops_effect_and_cost_validation(self):
        cfg = cfg_base()
        society_cfg(cfg)['channels'].pop('контакт')
        ch = society_cfg(cfg)['channels']['принуд_сдвиг']
        ch['nodes'] = ['долина']
        ch['cost'] = {'admin': 200}  # пул admin 300 хватит лишь на 1 ход из 5
        cfg['actors']['alpha']['resources']['admin'] = 250
        sim = Simulation(cfg)
        sim.run(6)
        unpaid = [e for e in all_events(sim, 'society_channel') if e.get('phase') == 'unpaid']
        self.assertTrue(unpaid)
        last_pressure = sim.society.pressure['долина']
        sim.run(3)
        self.assertEqual(sim.society.pressure['долина'], max(0.0, round(last_pressure - 0.03, 4)))
        self.assertTrue(sim.balance_ok())

        bad = cfg_base()
        society_cfg(bad)['channels']['принуд_сдвиг']['cost'] = {'admin': 2}  # payer задан, но проверим payer=None с cost
        society_cfg(bad)['channels']['принуд_сдвиг']['payer'] = None
        with self.assertRaises(ValueError):
            Simulation(bad)


class GroupPolicyTests(unittest.TestCase):
    def two_branches(self, turns=14):
        c_eq = cfg_base()
        s_eq = Simulation(c_eq)
        s_eq.run(turns)
        c_co = cfg_base()
        society_cfg(c_co)['policy_changes'] = [
            {'turn': 1, 'polity': 'alpha', 'policy': 'принуждение', 'target': 'all'},
        ]
        s_co = Simulation(c_co)
        s_co.run(turns)
        return s_eq, s_co

    def test_coercion_short_tax_profit_vs_long_legitimacy_desertion_and_trust(self):
        s_eq, s_co = self.two_branches(14)
        tax_eq = sum(e['collected'] for rec in s_eq.journal[:5] for e in rec['entries'] if e['kind'] == 'fiscal_tax')
        tax_co = sum(e['collected'] for rec in s_co.journal[:5] for e in rec['entries'] if e['kind'] == 'fiscal_tax')
        self.assertGreater(tax_co, tax_eq)  # краткосрочный налоговый доход выше

        self.assertLess(s_co.institutions.state['alpha']['legitimacy'], s_eq.institutions.state['alpha']['legitimacy'])
        self.assertLess(s_co.society.reputation['alpha'], s_eq.society.reputation['alpha'])
        des_eq = sum(sum(e['troop_losses'].values()) for e in all_events(s_eq, 'unit_desertion'))
        des_co = sum(sum(e['troop_losses'].values()) for e in all_events(s_co, 'unit_desertion'))
        self.assertGreater(des_co, des_eq)
        # Производительность труда на рецептах тоже падает при принуждении
        self.assertLess(s_co.recipes.total_out.get('изделие', 0), s_eq.recipes.total_out.get('изделие', 0))
        self.assertTrue(s_co.balance_ok() and s_eq.balance_ok())
        self.assertEqual(Simulation.restore(s_co.save()).save(), s_co.save())

    def test_warmup_stages_and_factors(self):
        cfg = cfg_base()
        society_cfg(cfg)['policy_changes'] = [
            {'turn': 1, 'polity': 'alpha', 'policy': 'принуждение', 'target': 'all'},
        ]
        sim = Simulation(cfg)
        sim.run(1)
        f1 = sim.society.tax_policy_factor('долина')
        sim.run(2)
        f3 = sim.society.tax_policy_factor('долина')
        self.assertLess(f1, f3)
        self.assertLess(f3, 1.6 + 1e-6)
        stage_ev = [e for e in all_events(sim, 'society_policy') if e.get('phase') == 'active']
        self.assertTrue(any(e['stage'] == 1 for e in stage_ev) and any(e['stage'] == 2 for e in stage_ev))
        self.assertTrue(sim.balance_ok())

    def test_policy_migration_push_drives_demography_flow(self):
        def run_with_push(policy_key):
            cfg = cfg_base()
            cfg['demography'] = {
                'groups': {'pop': 1.0}, 'defaults': {
                    'birth_per_mille': 0, 'death_per_mille': 0, 'hungry_death_per_mille': 0,
                },
                'migration': {
                    'per_turn': 5, 'rate': 0.1, 'min_pop': 5, 'transit_turns': 1,
                    'max_hops': 4, 'min_push': 0.5,
                    'allow': {'столица': ['сосед'], 'долина': [], 'грань': [], 'крепость': [], 'сосед': []},
                },
            }
            if policy_key is not None:
                society_cfg(cfg)['policy_changes'] = [
                    {'turn': 1, 'polity': 'alpha', 'policy': policy_key, 'target': 'all'}
                ]
                society_cfg(cfg)['policy_templates'][policy_key]['migration_push'] = 3.0
            sim = Simulation(cfg)
            sim.run(8)
            departed = sum(e['migrants'] for e in all_events(sim, 'demography_departed') if e['origin'] == 'столица')
            return departed, sim

        d_none, s_none = run_with_push(None)
        d_push, s_push = run_with_push('принуждение')
        self.assertEqual(d_none, 0)
        self.assertGreater(d_push, 0)
        self.assertTrue(s_push.balance_ok())
        self.assertEqual(Simulation.restore(s_push.save()).save(), s_push.save())

    def test_policy_unpaid_and_privilege_differential_trust(self):
        cfg = cfg_base()
        cfg['actors']['alpha']['resources']['admin'] = 0
        society_cfg(cfg)['policy_changes'] = [
            {'turn': 1, 'polity': 'alpha', 'policy': 'равные_права', 'target': 'all'},
        ]
        sim = Simulation(cfg)
        sim.run(4)
        self.assertTrue(all_events(sim, 'society_policy_unpaid'))
        self.assertEqual(sim.society.tax_policy_factor('долина'), 1.0)
        self.assertEqual(sim.society.reputation['alpha'], 50.0)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        cfg_p = cfg_base()
        society_cfg(cfg_p)['policy_templates']['привилегия'] = {
            'cost': {'admin': 1}, 'attitude_delta': 4.0, 'other_attitude_delta': -2.0, 'warmup_turns': 1,
        }
        society_cfg(cfg_p)['policy_changes'] = [
            {'turn': 1, 'polity': 'alpha', 'policy': 'привилегия', 'target': 'ремесло'},
        ]
        sp = Simulation(cfg_p)
        sp.run(6)
        att = sp.society.att_shift['столица']
        self.assertGreater(att['ремесло'], att['коренные'])
        self.assertGreater(att['ремесло'], att['переселенцы'])


class KnowledgeTests(unittest.TestCase):
    def test_all_unlock_results_and_recipe_gate(self):
        sim0 = Simulation(cfg_base())
        self.assertFalse(sim0.knowledge.recipe_unlocked('продвинутый_цех'))
        plan0, _ = sim0.effects._plan('alpha', 'эффект_открытие', 'alpha', 0)
        self.assertIsNotNone(plan0)  # отклонён до разблокировки

        sim = Simulation(cfg_base())
        for _ in range(10):
            sim.run(1)
            self.assertTrue(sim.balance_ok() and sim.council.balance_ok())
            r = Simulation.restore(sim.save())
            self.assertEqual(r.save(), sim.save())
            self.assertEqual(r.units.troops.types['страж'].quality, sim.units.troops.types['страж'].quality)
            self.assertEqual(r.recon.reliability['пост_канал'], sim.recon.reliability['пост_канал'])

        self.assertIn('цех_рецепт', sim.knowledge.known['alpha'])
        self.assertIn('приборный_проект', sim.knowledge.known['alpha'])
        self.assertTrue(sim.knowledge.recipe_unlocked('продвинутый_цех'))
        self.assertGreater(sim.recipes.total_out.get('изделие_2', 0), 0)
        plan1, _ = sim.effects._plan('alpha', 'эффект_открытие', 'alpha', sim.turn)
        self.assertIsNone(plan1)
        self.assertEqual(sim.units.troops.types['страж'].quality, 125)
        self.assertEqual(sim.mobility.profiles['линия'].locomotion, 'flight')
        self.assertEqual(sim.resources.sources['источник_заряда'].recovery, 3)
        self.assertEqual(sim.recon.channels['пост_канал']['radius'], 2)
        self.assertEqual(sim.recon.reliability['пост_канал'], 85)

    def test_recipe_locked_when_project_cannot_run(self):
        cfg = cfg_base()
        know_cfg(cfg)['site_tags'] = {}  # нет тега школы -> приборный проект встаёт, а рецептный цех пусть стартует без тега
        cfg['actors']['alpha']['resources']['запас'] = 3  # хватит на 1 шаг цех_рецепт (cost 2), дальше не хватит
        sim = Simulation(cfg)
        sim.run(5)
        paused_cost = [e for e in all_events(sim, 'knowledge_paused') if e['reason'] == 'cost']
        paused_req = [e for e in all_events(sim, 'knowledge_paused') if e['reason'] == 'requires']
        self.assertTrue(paused_cost and paused_req)
        self.assertFalse(sim.knowledge.done['приборный_проект'])
        self.assertTrue(sim.council.balance_ok() and sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        cfg_l = cfg_base()
        cfg_l['knowledge']['projects']['цех_рецепт']['requires_tags'] = ['отсутствующий_тег']
        s_l = Simulation(cfg_l)
        s_l.run(6)
        self.assertEqual(s_l.knowledge.progress['цех_рецепт'], 0)
        self.assertFalse(s_l.knowledge.recipe_unlocked('продвинутый_цех'))
        self.assertTrue(any(e['reason'] == 'knowledge' for e in all_events(s_l, 'recipe_blocked')))
        self.assertEqual(s_l.recipes.total_out.get('изделие_2', 0), 0)

    def test_requires_skill_cadres_gate(self):
        cfg = cfg_base()
        cfg['labor'] = {'workers': {n: 20 for n in cfg['nodes']}, 'skills': {'мастер': {'rank': 1, 'share': 1.0}}}
        # Обновим рецепты без skill, чтобы не зависели от skills
        cfg['recipes']['базовый_цех']['workers'] = 0
        know_cfg(cfg)['projects']['цех_рецепт']['requires_skill'] = {'skill': 'мастер', 'min_workers': 500}
        sim = Simulation(cfg)
        sim.run(4)
        self.assertEqual(sim.knowledge.progress['цех_рецепт'], 0)
        self.assertTrue(any(e['reason'] == 'requires' for e in all_events(sim, 'knowledge_paused')))

    def test_network_diffusion_vs_isolation_and_range_on_same_seed(self):
        def make(range_hops, with_channel=True):
            cfg = cfg_base()
            know_cfg(cfg)['projects']['сетевой_проект'] = {
                'owner': 'alpha', 'node': 'грань', 'duration': 2, 'starts': 1, 'result': {},
            }
            if with_channel:
                know_cfg(cfg)['channels'] = {
                    'обмен': {'projects': ['сетевой_проект'], 'from_nodes': ['крепость'],
                              'to_nodes': ['сосед'], 'range': range_hops, 'chance': 0.8},
                }
            sim = Simulation(cfg)
            sim.run(30)
            return sim

        # Крепость до соседа 4 ребра: при range=2 знания не доходят, при range=4 доходят, без канала — изоляция
        near = make(2)
        far = make(4)
        iso = make(4, with_channel=False)
        self.assertNotIn('сетевой_проект', near.knowledge.known['beta'])
        self.assertIn('сетевой_проект', far.knowledge.known['beta'])
        self.assertNotIn('сетевой_проект', iso.knowledge.known['beta'])
        diff_ev = [(rec['turn'], e) for rec in far.journal for e in rec['entries']
                   if e['kind'] == 'knowledge_diffused' and e['project'] == 'сетевой_проект']
        self.assertTrue(diff_ev)
        self.assertGreaterEqual(min(rec_turn for rec_turn, _ in diff_ev), 2)
        self.assertLess(min(rec_turn for rec_turn, _ in diff_ev), 30)
        self.assertTrue(far.balance_ok())
        self.assertEqual(Simulation.restore(far.save()).save(), far.save())

    def test_espionage_transfers_knowledge_via_covert(self):
        f = scenario('fog_front')
        base_sim = Simulation(f)
        holder_p = f['map']['places']['переправа']['owner']
        tkind = next(iter(base_sim.units.troops.types))
        f['knowledge'] = {
            'initial_known': {holder_p: ['секрет_ремесла']},
            'espionage': {'chance': 1.0, 'max_per_op': 2},
            'projects': {'секрет_ремесла': {'owner': holder_p, 'duration': 1, 'starts': 99,
                                             'result': {'troop_quality': {tkind: 1.3}}}},
        }
        prof = json.loads((ROOT / 'profiles/fog_front_mock.json').read_text(encoding='utf-8'))
        sim = Simulation(f)
        configure_strategy(sim, prof, False, sim.note)
        sim.run(6)
        stolen = all_events(sim, 'knowledge_stolen')
        self.assertTrue(stolen)
        self.assertEqual(stolen[0]['project'], 'секрет_ремесла')
        other = 'west' if holder_p == 'east' else 'east'
        self.assertIn('секрет_ремесла', sim.knowledge.known[other])
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
        self.assertTrue(sim.balance_ok())

        # Без блока espionage тот же шпионаж не переносит проект
        f_no = deepcopy(f)
        f_no['knowledge'].pop('espionage')
        sim_no = Simulation(f_no)
        configure_strategy(sim_no, prof, False, sim_no.note)
        sim_no.run(6)
        self.assertFalse(all_events(sim_no, 'knowledge_stolen'))

    def test_capture_transfer_vs_loss_rules(self):
        for keep_chance in (1.0, 0.0):
            sv = cfg_base()
            know_cfg(sv)['projects']['сетевой_проект'] = {
                'owner': 'alpha', 'node': 'грань', 'duration': 1, 'starts': 1, 'result': {},
            }
            know_cfg(sv).pop('channels', None)
            sv['institutions'] = {'polities': {'alpha': {
                'stability': {'legitimacy': 60, 'legitimacy_policy_weights': {}, 'unrest_policy_weights': {'tax_level': 20}},
                'policies': {'tax_level': 1.0},
                'factions': {'ф': {'support': 50, 'weights': {}}},
                'organs': {'о': {'seats': 1, 'quorum': 1, 'majority': 1}},
                'disorders': {'nodes': ['грань'], 'strike_at': 5, 'tax_refusal_at': 90, 'disobey_at': 90,
                              'rebellion_at': 30, 'clear_at': 2, 'rebellion': 'secede', 'secede_target': 'beta',
                              'post_secede_drop': 50},
            }}}
            society_cfg(sv)['policy_changes'] = []
            society_cfg(sv)['active_policies'] = {}
            know_cfg(sv)['capture'] = {'keep_chance': keep_chance, 'origin_keeps': False}
            sim = Simulation(sv)
            sim.run(8)
            cap = all_events(sim, 'knowledge_captured')
            self.assertTrue(cap)
            self.assertEqual(cap[0]['transferred'], keep_chance > 0)
            self.assertNotIn('сетевой_проект', sim.knowledge.known['alpha'])
            if keep_chance > 0:
                self.assertIn('сетевой_проект', sim.knowledge.known['beta'])
            else:
                self.assertNotIn('сетевой_проект', sim.knowledge.known['beta'])
            self.assertTrue(sim.balance_ok())
            self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_knowledge_visibility_and_tamper_rejected(self):
        sim = Simulation(cfg_base())
        sim.run(3)
        vk_b = sim.inspect('beta', False)['knowledge']
        vk_a = sim.inspect('alpha', False)['knowledge']
        self.assertEqual(vk_b, {})
        self.assertTrue(vk_a)
        bad = deepcopy(sim.save())
        bad['state']['knowledge']['known']['beta'] = ['цех_рецепт']
        with self.assertRaises(ValueError):
            Simulation.restore(bad)
        bad2 = deepcopy(sim.save())
        bad2['state']['knowledge']['progress']['цех_рецепт'] = 99
        with self.assertRaises(ValueError):
            Simulation.restore(bad2)


class SocietyValidationCliTests(unittest.TestCase):
    def test_invalid_society_and_knowledge_configs_no_side_effects(self):
        bad1 = cfg_base()
        society_cfg(bad1)['groups'] = ['дубль', 'дубль']
        snap1 = deepcopy(bad1)
        with self.assertRaises(ValueError):
            Simulation(bad1)
        self.assertEqual(bad1, snap1)

        bad2 = cfg_base()
        society_cfg(bad2)['channels']['принуд_сдвиг']['target_group'] = 'нет_группы'
        with self.assertRaises(ValueError):
            Simulation(bad2)

        bad3 = cfg_base()
        know_cfg(bad3)['locked_recipes'] = ['несуществующий_рецепт']
        snap3 = deepcopy(bad3)
        with self.assertRaises(ValueError):
            Simulation(bad3)
        self.assertEqual(bad3, snap3)

        bad4 = cfg_base()
        know_cfg(bad4)['projects']['цех_рецепт']['owner'] = 'чужой'
        with self.assertRaises(ValueError):
            Simulation(bad4)

    def test_manual_pause_and_cli_run_resume_replay(self):
        cfg = cfg_base()
        sim = Simulation(cfg)
        sim.strategy.configure({'alpha': HumanAgent(), 'beta': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        doc = sim.save()
        self.assertIn('planning', doc)
        self.assertTrue(Simulation.restore(doc).save() == doc)

        profile = ROOT / 'profiles/society_valley_mock.json'
        scen = ROOT / 'scenarios/society_valley.json'
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            full, part, res, rep = tmp / 'f.json', tmp / 'p.json', tmp / 'r.json', tmp / 'rep.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *map(str, args)],
                                      capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

            cli('run', scen, '--turns', '14', '--strategy', profile, '--save', full)
            cli('run', scen, '--turns', '5', '--strategy', profile, '--save', part)
            cli('resume', part, '--turns', '9', '--strategy', profile, '--save', res)
            cli('resume', part, '--turns', '9', '--replay', full, '--save', rep)
            self.assertEqual(full.read_bytes(), res.read_bytes())
            self.assertEqual(full.read_bytes(), rep.read_bytes())

            plain_f, plain_p, plain_r = tmp / 'pf.json', tmp / 'pp.json', tmp / 'pr.json'
            cli('run', scen, '--turns', '14', '--save', plain_f)
            cli('run', scen, '--turns', '6', '--save', plain_p)
            cli('resume', plain_p, '--turns', '8', '--save', plain_r)
            self.assertEqual(plain_f.read_bytes(), plain_r.read_bytes())


if __name__ == '__main__':
    unittest.main()
