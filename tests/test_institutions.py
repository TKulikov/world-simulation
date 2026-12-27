"""Институты власти этапа 10: органы (10.1), фракции (10.2), легитимность/бунты/режим (10.3), регионы (10.4)."""

from copy import deepcopy
from types import SimpleNamespace
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from world_simulation.core.persistence import read_json
from world_simulation.core.simulation import Simulation
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent
from tests.support import ROOT, scenario


def cfg_base():
    return scenario('polity_council')


def alpha_pol(cfg):
    return cfg['institutions']['polities']['alpha']


def events(sim, kind):
    return [e for rec in sim.journal for e in rec['entries'] if e['kind'] == kind]


class OrganProcedureTests(unittest.TestCase):
    def test_republic_two_chambers_election_and_quorum_majority(self):
        sim = Simulation(cfg_base())
        sim.run(6)
        self.assertTrue(all_events := events(sim, 'organ_vote'))
        senate_votes = [e for e in all_events if e['organ'] == 'senate']
        self.assertTrue(senate_votes)
        for e in senate_votes:
            for row in e['results'].values():
                self.assertEqual(row['yes'] + row['no'] + row['vacant'], 6)
                if row['pass']:
                    self.assertGreaterEqual(row['yes'], 4)
                    self.assertTrue(row['yes'] + row['no'] >= 4)
        laws = events(sim, 'institution_law')
        outcomes = {e['proposal']: e['outcome'] for e in laws}
        self.assertEqual(outcomes.get('снижение_подати'), 'rejected')
        self.assertEqual(outcomes.get('тяжёлая_дань'), 'enacted')
        self.assertEqual(sim.council.goals['alpha'][0].minimum, 60)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        r = Simulation.restore(sim.save())
        self.assertEqual(r.council.goals['alpha'][0].minimum, 60)
        r.run(10)
        self.assertTrue(r.balance_ok())

    def test_monarchy_appoint_and_ruler_veto(self):
        cfg = cfg_base()
        pol = alpha_pol(cfg)
        pol['organs'] = {
            'королевский_совет': {
                'seats': 3, 'formation': 'appoint', 'appoint_faction': 'аристократия',
                'holders': ['купцы', 'купцы', 'аристократия'],
                'quorum': 2, 'majority': 2, 'term_turns': 20, 'vote_every': 1,
            },
        }
        pol['enact'] = {'mode': 'all', 'ruler_veto': True}
        pol['factions']['аристократия']['weights'] = {'anti': -1}
        pol['factions']['купцы']['weights'] = {'trade': 1}
        pol['factions']['армия']['weights'] = {}
        pol['proposals'] = [
            {'id': 'приемлемый', 'vector': {'trade': 2, 'anti': 0.5}, 'policy_delta': {'tax_level': -0.03}, 'propose_on': [1]},
            {'id': 'вето_дворца', 'vector': {'trade': 2, 'anti': 5}, 'policy_delta': {'tax_level': 0.05}, 'propose_on': [1]},
        ]
        sim = Simulation(cfg)
        sim.run(4)
        laws = {e['proposal']: e for e in events(sim, 'institution_law')}
        self.assertEqual(laws['приемлемый']['outcome'], 'enacted')
        self.assertEqual(laws['вето_дворца']['outcome'], 'rejected')
        self.assertTrue(laws['вето_дворца'].get('ruler_veto'))
        self.assertEqual(laws['вето_дворца']['votes']['королевский_совет']['yes'], 2)
        self.assertTrue(all(r['pass'] for r in laws['вето_дворца']['votes'].values()))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_rotation_oligarchy_veto_and_ai_council_variant_on_same_seed(self):
        def run(veto_factions, majority):
            cfg = cfg_base()
            pol = alpha_pol(cfg)
            pol['organs'] = {
                'коллегия': {
                    'seats': 4, 'formation': 'rotation', 'term_turns': 20,
                    'holders': ['аристократия', 'армия', 'купцы', 'аристократия'],
                    'quorum': 4, 'majority': majority, 'veto_factions': veto_factions, 'vote_every': 1,
                },
            }
            pol['enact'] = {'mode': 'all'}
            pol['proposals'] = [{'id': 'дело', 'vector': {'спец': 1}, 'policy_delta': {'corruption': 0.1}, 'propose_on': [1]}]
            pol['factions']['аристократия']['weights'] = {'спец': 10}
            pol['factions']['купцы']['weights'] = {'спец': 10}
            pol['factions']['армия']['weights'] = {'спец': -20}
            sim = Simulation(cfg)
            sim.run(3)
            law = events(sim, 'institution_law')[0]
            return law, sim

        law_veto, sim_v = run(['армия'], 3)
        law_open, sim_o = run([], 3)
        self.assertEqual(law_veto['outcome'], 'rejected')
        self.assertEqual(law_open['outcome'], 'enacted')
        self.assertEqual(sim_v.institutions.state['alpha']['policies'].get('corruption'), 0.1)
        self.assertGreater(sim_o.institutions.state['alpha']['policies']['corruption'], 0.1)
        self.assertEqual(Simulation.restore(sim_v.save()).save(), sim_v.save())

    def test_rotation_term_changes_seats_deterministically_and_quorum_fail(self):
        cfg = cfg_base()
        pol = alpha_pol(cfg)
        pol['organs'] = {
            'трибунат': {'seats': 3, 'formation': 'rotation', 'term_turns': 2, 'holders': None,
                         'quorum': 3, 'majority': 3, 'vote_every': 1},
        }
        pol['proposals'] = []
        sim = Simulation(cfg)
        sim.run(6)
        reforms = events(sim, 'organ_reformed')
        self.assertTrue(any(e['reason'] == 'term_rotation' for e in reforms))
        holders = sim.institutions.state['alpha']['organs']['трибунат']
        self.assertEqual(len(holders), 3)

        # Порог кворума выше явки при вакансиях -> нет принятия
        cfg_q = cfg_base()
        pq = alpha_pol(cfg_q)
        pq['organs'] = {'узкий': {'seats': 5, 'formation': 'election', 'holders': ['аристократия', None, None, None, None],
                                  'quorum': 4, 'majority': 3, 'vote_every': 1}}
        sim_q = Simulation(cfg_q)
        sim_q.run(3)
        law = [e for e in events(sim_q, 'institution_law') if e['outcome'] != 'expired']
        self.assertTrue(law and all(e['outcome'] == 'rejected' for e in law))
        self.assertTrue(sim_q.balance_ok())

    def test_three_forms_on_one_scenario_and_legacy_council_mandate_compatible(self):
        # Три конфигурации одного базового сценария описывают республику, монархию и коллегию без смены кода
        republic = cfg_base()
        monarchy = cfg_base()
        mp = alpha_pol(monarchy)
        mp['organs'] = {'двор': {'seats': 2, 'formation': 'inherit', 'appoint_faction': 'аристократия',
                                  'quorum': 2, 'majority': 2, 'term_turns': 5}}
        oligarchy = cfg_base()
        alpha_pol(oligarchy)['organs'] = {'директорат': {'seats': 4, 'formation': 'rotation', 'term_turns': 3,
                                                          'quorum': 2, 'majority': 2}}
        for cfg in (republic, monarchy, oligarchy):
            sim = Simulation(cfg)
            sim.run(6)
            self.assertTrue(sim.balance_ok())
            self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Совместимость с прежним council_mandate
        def mandate_fixture():
            data = read_json(ROOT / 'scenarios' / 'river_crossing.json')
            data['actors']['west']['resources'] = {'treasury': 4}
            data['government_profiles'] = {
                'west': dict(source='Устав переправы', succession='election', autonomy='forces',
                             reserve='treasury', center='Совет', local='Службы',
                             offices={'head': 'Глава', 'deputy': 'Заместитель'}),
            }
            data['council_mandate'] = dict(
                version=1, actor='west', target='переправа', chair='harbor', command='harbor',
                quorum=1, majority=1, support_threshold=40, service_floor=4, report_age=2,
                report_confidence=60, emergency_vacancies=1, successor_resource='treasury',
                evidence_source='решение совета переправы',
                opportunity_facts=['crossing_clear', 'crossing_closed'],
                threat_facts=['rising_water', 'falling_water'],
                houses={'harbor': dict(name='Пристань', head='head', deputy='deputy',
                                       preference=0, opportunity=50, shortage=0, threat=30,
                                       deputy_preference=0, work='repair', motive='Удержать переправу',
                                       units=['west_patrol'])},
            )
            data['crises'] = {
                'occupation': dict(subject='west', node='переправа', source='Устав переправы',
                                   mode='formation_presence', earliest=1, interval=2, effects={},
                                   witnesses={'east': 1}, presence_required='Дозор ещё не прибыл'),
            }
            data['crisis_orders'] = [dict(turn=1, crisis='occupation', decision='activate')]
            data['unit_orders'] = [
                dict(turn=turn, authority='west', unit='west_patrol', action='move', target='переправа')
                for turn in (1, 2)
            ]
            return data

        m_plain = mandate_fixture()
        sim_plain = Simulation(m_plain)
        sim_plain.run(6)
        self.assertIsNotNone(sim_plain.politics.mandate)
        self.assertIsNone(sim_plain.institutions)

        m_both = mandate_fixture()
        m_both['institutions'] = {
            'polities': {
                'west': {
                    'factions': {'ф1': {'support': 50, 'weights': {'a': 1}}, 'ф2': {'support': 50, 'weights': {'a': -1}}},
                    'organs': {'совет': {'seats': 4, 'formation': 'election', 'term_turns': 4, 'quorum': 2, 'majority': 2}},
                    'proposals': [{'id': 'p1', 'vector': {'a': 1}, 'propose_on': [1]}],
                }
            }
        }
        sim_both = Simulation(m_both)
        sim_both.run(6)
        self.assertIsNotNone(sim_both.politics.mandate)
        self.assertIsNotNone(sim_both.institutions)
        self.assertTrue(sim_both.balance_ok())
        self.assertEqual(Simulation.restore(sim_both.save()).save(), sim_both.save())


