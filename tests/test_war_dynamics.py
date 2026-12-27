"""Этап 15: динамическая война, позиция leverage, цели, мир, суверенитет и обязательства (15.1–15.4)."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from world_simulation.core.simulation import Simulation
from world_simulation.forces.battles import OCCUPATION
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent
from tests.support import ROOT, scenario, stage


def base_cfg():
    cfg = scenario('war_dynamic')
    cfg['actors']['alpha']['actions'] = []
    return cfg


def mkp(**kw):
    p = {
        'new_owner': 'alpha', 'control_to': 'alpha', 'exchange_owner': 'beta',
        'capitulation_by': 'beta', 'payment_from': 'beta', 'payment_to': 'alpha',
    }
    p.update(kw)
    return p


def entries(sim, kind):
    return [e for rec in sim.journal for e in rec['entries'] if e['kind'] == kind]


def run_pair(cfg, cut, total, configure=None):
    sim = Simulation(deepcopy(cfg))
    if configure is not None:
        configure(sim)
    sim.run(cut)
    doc = sim.save()
    r = Simulation.restore(doc)
    if configure is not None:
        configure(r)
    r.run(total - cut)
    sim.run(total - cut)
    return sim, r


class LeverageAndGoalsTests(unittest.TestCase):
    def test_leverage_components_breakdown_and_restore(self):
        sim = Simulation(base_cfg())
        sim.run(3)
        rows = [e for e in entries(sim, 'wd_leverage')]
        self.assertEqual(len(rows), 3 * 4)
        for e in rows:
            self.assertEqual(set(e['components']), {'goals', 'territory', 'losses', 'economy', 'support'})
            self.assertAlmostEqual(round(sum(e['components'].values()), 3), e['leverage'], places=3)
        wab = sim.war_dynamics.summary()['leverage']['war_ab']
        self.assertEqual(set(wab), {'alpha', 'beta'})
        self.assertTrue(sim.balance_ok())
        self.assertTrue(sim.council.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_leverage_strong_and_weak_outcomes_same_seed(self):
        strong_cfg = base_cfg()
        for n in ('перевал', 'долина', 'твердыня'):
            strong_cfg['map']['places'][n]['owner'] = 'alpha'
            for s in strong_cfg['stores'].values():
                if s['node'] == n and s['resource'] == 'grain':
                    s['owner'] = 'alpha'
        weak_cfg = base_cfg()
        weak_cfg['wallets']['alpha'] = 2
        weak_cfg['wallets']['beta'] = 400
        for n in ('столица_a', 'порт_a'):
            weak_cfg['map']['places'][n]['owner'] = 'beta'
            for s in weak_cfg['stores'].values():
                if s['node'] == n and s['resource'] == 'grain':
                    s['owner'] = 'beta'

        s_sim = Simulation(strong_cfg)
        s_sim.run(2)
        w_sim = Simulation(weak_cfg)
        w_sim.run(2)
        self.assertEqual(s_sim.scenario['seed'], w_sim.scenario['seed'])
        s_alpha = s_sim.war_dynamics.leverage['war_ab']['alpha']
        w_alpha = w_sim.war_dynamics.leverage['war_ab']['alpha']
        self.assertGreater(s_alpha['leverage'], 20)
        self.assertLess(w_alpha['leverage'], -15)
        self.assertIn('sovereignty_transfer', s_alpha['demands'])
        self.assertNotIn('sovereignty_transfer', w_alpha['demands'])
        self.assertIn('full_capitulation', s_alpha['demands'])
        self.assertEqual(w_alpha['band'], 'weakened')

    def test_demand_gate_refusal_has_no_side_effects(self):
        cfg = base_cfg()
        cfg['war_dynamics']['commands'] = [
            # Слабая beta требует передачи суверенитета — запрещено её полосой
            {'turn': 2, 'op': 'propose', 'proposer': 'beta', 'template': 'мир_шаблон',
             'parties': ['beta', 'alpha'], 'params': mkp(term_kind='sovereignty_transfer')},
            # Полная капитуляция до открытия порога капитуляции цели — запрещена
            {'turn': 2, 'op': 'propose', 'proposer': 'beta', 'template': 'мир_капитуляции',
             'parties': ['beta', 'alpha'], 'params': mkp(term_kind='full_capitulation')},
            # Параметр вне subset шаблона — отказ дипломатии
            {'turn': 2, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_шаблон',
             'parties': ['alpha', 'beta'], 'params': mkp(transfer_nodes=['несуществующий'])},
        ]
        sim = Simulation(cfg)
        sim.run(3)
        refused = entries(sim, 'wd_peace_refused')
        reasons = {e['reason'] for e in refused}
        self.assertIn('demand_above_leverage', reasons)
        self.assertIn('subset:transfer_nodes', reasons)
        self.assertEqual(sim.diplomacy.talks, {})
        self.assertEqual(sim.diplomacy.serial, 0)
        self.assertEqual(sim.wallets, cfg['wallets'])
        self.assertTrue(sim.balance_ok())
        self.assertTrue(sim.council.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_high_leverage_rejects_concession_low_accepts_same_seed(self):
        def build(strong):
            sc = base_cfg()
            for b in sc['war_dynamics']['bands']:
                b['demands'] = sorted(set(b['demands']) | {'sovereignty_transfer'})
            sc['wallets']['beta'] = 20
            sc['war_dynamics']['peace']['auto_respond_sides'] = ['alpha']
            if strong:
                for n in ('перевал', 'долина', 'твердыня'):
                    sc['map']['places'][n]['owner'] = 'alpha'
                    for s in sc['stores'].values():
                        if s['node'] == n and s['resource'] == 'grain':
                            s['owner'] = 'alpha'
            else:
                sc['wallets']['alpha'] = 1
                sc['map']['places']['долина']['owner'] = 'beta'
            sc['war_dynamics']['commands'] = [
                {'turn': 1, 'op': 'propose', 'proposer': 'beta', 'template': 'мир_шаблон',
                 'parties': ['beta', 'alpha'],
                 'params': mkp(term_kind='white_peace', payment_amount=0)},
                {'turn': 2, 'op': 'propose', 'proposer': 'beta', 'template': 'мир_капитуляции',
                 'parties': ['beta', 'alpha'],
                 'params': mkp(term_kind='sovereignty_transfer', transfer_nodes=['порт_a'],
                               new_owner='beta')},
            ]
            return sc

        s_sim = Simulation(build(True))
        s_sim.run(4)
        w_sim = Simulation(build(False))
        w_sim.run(4)

        s_dec = {(e['term_kind'], e['side']): e for e in entries(s_sim, 'wd_peace_decision')}
        w_dec = {(e['term_kind'], e['side']): e for e in entries(w_sim, 'wd_peace_decision')}
        self.assertFalse(s_dec[('white_peace', 'alpha')]['accept'])
        self.assertFalse(s_dec[('sovereignty_transfer', 'alpha')]['accept'])
        self.assertTrue(w_dec[('white_peace', 'alpha')]['accept'])
        self.assertTrue(w_dec[('sovereignty_transfer', 'alpha')]['accept'])
        self.assertGreater(s_sim.war_dynamics.leverage['war_ab']['alpha']['leverage'],
                           w_sim.war_dynamics.leverage['war_ab']['alpha']['leverage'])
        self.assertEqual(s_sim.map['places']['порт_a']['owner'], 'alpha')
        self.assertEqual(w_sim.map['places']['порт_a']['owner'], 'beta')
        self.assertEqual(s_sim.scenario['seed'], w_sim.scenario['seed'])
        self.assertEqual(Simulation.restore(w_sim.save()).save(), w_sim.save())

    def test_extended_goal_obligation_amount_and_achievement(self):
        def cfg_with(amount):
            sc = base_cfg()
            sc['war_dynamics']['peace']['auto_respond_sides'] = []
            sc['war_dynamics']['goals'] = {
                'pay_goal': {
                    'kind': 'obligation', 'war': 'war_ab', 'side': 'alpha', 'template': 'дань_мир',
                    'amount_min': 20, 'payer': 'beta', 'payee': 'alpha', 'hold': 1,
                },
            }
            sc['war_dynamics']['commands'] = [
                {'turn': 1, 'op': 'propose', 'proposer': 'beta', 'template': 'дань_мир',
                 'parties': ['beta', 'alpha'],
                 'params': {'payment_amount': amount, 'payment_from': 'beta', 'payment_to': 'alpha', 'guarantors': ['gamma']},
                 'auto_sign': ['beta', 'alpha']},
            ]
            # Выплата инициируется beta; облегчаем её предложение класса tribute для теста цели
            for b in sc['war_dynamics']['bands']:
                if 'tribute' not in b['demands']:
                    b['demands'].append('tribute')
            return sc

        s_yes = Simulation(cfg_with(30))
        s_yes.run(4)
        s_no = Simulation(cfg_with(10))
        s_no.run(4)
        self.assertEqual(s_yes.war_dynamics.goal_progress['pay_goal']['achieved'], 1)
        self.assertIsNone(s_no.war_dynamics.goal_progress['pay_goal']['achieved'])
        self.assertEqual(Simulation.restore(s_yes.save()).save(), s_yes.save())

    def test_extended_goal_degrade_and_survive_two_outcomes(self):
        cfg = base_cfg()
        cfg['war_dynamics']['goals'] = {
            'deg_troops': {'kind': 'degrade', 'war': 'war_ab', 'side': 'alpha', 'target': 'beta',
                           'metric': 'troops', 'threshold': 25, 'hold': 1},
            'deg_combat': {'kind': 'degrade', 'war': 'war_ab', 'side': 'alpha', 'target': 'beta',
                           'metric': 'combat', 'threshold': 1, 'hold': 1},
            'surv_ok': {'kind': 'survive', 'war': 'war_ab', 'side': 'alpha', 'until_turn': 2, 'min_nodes': 1},
            'surv_fail': {'kind': 'survive', 'war': 'war_ab', 'side': 'beta', 'until_turn': 2, 'min_nodes': 99},
        }
        sim = Simulation(cfg)
        sim.run(4)
        gp = sim.war_dynamics.goal_progress
        self.assertIsNone(gp['deg_troops']['achieved'])  # у beta 38 бойцов > порога 25
        self.assertEqual(sim.war_dynamics.summary()['goals']['surv_ok']['status'], 'achieved')
        self.assertEqual(gp['surv_ok']['achieved'], 2)
        self.assertEqual(sim.war_dynamics.summary()['goals']['surv_fail']['status'], 'failed')
        self.assertEqual(len(entries(sim, 'wd_goal_achieved')), 1)

        cfg2 = base_cfg()
        cfg2['war_dynamics']['goals'] = {
            'deg_troops': {'kind': 'degrade', 'war': 'war_ab', 'side': 'alpha', 'target': 'beta',
                           'metric': 'troops', 'threshold': 5, 'hold': 1},
        }
        s2 = Simulation(cfg2)
        s2.run(4)
        self.assertIsNone(s2.war_dynamics.goal_progress['deg_troops']['achieved'])

    def test_degrade_production_metric_capacity(self):
        cfg = base_cfg()
        cfg['production_sites'] = {'goods_b': {'amount': 8, 'interval': 1, 'starts': 1}}
        cfg['war_dynamics']['goals'] = {
            'deg_p': {'kind': 'degrade', 'war': 'war_ab', 'side': 'alpha', 'target': 'beta',
                      'metric': 'production', 'threshold': 4, 'hold': 1},
        }
        s_high = Simulation(cfg)
        s_high.run(3)
        self.assertIsNone(s_high.war_dynamics.goal_progress['deg_p']['achieved'])
        cfg['war_dynamics']['goals']['deg_p']['threshold'] = 8
        s_met = Simulation(cfg)
        s_met.run(3)
        self.assertEqual(s_met.war_dynamics.goal_progress['deg_p']['achieved'], 1)


class SovereigntyTests(unittest.TestCase):
    def test_sovereignty_vs_control_store_and_depot_clauses(self):
        cfg = base_cfg()
        cfg['routes']['r_main']['authorized'] = ['beta']
        cfg['war_dynamics']['bands'][1]['demands'].append('sovereignty_transfer')
        cfg['war_dynamics']['peace']['auto_respond_sides'] = []
        cfg['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_шаблон',
             'parties': ['alpha', 'beta'],
             'params': mkp(term_kind='sovereignty_transfer', transfer_nodes=['перевал'],
                           new_owner='alpha', military_rule='keep', store_rule='share',
                           store_share=0.5, depot_rule='transfer', route_rule='grant',
                           offer_rule='grant'),
             'auto_sign': ['alpha', 'beta']},
        ]
        s_keep = Simulation(deepcopy(cfg))
        s_keep.run(4)
        self.assertEqual(s_keep.map['places']['перевал']['owner'], 'alpha')
        # Военный контроль OCCUPATION не менялся отдельным ключом — holder следует владельцу, если не было claim
        self.assertNotIn('перевал', [n for n, m in s_keep.contacts.claims.items() if m.get('OCCUPATION') == 'beta'])
        self.assertEqual(s_keep.stores['st_перевал'].owner, 'beta')
        self.assertLess(s_keep.stores['st_перевал'].grain, 200)
        self.assertEqual(s_keep.depots['dep_pass'].owner, 'alpha')
        self.assertIn('alpha', s_keep.depots['dep_pass'].authorized)
        self.assertIn('alpha', s_keep.routes['r_main'].authorized)
        self.assertTrue(s_keep.summary()['wars']['war_ab']['goals']['own_pass']['achieved'] is not None)
        self.assertTrue(s_keep.balance_ok())
        self.assertEqual(Simulation.restore(s_keep.save()).save(), s_keep.save())

        # Ветка transfer военного контроля: OCCUPATION явно назначается новому владельцу
        cfg_t = deepcopy(cfg)
        cfg_t['war_dynamics']['commands'][0]['params']['military_rule'] = 'transfer'
        cfg_t['war_dynamics']['commands'][0]['params']['store_rule'] = 'keep'
        s_tr = Simulation(cfg_t)
        s_tr.run(4)
        self.assertEqual(s_tr.contacts.claims['перевал'][OCCUPATION], 'alpha')
        self.assertGreater(s_tr.stores['st_перевал'].grain, s_keep.stores['st_перевал'].grain)
        self.assertEqual(Simulation.restore(s_tr.save()).save(), s_tr.save())

    def test_control_clause_only_occupation_and_local_obligations(self):
        cfg = base_cfg()
        cfg['war_dynamics']['bands'][1]['demands'].append('sovereignty_transfer')
        cfg['war_dynamics']['peace']['auto_respond_sides'] = []
        cfg['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_шаблон',
             'parties': ['alpha', 'beta'],
             'params': mkp(term_kind='control_transfer', control_nodes=['долина'], control_to='alpha'),
             'auto_sign': ['alpha', 'beta']},
            {'turn': 2, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_шаблон',
             'parties': ['alpha', 'beta'],
             'params': mkp(term_kind='sovereignty_transfer', transfer_nodes=['мост'], new_owner='alpha',
                           local_obligations='reset', civil_to='alpha'),
             'auto_sign': ['alpha', 'beta']},
        ]
        sim = Simulation(cfg)
        sim.run(5)
        # control_nodes меняет только военный контроль OCCUPATION, владелец остаётся beta
        self.assertEqual(sim.map['places']['долина']['owner'], 'beta')
        self.assertEqual(sim.units.node_holder('долина'), 'alpha')
        self.assertIsNotNone(sim.settlements.states['долина'].occupied_since)
        # transfer_nodes + reset обновляет owner и гражданское управление через очередь institutions
        self.assertEqual(sim.map['places']['мост']['owner'], 'alpha')
        reg = sim.institutions.state['beta']['regions']['мост']
        self.assertEqual(reg['local_actor'], 'alpha')
        self.assertEqual(reg['autonomy'], 0)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_break_peace_and_return_to_war_with_new_owner(self):
        cfg = base_cfg()
        cfg['war_dynamics']['bands'][1]['demands'].append('sovereignty_transfer')
        cfg['war_dynamics']['peace']['auto_respond_sides'] = []
        cfg['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_шаблон',
             'parties': ['alpha', 'beta'],
             'params': mkp(term_kind='sovereignty_transfer', transfer_nodes=['перевал'], new_owner='alpha'),
             'auto_sign': ['alpha', 'beta']},
            {'turn': 4, 'op': 'start_war', 'first': 'alpha', 'second': 'beta', 'cause': 'revanchism'},
        ]
        sim, r = run_pair(cfg, 5, 8)
        self.assertEqual(sim.wars.states['war_ab'].status, 'war')
        self.assertEqual(sim.map['places']['перевал']['owner'], 'alpha')
        statuses = {rec['turn']: rec['state']['wars']['war_ab']['status'] for rec in sim.journal}
        self.assertEqual(statuses[3], 'peace')
        self.assertEqual(statuses[5], 'war')
        self.assertEqual(sim.save(), r.save())

        # Снимки каждого хода ветки загружаются и продолжаются побайтово
        full = Simulation(cfg)
        docs = []
        for _ in range(8):
            full.step()
            docs.append(full.save())
        self.assertEqual(full.save(), sim.save())
        for doc in docs:
            self.assertEqual(Simulation.restore(doc).save(), doc)


class ZoneAndObligationTests(unittest.TestCase):
    def zone_cfg(self):
        cfg = base_cfg()
        cfg['war_dynamics']['peace']['auto_respond_sides'] = []
        cfg['war_dynamics']['commands'] = [
            {'turn': 2, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_зоны',
             'parties': ['alpha', 'beta'],
             'params': {'zone_nodes': ['перевал'], 'restricted_side': 'beta',
                        'protected_side': 'alpha', 'guarantors': ['gamma']},
             'auto_sign': ['alpha', 'beta']},
        ]
        return cfg

    def test_zone_initial_withdraw_including_in_transit(self):
        cfg = self.zone_cfg()
        cfg['edges']['e2']['cost'] = 6
        cfg['unit_orders'] = [
            {'turn': 1, 'unit': 'u_b2', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        sim = Simulation(cfg)
        sim.step()
        self.assertEqual(sim.units.units['u_b2'].edge, 'e2')
        self.assertEqual(sim.units.units['u_b2'].target, 'перевал')
        sim.run(4)
        # Отряд в пути остановлен, отряд в зоне выведен; эпизодов нарушения зоны нет
        self.assertEqual(sim.units.forms['u_b2'].node, 'долина')
        self.assertIsNone(sim.units.units['u_b2'].edge)
        self.assertIsNone(sim.units.units['u_b2'].target)
        self.assertEqual(sim.units.forms['u_b1'].node, 'долина')
        self.assertFalse([e for e in entries(sim, 'wd_episode') if e['row']['ep_kind'] == 'zone'])
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_zone_persistent_breach_single_punishment_partial_fine_guarantor(self):
        cfg = self.zone_cfg()
        cfg['unit_orders'] = [
            {'turn': 4, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        # Ограничиваем казну beta на момент штрафа: часть штрафа оплачивается, остаток записан
        cfg2 = self.zone_cfg()
        cfg2['wallets']['beta'] = 9
        cfg2['unit_orders'] = [
            {'turn': 4, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        s2 = Simulation(cfg2)
        s2.run(10)
        pun = entries(s2, 'wd_penalty_applied')
        self.assertEqual(len(pun), 1)
        ep = s2.war_dynamics.episodes[pun[0]['ep_id']]
        self.assertEqual(ep['fine'], 14)
        self.assertEqual(ep['fine_paid'], 9)
        self.assertEqual(ep['offender'], 'beta')
        self.assertEqual(ep['victim'], 'alpha')
        calls = entries(s2, 'wd_guarantee_call')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['guarantors'], ['gamma'])
        self.assertIn('beta', s2.war_dynamics.war_rights['alpha'])
        self.assertTrue(s2.balance_ok())
        self.assertTrue(s2.council.balance_ok())
        self.assertEqual(Simulation.restore(s2.save()).save(), s2.save())

    def test_zone_new_episode_after_clear_and_treaty_expiry(self):
        # Разные эпизоды при повторном входе в действующий договор: два разных наказанных эпизода.
        cfg2 = self.zone_cfg()
        cfg2['war_dynamics']['commands'][0]['turn'] = 1
        cfg2['war_dynamics']['commands'][0]['params']['duration'] = 10  # expires_turn = 10
        cfg2['unit_orders'] = [
            {'turn': 2, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
            {'turn': 4, 'unit': 'u_b1', 'action': 'move', 'target': 'долина', 'authority': 'beta'},
            {'turn': 6, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        s2 = Simulation(cfg2)
        s2.run(11)
        punished = [r for r in s2.war_dynamics.episodes.values()
                    if r['ep_kind'] == 'zone' and r['punished']]
        self.assertEqual(len(punished), 2)
        self.assertNotEqual(punished[0]['id'], punished[1]['id'])
        self.assertTrue(all(not r['active'] or r['started'] == 6 for r in punished))
        self.assertEqual(Simulation.restore(s2.save()).save(), s2.save())

        # Истечение договора: после expires_turn=5 новые эпизоды и штрафы по зоне не применяются.
        cfg = self.zone_cfg()
        cfg['war_dynamics']['commands'][0]['params']['duration'] = 4  # starts 2, expires 5
        cfg['unit_orders'] = [
            {'turn': 3, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        s1 = Simulation(cfg)
        s1.run(9)
        z_pun = [e for e in entries(s1, 'wd_penalty_applied') if e['ep_kind'] == 'zone']
        self.assertTrue(all(e['ep_id'] in s1.war_dynamics.episodes and s1.war_dynamics.episodes[e['ep_id']]['penalty_turn'] <= 5 for e in z_pun))
        self.assertFalse(any(r['active'] for r in s1.war_dynamics.episodes.values() if r['ep_kind'] == 'zone'))
        self.assertEqual(Simulation.restore(s1.save()).save(), s1.save())

    def test_zone_auto_war_on_breach(self):
        cfg = self.zone_cfg()
        cfg['war_dynamics']['enforcement']['templates']['мир_зоны']['auto_war'] = True
        cfg['unit_orders'] = [
            {'turn': 3, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        sim = Simulation(cfg)
        sim.run(8)
        self.assertTrue(sim.war_dynamics.war_rights['alpha']['beta']['used'])
        self.assertEqual(sim.wars.states['war_ab'].status, 'war')
        self.assertTrue(any(e.get('status') == 'breached' for e in entries(sim, 'dip_talk_status')))
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_diplomacy_payment_default_partial_grace_and_cure(self):
        for cure in (False, True):
            cfg = base_cfg()
            cfg['wallets']['beta'] = 25
            cfg['war_dynamics']['peace']['auto_respond_sides'] = []
            cfg['war_dynamics']['enforcement']['templates']['дань_мир']['grace_turns'] = 2
            cfg['war_dynamics']['enforcement']['templates']['дань_мир']['auto_cure'] = cure
            cfg['war_dynamics']['commands'] = [
                {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'дань_мир',
                 'parties': ['alpha', 'beta'],
                 'params': {'payment_amount': 40, 'payment_from': 'beta', 'payment_to': 'alpha',
                            'guarantors': ['gamma']},
                 'auto_sign': ['alpha', 'beta']},
            ]
            if cure:
                cfg['diplomacy']['commands'] = [
                    {'turn': 2, 'op': 'gift', 'sender': 'gamma', 'receiver': 'beta', 'amount': 30},
                ]
            sim = Simulation(cfg)
            sim.run(10)
            pay_eps = [r for r in sim.war_dynamics.episodes.values() if r['ep_kind'] == 'payment']
            self.assertEqual(len(pay_eps), 1)
            ep = pay_eps[0]
            self.assertTrue(ep['punished'])
            if cure:
                self.assertTrue(ep['cured'])
                self.assertEqual(ep['missing'], 0)
                self.assertEqual(ep['fine_paid'], 0)
                self.assertEqual(sim.war_dynamics.war_rights, {})
            else:
                self.assertFalse(ep['cured'])
                self.assertEqual(ep['penalty_turn'], ep['grace_until'])
                pun_rows = [e for e in entries(sim, 'wd_penalty_applied') if e['ep_id'] == ep['id']]
                self.assertEqual(len(pun_rows), 1)
                self.assertIn('beta', sim.war_dynamics.war_rights['alpha'])
            self.assertTrue(sim.balance_ok())
            self.assertTrue(sim.council.balance_ok())
            self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_accords_obligation_default_consequences_and_no_double_punishment(self):
        cfg = base_cfg()
        cfg['wallets']['beta'] = 8
        cfg['actors']['alpha']['actions'] = [
            {'id': 'offer_a', 'kind': 'propose_accord', 'resource': 'аккорд_дани', 'amount': 1, 'cost': {}}]
        cfg['actors']['beta']['actions'] = [
            {'id': 'sign_a', 'kind': 'sign_accord', 'resource': 'аккорд_дани', 'amount': 1, 'cost': {}}]
        cfg['diplomatic_accords'] = {
            'аккорд_дани': {
                'proposer': 'alpha', 'parties': ['alpha', 'beta'], 'purpose': 'Выплата по аккорду',
                'duration': 4,
                'payments': [{'payer': 'beta', 'payee': 'alpha', 'amount': 20}],
            },
        }
        cfg['war_dynamics']['enforcement']['accords'] = {
            'аккорд_дани': {'grace_turns': 1, 'fine': 12, 'trust_hit': 10.0, 'reliability_hit': 9.0,
                            'prestige_hit': 4.0, 'war_right': True, 'guarantors': {'alpha': ['gamma']}},
        }
        mock_w = {'alpha': {'1': {'steps': [stage('offer_a', 'action', {'action': 'offer_a'}, 1)], 'review_turn': 6}},
                  'beta': {'2': {'steps': [stage('sign_a', 'action', {'action': 'sign_a'}, 2)], 'review_turn': 6}}}

        def configure(s):
            s.strategy.configure({'alpha': MockAgent(mock_w), 'beta': MockAgent(mock_w)}, 'wait')

        sim, r = run_pair(cfg, 6, 10, configure=configure)
        acc_eps = [v for v in sim.war_dynamics.episodes.values() if v['id'].startswith('acc:')]
        self.assertEqual(len(acc_eps), 1)
        self.assertTrue(acc_eps[0]['punished'])
        pun_rows = entries(sim, 'wd_penalty_applied')
        self.assertEqual(len(pun_rows), 1)
        self.assertTrue(entries(sim, 'obligation_default'))
        self.assertTrue(sim.balance_ok())
        self.assertTrue(sim.council.balance_ok())
        self.assertEqual(sim.save(), r.save())


class CapitulationAndCoalitionTests(unittest.TestCase):
    def test_capitulation_threshold_crisis_and_full_capitulation(self):
        cfg = base_cfg()
        cfg['war_dynamics']['peace']['auto_respond_sides'] = []
        cfg['war_dynamics']['bands'][0]['min_leverage'] = 0.0  # порог strong снижен в тесте, но капитуляция всё равно закрыта до порога
        cfg['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_шаблон',
             'parties': ['alpha', 'beta'],
             'params': mkp(term_kind='control_transfer', control_nodes=['долина', 'мост'], control_to='alpha'),
             'auto_sign': ['alpha', 'beta']},
            {'turn': 4, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_капитуляции',
             'parties': ['alpha', 'beta'],
             'params': mkp(term_kind='full_capitulation', transfer_nodes=['твердыня'], new_owner='alpha'),
             'auto_sign': ['alpha', 'beta']},
        ]
        sim = Simulation(cfg)
        sim.run(8)
        self.assertTrue(sim.war_dynamics.capitulation['beta']['open'])
        self.assertEqual(sim.war_dynamics.capitulation['beta']['unlock'], 'full_capitulation')
        self.assertIn('beta', sim.war_dynamics.capitulated)
        coups = entries(sim, 'institution_coup')
        self.assertEqual(len(coups), 1)
        self.assertEqual(coups[0]['polity'], 'beta')
        self.assertEqual(sim.map['places']['твердыня']['owner'], 'alpha')
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
        sim.run(2)
        r = Simulation.restore(sim.save())
        r.run(2)

    def test_capitulation_treasury_and_no_combat_units_modes(self):
        cfg = base_cfg()
        cfg['wallets']['beta'] = 3
        cfg['war_dynamics']['capitulation']['policies']['beta'] = {
            'max_treasury': 5, 'key_nodes_share': 0.99, 'mode': 'any', 'unlock': 'partial_capitulation',
        }
        s_any = Simulation(cfg)
        s_any.run(2)
        self.assertTrue(s_any.war_dynamics.capitulation['beta']['open'])

        cfg2 = base_cfg()
        cfg2['wallets']['beta'] = 3
        cfg2['war_dynamics']['capitulation']['policies']['beta'] = {
            'max_treasury': 5, 'no_combat_units': True, 'mode': 'all', 'unlock': 'partial_capitulation',
        }
        s_all = Simulation(cfg2)
        s_all.run(2)
        # Все условия mode=all: казна пуста, но боеспособные отряды ещё есть -> капитуляция не открыта
        self.assertFalse(s_all.war_dynamics.capitulation.get('beta', {}).get('open', False))

    def test_full_capitulation_blocked_until_threshold_open(self):
        cfg = base_cfg()
        cfg['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_капитуляции',
             'parties': ['alpha', 'beta'], 'params': mkp(term_kind='full_capitulation', capitulation_by='beta')},
        ]
        sim = Simulation(cfg)
        sim.run(2)
        self.assertIn('capitulation_not_open', [e['reason'] for e in entries(sim, 'wd_peace_refused')])
        self.assertEqual(sim.diplomacy.talks, {})

    def test_third_party_join_by_treaty_union_decision_and_changed_pairs_restore(self):
        # По оборонному договору
        cfg_t = base_cfg()
        cfg_t['war_dynamics']['commands'] = [
            {'turn': 2, 'op': 'join_war', 'side': 'delta', 'against': 'beta', 'origin': 'treaty', 'key': 'war_db'},
        ]
        cfg_t['diplomacy']['commands'] = [
            {'turn': 1, 'op': 'propose', 'template': 'оборонный_пакт', 'proposer': 'alpha',
             'parties': ['alpha', 'delta'], 'params': {}, 'auto_sign': ['alpha', 'delta']},
        ]
        s_t, r_t = run_pair(cfg_t, 3, 7)
        self.assertIn('war_db', s_t.wars.rules)
        self.assertTrue(s_t.wars.hostile('delta', 'beta'))
        self.assertEqual(s_t.save(), r_t.save())

        # По членству в объединении
        cfg_u = base_cfg()
        cfg_u['war_dynamics']['commands'] = [
            {'turn': 2, 'op': 'join_war', 'side': 'delta', 'against': 'beta', 'origin': 'union',
             'org': 'коалиция_альфа', 'key': 'war_db'},
        ]
        s_u = Simulation(cfg_u)
        s_u.run(4)
        self.assertTrue(s_u.wars.hostile('delta', 'beta'))
        self.assertEqual(Simulation.restore(s_u.save()).save(), s_u.save())
        # История прошлых ходов не переписана: на ход 1 war_db отсутствует в снимке wars
        self.assertNotIn('war_db', s_u.journal[0]['state']['wars'])
        self.assertIn('war_db', s_u.journal[-1]['state']['wars'])
        self.assertEqual(set(cfg_u['wars']), set(scenario('war_dynamic')['wars']))
        self.assertTrue(set(s_u.journal[0]['state']['wars']) == set(cfg_u['wars']))

        # По собственному решению и повторный отказ без побочных эффектов
        cfg_d = base_cfg()
        cfg_d['war_dynamics']['commands'] = [
            {'turn': 2, 'op': 'join_war', 'side': 'delta', 'against': 'beta', 'origin': 'decision', 'key': 'war_db'},
            {'turn': 3, 'op': 'join_war', 'side': 'delta', 'against': 'beta', 'origin': 'decision', 'key': 'war_db2'},
        ]
        s_d = Simulation(cfg_d)
        s_d.run(5)
        self.assertNotIn('war_db2', s_d.wars.rules)
        self.assertIn('pair_exists', [e['reason'] for e in entries(s_d, 'wd_join_refused')])
        self.assertEqual(Simulation.restore(s_d.save()).save(), s_d.save())

        # Отказ по treaty без договора
        cfg_n = base_cfg()
        cfg_n['war_dynamics']['commands'] = [
            {'turn': 2, 'op': 'join_war', 'side': 'delta', 'against': 'beta', 'origin': 'treaty', 'key': 'war_db'},
        ]
        s_n = Simulation(cfg_n)
        s_n.run(4)
        self.assertNotIn('war_db', s_n.wars.rules)
        self.assertIn('no_defense_treaty', [e['reason'] for e in entries(s_n, 'wd_join_refused')])

    def test_separate_peace_only_signatories_and_exit_common_agreement(self):
        cfg = base_cfg()
        cfg['war_dynamics']['peace']['auto_respond_sides'] = []
        cfg['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'сепаратный_мир',
             'parties': ['alpha', 'beta'],
             'params': {'exit_org': 'общий_пакт', 'exit_members': ['beta']},
             'auto_sign': ['alpha', 'beta']},
        ]
        s, r = run_pair(cfg, 2, 6)
        self.assertEqual(s.wars.states['war_ab'].status, 'peace')
        self.assertEqual(s.wars.states['war_cb'].status, 'war')
        self.assertEqual(s.unions.members['общий_пакт'], ['alpha', 'gamma'])
        self.assertTrue(any(e['kind'] == 'wd_separate_peace' for e in entries(s, 'wd_separate_peace')))
        self.assertEqual(s.save(), r.save())

    def test_manual_war_right_use_and_expiry(self):
        cfg = base_cfg()
        cfg['war_dynamics']['peace']['auto_respond_sides'] = []
        cfg['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_зоны',
             'parties': ['alpha', 'beta'],
             'params': {'zone_nodes': ['перевал'], 'restricted_side': 'beta',
                        'protected_side': 'alpha', 'guarantors': ['gamma']},
             'auto_sign': ['alpha', 'beta']},
            {'turn': 7, 'op': 'use_war_right', 'holder': 'alpha', 'against': 'beta'},
            {'turn': 8, 'op': 'use_war_right', 'holder': 'alpha', 'against': 'beta'},
        ]
        cfg['unit_orders'] = [
            {'turn': 3, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        # war_right_turns=6 -> до хода ~10 право активно; используем на ход 7
        sim = Simulation(cfg)
        sim.run(10)
        rights = sim.war_dynamics.war_rights['alpha']['beta']
        self.assertTrue(rights['used'])
        self.assertTrue(any(e['kind'] == 'wd_war_right_refused' for e in entries(sim, 'wd_war_right_refused')))
        self.assertEqual(sim.wars.states['war_ab'].status, 'war')
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Истечение права: use после until
        cfg_e = base_cfg()
        cfg_e['war_dynamics']['peace']['auto_respond_sides'] = []
        cfg_e['war_dynamics']['enforcement']['templates']['мир_зоны']['war_right_turns'] = 2
        cfg_e['unit_orders'] = [
            {'turn': 2, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        # Подписание на ход 1 и проникновение на ход 2, штраф на ход 3, until=5, попытка на ход 9
        cfg_e['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_зоны',
             'parties': ['alpha', 'beta'],
             'params': {'zone_nodes': ['перевал'], 'restricted_side': 'beta',
                        'protected_side': 'alpha', 'guarantors': ['gamma']},
             'auto_sign': ['alpha', 'beta']},
            {'turn': 9, 'op': 'use_war_right', 'holder': 'alpha', 'against': 'beta'},
        ]
        s_e = Simulation(cfg_e)
        s_e.run(11)
        self.assertFalse(s_e.war_dynamics.war_rights['alpha']['beta']['used'])
        self.assertTrue(any(e['kind'] == 'wd_war_right_refused' for e in entries(s_e, 'wd_war_right_refused')))
        self.assertEqual(Simulation.restore(s_e.save()).save(), s_e.save())


class FogPersistenceAndCliTests(unittest.TestCase):
    def rich_cfg(self):
        cfg = base_cfg()
        cfg['war_dynamics']['bands'][1]['demands'].append('sovereignty_transfer')
        cfg['war_dynamics']['commands'] = [
            {'turn': 1, 'op': 'propose', 'proposer': 'alpha', 'template': 'мир_зоны',
             'parties': ['alpha', 'beta'],
             'params': {'zone_nodes': ['перевал'], 'restricted_side': 'beta',
                        'protected_side': 'alpha', 'guarantors': ['gamma']},
             'auto_sign': ['alpha', 'beta']},
            {'turn': 2, 'op': 'join_war', 'side': 'delta', 'against': 'beta', 'origin': 'decision', 'key': 'war_db'},
        ]
        cfg['unit_orders'] = [
            {'turn': 3, 'unit': 'u_b1', 'action': 'move', 'target': 'перевал', 'authority': 'beta'},
        ]
        return cfg

    def test_fog_hides_other_sides_leverage_goals_and_episodes(self):
        sim = Simulation(self.rich_cfg())
        sim.run(6)
        ins_d = sim.inspect('delta', False)['war_dynamics']
        self.assertNotIn('war_ab', ins_d['wars'])
        self.assertNotIn('alpha', ins_d['wars'])
        self.assertEqual(ins_d['goals'], {})
        self.assertFalse(any(ep['offender'] == 'beta' and ep['victim'] == 'alpha'
                             and ep['ep_kind'] == 'zone' for ep in ins_d['episodes']))

        ins_a = sim.inspect('alpha', False)['war_dynamics']
        self.assertIn('war_ab', ins_a['wars'])
        self.assertIn('components', ins_a['wars']['war_ab'])
        # Чужая внутренняя информация (детали потерь/казны) не выдаётся в visible
        self.assertNotIn('details', ins_a['wars']['war_ab'])

        ctx = sim.strategy.context('delta', sim.strategy.evidence('delta'), None, 'тест').json
        self.assertIsInstance(ctx, str)
        self.assertLessEqual(
            len(json.dumps(ins_a, ensure_ascii=False).encode('utf-8')),
            sim.war_dynamics.context_bytes,
        )

    def test_byte_resume_at_every_turn_with_dynamic_pairs(self):
        sim = Simulation(self.rich_cfg())
        sim.run(9)
        full_doc = sim.save()
        self.assertIn('war_db', full_doc['state']['wars'])
        self.assertEqual(Simulation.restore(full_doc).save(), full_doc)
        for k in range(1, 9):
            part = Simulation(self.rich_cfg())
            part.run(k)
            r = Simulation.restore(part.save())
            r.run(9 - k)
            self.assertEqual(r.save(), full_doc, f'расхождение на точке {k}')

    def test_manual_pause_with_pending_inst_ops_and_restore(self):
        cfg = self.rich_cfg()
        sim = Simulation(cfg)
        sim.strategy.configure({a: HumanAgent() for a in ('alpha', 'beta', 'gamma', 'delta')}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        doc = sim.save()
        self.assertIn('planning', doc)
        r = Simulation.restore(doc)
        self.assertEqual(r.save(), doc)

    def test_tamper_snapshots_and_invalid_configs(self):
        sim = Simulation(self.rich_cfg())
        sim.run(5)
        base_doc = sim.save()

        bad1 = deepcopy(base_doc)
        bad1['state']['war_dynamics']['leverage']['war_ab']['alpha']['leverage'] += 5
        with self.assertRaises(ValueError):
            Simulation.restore(bad1)

        bad2 = deepcopy(base_doc)
        bad2['state']['war_dynamics']['goal_progress']['surv_a']['streak'] += 3
        with self.assertRaises(ValueError):
            Simulation.restore(bad2)

        bad3 = deepcopy(base_doc)
        bad3['state']['war_dynamics']['episodes']['fake'] = {'id': 'fake'}
        with self.assertRaises(ValueError):
            Simulation.restore(bad3)

        for mutate in (
            lambda c: c['war_dynamics'].update({'unknown_block': 1}),
            lambda c: c['war_dynamics']['bands'][0].update({'demands': ['bogus_class']}),
            lambda c: c['war_dynamics']['goals'].update({'g_bad': {'kind': 'survive', 'war': 'war_ab', 'side': 'beta', 'until_turn': 0}}),
            lambda c: c['war_dynamics']['leverage'].update({'key_nodes': ['нет_такого_узла']}),
        ):
            cfg = base_cfg()
            mutate(cfg)
            snap = deepcopy(cfg)
            with self.assertRaises(ValueError):
                Simulation(cfg)
            self.assertEqual(cfg, snap)

        # Без блока war_dynamics ключ в снимке отсутствует и сценарий работает как прежде
        plain = base_cfg()
        plain.pop('war_dynamics')
        p_sim = Simulation(plain)
        p_sim.run(3)
        self.assertNotIn('war_dynamics', p_sim.save()['state'])
        self.assertEqual(Simulation.restore(p_sim.save()).save(), p_sim.save())

    def test_controller_mock_cli_run_resume_replay_and_inspect(self):
        scen = ROOT / 'scenarios/war_dynamic.json'
        prof = ROOT / 'profiles/war_dynamic_mock.json'
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            full, part, res, rep = tmp / 'f.json', tmp / 'p.json', tmp / 'r.json', tmp / 'rep.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *map(str, args)],
                                      capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

            cli('run', scen, '--turns', '12', '--strategy', prof, '--save', full)
            cli('run', scen, '--turns', '5', '--strategy', prof, '--save', part)
            cli('resume', part, '--turns', '7', '--strategy', prof, '--save', res)
            cli('resume', part, '--turns', '7', '--replay', full, '--save', rep)
            self.assertEqual(full.read_bytes(), res.read_bytes())
            self.assertEqual(full.read_bytes(), rep.read_bytes())

            # Продолжение с --days и --until также побайтово совпадает
            full_d, part_d, res_d = tmp / 'fd.json', tmp / 'pd.json', tmp / 'rd.json'
            cli('run', scen, '--days', '24', '--strategy', prof, '--save', full_d)
            cli('run', scen, '--days', '9', '--strategy', prof, '--save', part_d)
            cli('resume', part_d, '--until', '2000-01-24', '--strategy', prof, '--save', res_d)
            # Сверяем, что продолжение по дням достигло тех же ходов (без хвоста неполного дня)
            self.assertEqual(full_d.read_bytes(), res_d.read_bytes())

            # В контроллерной ветке были и принятый шаблон зоны, и отказ сверх позиции
            doc = json.loads(full.read_text(encoding='utf-8'))
            kinds = {e['kind'] for r in doc['journal'] for e in r['entries']}
            self.assertIn('wd_activated', kinds)
            self.assertIn('wd_peace_refused', kinds)
            cli('inspect', full, '--actor', 'alpha')
            cli('validate', scen)


if __name__ == '__main__':
    unittest.main()
