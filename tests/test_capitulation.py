"""Проверки передачи военного контроля в ходе осады."""

from copy import deepcopy
from pathlib import Path
import unittest

from world_simulation.forces.battles import OCCUPATION
from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.controller import ReplayAgent
from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'fort_siege.json'
FORT = 'речные ворота'


def surrender(turn, recipient='wardens'):
    return dict(turn=turn, authority='garrison', unit='fort_guard', action='surrender',
                target=FORT, opponent=recipient)


class CapitulationTest(unittest.TestCase):
    def test_surrender_transfers_military_control_and_replays(self):
        data = read_json(SCENARIO)
        data['unit_orders'] = [data['unit_orders'][0], surrender(2), surrender(3)]
        data['actors']['observer'] = {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': []}
        actors = dict.fromkeys(data['actors'], MockAgent())
        sim = Simulation(data)
        sim.strategy.configure(actors, 'wait')
        sim.step()
        checkpoint = sim.save()
        sim.step()
        self.assertEqual(sim.contacts.claims[FORT][OCCUPATION], 'wardens')
        self.assertEqual(sim.map['places'][FORT]['owner'], 'garrison')
        self.assertEqual(sim.units.forms['fort_guard'].owner, 'garrison')
        self.assertEqual(sim.units.forms['fort_guard'].node, FORT)
        self.assertEqual(sim.units.forms['fort_guard'].combat, 2)
        self.assertNotIn('sieges', sim.snapshot()['units'])
        self.assertIn('siege_surrender', {event['kind'] for event in sim.summary()['changes']})
        self.assertFalse(any(entry['kind'] == 'siege_report' for entry in sim.strategy.evidence('garrison')))
        sim.step()
        for actor in ('garrison', 'wardens'):
            self.assertTrue(any(entry['kind'] == 'siege_report' for entry in sim.strategy.evidence(actor)))
        self.assertFalse(any(entry['kind'] == 'siege_report' for entry in sim.strategy.evidence('observer')))
        repeated, = [entry for entry in sim.current if entry['kind'] == 'unit_order']
        self.assertFalse(repeated['applied'])
        resumed = Simulation.restore(checkpoint)
        resumed.strategy.configure(actors, 'wait')
        resumed.run(2)
        self.assertEqual(resumed.save(), sim.save())
        replay = Simulation(data)
        replay.strategy.configure(dict.fromkeys(actors, ReplayAgent(sim.strategy.records.values())), 'wait')
        replay.run(3)
        self.assertEqual(replay.save(), sim.save())

    def test_surrender_requires_an_established_and_live_siege(self):
        fixture = read_json(SCENARIO)
        variants = (
            ('без осады', [surrender(2)]),
            ('осада в тот же ход', [fixture['unit_orders'][0], surrender(1)]),
            ('осада снята', [*fixture['unit_orders'], surrender(3)]),
        )
        for case, orders in variants:
            with self.subTest(case=case):
                data = {**fixture, 'unit_orders': orders}
                sim = Simulation(data)
                sim.run(orders[-1]['turn'])
                self.assertNotIn(FORT, sim.contacts.claims)
                result, = [row for row in sim.current
                           if row['kind'] == 'unit_order' and row['action'] == 'surrender']
                self.assertFalse(result['applied'])

    def test_competing_besiegers_prevent_surrender(self):
        data = read_json(SCENARIO)
        data['actors']['rivals'] = deepcopy(data['actors']['wardens'])
        data['formations']['rival_guard'] = dict(data['formations']['approach_guard'],
                                                 owner='rivals', node='запасной пост')
        data['units']['rival_guard'] = deepcopy(data['units']['approach_guard'])
        edge = 'западные ворота'
        endpoints = ['запасной пост', FORT]
        data['edges'][edge] = {'nodes': endpoints, 'cost': 1}
        data['routes']['дорога к крепости']['edges'].append(edge)
        data['map']['links'][edge] = dict(nodes=endpoints, source='Учебный сценарий',
                                         provenance='hypothesis', edge=edge)
        second_siege = dict(data['unit_orders'][0], authority='rivals', unit='rival_guard')
        data['unit_orders'] = [data['unit_orders'][0], second_siege, surrender(2)]
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(set(sim.units.sieges.active), {'approach_guard', 'rival_guard'})
        self.assertNotIn(FORT, sim.contacts.claims)
        result, = [row for row in sim.current if row['kind'] == 'unit_order']
        self.assertFalse(result['applied'])


if __name__ == '__main__':
    unittest.main()
