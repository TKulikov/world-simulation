"""Этап 17: многоэтапный бой, среды и водные операции, базы, производство отрядов, эффекты и флаги (17.1–17.6)."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from world_simulation.core.model import combat_points, combat_value
from world_simulation.core.simulation import Simulation
from world_simulation.forces.sieges import Siege
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent, configure_strategy
from tests.support import ROOT, scenario, stage


def base_wf():
    sc = scenario('warfare_world')
    sc['actors']['alpha']['actions'] = []
    sc['warfare'] = {'context_bytes': 3200}
    return sc


def add_unit(sc, key, owner, node, n=20, kind='пехотин', mob='ground', profile='гарнизон', readiness=None):
    cap = max(20, n * 3)
    u = {'role': 'отряд', 'profile': profile, 'speed': 1, 'reserve': cap, 'capacity': cap,
         'routes': ['водная_дорога'] if mob == 'naval' else ['водная_дорога', 'сухая_дорога', 'дальний_тракт'],
         'mobility': mob}
    br = {'пехотин': 'пехота', 'существо_тип': 'звери', 'машина_тип': 'машины'}[kind]
    f = {'owner': owner, 'node': node, 'control': 1, 'troops': {kind: n}, 'branch_limits': {br: n},
         'scale': 'ordinary', 'provenance': 'hypothesis'}
    if readiness is not None:
        u['readiness'] = readiness
    sc['units'][key] = u
    sc['formations'][key] = f


def clean_units(sc):
    sc['units'] = {}
    sc['formations'] = {}
    sc['naval']['ferry'] = {}
    sc['rations_per_supply'] = {}
    return sc


def set_owner(sc, node, owner):
    sc['map']['places'][node]['owner'] = owner
    for st in sc['stores'].values():
        if st['node'] == node and st.get('resource', 'grain') == 'grain':
            st['owner'] = owner


def entries(sim, kind):
    return [e for rec in sim.journal for e in rec['entries'] if e['kind'] == kind]


def paired_run(cfg, cut, total, configure=None):
    sim = Simulation(deepcopy(cfg))
    if configure is not None:
        configure(sim)
    sim.run(cut)
    r = Simulation.restore(sim.save())
    if configure is not None:
        configure(r)
    r.run(total - cut)
    sim.run(total - cut)
    return sim, r


def battle_scenario(specs, combat_cfg, engagements):
    sc = clean_units(base_wf())
    for key, (owner, node, n) in specs.items():
        add_unit(sc, key, owner, node, n=n)
    sc['rations_per_supply'] = {'гарнизон': 2}
    sc['warfare']['combat'] = combat_cfg
    sc['warfare']['engagements'] = engagements
    return sc


class MultiStageCombatTests(unittest.TestCase):
    def test_crushing_overmatch_vs_equal_attrition_same_seed(self):
        c_eq = {
            'enabled': True, 'stages_per_turn': 1, 'multi_turn': True, 'max_stages': 5, 'rout_ratio': 0.05,
            'stage_readiness_loss': 0.05, 'prisoner_share': 0.0, 'encircled_prisoner_share': 0.0,
            'winner_loss_base': 0.15, 'loser_loss_base': 0.15, 'draw_loss_base': 0.15,
        }
        s_eq = Simulation(battle_scenario(
            {'a1': ('alpha', 'даль', 20), 'b1': ('beta', 'даль', 20)}, c_eq,
            [{'turn': 1, 'node': 'даль', 'side_a': 'alpha', 'side_b': 'beta', 'units_a': ['a1'], 'units_b': ['b1']}]))
        s_eq.run(6)
        c_cr = dict(c_eq, winner_loss_min=0.02, winner_loss_base=0.05, loser_loss_base=0.2)
        s_cr = Simulation(battle_scenario(
            {'a1': ('alpha', 'даль', 30), 'a2': ('alpha', 'даль', 30), 'b1': ('beta', 'даль', 3)}, c_cr,
            [{'turn': 1, 'node': 'даль', 'side_a': 'alpha', 'side_b': 'beta',
              'units_a': ['a1', 'a2'], 'units_b': ['b1']}]))
        s_cr.run(6)

        st_eq = entries(s_eq, 'battle_stage')
        st_cr = entries(s_cr, 'battle_stage')
        self.assertGreaterEqual(len(st_eq), 4)
        a_eq_loss = sum(sum(e['troop_losses'].get(k, {}).values()) for e in st_eq for k in e['sides']['alpha'])
        b_eq_loss = sum(sum(e['troop_losses'].get(k, {}).values()) for e in st_eq for k in e['sides']['beta'])
        a_cr_loss = sum(sum(e['troop_losses'].get(k, {}).values()) for e in st_cr for k in e['sides']['alpha'])
        over = entries(s_cr, 'battle_over')
        self.assertTrue(over and over[0]['winner'] == 'alpha')
        # Победитель при подавляющем преимуществе теряет существенно меньше, чем стороны тяжёлого равного боя
        self.assertLess(a_cr_loss, min(a_eq_loss, b_eq_loss))
        for s in (s_eq, s_cr):
            self.assertTrue(s.contacts.balance.matches())
            self.assertTrue(s.balance_ok())
            self.assertEqual(Simulation.restore(s.save()).save(), s.save())

    def test_ongoing_battle_between_turns_reserve_and_retreat(self):
        cfg = battle_scenario(
            {'a1': ('alpha', 'даль', 15), 'b1': ('beta', 'даль', 16), 'a_res': ('alpha', 'даль', 20)},
            {'enabled': True, 'stages_per_turn': 1, 'multi_turn': True, 'max_stages': 8,
             'rout_ratio': 0.05, 'prisoner_share': 0.0, 'stage_readiness_loss': 0.02},
            [{'turn': 1, 'node': 'даль', 'side_a': 'alpha', 'side_b': 'beta',
              'units_a': ['a1'], 'units_b': ['b1']}])
        cfg['warfare']['commands'] = [
            {'turn': 2, 'op': 'commit_reserve', 'side': 'alpha', 'node': 'даль', 'limit': 1},
            {'turn': 3, 'op': 'battle_retreat', 'side': 'beta', 'node': 'даль'},
        ]
        s, r = paired_run(cfg, 2, 5)
        # После хода 2 состояние продолжающегося боя есть в снимке и побайтово загружается
        self.assertEqual(s.save(), r.save())
        self.assertTrue(any(e['kind'] == 'bf_reserve_committed' for e in entries(s, 'bf_reserve_committed')))
        res_ev = entries(s, 'bf_reserve_committed')[0]
        self.assertIn('a_res', res_ev['units'])
        self.assertTrue(entries(s, 'bf_withdraw'))
        self.assertNotEqual(s.units.forms['b1'].node, 'даль')
        self.assertTrue(s.contacts.balance.matches())

    def test_encirclement_prisoners_and_troop_balance(self):
        def build(encircled):
            sc = clean_units(base_wf())
            add_unit(sc, 'a1', 'alpha', 'остров', n=30)
            add_unit(sc, 'b1', 'beta', 'остров', n=20)
            sc['rations_per_supply'] = {'гарнизон': 2}
            sc['wars']['война_а_б']['retreat'] = {'capture_after': 2, 'readiness_loss': 0.5}
            sc['warfare']['combat'] = {
                'enabled': True, 'stages_per_turn': 2, 'multi_turn': True, 'max_stages': 4,
                'rout_ratio': 0.9, 'encircled_prisoner_share': 0.6, 'prisoner_share': 0.05,
                'stage_readiness_loss': 0.05,
            }
            if encircled:
                sc['events'] = [{'turn': 1, 'edge': 'w1', 'open': False}, {'turn': 1, 'edge': 'w2', 'open': False}]
            sc['warfare']['engagements'] = [
                {'turn': 1, 'node': 'остров', 'side_a': 'alpha', 'side_b': 'beta', 'units_a': ['a1'], 'units_b': ['b1']}]
            return sc

        s_enc = Simulation(build(True))
        s_enc.run(4)
        s_open = Simulation(build(False))
        s_open.run(4)
        cap_enc = sum(e['people'] for e in entries(s_enc, 'unit_taken_prisoner'))
        cap_open = sum(e['people'] for e in entries(s_open, 'unit_taken_prisoner'))
        self.assertGreater(cap_enc, cap_open)
        self.assertGreater(sum(sum(c.values()) for c in s_enc.units.retreats.prisoners.held.values()), 0)
        for s in (s_enc, s_open):
            self.assertTrue(s.contacts.balance.matches())
            self.assertTrue(s.balance_ok())
            self.assertEqual(Simulation.restore(s.save()).save(), s.save())

    def test_legacy_formula_preserved_without_combat_block(self):
        sc = battle_scenario(
            {'a1': ('alpha', 'даль', 30), 'b1': ('beta', 'даль', 10)},
            {'enabled': False}, [])
        # Используем реальный штурм через unit_orders (без включённого многоэтапного боя)
        sc2 = clean_units(base_wf())
        add_unit(sc2, 'a1', 'alpha', 'бухта', n=40)
        add_unit(sc2, 'b1', 'beta', 'верфь', n=10)
        sc2['rations_per_supply'] = {'гарнизон': 2}
        sc2['unit_orders'] = [{'turn': 1, 'unit': 'a1', 'action': 'attack', 'target': 'верфь',
                               'opponent': 'beta', 'authority': 'alpha'}]
        s = Simulation(sc2)
        s.run(3)
        self.assertFalse(entries(s, 'battle_stage'))
        self.assertTrue(any(e['kind'] == 'battle' for e in s.journal[-1]['entries']) or entries(s, 'battle'))
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())


class WaterAndDomainTests(unittest.TestCase):
    def test_water_battle_on_edge_and_node(self):
        # На водном ребре w2 через авто-битву среды
        sc = clean_units(base_wf())
        set_owner(sc, 'остров', 'gamma')
        set_owner(sc, 'гавань', 'gamma')
        sc['edges']['w2']['cost'] = 10
        add_unit(sc, 'ship_a1', 'alpha', 'остров', n=25, mob='naval')
        add_unit(sc, 'ship_b1', 'beta', 'гавань', n=25, mob='naval')
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['unit_orders'] = [
            {'turn': 1, 'unit': 'ship_a1', 'action': 'move', 'target': 'гавань', 'authority': 'alpha'},
            {'turn': 1, 'unit': 'ship_b1', 'action': 'move', 'target': 'остров', 'authority': 'beta'},
        ]
        sc['warfare']['domains'] = {'водная': {'locomotion': 'naval', 'edges': ['w1', 'w2'], 'auto_battle': True}}
        sc['warfare']['unit_domains'] = {'ship_a1': 'водная', 'ship_b1': 'водная'}
        sc['warfare']['combat'] = {'enabled': True, 'stages_per_turn': 1, 'multi_turn': True,
                                   'max_stages': 4, 'rout_ratio': 0.2, 'prisoner_share': 0}
        s = Simulation(sc)
        s.run(5)
        st_edge = [e for e in entries(s, 'battle_stage') if e.get('edge') == 'w2']
        self.assertTrue(st_edge)
        self.assertTrue(all(e['rolls'] for e in st_edge))
        self.assertTrue(s.contacts.balance.matches())
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())

        # Бой водных сил в узле через сценарное сражение
        scn = clean_units(base_wf())
        add_unit(scn, 'ship_a', 'alpha', 'бухта', n=25, mob='naval')
        add_unit(scn, 'ship_b', 'beta', 'бухта', n=20, mob='naval')
        scn['rations_per_supply'] = {'гарнизон': 2}
        scn['warfare']['domains'] = {'водная': {'locomotion': 'naval'}}
        scn['warfare']['unit_domains'] = {'ship_a': 'водная', 'ship_b': 'водная'}
        scn['warfare']['combat'] = {'enabled': True, 'stages_per_turn': 2, 'multi_turn': False,
                                    'prisoner_share': 0, 'rout_ratio': 0.3}
        scn['warfare']['engagements'] = [
            {'turn': 1, 'node': 'бухта', 'side_a': 'alpha', 'side_b': 'beta', 'domain': 'водная'}]
        sn = Simulation(scn)
        sn.run(3)
        st_node = [e for e in entries(sn, 'battle_stage') if e.get('node') == 'бухта']
        self.assertTrue(st_node)
        self.assertTrue(any(e['troop_losses'] for e in st_node))
        self.assertTrue(sn.contacts.balance.matches())
        self.assertEqual(Simulation.restore(sn.save()).save(), sn.save())

    def test_carrier_passenger_loss_and_ferry_wear_recovery(self):
        sc = clean_units(base_wf())
        add_unit(sc, 'ship_b', 'beta', 'бухта', n=10, mob='naval')
        add_unit(sc, 'land_b', 'beta', 'бухта', n=20, mob='ground')
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['naval']['ferry']['ship_b'] = 30
        sc['unit_orders'] = [{'turn': 1, 'unit': 'land_b', 'action': 'move', 'target': 'остров', 'authority': 'beta'}]
        sc['warfare']['transport'] = {
            'passenger_loss_share': 0.5, 'cargo_loss_share': 0.5, 'cargo_capture_share': 0.5,
            'ferry_wear_on_intercept': 0.6, 'ferry_repair_per_turn': 0.3, 'ferry_min_factor': 0.2,
        }
        sc['warfare']['commands'] = [
            {'turn': 1, 'phase': 'after_move', 'op': 'transport_strike', 'edge': 'w1', 'captor': 'alpha', 'victim': 'beta'}]
        s1 = Simulation(sc)
        s1.step()
        # Сразу после перехвата: часть пассажиров потеряна, износ парома 0.6 -> вместимость 0.4 от номинала
        self.assertLess(sum(s1.units.forms['land_b'].troops.values()), 20)
        self.assertAlmostEqual(s1.warfare.ferry_factor('ship_b'), 0.4, places=4)
        doc1 = s1.save()
        self.assertEqual(Simulation.restore(doc1).save(), doc1)
        self.assertTrue(s1.contacts.balance.matches())
        self.assertTrue(s1.inventory.balance_ok())

        # Далее паром стоит без движения и восстанавливает износ до полной вместимости
        s_rest, r_rest = paired_run(cfg=sc, cut=1, total=8)
        self.assertAlmostEqual(s_rest.warfare.ferry_factor('ship_b'), 1.0, places=4)
        self.assertEqual(s_rest.warfare.ferry_wear.get('ship_b', 0.0), 0.0)
        self.assertEqual(s_rest.save(), r_rest.save())

    def test_ferry_wear_from_crossing_vs_zero_wear(self):
        def build(wear_rate):
            sc = clean_units(base_wf())
            set_owner(sc, 'остров', 'gamma')
            add_unit(sc, 'ship_a', 'alpha', 'бухта', n=10, mob='naval')
            sc['rations_per_supply'] = {'гарнизон': 2}
            sc['naval']['ferry'] = {'ship_a': 20}
            sc['edges']['w1']['cost'] = 10
            sc['unit_orders'] = [{'turn': 1, 'unit': 'ship_a', 'action': 'move', 'target': 'остров', 'authority': 'alpha'}]
            sc['warfare']['transport'] = {'ferry_wear_per_crossing': wear_rate, 'ferry_repair_per_turn': 0.0}
            return sc

        s_wear = Simulation(build(0.2))
        s_zero = Simulation(build(0.0))
        s_wear.run(2)
        s_zero.run(2)
        self.assertTrue(any('w1' in [s_wear.journal[i]['state']['units']['units']['ship_a'].get('edge')] for i in range(len(s_wear.journal))))
        self.assertLess(s_wear.warfare.ferry_factor('ship_a'), 1.0)
        self.assertEqual(s_zero.warfare.ferry_factor('ship_a'), 1.0)
        self.assertEqual(Simulation.restore(s_wear.save()).save(), s_wear.save())

    def test_real_caravan_intercept_cargo_and_store_cargo_balance(self):
        sc = base_wf()
        clean_units(sc)
        sc['stores']['s_остров']['grain'] = 20
        sc['offers'] = {'зерно_на_воде': {'source': 's_бухта', 'amount': 4, 'price': 2}}
        sc['routes']['водная_дорога']['toll'] = 1
        sc['caravans'] = {
            'обоз_бета': {'owner': 'beta', 'node': 'остров', 'destination': 's_остров', 'supply_nodes': [],
                          'permits': {'водная_дорога': None}, 'allowed_routes': ['водная_дорога'], 'reserve': 15,
                          'capacity': 15, 'toll_limit': 5, 'profile': 'обоз', 'speed': 1},
        }
        sc['warfare']['transport'] = {'cargo_loss_share': 0.5, 'cargo_capture_share': 0.5}
        sc['warfare']['commands'] = [
            {'turn': 5, 'phase': 'after_move', 'op': 'transport_strike', 'edge': 'w1', 'captor': 'alpha', 'victim': 'beta'}]
        s = Simulation(sc)
        s.run(4)
        tot4 = s.inventory.inventory_totals()['grain']
        self.assertEqual(s.caravans['обоз_бета'].cargo, 4)
        s, r = paired_run(cfg=sc, cut=5, total=8)
        ev = entries(s, 'bf_transport_loss')
        self.assertTrue(ev and ev[0]['cargo'])
        c_row = ev[0]['cargo'][0]
        self.assertEqual(c_row['to_captor'], 1)
        self.assertEqual(c_row['lost'], 1)
        self.assertTrue(s.inventory.balance_ok())
        self.assertEqual(s.save(), r.save())

        # Складской груз: перенос доли каптору и списание потери
        scg = base_wf()
        scg['warfare']['transport'] = {'cargo_loss_share': 0.5, 'cargo_capture_share': 0.5}
        scg['warfare']['commands'] = [
            {'turn': 2, 'op': 'cargo_strike', 'node': 'остров', 'captor': 'alpha', 'victim': 'beta', 'resource': 'плиты'}]
        sg = Simulation(scg)
        sg.run(4)
        self.assertTrue(sg.inventory.balance_ok())
        self.assertTrue(any(e['rows'] for e in entries(sg, 'bf_store_cargo')))
        self.assertEqual(Simulation.restore(sg.save()).save(), sg.save())

    def test_naval_blockade_and_common_siege_isolation(self):
        sc = clean_units(base_wf())
        add_unit(sc, 'ship_a', 'alpha', 'остров', n=20, mob='naval')
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['warfare']['domains'] = {'водная': {'locomotion': 'naval', 'blockade': True, 'edges': ['w1', 'w2']}}
        sc['warfare']['unit_domains'] = {'ship_a': 'водная'}
        s = Simulation(sc)
        s.run(2)
        self.assertEqual(set(s.warfare.blockade_edges_against('остров', 'beta')), {'w1', 'w2'})
        self.assertFalse(s.units.movement.allowed(s.units.units['ship_a'], 'w1', 'beta', live=True))

        # Общий расчёт изоляции осады: одна осаждающая ветка на w1 блокирует только w1, вода без флота остаётся открытой
        siege_row = Siege('alpha', 'alpha', 'остров', 'beta', 'w1')
        self.assertTrue(s.units.sieges.isolated('остров', 'beta', [siege_row]))
        s_plain = clean_units(base_wf())
        add_unit(s_plain, 'ship_a', 'alpha', 'остров', n=20, mob='naval')
        s_plain['rations_per_supply'] = {'гарнизон': 2}
        sp = Simulation(s_plain)
        self.assertFalse(sp.units.sieges.isolated('остров', 'beta', [siege_row]))
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())

    def test_three_domains_one_loop_intercept_and_stealth(self):
        def build(stealth_val):
            sc = clean_units(base_wf())
            sc['map']['places']['остров']['owner'] = 'gamma'
            sc['stores']['s_остров']['owner'] = 'gamma'
            sc['edges']['w1']['cost'] = 8
            add_unit(sc, 'w_move_a', 'alpha', 'бухта', mob='naval')
            add_unit(sc, 'w_int_b', 'beta', 'остров', mob='naval')
            add_unit(sc, 'air_move_a', 'alpha', 'верфь', mob='flight')
            add_unit(sc, 'air_int_b', 'beta', 'даль', mob='flight')
            add_unit(sc, 'jp_move_a', 'alpha', 'перекрёсток', mob='flight')
            add_unit(sc, 'jp_int_b', 'beta', 'бухта', mob='flight')
            for k in ('w_int_b', 'air_int_b', 'jp_int_b'):
                sc['formations'][k]['troops'] = {'пехотин': 30}
                sc['formations'][k]['branch_limits'] = {'пехота': 30}
            sc['rations_per_supply'] = {'гарнизон': 2}
            sc['unit_orders'] = [
                {'turn': 1, 'unit': 'w_move_a', 'action': 'move', 'target': 'остров', 'authority': 'alpha'},
                {'turn': 1, 'unit': 'air_move_a', 'action': 'move', 'target': 'даль', 'authority': 'alpha'},
                {'turn': 1, 'unit': 'jp_move_a', 'action': 'move', 'target': 'бухта', 'authority': 'alpha'},
            ]
            sc['warfare']['domains'] = {
                'канал': {'locomotion': 'naval', 'intercept': True, 'reach': 2, 'intercept_chance': 1.0,
                          'stealth_factor': 1.0, 'stealth_units': {'w_move_a': stealth_val},
                          'outcomes': {'stop_ratio': 0.1, 'pushback_ratio': 10.0, 'rout_ratio': 15.0,
                                       'stop_loss': 0.2}},
                'эфир': {'locomotion': 'flight', 'intercept': True, 'reach': 2, 'intercept_chance': 1.0,
                         'stealth_factor': 1.0,
                         'outcomes': {'pushback_ratio': 0.5, 'rout_ratio': 15.0, 'pushback_loss': 0.2}},
                'переход': {'locomotion': 'flight', 'intercept': True, 'reach': 2, 'intercept_chance': 1.0,
                            'stealth_factor': 1.0,
                            'outcomes': {'rout_ratio': 0.5, 'rout_loss': 0.3, 'rout_troop_loss': 0.2}},
            }
            sc['warfare']['unit_domains'] = {
                'w_move_a': 'канал', 'w_int_b': 'канал',
                'air_move_a': 'эфир', 'air_int_b': 'эфир',
                'jp_move_a': 'переход', 'jp_int_b': 'переход',
            }
            return sc

        s = Simulation(build(0.0))
        s.run(2)
        by_dom = {e['domain']: e['outcome'] for e in entries(s, 'bf_intercept') if e['outcome'] != 'evaded'}
        self.assertEqual(by_dom, {'канал': 'stop', 'эфир': 'pushback', 'переход': 'rout'})
        self.assertTrue(s.contacts.balance.matches())
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())

        # Полная маскировка снижает шанс до нуля — те же три среды уходят от перехвата
        sc_st = build(1.0)
        sc_st['warfare']['domains']['эфир']['stealth_units'] = {'air_move_a': 1.0}
        sc_st['warfare']['domains']['переход']['stealth_units'] = {'jp_move_a': 1.0}
        s_st = Simulation(sc_st)
        s_st.run(2)
        outcomes = [e['outcome'] for e in entries(s_st, 'bf_intercept')]
        self.assertEqual(outcomes, ['evaded'] * len(outcomes))
        self.assertTrue(outcomes)

        # В исходнике модуля нет ветвлений по именам этих сред
        src = (ROOT / 'world_simulation/forces/warfare.py').read_text(encoding='utf-8')
        for dname in ('канал', 'эфир', 'переход', 'водная'):
            self.assertNotIn(f"'{dname}'", src)
            self.assertNotIn(f'"{dname}"', src)

    def test_domain_supremacy_limits_enemy_intercept_and_operations(self):
        def build(strong_alpha):
            sc = clean_units(base_wf())
            set_owner(sc, 'перекрёсток', 'gamma')
            add_unit(sc, 'air_move_a', 'alpha', 'верфь', n=80 if strong_alpha else 20, mob='flight')
            add_unit(sc, 'air_int_b', 'beta', 'даль', n=20, mob='flight')
            add_unit(sc, 'b_mover', 'beta', 'верфь', n=15, mob='flight')
            sc['rations_per_supply'] = {'гарнизон': 2}
            sc['unit_orders'] = [
                {'turn': 1, 'unit': 'air_move_a', 'action': 'move', 'target': 'даль', 'authority': 'alpha'},
                {'turn': 1, 'unit': 'b_mover', 'action': 'move', 'target': 'перекрёсток', 'authority': 'beta'},
            ]
            sc['warfare']['domains'] = {
                'эфир': {'locomotion': 'flight', 'intercept': True, 'reach': 2, 'intercept_chance': 1.0,
                         'supremacy_ratio': 1.3, 'supremacy_enemy_intercept_mult': 0.0,
                         'supremacy_intercept_bonus': 0.3, 'supremacy_operation_loss': 0.2,
                         'outcomes': {'stop_ratio': 0.1, 'stop_loss': 0.5}},
            }
            sc['warfare']['unit_domains'] = {'air_move_a': 'эфир', 'air_int_b': 'эфир', 'b_mover': 'эфир'}
            return sc

        s_weak = Simulation(build(False))
        s_weak.run(2)
        s_strong = Simulation(build(True))
        s_strong.run(2)
        outs_weak = [e['outcome'] for e in entries(s_weak, 'bf_intercept') if e['subject'] == 'air_move_a']
        outs_strong = [e['outcome'] for e in entries(s_strong, 'bf_intercept') if e['subject'] == 'air_move_a']
        self.assertIn('stop', outs_weak)
        self.assertTrue(outs_strong and all(o == 'evaded' for o in outs_strong))
        self.assertTrue(entries(s_strong, 'bf_supremacy_pressure'))
        self.assertTrue(s_strong.contacts.balance.matches())
        self.assertEqual(Simulation.restore(s_strong.save()).save(), s_strong.save())

    def test_legacy_naval_scenario_without_regression(self):
        s_base = Simulation(scenario('river_sea_ops'))
        s_base.run(8)
        sc2 = scenario('river_sea_ops')
        sc2['warfare'] = {'context_bytes': 3200}
        s_wf = Simulation(sc2)
        s_wf.run(8)
        self.assertEqual([r['entries'] for r in s_base.journal], [r['entries'] for r in s_wf.journal])
        st1 = {k: v for k, v in s_base.save()['state'].items() if k != 'wars'}
        st2 = {k: v for k, v in s_wf.save()['state'].items() if k != 'wars' and k != 'warfare'}
        self.assertEqual(st1, st2)


class BasesAndProductionTests(unittest.TestCase):
    def test_naval_bases_by_initial_owner_two_branches(self):
        def build(port_owner):
            sc = clean_units(base_wf())
            set_owner(sc, 'бухта', port_owner)
            add_unit(sc, 'ship_a', 'alpha', 'остров', n=15, mob='naval')
            sc['rations_per_supply'] = {'гарнизон': 2}
            sc['warfare']['bases'] = {'naval': {'range': 1, 'secure_turns': 0, 'nodes': ['бухта', 'остров', 'гавань']}}
            return sc

        # Атакующий naval отряд alpha при базе alpha на бухте может идти на w1; при потере бухты (база beta) дальность закрывается
        s_own = Simulation(build('alpha'))
        s_lost = Simulation(build('beta'))
        self.assertTrue(s_own.warfare.naval_edge_ok(s_own.naval, s_own.units.units['ship_a'], 'w1', 'alpha'))
        self.assertFalse(s_lost.warfare.naval_edge_ok(s_lost.naval, s_lost.units.units['ship_a'], 'w1', 'alpha'))
        self.assertEqual(Simulation.restore(s_lost.save()).save(), s_lost.save())

    def test_base_secure_turns_timeline_and_immediate_loss(self):
        sc = base_wf()
        clean_units(sc)
        add_unit(sc, 'atk_a', 'alpha', 'верфь', n=40)
        add_unit(sc, 'def_b', 'beta', 'даль', n=2)
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['wars']['война_а_б']['retreat'] = {'capture_after': 2, 'readiness_loss': 0.5}
        sc['warfare']['bases'] = {'возд': {'range': 1, 'secure_turns': 2, 'nodes': ['даль', 'верфь']}}
        sc['unit_orders'] = [
            {'turn': 1, 'unit': 'atk_a', 'action': 'attack', 'target': 'даль', 'opponent': 'beta', 'authority': 'alpha'}]
        sim = Simulation(sc)
        switch_since = None
        for t in range(1, 7):
            sim.step()
            row = sim.warfare.base_ctrl['даль']
            if row['controller'] == 'alpha':
                switch_since = row['since']
                break
        self.assertIsNotNone(switch_since)
        self.assertEqual(sim.units.node_holder('даль'), 'alpha')
        # Сразу после переключения база 'даль' у beta уже не базируется, а у alpha ещё на сроке закрепления
        self.assertNotIn('даль', sim.warfare._operational_bases('возд', 'beta'))
        self.assertNotIn('даль', sim.warfare._operational_bases('возд', 'alpha'))
        # Дошагиваем ровно до since + secure_turns: база закреплена у нового владельца
        remaining = (switch_since + 2) - sim.turn
        self.assertGreaterEqual(remaining, 0)
        sim.run(remaining)
        self.assertIn('даль', sim.warfare._operational_bases('возд', 'alpha'))
        self.assertNotIn('даль', sim.warfare._operational_bases('возд', 'beta'))
        doc = sim.save()
        self.assertEqual(Simulation.restore(doc).save(), doc)

    def test_production_with_recipe_labor_and_refusal_without_cost(self):
        def build(starve_labor):
            sc = clean_units(base_wf())
            add_unit(sc, 'a_keep', 'alpha', 'верфь', n=5)
            sc['rations_per_supply'] = {'гарнизон': 2}
            sc['labor'] = {
                'workers': {'верфь': 100},
                'skills': {'базовая': {'rank': 0, 'share': 1.0}},
                'priority': ['труд_сектор', 'production', 'military', 'training', 'construction'],
                'sector_workers': {'верфь': {'труд_сектор': 100 if starve_labor else 10}},
            }
            sc['warfare']['domains'] = {'водная': {'locomotion': 'naval'}}
            sc['warfare']['unit_projects'] = {
                'recipes': {
                    'галера': {
                        'node': 'верфь', 'owner': 'alpha', 'troops': {'пехотин': 8},
                        'unit_profile': 'гарнизон', 'mobility': 'naval', 'domain': 'водная',
                        'inputs': [{'store': 'плиты_v', 'amount': 10}], 'pool_cost': {'серебро': 5},
                        'duration': 2, 'workers': 10, 'routes': ['водная_дорога'], 'capacity': 12,
                    },
                },
                'schedule': [{'turn': 1, 'recipe': 'галера'}],
            }
            return sc

        ok_sim, r_ok = paired_run(build(False), 1, 5)
        new_keys = [k for k in ok_sim.units.units if k.startswith('u_proj')]
        self.assertEqual(len(new_keys), 1)
        self.assertEqual(ok_sim.units.forms[new_keys[0]].owner, 'alpha')
        self.assertEqual(ok_sim.units.units[new_keys[0]].mobility, 'naval')
        self.assertEqual(ok_sim.warfare.unit_domain(new_keys[0]), 'водная')
        # Входы списаны ровно один раз на сумму рецепта (10 плит) и ещё раз не списываются на последующих ходах
        # Проверим через inventory totals: ресурс плиты уменьшился на 10 относительно соседнего производства (нет производства плит в сценарии)
        init_p_grain = scenario('warfare_world')['stores']['плиты_v']['grain']
        self.assertEqual(ok_sim.stores['плиты_v'].grain, init_p_grain - 10)
        self.assertEqual(ok_sim.inventory.extra_destroyed.get('плиты', 0), 10)
        self.assertTrue(ok_sim.balance_ok())
        self.assertTrue(ok_sim.council.balance_ok())
        self.assertTrue(ok_sim.contacts.balance.matches())
        self.assertEqual(ok_sim.save(), r_ok.save())

        s_no = Simulation(build(True))
        s_no.run(4)
        self.assertFalse([k for k in s_no.units.units if k.startswith('u_proj')])
        refused = entries(s_no, 'bf_project_refused')
        self.assertTrue(refused and refused[0]['reason'] == 'labor')
        # Входные плиты не списаны при отказе
        self.assertEqual(s_no.stores['плиты_v'].grain, scenario('warfare_world')['stores']['плиты_v']['grain'])
        self.assertTrue(s_no.balance_ok())
        self.assertEqual(Simulation.restore(s_no.save()).save(), s_no.save())

    def test_production_insufficient_pool_cost_refusal(self):
        sc = clean_units(base_wf())
        add_unit(sc, 'a_keep', 'alpha', 'верфь', n=5)
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['warfare']['unit_projects'] = {
            'recipes': {
                'дорогой': {'node': 'верфь', 'owner': 'alpha', 'troops': {'пехотин': 8},
                            'inputs': [{'store': 'плиты_v', 'amount': 5}],
                            'pool_cost': {'серебро': 5000}, 'duration': 1},
            },
            'schedule': [{'turn': 1, 'recipe': 'дорогой'}],
        }
        s = Simulation(sc)
        s.run(3)
        self.assertTrue(entries(s, 'bf_project_refused'))
        self.assertEqual(s.stores['плиты_v'].grain, 80)
        self.assertEqual(s.council.resources['alpha']['серебро'], 100)
        self.assertTrue(s.balance_ok())
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())


class QueueAndTraitsTests(unittest.TestCase):
    def queue_cfg(self, stacking_kind='max'):
        sc = clean_units(base_wf())
        add_unit(sc, 'u_a', 'alpha', 'бухта', n=20)
        add_unit(sc, 'u_b', 'beta', 'бухта', n=20)
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['actors']['alpha']['resources']['серебро'] = 60
        sc['warfare']['combat'] = {'enabled': True, 'stages_per_turn': 1, 'multi_turn': False, 'prisoner_share': 0}
        sc['warfare']['effects_queue'] = {
            'stacking': {'shield': stacking_kind, 'combat': 'sum'},
            'effects': {
                'щит': {'target': 'side', 'cost': {'серебро': 8},
                        'modifiers': [{'kind': 'shield', 'value': 20.0, 'duration': 3}]},
                'слабый_щит': {'target': 'side', 'cost': {'серебро': 4},
                               'modifiers': [{'kind': 'shield', 'value': 10.0, 'duration': 3}]},
                'усиление': {'target': 'unit', 'cost': {'серебро': 6},
                             'modifiers': [{'kind': 'combat', 'value': 10.0, 'duration': 1}],
                             'primitives': [{'op': 'unit_readiness', 'delta': 0.1}]},
                'перекрыть': {'target': 'node', 'cost': {'серебро': 4},
                              'primitives': [{'op': 'close_edge', 'edge': 'l1', 'duration': 2}]},
                'слишком_дорого': {'target': 'unit', 'cost': {'серебро': 500},
                                   'primitives': [{'op': 'unit_readiness', 'delta': 5.0}]},
            },
            'intents': [
                {'turn': 1, 'stage': 'pre_move', 'effect': 'перекрыть', 'actor': 'alpha', 'target': 'бухта', 'source': 's5'},
                {'turn': 1, 'stage': 'pre_battle', 'effect': 'щит', 'actor': 'alpha', 'target': 'alpha', 'source': 's1'},
                {'turn': 1, 'stage': 'pre_battle', 'effect': 'щит', 'actor': 'alpha', 'target': 'alpha', 'source': 's1'},
                {'turn': 1, 'stage': 'pre_battle', 'effect': 'слабый_щит', 'actor': 'alpha', 'target': 'alpha', 'source': 's2'},
                {'turn': 1, 'stage': 'pre_battle', 'effect': 'усиление', 'actor': 'alpha', 'target': 'u_a', 'source': 's3'},
                {'turn': 1, 'stage': 'pre_battle', 'effect': 'слишком_дорого', 'actor': 'alpha', 'target': 'u_a', 'source': 's4'},
                {'turn': 1, 'stage': 'post_battle', 'effect': 'усиление', 'actor': 'alpha', 'target': 'u_a', 'source': 's6'},
            ],
        }
        sc['warfare']['engagements'] = [
            {'turn': 1, 'node': 'бухта', 'side_a': 'alpha', 'side_b': 'beta', 'units_a': ['u_a'], 'units_b': ['u_b']}]
        return sc

    def test_queue_stages_battle_factors_dedup_and_no_double_charge(self):
        s = Simulation(self.queue_cfg('max'))
        silver0 = s.council.resources['alpha']['серебро']
        s.run(3)
        # Исполнены перекрыть(4), щит(8), слабый_щит(4), усиление(6) на pre_battle и усиление post_battle (6)?
        # post_battle усиление от того же actor/effect, но другое target? target тот же u_a, source s6 отличен -> дедуп по source пропускает.
        # Однако cooldown=0, второй усиление в post_battle исполнится и снимет... проверим точную сумму по журналу executed
        exec_costs = {}
        for e in entries(s, 'bf_effect_executed'):
            exec_costs[e['effect']] = exec_costs.get(e['effect'], 0) + 1
        # Дубликат щит и слишком_дорого отклонены, в балансе нет их стоимости
        silver_spent = 60 - s.council.resources['alpha']['серебро']
        expected_spent = (exec_costs.get('щит', 0) * 8 + exec_costs.get('слабый_щит', 0) * 4
                          + exec_costs.get('усиление', 0) * 6 + exec_costs.get('перекрыть', 0) * 4)
        self.assertEqual(silver_spent, expected_spent)
        self.assertEqual(exec_costs.get('щит', 0), 1)
        self.assertEqual(exec_costs.get('слишком_дорого', 0), 0)
        reasons = {e['reason'] for e in entries(s, 'bf_effect_blocked')}
        self.assertIn('duplicate_target_source', reasons)
        self.assertIn('cost:серебро', reasons)

        # non-stacking max оставил один щит (20)
        shields = [m for m in s.warfare.mods if m['kind'] == 'shield']
        self.assertEqual(len(shields), 1)
        self.assertEqual(shields[0]['value'], 20.0)
        # battle_factors содержит вклад модификаторов
        bfs = entries(s, 'battle_factors')
        self.assertTrue(bfs)
        alpha_eff = bfs[0]['effects']['alpha']
        self.assertIn('щит', alpha_eff)
        self.assertIn('усиление', alpha_eff)
        self.assertEqual(alpha_eff['щит'], combat_value(combat_points(20.0)))
        # pre_move close_edge закрыл l1 на два хода (1 и 2), на третий истёк
        closed_by_turn = {r['turn']: r['state']['closed_edges'] for r in s.journal}
        self.assertIn('l1', closed_by_turn[1])
        self.assertIn('l1', closed_by_turn[2])
        self.assertNotIn('l1', closed_by_turn[3])
        self.assertTrue(s.council.balance_ok())
        self.assertTrue(s.inventory.balance_ok())
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())

    def test_queue_stacking_none_and_sum_modes(self):
        # 'none': вторая ненакладываемая модификация отклоняется ДО списания стоимости
        sc_none = self.queue_cfg('none')
        # Уберём пост боя и перекрыть, оставим только щит и слабый щит
        sc_none['warfare']['effects_queue']['intents'] = [
            it for it in sc_none['warfare']['effects_queue']['intents']
            if it['effect'] in ('щит', 'слабый_щит')]
        s_none = Simulation(sc_none)
        s_none.run(2)
        self.assertIn('modifier_conflict', {e['reason'] for e in entries(s_none, 'bf_effect_blocked')})
        # Потрачен только щит (8) — слабый_щит (4) отклонён без списания
        self.assertEqual(60 - s_none.council.resources['alpha']['серебро'], 8)
        self.assertEqual(Simulation.restore(s_none.save()).save(), s_none.save())

        # 'sum': разные источники суммируются (два щита активны)
        sc_sum = self.queue_cfg('sum')
        sc_sum['warfare']['effects_queue']['intents'] = [
            it for it in sc_sum['warfare']['effects_queue']['intents']
            if it['effect'] in ('щит', 'слабый_щит')]
        s_sum = Simulation(sc_sum)
        s_sum.run(2)
        shields = [m for m in s_sum.warfare.mods if m['kind'] == 'shield']
        self.assertEqual(len(shields), 2)
        self.assertEqual(60 - s_sum.council.resources['alpha']['серебро'], 12)
        self.assertEqual(Simulation.restore(s_sum.save()).save(), s_sum.save())

    def test_legacy_battle_includes_effect_in_battle_factors(self):
        sc = clean_units(base_wf())
        add_unit(sc, 'u_a', 'alpha', 'бухта', n=30)
        add_unit(sc, 'u_b', 'beta', 'бухта', n=10)
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['warfare']['effects_queue'] = {
            'effects': {
                'укрепление': {'target': 'side', 'cost': {},
                               'modifiers': [{'kind': 'shield', 'value': 5.0, 'duration': 2}]},
            },
            'intents': [{'turn': 1, 'stage': 'pre_battle', 'effect': 'укрепление', 'actor': 'alpha',
                         'target': 'alpha', 'source': 'q1'}],
        }
        # Без combat.enabled используется прежний бой; для стадии pre_battle до броска у нас after_contacts — используем многоэтапный бой с явным battle_factors
        sc['warfare']['combat'] = {'enabled': True, 'stages_per_turn': 1, 'multi_turn': False, 'prisoner_share': 0}
        sc['warfare']['engagements'] = [
            {'turn': 1, 'node': 'бухта', 'side_a': 'alpha', 'side_b': 'beta', 'units_a': ['u_a'], 'units_b': ['u_b']}]
        s = Simulation(sc)
        s.run(2)
        bfs = entries(s, 'battle_factors')
        self.assertTrue(bfs)
        self.assertIn('укрепление', bfs[0]['effects']['alpha'])
        self.assertEqual(bfs[0]['effects']['alpha']['укрепление'], combat_value(combat_points(5.0)))
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())

    def test_cooldown_blocks_repeat_without_charge(self):
        sc = clean_units(base_wf())
        add_unit(sc, 'u_a', 'alpha', 'бухта', n=10)
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['warfare']['effects_queue'] = {
            'effects': {
                'импульс': {'target': 'unit', 'cost': {'серебро': 5}, 'cooldown': 3,
                            'primitives': [{'op': 'unit_readiness', 'delta': 0.1}]},
            },
            'intents': [
                {'turn': 1, 'stage': 'pre_battle', 'effect': 'импульс', 'actor': 'alpha', 'target': 'u_a', 'source': 'a'},
                {'turn': 2, 'stage': 'pre_battle', 'effect': 'импульс', 'actor': 'alpha', 'target': 'u_a', 'source': 'b'},
            ],
        }
        s = Simulation(sc)
        s.run(3)
        blocked = entries(s, 'bf_effect_blocked')
        self.assertTrue(any(e['reason'] == 'cooldown' for e in blocked))
        self.assertEqual(100 - s.council.resources['alpha']['серебро'], 5)
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())

    def test_mixed_traits_living_creature_machine_one_run(self):
        sc = clean_units(base_wf())
        add_unit(sc, 'солдат', 'alpha', 'бухта', n=20, kind='пехотин', profile='гарнизон')
        add_unit(sc, 'существо', 'alpha', 'бухта', n=12, kind='существо_тип', profile='существо')
        add_unit(sc, 'машина', 'alpha', 'бухта', n=12, kind='машина_тип', mob='ground', profile='машина', readiness=0.8)
        sc['rations_per_supply'] = {'гарнизон': 2, 'существо': 2, 'машина': 2}
        sc['morale'] = {'initial': 25, 'attack_min': 30, 'rout_threshold': 10, 'desertion_threshold': 5}
        sc['service'] = {'initial': 0, 'tenure_step': 2}
        sc['wounded'] = {'percent': 50, 'hospitals': {'бухта': 10}}
        sc['disease'] = {'base_risk': 0.4, 'crowd_bonus': 0.0, 'supply_relief': 0.0,
                         'recovery_rest': 0.0, 'recovery_field': 0.0}
        sc['warfare']['unit_traits'] = {
            'profiles': {
                'гарнизон': {'food': True, 'food_resource': 'пища', 'morale': True, 'desertion': True,
                             'disease': True, 'aging': True, 'heal': True, 'repair': False},
                'существо': {'food': False, 'morale': False, 'desertion': False, 'disease': False,
                             'aging': True, 'heal': True, 'repair': False},
                'машина': {'food': False, 'morale': False, 'desertion': False, 'disease': False,
                           'aging': False, 'heal': False, 'repair': True},
            },
            'food': {'amount': 2, 'shortage_loss': 1.0},
            'repair': {'pool': 'детали', 'amount': 2, 'readiness_gain': 0.2},
        }
        sim = Simulation(sc)
        d0 = sim.council.resources['alpha']['детали']
        food0 = sim.stores['пища_b'].grain
        m_r0 = sim.units.units['машина'].readiness
        sim.run(5)
        self.assertFalse(sim.morale.can_assault('солдат'))
        self.assertTrue(sim.morale.can_assault('машина'))
        self.assertTrue(sim.morale.can_assault('существо'))
        self.assertEqual(sim.morale.value('машина'), 25)
        self.assertEqual(sim.morale.value('существо'), 25)
        ds = entries(sim, 'disease_state')
        self.assertTrue(ds)
        self.assertTrue(all(set(e['rows']) == {'солдат'} for e in ds))
        tenure = sim.service.tenure
        self.assertEqual(tenure['машина'], 0)
        self.assertGreater(tenure['солдат'], 0)
        self.assertGreater(tenure['существо'], 0)
        self.assertGreater(sim.units.units['машина'].readiness, m_r0)
        spent_details = d0 - sim.council.resources['alpha']['детали']
        repair_events = [e for e in entries(sim, 'bf_repair')]
        self.assertEqual(spent_details, 2 * len(repair_events))
        self.assertTrue(all(e['subject'] == 'машина' for e in repair_events))
        self.assertLess(sim.stores['пища_b'].grain, food0)
        self.assertEqual({e['subject'] for e in entries(sim, 'bf_food')}, {'солдат'})
        self.assertTrue(sim.balance_ok())
        self.assertTrue(sim.council.balance_ok())
        self.assertTrue(sim.contacts.balance.matches())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
        r = Simulation.restore(sim.save())
        r.run(2)
        sim.run(2)
        self.assertEqual(r.save(), sim.save())

    def test_morale_flag_blocks_spirit_loss_in_battle(self):
        sc = clean_units(base_wf())
        add_unit(sc, 'hum_a', 'alpha', 'даль', n=20, profile='гарнизон')
        add_unit(sc, 'mac_b', 'beta', 'даль', n=20, kind='машина_тип', profile='машина')
        sc['rations_per_supply'] = {'гарнизон': 2, 'машина': 2}
        sc['morale'] = {'initial': 50}
        sc['warfare']['unit_traits'] = {
            'profiles': {'гарнизон': {'morale': True}, 'машина': {'morale': False}},
        }
        sc['warfare']['combat'] = {'enabled': True, 'stages_per_turn': 1, 'multi_turn': True,
                                   'max_stages': 5, 'rout_ratio': 0.05, 'prisoner_share': 0.0,
                                   'stage_readiness_loss': 0.02}
        sc['warfare']['engagements'] = [
            {'turn': 1, 'node': 'даль', 'side_a': 'alpha', 'side_b': 'beta',
             'units_a': ['hum_a'], 'units_b': ['mac_b']}]
        s = Simulation(sc)
        s.run(4)
        self.assertLess(s.morale.value('hum_a'), 50)
        self.assertEqual(s.morale.value('mac_b'), 50)
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())

    def test_heal_flag_and_mobilization_labor_employment(self):
        def build(with_traits):
            sc = deepcopy(scenario('warfare_world'))
            sc['troop_types']['пехотин']['recruit_from'] = 'население'
            for a in sc['actors'].values():
                a['resources']['население'] = 200
            clean_units(sc)
            add_unit(sc, 'машина_b', 'beta', 'верфь', n=15, kind='машина_тип', mob='ground', profile='машина')
            add_unit(sc, 'чел_b', 'beta', 'верфь', n=15)
            add_unit(sc, 'атак_a', 'alpha', 'бухта', n=40)
            sc['rations_per_supply'] = {'гарнизон': 2, 'машина': 2}
            sc['wounded'] = {'percent': 60, 'hospitals': {'верфь': 20, 'бухта': 20}, 'outcomes': {}}
            sc['unit_orders'] = [{'turn': 1, 'unit': 'атак_a', 'action': 'attack', 'target': 'верфь',
                                  'opponent': 'beta', 'authority': 'alpha'}]
            if with_traits:
                sc['warfare']['unit_traits'] = {'profiles': {'машина': {'heal': False}, 'гарнизон': {'heal': True}}}
            return sc

        s_off = Simulation(build(False))
        s_off.run(2)
        s_on = Simulation(build(True))
        s_on.run(2)
        bat_off = next(e for e in entries(s_off, 'battle') if e.get('rolls'))
        bat_on = next(e for e in entries(s_on, 'battle') if e.get('rolls'))
        self.assertIn('машина_b', bat_off.get('wounded_troops', {}))
        self.assertNotIn('машина_b', bat_on.get('wounded_troops', {}))
        self.assertIn('машина_b', bat_on['troop_losses'])
        self.assertEqual(Simulation.restore(s_on.save()).save(), s_on.save())

        # Mobilization labor check
        hf = scenario('human_factor')
        limits = {}
        for high in (False, True):
            d = deepcopy(hf)
            d['mobilization']['sites']['тыл']['settlement'] = 'тыл'
            d['mobilization']['sites']['тыл']['money_per_person'] = 0
            d['labor'] = {
                'workers': {n: 100 for n in d['nodes']},
                'priority': ['труд_сектор', 'military', 'sector', 'training', 'construction', 'production'],
                'sector_workers': {'тыл': {'труд_сектор': 95 if high else 0}},
            }
            s = Simulation(d)
            (n, kind), rule = next((k, r) for k, r in s.mobilization.rules.items() if k[0] == 'тыл')
            limits[high] = s.mobilization.limit_people('тыл', kind, 50, rule['actor'])[0]
        self.assertLess(limits[True], limits[False])


class FogPersistAndCliTests(unittest.TestCase):
    def test_fog_hides_enemy_battles_projects_and_modifiers(self):
        sc = clean_units(base_wf())
        add_unit(sc, 'u_a', 'alpha', 'бухта', n=20)
        add_unit(sc, 'u_b', 'beta', 'бухта', n=20)
        sc['rations_per_supply'] = {'гарнизон': 2}
        sc['warfare']['combat'] = {'enabled': True, 'multi_turn': True, 'max_stages': 6, 'rout_ratio': 0.05}
        sc['warfare']['engagements'] = [
            {'turn': 1, 'node': 'бухта', 'side_a': 'alpha', 'side_b': 'beta', 'units_a': ['u_a'], 'units_b': ['u_b']}]
        sc['warfare']['unit_projects'] = {
            'recipes': {'малый': {'node': 'верфь', 'owner': 'alpha', 'troops': {'пехотин': 3}, 'duration': 5,
                                  'inputs': []}},
            'schedule': [{'turn': 1, 'recipe': 'малый'}],
        }
        s = Simulation(sc)
        s.run(2)
        view_g = s.inspect('gamma', False)['warfare']
        self.assertEqual(view_g['battles'], {})
        self.assertEqual(view_g['projects'], {})
        view_a = s.inspect('alpha', False)['warfare']
        self.assertTrue(view_a['projects'])
        for row in view_a['battles'].values():
            self.assertNotIn('units', row)
            self.assertIn('own_units', row)
        self.assertEqual(Simulation.restore(s.save()).save(), s.save())

    def test_tamper_and_invalid_configs_and_without_block(self):
        sc = base_wf()
        s = Simulation(sc)
        s.run(3)
        doc = s.save()
        for mutate in (
            lambda d: d['state']['warfare'].update({'queue_serial': 999}),
            lambda d: d['state']['warfare']['base_ctrl'].update({'бухта': {'controller': 'beta', 'since': 1}}),
            lambda d: d['state']['warfare']['mods'].append({'uid': 'bad', 'effect': 'x', 'kind': 'y', 'value': 1,
                                                           'scope': 'side', 'target_id': 'alpha', 'side': 'alpha',
                                                           'until': 5}),
        ):
            bad = deepcopy(doc)
            mutate(bad)
            with self.assertRaises(ValueError):
                Simulation.restore(bad)

        for bad_cfg in (
            lambda c: c['warfare'].update({'bogus': 1}),
            lambda c: c['warfare'].update({'domains': {'d': {'locomotion': 'subspace'}}}),
            lambda c: c['warfare'].update({'combat': {'stages_per_turn': 0}}),
            lambda c: c['warfare'].update({'effects_queue': {'stacking': {'x': 'multiply'}}}),
            lambda c: c['warfare'].update({'unit_traits': {'repair': {}}}),
        ):
            cfg = base_wf()
            bad_cfg(cfg)
            snap = deepcopy(cfg)
            with self.assertRaises(ValueError):
                Simulation(cfg)
            self.assertEqual(cfg, snap)

        plain = scenario('warfare_world')
        plain.pop('warfare')
        plain['actors']['alpha']['actions'] = []
        p_sim = Simulation(plain)
        p_sim.run(3)
        self.assertNotIn('warfare', p_sim.save()['state'])
        self.assertEqual(Simulation.restore(p_sim.save()).save(), p_sim.save())

    def test_manual_pause_with_warfare_state(self):
        s = Simulation(scenario('warfare_world'))
        s.strategy.configure({a: HumanAgent() for a in ('alpha', 'beta', 'gamma')}, 'pause')
        with self.assertRaises(Paused):
            s.step()
        doc = s.save()
        self.assertIn('planning', doc)
        self.assertEqual(Simulation.restore(doc).save(), doc)

    def test_controller_cli_run_resume_replay_days_inspect(self):
        scen = ROOT / 'scenarios/warfare_world.json'
        prof = ROOT / 'profiles/warfare_world_mock.json'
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

            fd, pd, rd = tmp / 'fd.json', tmp / 'pd.json', tmp / 'rd.json'
            cli('run', scen, '--days', '24', '--strategy', prof, '--save', fd)
            cli('run', scen, '--days', '9', '--strategy', prof, '--save', pd)
            cli('resume', pd, '--until', '2000-01-24', '--strategy', prof, '--save', rd)
            self.assertEqual(fd.read_bytes(), rd.read_bytes())

            pf, pp, pr = tmp / 'pf.json', tmp / 'pp.json', tmp / 'pr.json'
            cli('run', scen, '--turns', '10', '--save', pf)
            cli('run', scen, '--turns', '4', '--save', pp)
            cli('resume', pp, '--turns', '6', '--save', pr)
            self.assertEqual(pf.read_bytes(), pr.read_bytes())

            cli('inspect', full, '--actor', 'alpha')
            cli('validate', scen)
            doc = json.loads(full.read_text(encoding='utf-8'))
            kinds = {e['kind'] for r in doc['journal'] for e in r['entries']}
            self.assertIn('unit_produced', kinds)
            self.assertIn('bf_effect_executed', kinds)


if __name__ == '__main__':
    unittest.main()
