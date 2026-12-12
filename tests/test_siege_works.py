"""Проверки подготовки подхода и её учёта при штурме."""

from pathlib import Path
import unittest

from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'fort_siege.json'
FORT = 'речные ворота'
APPROACH = 'дорога к воротам'
ATTACKER = 'approach_guard'


def assault_scenario():
    data = read_json(SCENARIO)
    data['seed'] = 1
    data['map']['places'][FORT].update(defense_bonus=4, siege_reduction=3)
    data['edges'][APPROACH]['cost'] = 2
    data['unit_orders'] = [
        data['unit_orders'][0],
        dict(turn=2, authority='wardens', unit=ATTACKER, action='prepare_siege', target=FORT),
        dict(turn=3, authority='wardens', unit=ATTACKER, action='attack', target=FORT, opponent='garrison'),
    ]
    return data


def last_battle(simulation):
    battle, = (row for row in simulation.current if row['kind'] == 'battle')
    return battle


class SiegeWorksTest(unittest.TestCase):
    def test_prepared_approach_changes_assault_and_survives_both_checkpoints(self):
        data = assault_scenario()
        simulation = Simulation(data)
        simulation.run(2)
        self.assertEqual(simulation.summary()['sieges'][ATTACKER]['prepared_turn'], 2)
        resumed = Simulation.restore(simulation.save())
        resumed.run(1)
        self.assertNotIn(ATTACKER, resumed.units.sieges.active)
        self.assertEqual(resumed.units.battles.assaults[ATTACKER].position_reduction, 30)
        resumed = Simulation.restore(resumed.save())
        resumed.run(1)
        prepared = last_battle(resumed)

        simulation.run(2)
        self.assertEqual(simulation.save(), resumed.save())
        self.assertEqual(prepared['siege_reduction'], 3)
        self.assertEqual(prepared['position_bonus'], {'garrison': 1})
        self.assertEqual(prepared['winner'], 'wardens')

        del data['unit_orders'][1]
        ordinary = Simulation(data)
        ordinary.run(4)
        unprepared = last_battle(ordinary)
        self.assertEqual(unprepared['rolls'], prepared['rolls'])
        self.assertEqual(unprepared['strength'], prepared['strength'])
        self.assertNotIn('siege_reduction', unprepared)
        self.assertEqual(unprepared['position_bonus'], {'garrison': 4})
        self.assertEqual(unprepared['winner'], 'garrison')

    def test_siege_reduction_must_be_within_position_bonus(self):
        for reduction in (-1, 4.1, True, '3'):
            with self.subTest(reduction=reduction):
                data = assault_scenario()
                data['map']['places'][FORT]['siege_reduction'] = reduction
                with self.assertRaisesRegex(ValueError, 'некорректное описание узла'):
                    Simulation(data)

    def test_unestablished_blockade_cannot_prepare(self):
        data = assault_scenario()
        del data['unit_orders'][0]
        simulation = Simulation(data)
        simulation.run(2)
        unit_order, = (row for row in simulation.current if row['kind'] == 'unit_order')
        self.assertFalse(unit_order['applied'])
        self.assertNotIn('sieges', simulation.summary())

    def test_works_do_not_follow_attack_to_another_edge(self):
        data = assault_scenario()
        alternate = 'запасная дорога к воротам'
        data['edges'][alternate] = dict(nodes=['тракт', FORT], cost=1)
        data['routes']['дорога к крепости']['edges'].append(alternate)
        data['map']['links'][alternate] = dict(nodes=['тракт', FORT], source='Учебный сценарий',
                                                provenance='hypothesis', edge=alternate)
        data['events'] = [dict(turn=3, edge=APPROACH, open=False, notify={})]
        simulation = Simulation(data)
        simulation.run(3)
        battle = last_battle(simulation)
        self.assertEqual(battle['position_bonus'], {'garrison': 4})
        self.assertNotIn('siege_reduction', battle)
        self.assertEqual(battle['winner'], 'garrison')

    def test_continuing_assault_does_not_reuse_spent_preparation(self):
        data = assault_scenario()
        data['seed'] = 7
        data['unit_orders'][-1]['committed'] = True
        simulation = Simulation(data)
        simulation.run(4)
        first = last_battle(simulation)
        self.assertEqual(first['siege_reduction'], 3)
        self.assertEqual(first['winner'], 'garrison')
        resumed = Simulation.restore(simulation.save())
        resumed.run(2)
        second = last_battle(resumed)
        self.assertEqual(second['position_bonus'], {'garrison': 4})
        self.assertNotIn('siege_reduction', second)


if __name__ == '__main__':
    unittest.main()
