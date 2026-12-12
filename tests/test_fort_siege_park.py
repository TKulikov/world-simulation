"""Сквозное сравнение решений у Речных ворот из одной контрольной точки."""

from pathlib import Path
import unittest

from turns import Simulation, read_json


SCENARIOS = Path(__file__).resolve().parents[1] / 'scenarios'
BASE = SCENARIOS / 'fort_siege_park.json'
BRANCHES = BASE.with_suffix('')
FORT = 'речные ворота'
PARK = 'siege_park'
PARK_STOCK = 'запас осады'
REPAIR_STOCK = 'запас ремонта'
CONVOY = 'обоз снабжения'


def branch(saved, name):
    sim = Simulation.restore(saved)
    sim.add_events(read_json(BRANCHES / name))
    return sim


def single_battle(sim):
    battle, = [row for turn in sim.journal for row in turn['entries'] if row['kind'] == 'battle']
    return battle


class FortSiegeParkTest(unittest.TestCase):
    def common_checkpoint(self):
        sim = Simulation(read_json(BASE))
        sim.step()
        self.assertEqual(sim.units.forms[PARK].node, 'тыловой склад')
        self.assertEqual(sim.caravans[CONVOY].cargo, 2)
        self.assertEqual(sim.stores[PARK_STOCK].grain, 0)
        return sim.save()

    def test_three_decisions_from_same_checkpoint(self):
        saved = self.common_checkpoint()
        immediate = branch(saved, 'immediate_assault.json')
        immediate.step()
        direct_battle = single_battle(immediate)
        self.assertEqual(direct_battle['turn'], 2)
        self.assertEqual(direct_battle['position_bonus'], {'garrison': 4})
        self.assertEqual(direct_battle['winner'], 'garrison')

        blockade = Simulation.restore(saved)
        blockade.run(7)
        self.assertFalse(any(row['kind'] == 'battle' for turn in blockade.journal for row in turn['entries']))
        self.assertIn('approach_guard', blockade.units.sieges.active)
        self.assertGreater(blockade.stores['склад крепости'].missed, 0)
        self.assertEqual(blockade.stores[PARK_STOCK].grain, 2)

        waiting = branch(saved, 'wait_for_park.json')
        waiting.step()
        self.assertEqual(waiting.units.forms[PARK].node, 'тракт')
        self.assertEqual(waiting.stores[PARK_STOCK].grain, 0)
        waiting.step()
        self.assertEqual(waiting.stores[PARK_STOCK].grain, 2)
        self.assertEqual(waiting.caravans[CONVOY].cargo, 0)
        waiting.step()
        deployed = waiting.snapshot()['siege_parks'][PARK]
        self.assertEqual((deployed['started'], deployed['ready_turn']), (4, 6))

        resumed = Simulation.restore(waiting.save())
        resumed.run(3)
        self.assertEqual(resumed.stores[PARK_STOCK].grain, 0)
        self.assertEqual(resumed.stores[PARK_STOCK].issued, 2)
        damaged = Simulation.restore(resumed.save())
        damaged.step()
        assisted_battle = single_battle(damaged)
        self.assertEqual(assisted_battle['turn'], 8)
        self.assertEqual(assisted_battle['rolls'], direct_battle['rolls'])
        self.assertEqual(assisted_battle['strength'], direct_battle['strength'])
        self.assertEqual(assisted_battle['position_bonus'], {'garrison': 1})
        self.assertEqual(assisted_battle['winner'], 'wardens')
        waiting.run(4)
        self.assertEqual(damaged.save(), waiting.save())
        replay = Simulation(waiting.save()['scenario'])
        replay.run(8)
        self.assertEqual(replay.save(), waiting.save())
        self.assertTrue(all(sim.balance_ok() for sim in (immediate, blockade, waiting)))

    def test_repair_and_fire_require_local_supplies(self):
        saved = self.common_checkpoint()
        waiting = branch(saved, 'wait_for_park.json')
        waiting.add_events({'unit_orders': [
            dict(turn=2, authority='garrison', unit='fort_guard', action='repair_fort', target=FORT),
            dict(turn=5, authority='wardens', unit=PARK, action='use_park', target=FORT),
        ]})
        waiting.run(5)
        self.assertEqual(waiting.stores[REPAIR_STOCK].grain, 1)
        self.assertEqual(waiting.stores[PARK_STOCK].issued, 0)
        for turn, action in [(2, 'repair_fort'), (5, 'use_park')]:
            order, = [row for row in waiting.journal[turn - 1]['entries']
                      if row['kind'] == 'unit_order' and row['action'] == action]
            self.assertFalse(order['applied'])

        repaired = branch(waiting.save(), 'repair_fort.json')
        repaired.add_events({'unit_orders': [
            dict(turn=8, authority='wardens', unit=PARK, action='use_park', target=FORT),
        ]})
        repaired.step()
        orders = {row['action']: row['applied'] for row in repaired.current if row['kind'] == 'unit_order'}
        self.assertTrue(orders['repair_fort'])
        self.assertTrue(orders['use_park'])
        repaired.step()
        repeated, = [row for row in repaired.current if row['kind'] == 'unit_order' and row['action'] == 'use_park']
        self.assertFalse(repeated['applied'])
        self.assertEqual(repaired.stores[REPAIR_STOCK].grain, 0)
        self.assertEqual(repaired.stores[REPAIR_STOCK].issued, 1)
        self.assertEqual(repaired.stores[PARK_STOCK].issued, 2)
        self.assertEqual(single_battle(repaired)['position_bonus'], {'garrison': 4})
        self.assertEqual(single_battle(repaired)['winner'], 'garrison')
        self.assertTrue(repaired.balance_ok())

        waiting.step()
        waiting.add_events({'unit_orders': [
            dict(turn=8, authority='garrison', unit='fort_guard', action='repair_fort', target=FORT),
        ]})
        waiting.step()
        late_repair, = [row for row in waiting.current
                        if row['kind'] == 'unit_order' and row['action'] == 'repair_fort']
        self.assertFalse(late_repair['applied'])
        self.assertEqual(waiting.stores[REPAIR_STOCK].grain, 1)
        self.assertEqual(single_battle(waiting)['winner'], 'wardens')

    def test_withdrawal_folds_park_and_preserves_supplies(self):
        sim = branch(self.common_checkpoint(), 'wait_for_park.json')
        sim.add_events({'unit_orders': [
            dict(turn=5, authority='wardens', unit=PARK, action='retreat', target='тыловой склад'),
        ]})
        sim.run(3)
        self.assertIn(PARK, sim.snapshot()['siege_parks'])
        resumed = Simulation.restore(sim.save())
        resumed.step()
        self.assertEqual(resumed.units.forms[PARK].node, 'тыловой склад')
        self.assertEqual(resumed.snapshot()['siege_parks'], {})
        self.assertTrue(any(entry['kind'] == 'park_folded' for entry in resumed.current))
        resumed.run(2)
        self.assertEqual(resumed.stores[PARK_STOCK].grain, 2)
        self.assertEqual(resumed.stores[PARK_STOCK].issued, 0)
        self.assertEqual(resumed.snapshot()['fortifications'], {})
        self.assertTrue(resumed.balance_ok())


if __name__ == '__main__':
    unittest.main()
