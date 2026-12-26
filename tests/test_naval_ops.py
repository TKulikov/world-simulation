"""Расширение: речные, морские и воздушные операции."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from tests.support import scenario, stage
from turns import Simulation
from world_simulation.strategy.providers import MockAgent


def journal_kinds(sim, kind):
    return [e for t in sim.journal for e in t['entries'] if e['kind'] == kind]


class NavalOpsTests(unittest.TestCase):
    def test_ferry_required_vs_truce_delivery(self):
        base = json.loads(Path('scenarios/river_sea_ops.json').read_text(encoding='utf-8'))
        unprotected = Simulation(deepcopy(base))
        unprotected.run(5)
        inter = journal_kinds(unprotected, 'naval_intercepted')
        self.assertTrue(inter)
        row = inter[0]
        self.assertLess(row['readiness'], row['readiness_before'])
        self.assertEqual(unprotected.units.forms['десант'].node, 'порт')
        self.assertIsNone(unprotected.units.units['десант'].edge)
        self.assertFalse(journal_kinds(unprotected, 'naval_landing'))
        self.assertTrue(unprotected.balance_ok())
        self.assertEqual(unprotected.save(), Simulation.restore(unprotected.save()).save())

        # Перемирие по войне пары снимает перехват: та же переправа приходит и высаживается.
        truce = Simulation(deepcopy(base))
        truce.add_events(json.loads(Path('scenarios/river_sea_ops/truce_events.json').read_text(encoding='utf-8')))
        truce.run(5)
        self.assertFalse(journal_kinds(truce, 'naval_intercepted'))
        self.assertTrue(journal_kinds(truce, 'naval_landing'))
        self.assertEqual(truce.units.forms['десант'].node, 'остров')
        self.assertTrue(truce.balance_ok())
        self.assertEqual(truce.save(), Simulation.restore(truce.save()).save())

        # Без транспорта с пропускной способностью переправа через воду отклоняется без побочных эффектов.
        no_ferry_data = deepcopy(base)
        no_ferry_data['naval']['ferry'] = {}
        no_ferry_data['wars']['морская война']['initial'] = 'peace'
        no_ferry = Simulation(no_ferry_data)
        no_ferry.step()
        order = [e for e in no_ferry.current if e['kind'] == 'unit_order' and e['subject'] == 'десант']
        self.assertEqual(len(order), 1)
        self.assertFalse(order[0]['applied'])
        self.assertEqual(no_ferry.units.forms['десант'].node, 'порт')
        self.assertEqual(no_ferry.units.units['десант'].progress, 0)
        self.assertFalse(journal_kinds(no_ferry, 'naval_landing'))

        # Малой вместимости парома (10 человек на 20 десантников) тоже недостаточно.
        small_ferry_data = deepcopy(base)
        small_ferry_data['naval']['ferry']['корабль'] = 10
        small_ferry_data['wars']['морская война']['initial'] = 'peace'
        small_ferry = Simulation(small_ferry_data)
        small_ferry.step()
        self.assertEqual(small_ferry.units.forms['десант'].node, 'порт')

    def test_escorted_crossing_defends_and_lands(self):
        data = json.loads(Path('scenarios/river_sea_ops.json').read_text(encoding='utf-8'))
        data['formations']['фрегат'] = dict(data['formations']['корабль'])
        data['units']['фрегат'] = dict(data['units']['корабль'], readiness=2)
        sim = Simulation(data)
        sim.run(6)
        self.assertTrue(journal_kinds(sim, 'naval_defended'))
        self.assertFalse(journal_kinds(sim, 'naval_intercepted'))
        self.assertTrue(journal_kinds(sim, 'naval_landing'))
        self.assertEqual(sim.units.forms['десант'].node, 'остров')
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_naval_paths_base_range_and_landing_assault(self):
        # Корабль ходит только по водным рёбрам и в радиусе базирования base_range=1.
        data = json.loads(Path('scenarios/river_sea_ops.json').read_text(encoding='utf-8'))
        data['wars']['морская война']['initial'] = 'peace'
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'корабль', 'action': 'move', 'target': 'остров'},
            {'turn': 4, 'authority': 'west', 'unit': 'корабль', 'action': 'move', 'target': 'далёкий мыс'},
            {'turn': 5, 'authority': 'west', 'unit': 'корабль', 'action': 'move', 'target': 'верфь'},
        ]
        sim = Simulation(data)
        for _ in range(6):
            sim.step()
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        ship_orders = [e for t in sim.journal for e in t['entries']
                       if e['kind'] == 'unit_order' and e['subject'] == 'корабль']
        self.assertEqual([(e['target'], e['applied']) for e in ship_orders],
                         [('остров', True), ('далёкий мыс', False), ('верфь', False)])
        self.assertEqual(sim.units.forms['корабль'].node, 'остров')
        self.assertTrue(sim.balance_ok())

        # Морской десант приказом attack через водное ребро: переправа и штурм острова.
        atk = json.loads(Path('scenarios/river_sea_ops.json').read_text(encoding='utf-8'))
        atk['map']['places']['остров']['owner'] = 'east'
        atk['formations']['рейдер']['node'] = 'далёкий мыс'
        atk['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'десант', 'action': 'attack',
             'target': 'остров', 'opponent': 'east', 'committed': True},
        ]
        sim_a = Simulation(atk)
        sim_a.run(6)
        battles = [e for e in journal_kinds(sim_a, 'battle') if e['subject'] == 'остров']
        self.assertTrue(battles)
        self.assertEqual(sim_a.units.node_holder('остров'), 'west')
        self.assertEqual(sim_a.units.forms['десант'].node, 'остров')
        self.assertTrue(sim_a.balance_ok())
        self.assertEqual(sim_a.save(), Simulation.restore(sim_a.save()).save())

    def test_destination_control_change_mid_crossing(self):
        data = json.loads(Path('scenarios/river_sea_ops.json').read_text(encoding='utf-8'))
        data['edges']['речной проход']['cost'] = 6
        data['map']['places']['остров']['owner'] = 'west'
        data['formations']['рейдер']['node'] = 'далёкий мыс'
        data['actors']['west']['actions'] = [
            {'id': 'offer', 'kind': 'propose_accord', 'resource': 'передача', 'amount': 1, 'cost': {}}]
        data['actors']['east']['actions'] = [
            {'id': 'sign', 'kind': 'sign_accord', 'resource': 'передача', 'amount': 1, 'cost': {}}]
        data['diplomatic_accords'] = {'передача': {
            'proposer': 'west', 'parties': ['west', 'east'], 'purpose': 'Передача порта',
            'duration': 6, 'control': [{'node': 'остров', 'side': 'east'}]}}
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'десант', 'action': 'move', 'target': 'остров'}]

        fixtures = {
            'west': {'1': {'steps': [stage('o', 'action', {'action': 'offer'}, 1)], 'review_turn': 2}},
            'east': {'2': {'steps': [stage('s', 'action', {'action': 'sign'}, 2)], 'review_turn': 3}},
        }

        def fresh():
            s = Simulation(deepcopy(data))
            s.strategy.configure({'west': MockAgent(fixtures), 'east': MockAgent(fixtures)}, 'wait')
            return s

        direct = fresh()
        direct.run(2)
        self.assertEqual(direct.units.node_holder('остров'), 'west')
        direct.step()
        self.assertEqual(direct.units.node_holder('остров'), 'east')
        self.assertEqual(direct.units.forms['десант'].node, 'порт')
        self.assertIsNone(direct.units.units['десант'].edge)
        self.assertTrue(any(e['kind'] == 'unit_blocked' and e['subject'] == 'десант' for e in direct.current))
        direct.run(3)

        # Продолжение с середины перехода (ход 2) даёт тот же итог.
        part = fresh()
        part.run(2)
        resumed = Simulation.restore(part.save())
        resumed.strategy.configure({'west': MockAgent(fixtures), 'east': MockAgent(fixtures)}, 'wait')
        resumed.run(4)
        self.assertEqual(resumed.save(), direct.save())

    def test_flight_compatibility_and_no_wars_visibility(self):
        # Перелёт проходит напрямую через морскую даль, не нуждается в базах/паромах и не перехватывается флотом.
        data = json.loads(Path('scenarios/river_sea_ops.json').read_text(encoding='utf-8'))
        data['formations']['авиация'] = {
            'owner': 'west', 'node': 'порт', 'control': 1, 'troops': {'десантники': 10},
            'branch_limits': {'пехота': 10}, 'scale': 'ordinary', 'provenance': 'example',
        }
        data['units']['авиация'] = {
            'role': 'авиация', 'profile': 'гарнизон', 'speed': 2, 'reserve': 20, 'capacity': 20,
            'upkeep': 1, 'readiness': 1, 'routes': [], 'mobility': 'flight',
        }
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'авиация', 'action': 'move', 'target': 'далёкий мыс'}]
        sim = Simulation(data)
        sim.run(3)
        self.assertEqual(sim.units.forms['авиация'].node, 'далёкий мыс')
        self.assertFalse([e for e in journal_kinds(sim, 'naval_intercepted') if e['subject'] == 'авиация'])
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        # Явный пустой wars: перехвата нет, переправа проходит по тем же правилам парома.
        empty_wars = json.loads(Path('scenarios/river_sea_ops.json').read_text(encoding='utf-8'))
        empty_wars['wars'] = {}
        s2 = Simulation(empty_wars)
        s2.run(4)
        self.assertFalse(journal_kinds(s2, 'naval_intercepted'))
        self.assertEqual(s2.units.forms['десант'].node, 'остров')
        self.assertEqual(s2.save(), Simulation.restore(s2.save()).save())

    def test_invalid_naval_configs_rejected(self):
        base = json.loads(Path('scenarios/river_sea_ops.json').read_text(encoding='utf-8'))
        for mutate in (
            lambda d: d['naval'].update(edges={'нет_ребра': 'river'}),
            lambda d: d['naval'].update(edges={'речной проход': 'lake'}),
            lambda d: d['naval'].update(ferry={'десант': 10}),
            lambda d: d['naval'].update(bases={'east': ['остров']}),  # у west naval без базы
            lambda d: d['naval'].update(base_range=0),
        ):
            bad = deepcopy(base)
            mutate(bad)
            with self.assertRaises(ValueError):
                Simulation(bad)


if __name__ == '__main__':
    unittest.main()
