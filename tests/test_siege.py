"""Проверки осады на общей карте и её влияния на обоз."""

from pathlib import Path
import unittest

from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.controller import ReplayAgent
from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'fort_siege.json'
GUARD = 'approach_guard'
ROAD = 'дорога к воротам'
FORT = 'речные ворота'


class SiegeTest(unittest.TestCase):
    def test_occupied_position_changes_assault_outcome_and_losses(self):
        data = read_json(SCENARIO)
        data['seed'] = 1
        data['unit_orders'] = [
            dict(turn=1, authority='wardens', unit=GUARD, action='attack', target=FORT, opponent='garrison'),
        ]
        fortified = Simulation(data)
        fortified.step()
        data['map']['places'][FORT]['defense_bonus'] = 0
        data['map']['places'][FORT]['siege_reduction'] = 0
        open_position = Simulation(data)
        open_position.step()
        siege, = [entry for entry in fortified.current if entry['kind'] == 'battle']
        field, = [entry for entry in open_position.current if entry['kind'] == 'battle']
        self.assertEqual(siege['rolls'], field['rolls'])
        self.assertEqual(siege['strength'], field['strength'])
        self.assertEqual(siege['position_bonus'], {'garrison': 4})
        self.assertEqual(siege['winner'], 'garrison')
        self.assertEqual(field['winner'], 'wardens')
        self.assertLess(siege['combat_losses']['fort_guard'], field['combat_losses']['fort_guard'])
        self.assertGreater(siege['combat_losses'][GUARD], field['combat_losses'][GUARD])

    def test_empty_fort_and_recapture_use_current_military_holder(self):
        data = read_json(SCENARIO)
        data['unit_orders'] = [
            dict(turn=1, authority='wardens', unit=GUARD, action='attack', target=FORT, opponent='garrison'),
            dict(turn=1, authority='garrison', unit='fort_guard', action='retreat', target='тракт'),
            dict(turn=2, authority='garrison', unit='fort_guard', action='attack', target=FORT, opponent='wardens'),
        ]
        sim = Simulation(data)
        sim.step()
        occupation, = [entry for entry in sim.current if entry['kind'] == 'battle']
        self.assertEqual(occupation['winner'], 'wardens')
        self.assertEqual(occupation['combat_losses'], {})
        self.assertNotIn('position_bonus', occupation)
        resumed = Simulation.restore(sim.save())
        resumed.step()
        attack, = [entry for entry in resumed.current if entry['kind'] == 'battle']
        self.assertEqual(attack['position_bonus'], {'wardens': 4})
        self.assertEqual(resumed.map['places'][FORT]['owner'], 'garrison')
        sim.step()
        self.assertEqual(resumed.save(), sim.save())

    def test_besiege_delays_delivery_and_survives_checkpoint(self):
        data = read_json(SCENARIO)
        sim = Simulation(data)
        agents = {'wardens': MockAgent(), 'garrison': MockAgent()}
        sim.strategy.configure(agents, 'wait')
        sim.step()
        self.assertEqual(sim.caravans['обоз'].cargo, 3)
        self.assertEqual(sim.units.forms[GUARD].node, 'тракт')
        self.assertEqual(sim.snapshot()['units']['sieges'][GUARD]['edge'], ROAD)
        self.assertTrue(sim.summary()['sieges'][GUARD]['isolated'])
        self.assertEqual(sim.map['places'][FORT]['owner'], 'garrison')
        self.assertEqual(sim.contacts.claims, {})

        resumed = Simulation.restore(sim.save())
        resumed.strategy.configure(agents, 'wait')
        resumed.step()
        self.assertIn(ROAD, resumed.caravans['обоз'].blocked)
        self.assertEqual(resumed.caravans['обоз'].node, 'тракт')
        self.assertEqual(resumed.caravans['обоз'].cargo, 3)
        self.assertEqual(resumed.stores['склад крепости'].grain, 0)

        resumed.step()
        self.assertNotIn(GUARD, resumed.snapshot()['units'].get('sieges', {}))
        self.assertEqual(resumed.stores['склад крепости'].missed, 1)
        resumed.run(4)
        sim.run(6)
        self.assertEqual(resumed.save(), sim.save())
        self.assertEqual(resumed.caravans['обоз'].cargo, 0)
        self.assertTrue(resumed.balance_ok())
        replay = Simulation(data)
        replay.strategy.configure(dict.fromkeys(agents, ReplayAgent(sim.strategy.records.values())), 'wait')
        replay.run(7)
        self.assertEqual(replay.save(), sim.save())

        data['unit_orders'] = []
        open_road = Simulation(data)
        open_road.run(7)
        self.assertLess(open_road.stores['склад крепости'].missed,
                        resumed.stores['склад крепости'].missed)

    def test_caravan_can_use_unblocked_approach(self):
        data = read_json(SCENARIO)
        data['unit_orders'] = data['unit_orders'][:1]
        edge = 'дорога от поста к воротам'
        endpoints = ['запасной пост', FORT]
        data['edges'][edge] = {'nodes': endpoints, 'cost': 1}
        data['routes']['дорога к крепости']['edges'].append(edge)
        data['map']['links'][edge] = dict(nodes=endpoints, source='Учебный сценарий',
                                         provenance='hypothesis', edge=edge)
        sim = Simulation(data)
        sim.run(5)
        self.assertIn(GUARD, sim.snapshot()['units']['sieges'])
        self.assertFalse(sim.summary()['sieges'][GUARD]['isolated'])
        self.assertEqual(sim.caravans['обоз'].node, FORT)
        self.assertEqual(sim.caravans['обоз'].cargo, 0)
        self.assertEqual(sim.stores['склад крепости'].issued, 3)
        self.assertEqual(sim.stores['склад крепости'].missed, 2)
        self.assertTrue(sim.balance_ok())

    def test_ground_movement_opens_on_turn_after_stop(self):
        data = read_json(SCENARIO)
        data['unit_orders'] += [
            dict(turn=turn, authority='garrison', unit='fort_guard', action='move', target='тракт')
            for turn in (3, 4)
        ]
        sim = Simulation(data)
        sim.run(3)
        self.assertEqual(sim.units.forms['fort_guard'].node, FORT)
        self.assertNotIn(GUARD, sim.snapshot()['units'].get('sieges', {}))
        move, = [row for row in sim.journal[-1]['entries']
                 if row['kind'] == 'unit_order' and row['subject'] == 'fort_guard']
        self.assertFalse(move['applied'])
        sim.step()
        self.assertEqual(sim.units.forms['fort_guard'].node, 'тракт')

    def test_loss_of_readiness_unblocks_the_road(self):
        data = read_json(SCENARIO)
        data['unit_orders'] = data['unit_orders'][:1]
        data['units'][GUARD].update(reserve=1, readiness=1, review_after=1)
        sim = Simulation(data)
        sim.step()
        self.assertIn(GUARD, sim.snapshot()['units']['sieges'])
        sim.step()
        self.assertEqual(sim.units.units[GUARD].readiness, 0)
        self.assertNotIn(GUARD, sim.snapshot()['units'].get('sieges', {}))

    def test_flight_unit_cannot_hold_ground_approach(self):
        data = read_json(SCENARIO)
        data['units'][GUARD]['mobility'] = 'flight'
        sim = Simulation(data)
        sim.run(3)
        order, = [row for row in sim.journal[0]['entries']
                  if row['kind'] == 'unit_order' and row['subject'] == GUARD]
        self.assertFalse(order['applied'])
        self.assertEqual(sim.caravans['обоз'].cargo, 0)
        self.assertEqual(sim.stores['склад крепости'].missed, 0)


if __name__ == '__main__':
    unittest.main()
