"""Проверки условных приказов на карте."""

from pathlib import Path
import unittest

from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'node_battle.json'
CROSSING = 'переправа'
WHEN_ARRIVED = {'opponent_arrived': True}


class ConditionalOrdersTest(unittest.TestCase):
    def scenario(self, action='attack', turn=2):
        data = read_json(SCENARIO)
        data['formations']['east_guard']['node'] = 'восточный лагерь'
        data['unit_orders'] = [
            dict(turn=1, authority='east', unit='east_guard', action='move', target=CROSSING),
            dict(turn=turn, authority='west', unit='west_guard', action=action, target=CROSSING,
                 opponent='east', when=WHEN_ARRIVED),
        ]
        return data

    def test_arrival_triggers_condition_and_survives_restore(self):
        sim = Simulation(self.scenario())
        sim.run(1)
        restored = Simulation.restore(sim.save())
        restored.run(1)
        sim.run(1)
        self.assertEqual(sim.save(), restored.save())
        attack, = (entry for entry in sim.current if entry['kind'] == 'unit_order')
        self.assertTrue(attack['condition_met'])
        self.assertTrue(attack['applied'])
        self.assertTrue(any(entry['kind'] == 'battle' for entry in sim.current))

    def test_stale_arrival_leaves_scheduled_attack_unapplied(self):
        sim = Simulation(self.scenario(turn=3))
        sim.run(3)
        attack, = (entry for entry in sim.current if entry['kind'] == 'unit_order')
        self.assertFalse(attack['condition_met'])
        self.assertFalse(attack['applied'])
        self.assertFalse(any(entry['kind'] == 'battle' for entry in sim.current))

    def test_arrival_can_trigger_siege(self):
        sim = Simulation(self.scenario(action='besiege'))
        sim.run(2)
        self.assertEqual(sim.units.sieges.active['west_guard'].target, CROSSING)
        siege, = (entry for entry in sim.current if entry['kind'] == 'unit_order')
        self.assertTrue(siege['condition_met'])

    def test_rejects_malformed_condition(self):
        data = self.scenario()
        malformed = data['unit_orders'][1]
        for condition in ({'opponent_arrived': 1}, {'opponent_arrived': False},
                          {'observer': 'west_guard'}, 'opponent_arrived'):
            with self.subTest(condition=condition):
                malformed['when'] = condition
                with self.assertRaisesRegex(ValueError, 'when'):
                    Simulation(data)

    def test_condition_added_after_a_turn_is_serialized(self):
        data = self.scenario()
        attack = data['unit_orders'].pop()
        sim = Simulation(data)
        sim.run(1)
        sim.add_events({'unit_orders': [attack]})
        self.assertEqual(sim.save()['scenario']['unit_orders'][-1]['when'], WHEN_ARRIVED)
        restored = Simulation.restore(sim.save())
        restored.run(1)
        self.assertTrue(any(entry['kind'] == 'battle' for entry in restored.current))


if __name__ == '__main__':
    unittest.main()
