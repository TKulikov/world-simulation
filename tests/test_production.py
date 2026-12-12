"""Выпуск, складские остатки и смена контроля в начале хода."""

from pathlib import Path
import unittest

from world_simulation.forces.battles import OCCUPATION
from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'production_under_occupation.json'
MAIN = 'главный склад'
REAR = 'тыловой склад'
NODE = 'главный посёлок'


class ProductionTest(unittest.TestCase):
    def test_occupation_spends_stock_and_release_resumes_output(self):
        sim = Simulation(read_json(SCENARIO))
        sim.step()
        self.assertEqual(sim.contacts.claims[NODE][OCCUPATION], 'west')
        self.assertEqual((sim.stores[MAIN].grain, sim.stores[MAIN].missed), (6, 0))
        self.assertEqual(list(sim.production.arrivals(MAIN, 2, 4)), [])

        sim.step()
        self.assertEqual((sim.stores[MAIN].grain, sim.stores[MAIN].missed), (2, 0))
        resumed = Simulation.restore(sim.save())
        resumed.step()
        self.assertEqual((resumed.stores[MAIN].grain, resumed.stores[MAIN].missed), (0, 2))
        resumed.step()
        self.assertEqual(resumed.contacts.claims[NODE][OCCUPATION], 'east')
        self.assertEqual(
            [(entry['subject'], entry['node'], entry['owner'], entry['holder'],
              entry['resource'], entry['source'], entry['amount'])
             for entry in resumed.current if entry['kind'] == 'production_blocked'],
            [(MAIN, NODE, 'east', 'west', 'grain', 'grain_harvest', 6),
             (MAIN, NODE, 'east', 'west', 'grain', 'production', 4)],
        )
        self.assertEqual(list(resumed.production.arrivals(MAIN, 5, 5)), [(5, 4)])
        resumed.step()
        self.assertEqual((resumed.stores[MAIN].issued, resumed.stores[MAIN].missed), (14, 6))
        self.assertEqual(resumed.stores[REAR].grain, 7)
        self.assertTrue(resumed.balance_ok())
        sim.run(3)
        self.assertEqual(resumed.save(), sim.save())

    def test_existing_harvest_requires_opt_in(self):
        for opted_in in (False, True):
            with self.subTest(opted_in=opted_in):
                data = read_json(SCENARIO)
                del data['production_sites'][MAIN]
                if opted_in:
                    data['production_sites'][MAIN] = {}
                sim = Simulation(data)
                sim.run(4)
                self.assertEqual(sim.stores[MAIN].issued, 6 if opted_in else 10)
                self.assertTrue(sim.balance_ok())

    def test_mine_keeps_unextracted_stock_until_available(self):
        data = read_json(SCENARIO)
        data['stores']['ore'] = dict(owner='east', node=NODE, grain=0, resource='crystal')
        data['mines'] = {'mine': dict(store='ore', remaining=5, batch=3, starts=2, interval=1)}
        data['production_sites']['ore'] = dict(amount=1, starts=1, interval=2)
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual((sim.stores['ore'].grain, sim.resources.mines['mine'].remaining), (1, 5))
        blocked, = (entry for entry in sim.current if entry.get('mine') == 'mine')
        self.assertEqual((blocked['kind'], blocked['source'], blocked['amount']),
                         ('production_blocked', 'extraction', 3))
        resumed = Simulation.restore(sim.save())
        resumed.run(2)
        self.assertEqual((resumed.stores['ore'].grain, resumed.resources.mines['mine'].remaining), (7, 0))
        self.assertTrue(resumed.balance_ok())

    def test_validates_production_sites(self):
        for sites in ({'missing': {'amount': 1}}, {REAR: {}}, {REAR: {'amount': True}},
                      {REAR: {'amount': 1, 'interval': 0}}, {REAR: {'amount': 1, 'starts': -1}}):
            with self.subTest(sites=sites):
                data = read_json(SCENARIO)
                data['production_sites'] = sites
                with self.assertRaisesRegex(ValueError, 'production_sites'):
                    Simulation(data)