class FactionAndGoalTests(unittest.TestCase):
    def test_council_decision_changes_with_faction_balance_same_seed(self):
        def run_support(noble, merch):
            cfg = cfg_base()
            p = alpha_pol(cfg)
            p['factions']['аристократия']['support'] = noble
            p['factions']['купцы']['support'] = merch
            p['factions']['армия']['support'] = 5
            p['organs'] = {'senate': {'seats': 9, 'formation': 'election', 'term_turns': 10,
                                      'quorum': 5, 'majority': 5, 'vote_every': 1}}
            p['proposals'] = [{'id': 'дань_для_армии', 'vector': {'tax': 1}, 'policy_delta': {'tax_level': 0.2}, 'propose_on': [1]}]
            sim = Simulation(cfg)
            sim.run(3)
            return events(sim, 'institution_law')[0]['outcome'], sim

        out_low, _ = run_support(5, 90)
        out_high, sim_high = run_support(90, 5)
        self.assertEqual(out_low, 'rejected')
        self.assertEqual(out_high, 'enacted')
        self.assertTrue(sim_high.balance_ok())

    def test_faction_support_reasons_from_policies_war_and_influence(self):
        sim = Simulation(cfg_base())
        sim.run(8)
        fac_ev = events(sim, 'institution_faction')
        self.assertTrue(fac_ev)
        for e in fac_ev:
            self.assertIn('policy_part', e)
            self.assertIn('req_part', e)
            self.assertIn('war_part', e)
            self.assertAlmostEqual(e['delta'], e['support'] - e['before'], places=3)
        # Налоговая чувствительность купцов: рост tax_level снижает поддержку купцов сильнее, чем поддержку армии
        high_tax = cfg_base()
        alpha_pol(high_tax)['policies']['tax_level'] = 0.6
        alpha_pol(high_tax)['factions']['купцы']['requirements'] = []
        s_hi = Simulation(high_tax)
        s_hi.run(4)
        merchant_ev = [e for e in events(s_hi, 'institution_faction') if e['faction'] == 'купцы']
        self.assertTrue(merchant_ev and all(e['delta'] < 0 for e in merchant_ev))

    def test_mandate_floor_removes_unpopular_faction_seats(self):
        cfg = cfg_base()
        p = alpha_pol(cfg)
        p['faction_mandate_floor'] = 40
        p['factions']['купцы']['support'] = 10
        sim = Simulation(cfg)
        sim.run(1)
        self.assertTrue(any(e['kind'] == 'mandate_lost' and 'купцы' in e['factions'] for e in sim.journal[0]['entries']))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_goal_overlay_combines_institutions_and_demography_tiers(self):
        from tests.test_economy import chain_cfg

        cfg = chain_cfg()
        cfg['actors']['west']['goals'] = [
            {'id': 'g_tool', 'resource': 'инструменты', 'minimum': 10, 'priority': 1, 'deadline': 500, 'review_every': 5},
        ]
        cfg['demography'] = {
            'groups': {'работники': 1.0}, 'labor_group': 'работники',
            'defaults': {'birth_per_mille': 0, 'death_per_mille': 0, 'hungry_death_per_mille': 0},
            'tiers': {
                'order': ['low', 'high'], 'initial': 'high',
                'levels': {
                    'low': {'min_population': 0, 'goal_minimum': {}},
                    'high': {'min_population': 0, 'goal_minimum': {'инструменты': 500}},
                },
            },
        }
        cfg['institutions'] = {
            'polities': {
                'west': {
                    'factions': {'f1': {'support': 60, 'weights': {'x': 5}}},
                    'organs': {'sovet': {'seats': 3, 'formation': 'appoint', 'appoint_faction': 'f1', 'quorum': 2, 'majority': 2}},
                    'proposals': [{'id': 'goal_law', 'vector': {'x': 1}, 'goal_minimum': {'инструменты': 900},
                                   'propose_on': [1], 'law_turns': 3}],
                }
            }
        }
        sim = Simulation(cfg)
        sim.run(2)
        goal = next(g for g in sim.council.goals['west'] if g.resource == 'инструменты')
        self.assertEqual(goal.minimum, 900)
        self.assertEqual(Simulation.restore(sim.save()).council.goals, sim.council.goals)
        sim.run(5)
        goal2 = next(g for g in sim.council.goals['west'] if g.resource == 'инструменты')
        self.assertEqual(goal2.minimum, 500)
        self.assertTrue(sim.balance_ok())

