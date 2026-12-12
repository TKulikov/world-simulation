"""Проверки окружения по доступным путям к опорным узлам."""

from pathlib import Path
import unittest

from world_simulation.core.persistence import checkpoint
from world_simulation.strategy.providers import HumanAgent
from world_simulation.strategy.controller import Paused
from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'river_pocket.json'


class PocketsTest(unittest.TestCase):
    def test_cutting_both_roads_traps_two_nodes_until_one_opens(self):
        data = read_json(SCENARIO)
        sim = Simulation(data)
        sim.step()
        expected = [{
            'actor': 'garrison', 'nodes': ['верхняя слобода', 'нижняя слобода'],
            'units': ['lower_guard', 'upper_guard'], 'cut_edges': ['северный переход', 'южный переход'],
            'since': 1,
        }]
        self.assertEqual(sim.summary()['pockets'], expected)
        self.assertEqual(sim.save()['state']['pockets'], expected)

        restored = Simulation.restore(sim.save())
        restored.run(2)
        self.assertEqual(restored.summary()['pockets'], expected)
        self.assertIn('северный переход', restored.caravans['обоз слобод'].blocked)
        self.assertEqual(restored.stores['запас слободы'].grain, 0)
        restored.step()
        self.assertEqual(restored.summary()['pockets'], [])
        self.assertEqual(restored.stores['запас слободы'].missed, 1)
        restored.run(6)
        sim.run(9)
        self.assertEqual(sim.save(), restored.save())
        self.assertTrue(restored.balance_ok())
        self.assertEqual(restored.stores['запас слободы'].issued, 6)
        changes = [(row['turn'], event['kind']) for row in restored.journal for event in row['entries']
                   if event['kind'] in ('pocket_started', 'pocket_ended')]
        self.assertEqual(changes, [(1, 'pocket_started'), (4, 'pocket_ended')])

    def test_open_detour_preserves_exit_and_closed_roads_alone_are_not_a_pocket(self):
        data = read_json(SCENARIO)
        data['unit_orders'] = [data['unit_orders'][0]]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.summary()['pockets'], [])

        data['unit_orders'] = []
        data['events'] = [dict(turn=1, edge=edge, open=False, notify={})
                          for edge in ('северный переход', 'южный переход')]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.summary()['pockets'], [])

    def test_open_road_without_right_of_way_is_not_a_detour(self):
        data = read_json(SCENARIO)
        data['unit_orders'] = [data['unit_orders'][0]]
        route = data['routes']['речные дороги']
        route['edges'].remove('южный переход')
        data['routes']['ограниченный переход'] = {
            'edges': ['южный переход'], 'authority': 'wardens', 'authorized': ['wardens'],
        }
        sim = Simulation(data)
        sim.step()
        pocket, = sim.summary()['pockets']
        self.assertEqual(pocket['cut_edges'], ['северный переход'])

    def test_anchor_inside_component_counts_as_ground_supply_access(self):
        data = read_json(SCENARIO)
        data['ground_supply_anchors']['garrison'].append('нижняя слобода')
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.summary()['pockets'], [])

    def test_ground_unit_can_leave_after_blockade_lifts(self):
        data = read_json(SCENARIO)
        data['unit_orders'].extend(dict(turn=turn, authority='garrison', unit='lower_guard',
                                        action='retreat', target='южный пост') for turn in (3, 5))
        sim = Simulation(data)
        sim.run(3)
        self.assertEqual(sim.units.forms['lower_guard'].node, 'нижняя слобода')
        self.assertTrue(any(row['kind'] == 'unit_blocked' and row.get('siege') == 'south_watch'
                            for row in sim.current))
        sim.run(2)
        self.assertEqual(sim.units.forms['lower_guard'].node, 'южный пост')
        self.assertEqual(sim.summary()['pockets'], [])

    def test_paused_turn_keeps_last_completed_pocket_state(self):
        data = read_json(SCENARIO)
        data['events'] = [dict(turn=2, edge=edge, open=False, notify={})
                          for edge in ('северный переход', 'южный переход')]
        sim = Simulation(data)
        sim.step()
        sim.strategy.configure({'garrison': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        restored = Simulation.restore(sim.save())
        self.assertTrue(restored.strategy.paused)
        self.assertEqual(restored.summary()['pockets'], sim.journal[-1]['state']['pockets'])

    def test_checkpoint_rejects_forged_pocket_participants_and_boundary(self):
        for field, value in (('units', ['запасной отряд']), ('cut_edges', ['дорога между слободами'])):
            with self.subTest(field=field):
                sim = Simulation(read_json(SCENARIO))
                sim.step()
                save = sim.save()
                for state in (save['state'], save['journal'][-1]['state']):
                    state['pockets'][0][field] = value
                save.pop('checksum')
                with self.assertRaisesRegex(ValueError, 'Некорректное состояние окружения'):
                    Simulation.restore(checkpoint(save))
