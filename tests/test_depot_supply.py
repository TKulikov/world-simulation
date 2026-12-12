"""Товарные поставки, профильное снабжение и готовность отряда."""

from pathlib import Path
import unittest

from world_simulation.forces.battles import OCCUPATION
from world_simulation.economy.records import Reservation
from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'field_supply_delivery.json'
STORE = 'склад поста'
DEPOT = 'склад обеспечения поста'


class DepotSupplyTest(unittest.TestCase):
    def test_reserve_delivery_keeps_guard_supplied_after_loss_of_production(self):
        for backup in (False, True):
            with self.subTest(backup=backup):
                data = read_json(SCENARIO)
                if not backup:
                    del data['offers']['резервная партия']
                sim = Simulation(data)
                sim.run(4)
                self.assertEqual(sim.contacts.claims['мельница'][OCCUPATION], 'west')
                self.assertIn('production_blocked', {entry['kind'] for entry in sim.current})
                self.assertEqual(sim.stores[STORE].grain, 0)
                resumed = Simulation.restore(sim.save())
                resumed.step()
                deliveries = [entry['amount'] for entry in resumed.current if entry['kind'] == 'unload']
                self.assertEqual(deliveries, [3] if backup else [])
                self.assertEqual(resumed.units.units['east_guard'].reserve, int(backup))
                resumed.run(2)
                self.assertEqual(resumed.units.units['east_guard'].readiness, 2 if backup else 0)
                self.assertEqual(resumed.stores[STORE].issued, 7 if backup else 4)
                self.assertTrue(resumed.balance_ok())
                sim.run(3)
                self.assertEqual(resumed.save(), sim.save())

    def test_whole_batches_respect_bookings_and_share_one_source(self):
        data = read_json(SCENARIO)
        second = 'я'
        data['depots'][second] = dict(data['depots'][DEPOT])
        data['depot_replenishment'] = {
            second: dict(store=STORE, cost=2, amount=3),
            DEPOT: dict(store=STORE, cost=2, amount=3),
        }
        data['stores'][STORE]['grain'] = 4
        data['offers']['бронь'] = dict(source=STORE, amount=1, price=0)
        sim = Simulation(data)
        sim.reservations['обоз'] = Reservation('бронь', 1, 2)
        sim.depot_supply.advance()
        self.assertEqual((sim.depots[DEPOT].stock, sim.depots[second].stock), (3, 0))
        self.assertEqual((sim.stores[STORE].grain, sim.stores[STORE].issued), (2, 2))
        entry, = sim.current
        self.assertEqual((entry['kind'], entry['store'], entry['spent'], entry['amount']),
                         ('depot_replenished', STORE, 2, 3))
        self.assertTrue(sim.balance_ok())

    def test_validates_local_owner_and_batch_sizes(self):
        for changes in ({'store': 'склад мельницы'}, {'store': 'резерв торговцев'},
                        {'store': []}, {'cost': True}, {'amount': 0}):
            with self.subTest(changes=changes):
                data = read_json(SCENARIO)
                data['depot_replenishment'][DEPOT].update(changes)
                with self.assertRaisesRegex(ValueError, 'depot_replenishment'):
                    Simulation(data)
