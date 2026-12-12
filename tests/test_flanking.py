"""Сквозные проверки условного боя после отхода на учебной карте."""

from pathlib import Path
import unittest

from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'conditional_flank.json'
TARGET = 'ложбина'


def battle_in(simulation):
    battle, = (entry for entry in simulation.current if entry['kind'] == 'battle')
    return battle


class FlankingTest(unittest.TestCase):
    def test_conditional_attack_from_two_positions_after_withdrawal(self):
        data = read_json(SCENARIO)
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.units.forms['ridge_guard'].node, 'тыловой пост')
        self.assertEqual(sim.units.forms['north'].node, 'северный выступ')
        self.assertEqual(sim.units.forms['south'].node, 'южная выемка')
        self.assertEqual(sim.units.forms['column'].node, TARGET)
        resumed = Simulation.restore(sim.save())
        resumed.step()
        sim.step()
        self.assertEqual(resumed.save(), sim.save())
        flanked = battle_in(sim)
        self.assertEqual(flanked['sides'], {'ridge_watch': ['north', 'south'], 'road_column': ['column']})
        self.assertEqual(flanked['position_bonus'], {'ridge_watch': 4})
        self.assertEqual(flanked['winner'], 'ridge_watch')
        self.assertTrue(resumed.balance_ok())

        data['map']['places'][TARGET]['flank_bonus'] = 0
        open_position = Simulation(data)
        open_position.run(5)
        normal = battle_in(open_position)
        self.assertEqual(normal['rolls'], flanked['rolls'])
        self.assertEqual(normal['strength'], flanked['strength'])
        self.assertEqual(normal['winner'], 'road_column')

    def test_no_battle_when_opponent_declines_pursuit(self):
        data = read_json(SCENARIO)
        data['unit_orders'] = [order for order in data['unit_orders'] if order['unit'] != 'column']
        sim = Simulation(data)
        sim.run(5)
        self.assertEqual(sim.units.forms['column'].node, 'восточный тракт')
        self.assertEqual(sim.units.forms['north'].node, 'северный выступ')
        self.assertEqual(sim.units.forms['south'].node, 'южная выемка')
        self.assertFalse(any(entry['kind'] == 'battle' for entry in sim.current))

    def test_same_approach_does_not_get_a_flank_bonus(self):
        data = read_json(SCENARIO)
        data['unit_orders'][3]['target'] = 'северный выступ'
        sim = Simulation(data)
        sim.run(5)
        battle = battle_in(sim)
        self.assertEqual(battle['sides']['ridge_watch'], ['north', 'south'])
        self.assertNotIn('position_bonus', battle)
        self.assertEqual(battle['winner'], 'road_column')

    def test_different_arrival_turns_do_not_combine_into_one_flank(self):
        data = read_json(SCENARIO)
        data['edges']['северный склон']['cost'] = 2
        sim = Simulation(data)
        sim.run(5)
        first = battle_in(sim)
        self.assertEqual(first['sides']['ridge_watch'], ['south'])
        self.assertNotIn('position_bonus', first)
        sim.step()
        second = battle_in(sim)
        self.assertEqual(second['sides']['ridge_watch'], ['north'])
        self.assertNotIn('position_bonus', second)

    def test_conditional_blockades_create_pocket_only_after_both_arrivals(self):
        data = read_json(SCENARIO.with_name('river_pocket.json'))
        data['formations']['upper_guard']['node'] = 'северный пост'
        data['formations']['lower_guard']['node'] = 'южный пост'
        data['unit_orders'] = [
            dict(turn=1, authority='garrison', unit='upper_guard', action='move', target='верхняя слобода'),
            dict(turn=1, authority='garrison', unit='lower_guard', action='move', target='нижняя слобода'),
            *(dict(order, turn=2, when={'opponent_arrived': True}) for order in data['unit_orders'][:2]),
        ]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.summary()['pockets'], [])
        sim = Simulation.restore(sim.save())
        sim.step()
        pocket, = sim.summary()['pockets']
        self.assertEqual(pocket['since'], 2)
        self.assertEqual(pocket['units'], ['lower_guard', 'upper_guard'])

        del data['unit_orders'][1]
        other = Simulation(data)
        other.run(2)
        self.assertEqual(other.summary()['pockets'], [])
        self.assertEqual(set(other.summary()['sieges']), {'north_watch'})