class StabilityAndRegimeTests(unittest.TestCase):
    def crisis_cfg(self, response_mode='none', rebellion='autonomy'):
        cfg = cfg_base()
        p = alpha_pol(cfg)
        p['disorders'].update({
            'nodes': ['округ'], 'strike_at': 15, 'tax_refusal_at': 25, 'disobey_at': 35,
            'rebellion_at': 90, 'clear_at': 10, 'rebellion': rebellion, 'secede_target': 'beta',
            'strike_output_factor': 0.25, 'tax_refusal_factor': 0.1,
        })
        p['stability']['unrest_policy_weights'] = {'tax_level': 80}
        p['stability']['legitimacy_policy_weights'] = {'tax_level': 0}
        p['policies']['tax_level'] = 0.3
        p['response'] = {'mode': response_mode, 'unrest_at': 25, 'legitimacy_at': 30, 'cooldown_turns': 3,
                         'rearm_unrest': 12, 'reform_unrest_drop': 20, 'reform_legitimacy_gain': 8,
                         'reform_policy_delta': {'tax_level': -0.05},
                         'repress_unrest_drop': 25, 'repress_legitimacy_loss': 12, 'repress_policy_add': 1}
        return cfg

    def test_disorder_strike_reduces_output_and_tax_refusal_reduces_fiscal_once_per_crisis(self):
        sim = Simulation(self.crisis_cfg('none', 'autonomy'))
        sim.run(8)
        dis = [e for e in events(sim, 'institution_disorder') if e['node'] == 'округ']
        kinds = [e['disorder'] for e in dis]
        self.assertIn('strike', kinds)
        self.assertIn('tax_refusal', kinds)
        # Каждый тип события беспорядка сработал максимум один раз за кризисную эпизоду без просадки ниже clear_at
        episodes = []
        cur = []
        for rec in sim.journal:
            for e in rec['entries']:
                if e['kind'] == 'institution_disorder' and e['node'] == 'округ':
                    cur.append(e['disorder'])
                if e['kind'] == 'institution_crisis' and e['node'] == 'округ' and e['phase'] == 'resolved':
                    episodes.append(cur)
                    cur = []
        for ep in episodes + ([cur] if cur else []):
            self.assertEqual(len(ep), len(set(ep)))

        # Сравнение выпуска цеха на округе в стачке и без стачки при одном seed
        base_plain = cfg_base()
        base_plain.pop('institutions')
        s_ref = Simulation(base_plain)
        s_ref.run(6)
        self.assertGreater(s_ref.recipes.total_out.get('изделие', 0), sim.recipes.total_out.get('изделие', 0))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_tax_factor_and_local_rights_change_fiscal_collection(self):
        inst_only = Simulation(cfg_base())
        inst_only.run(4)
        self.assertAlmostEqual(inst_only.institutions.tax_factor('округ'), 0.6)

        # Отзыв права на налог и снижение автономии меняют tax_factor и реальный сбор
        reformed = cfg_base()
        p = alpha_pol(reformed)
        p['reforms'] = [
            {'turn': 2, 'node': 'округ', 'action': 'set_autonomy', 'autonomy': 0},
            {'turn': 3, 'node': 'округ', 'action': 'revoke_right', 'right': 'tax'},
        ]
        sim_r = Simulation(reformed)
        sim_r.run(1)
        f_early = sim_r.institutions.tax_factor('округ')
        self.assertLess(f_early, 1.0)
        sim_r.run(3)
        self.assertEqual(sim_r.institutions.tax_factor('округ'), 1.0)
        self.assertEqual(Simulation.restore(sim_r.save()).save(), sim_r.save())

    def test_garrison_disobedience_blocks_orders_without_unit_teleport(self):
        cfg = self.crisis_cfg('none', 'autonomy')
        # Поднимем дисобей до низкого порога и подадим приказ на ход 3
        alpha_pol(cfg)['disorders']['disobey_at'] = 15
        alpha_pol(cfg)['disorders']['tax_refusal_at'] = 40
        alpha_pol(cfg)['disorders']['strike_at'] = 40
        cfg['unit_orders'] = [
            {'turn': 3, 'authority': 'alpha', 'unit': 'гарнизон_1', 'action': 'move', 'target': 'центр'},
            {'turn': 5, 'authority': 'alpha', 'unit': 'гарнизон_1', 'action': 'move', 'target': 'центр'},
        ]
        sim = Simulation(cfg)
        sim.run(6)
        refused = [e for e in events(sim, 'unit_disobedient') if e['unit'] == 'гарнизон_1']
        self.assertTrue(refused and all(e['reason'] == 'garrison_disobedience' for e in refused))
        self.assertEqual(sim.units.forms['гарнизон_1'].node, 'округ')
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_rebellion_secession_transfers_node_without_resource_teleport_and_resume(self):
        cfg = self.crisis_cfg('none', 'secede')
        alpha_pol(cfg)['disorders']['rebellion_at'] = 25
        sim = Simulation(cfg)
        sim.run(1)
        owners_before = dict(sim.map['places'])
        grain_map = {k: (s.grain, s.owner) for k, s in sim.stores.items()}
        initial_map = {n: sim.initial_inventory for n in ()}  # контроль ниже через balance_ok
        sim.run(11)
        secessions = [e for e in events(sim, 'institution_secession') if e['node'] == 'округ']
        self.assertTrue(secessions)
        self.assertEqual(len(secessions), 1)  # один раз за кризис
        self.assertEqual(sim.map['places']['округ']['owner'], 'beta')
        self.assertEqual(sim.map['places']['центр']['owner'], 'alpha')
        # Склады не переписаны новому владельцу и товары на складах остались физически
        self.assertEqual(sim.stores['амбар_округа'].owner, grain_map['амбар_округа'][1])
        self.assertTrue(sim.balance_ok() and sim.council.balance_ok())

        doc = sim.save()
        self.assertEqual(Simulation.restore(doc).save(), doc)
        r1, r2 = Simulation.restore(doc), Simulation.restore(doc)
        r1.run(5)
        r2.run(5)
        self.assertEqual(r1.save(), r2.save())

        # Тампер владения или легитимности отклоняется
        bad = deepcopy(doc)
        bad['state']['institutions']['owners']['округ'] = 'alpha'
        with self.assertRaises(ValueError):
            Simulation.restore(bad)
        bad2 = deepcopy(doc)
        bad2['state']['institutions']['polities']['alpha']['legitimacy'] += 5
        with self.assertRaises(ValueError):
            Simulation.restore(bad2)

    def test_coup_replaces_ruler_form_and_not_twice_in_one_crisis(self):
        cfg = cfg_base()
        p = alpha_pol(cfg)
        p['policies']['corruption'] = 0.0
        p['stability']['legitimacy_policy_weights'] = {'tax_level': -2}
        p['stability']['legitimacy'] = 15
        p['coup'] = {'at_legitimacy': 20, 'rearm_at': 80, 'cooldown_turns': 1, 'new_legitimacy': 35, 'form': 'директорат'}
        p['proposals'] = []
        sim = Simulation(cfg)
        sim.run(30)
        coups = events(sim, 'institution_coup')
        self.assertEqual(len(coups), 1)
        pol = sim.institutions.state['alpha']
        self.assertEqual(pol['active_form'], 'директорат')
        self.assertNotEqual(pol['constitutional_form'], pol['active_form'])
        self.assertEqual(pol['policies']['tax_level'], 0.3)
        self.assertGreaterEqual(pol['legitimacy'], 0)
        self.assertTrue(pol['coup_latched'])
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_compromise_reform_vs_repression_two_branches_same_seed(self):
        def run(mode):
            cfg = self.crisis_cfg(mode, 'autonomy')
            p = alpha_pol(cfg)
            p['response'].update({'unrest_at': 25, 'reform_unrest_drop': 35, 'reform_legitimacy_gain': 15,
                                  'repress_unrest_drop': 35, 'repress_legitimacy_loss': 20})
            sim = Simulation(cfg)
            sim.run(5)
            st = sim.institutions.state['alpha']
            avg_u = sum(st['unrest'].values()) / len(st['unrest'])
            return st['legitimacy'], avg_u, st['policies'].get('repression', 0), sim

        leg_r, u_r, rep_r, s_r = run('compromise')
        leg_s, u_s, rep_s, s_s = run('repression')
        self.assertGreater(leg_r, leg_s)
        self.assertGreater(rep_s, rep_r)
        self.assertTrue(s_r.balance_ok() and s_s.balance_ok())
        self.assertEqual(Simulation.restore(s_r.save()).save(), s_r.save())


class RegionRightsAndAdminTests(unittest.TestCase):
    def test_refused_reform_no_state_side_effects(self):
        for cause in ('mandate', 'resistance', 'holder'):
            cfg = cfg_base()
            p = alpha_pol(cfg)
            if cause == 'mandate':
                p['admin']['reform_min_legitimacy'] = 100
                p['stability']['legitimacy'] = 10
                p['reforms'] = [{'turn': 1, 'node': 'округ', 'action': 'revoke_autonomy', 'step': 40}]
            elif cause == 'resistance':
                p['regions']['округ']['autonomy'] = 100
                p['factions']['купцы']['support'] = 100
                p['admin']['reform_power'] = 1
                p['reforms'] = [{'turn': 1, 'node': 'округ', 'action': 'revoke_autonomy', 'step': 40}]
            else:
                p['reforms'] = [{'turn': 1, 'node': 'порт', 'action': 'revoke_autonomy', 'step': 40}]
                p['regions']['порт'] = {'autonomy': 10}
            sim = Simulation(cfg)
            doc_before = deepcopy(sim.institutions.state['alpha']['regions'])
            sim.run(1)
            refused = [e for e in sim.journal[0]['entries'] if e['kind'] == 'institution_reform_refused']
            self.assertTrue(refused, f'ожидался отказ для {cause}')
            self.assertEqual(sim.institutions.state['alpha']['regions'], doc_before)
            self.assertTrue(sim.balance_ok())
            self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_distance_and_admin_funding_affect_reach_and_rights_effects(self):
        cfg = cfg_base()
        p = alpha_pol(cfg)
        p['admin']['pool_resource'] = 'серебро'
        p['admin']['upkeep_per_region'] = 5
        p['admin']['max_distance'] = 5
        p['admin']['reform_min_legitimacy'] = 0
        p['admin']['reform_power'] = 1000
        cfg['actors']['alpha']['resources']['серебро'] = 5
        p['reforms'] = [{'turn': 1, 'node': 'округ', 'action': 'set_autonomy', 'autonomy': 20}]
        sim = Simulation(cfg)
        sim.run(2)
        self.assertLess(sim.institutions.state['alpha']['apparatus'], 1.0)
        self.assertTrue(sim.council.balance_ok())

        cfg2 = cfg_base()
        cfg2['actors']['alpha']['resources']['серебро'] = 0
        p2 = alpha_pol(cfg2)
        p2['admin'].update({'pool_resource': 'серебро', 'upkeep_per_region': 5, 'max_distance': 5,
                            'reform_min_legitimacy': 0, 'reform_power': 1000})
        p2['reforms'] = [{'turn': 1, 'node': 'округ', 'action': 'set_autonomy', 'autonomy': 20},
                         {'turn': 1, 'node': 'центр', 'action': 'set_autonomy', 'autonomy': 77}]
        sim2 = Simulation(cfg2)
        sim2.run(1)
        reasons = [e['reason'] for e in events(sim2, 'institution_reform_refused')]
        self.assertIn('distance', reasons)
        self.assertEqual(sim2.institutions.state['alpha']['regions']['округ']['autonomy'], 50)
        self.assertEqual(sim2.institutions.state['alpha']['regions']['центр']['autonomy'], 77)
        self.assertEqual(Simulation.restore(sim2.save()).save(), sim2.save())

    def test_levy_justice_foreign_rights_behaviour(self):
        cfg = cfg_base()
        p = alpha_pol(cfg)
        p['regions']['округ']['rights'] = {'tax': True, 'justice': True, 'levy': False, 'foreign': True}
        sim = Simulation(cfg)
        self.assertEqual(sim.institutions.foreign_policy_owner('alpha', 'округ'), 'local')
        self.assertEqual(sim.institutions.foreign_policy_owner('alpha', 'центр'), 'alpha')
        refused_flag = sim.institutions.unit_refuses_order(
            'гарнизон_1', SimpleNamespace(action='reinforce', authority='alpha'), lambda *a, **k: None)
        self.assertTrue(refused_flag)
        allowed_levy = sim.institutions.unit_refuses_order(
            'гарнизон_1', SimpleNamespace(action='reinforce', authority='local'), lambda *a, **k: None)
        self.assertFalse(allowed_levy)
        self.assertTrue(sim.balance_ok())

        p3 = cfg_base()
        alpha_pol(p3)['policies']['tax_level'] = 0.4
        alpha_pol(p3)['stability']['unrest_policy_weights'] = {'tax_level': 20}
        alpha_pol(p3)['stability']['legitimacy_policy_weights'] = {'tax_level': 0}
        alpha_pol(p3)['regions']['округ']['rights']['justice'] = False
        alpha_pol(p3)['disorders']['nodes'] = ['округ']
        s_noj = Simulation(p3)
        s_noj.run(3)
        noj_u = s_noj.institutions.state['alpha']['unrest']['округ']

        p4 = deepcopy(p3)
        alpha_pol(p4)['regions']['округ']['rights']['justice'] = True
        s_j = Simulation(p4)
        s_j.run(3)
        j_u = s_j.institutions.state['alpha']['unrest']['округ']
        self.assertLess(j_u, noj_u)
        self.assertTrue(s_j.balance_ok())

    def test_invalid_institutions_configs_rejected_without_side_effects(self):
        mutations = [
            lambda c: alpha_pol(c)['organs']['senate'].__setitem__('formation', 'плохая'),
            lambda c: alpha_pol(c)['organs']['senate'].__setitem__('quorum', 99),
            lambda c: alpha_pol(c)['factions']['купцы'].__setitem__('support', 150),
            lambda c: alpha_pol(c)['regions']['округ']['rights'].__setitem__('bad_right', True),
            lambda c: c['institutions']['polities'].__setitem__('чужой_актор', {}),
        ]
        for fn in mutations:
            bad = cfg_base()
            fn(bad)
            snap = deepcopy(bad)
            with self.assertRaises(ValueError):
                Simulation(bad)
            self.assertEqual(bad, snap)

    def test_visibility_hides_other_polity_internals(self):
        sim = Simulation(cfg_base())
        sim.run(3)
        vw = sim.inspect('alpha', False)['institutions']
        vb = sim.inspect('beta', False)['institutions']
        vl = sim.inspect('local', False)['institutions']
        self.assertIn('alpha', vw)
        self.assertNotIn('beta', vb)
        self.assertNotIn('alpha', vb)
        self.assertEqual(vl, {})


class InstitutionsCliTests(unittest.TestCase):
    def test_manual_pause_and_cli_run_resume_replay_days(self):
        cfg = cfg_base()
        sim = Simulation(cfg)
        sim.strategy.configure({'alpha': HumanAgent(), 'beta': HumanAgent(), 'local': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        doc = sim.save()
        self.assertIn('planning', doc)
        self.assertEqual(Simulation.restore(doc).save(), doc)

        profile = ROOT / 'profiles/polity_council_mock.json'
        scen = ROOT / 'scenarios/polity_council.json'
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            full, part, res, rep = tmp / 'f.json', tmp / 'p.json', tmp / 'r.json', tmp / 'rep.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *map(str, args)],
                                      capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

            cli('run', scen, '--turns', '16', '--strategy', profile, '--save', full)
            cli('run', scen, '--turns', '6', '--strategy', profile, '--save', part)
            cli('resume', part, '--turns', '10', '--strategy', profile, '--save', res)
            cli('resume', part, '--turns', '10', '--replay', full, '--save', rep)
            self.assertEqual(full.read_bytes(), res.read_bytes())
            self.assertEqual(full.read_bytes(), rep.read_bytes())

            cfg_d = cfg_base()
            cfg_d['days_per_turn'] = 4
            scen_d = tmp / 'pd.json'
            scen_d.write_text(json.dumps(cfg_d, ensure_ascii=False), encoding='utf-8')
            pf, pp, pr = tmp / 'df.json', tmp / 'dp.json', tmp / 'dr.json'
            cli('run', scen_d, '--turns', '8', '--strategy', profile, '--save', pf)
            cli('run', scen_d, '--days', '10', '--strategy', profile, '--save', pp)
            self.assertEqual(json.loads(pp.read_text(encoding='utf-8')).get('pending_days'), 2)
            until_date = (Simulation(cfg_d).start + timedelta(days=8 * 4 - 1)).isoformat()
            cli('resume', pp, '--until', until_date, '--strategy', profile, '--save', pr)
            self.assertEqual(pf.read_bytes(), pr.read_bytes())


if __name__ == '__main__':
    unittest.main()
