"""Пополнение формирований из общего складского запаса."""

from pathlib import Path
import unittest

from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parent / 'scenarios' / 'crossing_reinforcements.json'
POST = 'западный пост'
STORE = 'склад снаряжения'
GUARD = 'west_guard'


def reinforce(unit=GUARD):
    return dict(turn=1, authority='west', unit=unit, action='reinforce', target=POST)


class ReinforcementTest(unittest.TestCase):
    def test_battle_rest_reinforcement_and_resume(self):
        data = read_json(SCENARIO)
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.units.forms[GUARD].combat, 1.6)
        self.assertEqual(sim.units.units[GUARD].readiness, 1.6)

        resumed = Simulation.restore(sim.save())
        resumed.run(2)
        gains = [row for turn in resumed.journal for row in turn['entries']
                 if row['kind'] == 'unit_reinforced']
        self.assertEqual([(row['gained'], row['combat'], row['spent']) for row in gains],
                         [(0.3, 1.9, 2), (0.1, 2, 2)])
        self.assertEqual(resumed.units.units[GUARD].readiness, 1.6)
        self.assertEqual(resumed.stores[STORE].grain, 0)
        self.assertEqual(resumed.stores[STORE].issued, 4)
        self.assertEqual(resumed.council.resources['west']['volunteers'], 0)
        self.assertEqual(resumed.council.net_production['volunteers'], -4)
        self.assertEqual([row['recruitment']['spent'] for row in gains], [2, 2])
        self.assertTrue(resumed.balance_ok())
        self.assertTrue(resumed.council.balance_ok())

        resumed = Simulation.restore(resumed.save())
        resumed.step()
        self.assertEqual(resumed.units.units[GUARD].readiness, 2)
        sim.run(3)
        self.assertEqual(resumed.save(), sim.save())

    def test_competing_orders_spend_stock_once_and_ignore_full_units(self):
        data = read_json(SCENARIO)
        del data['reinforcement_sites'][POST]['recruitment']
        data['formations'][GUARD]['combat'] = 1
        data['units'][GUARD]['readiness'] = 1
        for key, combat in [('a_full', 2), ('b_guard', 1)]:
            data['formations'][key] = dict(data['formations'][GUARD], combat=combat)
            data['units'][key] = dict(data['units'][GUARD])
        data['stores'][STORE]['grain'] = 2
        data['unit_orders'] = [reinforce(GUARD), reinforce('b_guard'), reinforce('a_full')]
        sim = Simulation(data)
        sim.step()
        self.assertEqual({row['subject']: row['applied'] for row in sim.current if row['kind'] == 'unit_order'},
                         {'a_full': False, 'b_guard': True, GUARD: False})
        self.assertEqual(sim.stores[STORE].issued, 2)
        self.assertTrue(sim.balance_ok())

    def test_advancing_side_needs_control_authorization_volunteers_and_equipment(self):
        for obstacle in (None, 'права набора', 'контроль', 'люди', 'снаряжение', 'местный резерв'):
            with self.subTest(obstacle=obstacle):
                data = read_json(SCENARIO)
                data['units'][GUARD]['readiness'] = 0
                data['formations']['east_guard']['combat'] = data['units']['east_guard']['readiness'] = 1
                data['stores'][STORE]['owner'] = 'east'
                terms = data['reinforcement_sites'][POST]['recruitment']
                terms['authorized'] = [] if obstacle == 'права набора' else ['east']
                supplies = 1 if obstacle == 'снаряжение' else 4
                people = 1 if obstacle == 'люди' else 4
                data['stores'][STORE]['grain'] = supplies
                data['actors']['west']['resources']['volunteers'] = people
                if obstacle == 'местный резерв':
                    data['actors']['west']['retain'] = {'volunteers': 3}
                arrival = dict(turn=1, authority='east', unit='east_guard', action='move', target=POST)
                if obstacle != 'контроль':
                    arrival.update(action='attack', opponent='west')
                data['unit_orders'] = [arrival, dict(reinforce('east_guard'), authority='east', turn=2)]

                sim = Simulation(data)
                sim.step()
                self.assertEqual(sim.units.forms['east_guard'].node, POST)
                sim.step()
                order, = (row for row in sim.current if row['kind'] == 'unit_order')
                self.assertEqual(order['applied'], obstacle is None)
                spent = 2 if obstacle is None else 0
                self.assertEqual(sim.stores[STORE].grain, supplies - spent)
                self.assertEqual(sim.council.resources['west']['volunteers'], people - spent)
                self.assertTrue(sim.council.balance_ok())
                self.assertTrue(sim.balance_ok())

    def test_reinforcement_uses_control_and_supply_after_other_orders(self):
        for obstacle in ('захват', 'чужой склад', 'нехватка снабжения', 'детальная сцена'):
            with self.subTest(obstacle=obstacle):
                data = read_json(SCENARIO)
                data['formations'][GUARD]['combat'] = 1
                data['units'][GUARD]['readiness'] = 0
                data['unit_orders'] = [reinforce()]
                if obstacle == 'захват':
                    data['unit_orders'].append(dict(turn=1, authority='east', unit='east_guard',
                                                    action='attack', target=POST, opponent='west'))
                elif obstacle == 'чужой склад':
                    data['stores'][STORE]['owner'] = 'east'
                elif obstacle == 'нехватка снабжения':
                    data['depots'].clear()
                    data['units'][GUARD]['reserve'] = 0
                else:
                    data['scale_events'] = [dict(turn=1, node=POST, scale='pf2e')]
                sim = Simulation(data)
                sim.step()
                order, = (row for row in sim.current if row['kind'] == 'unit_order' and row['subject'] == GUARD)
                self.assertFalse(order['applied'])
                self.assertEqual(sim.stores[STORE].issued, 0)
                self.assertEqual(sim.units.forms[GUARD].combat, 1)

    def test_validation_rejects_bad_site_and_unauthorized_order(self):
        for invalid in (dict(store='missing'), dict(cost=True), dict(amount=0.25), dict(max_combat=0.2)):
            with self.subTest(invalid=invalid):
                data = read_json(SCENARIO)
                data['reinforcement_sites'][POST].update(invalid)
                with self.assertRaisesRegex(ValueError, 'для пополнения нужны'):
                    Simulation(data)
        for invalid in (dict(actor='missing'), dict(resource='unknown'), dict(cost=0),
                        dict(authorized=['east', 'east'])):
            with self.subTest(invalid=invalid):
                data = read_json(SCENARIO)
                data['reinforcement_sites'][POST]['recruitment'].update(invalid)
                with self.assertRaisesRegex(ValueError, 'для набора нужны'):
                    Simulation(data)
        sim = Simulation(read_json(SCENARIO))
        with self.assertRaisesRegex(ValueError, 'нет полномочий'):
            sim.add_events({'unit_orders': [dict(reinforce(), turn=6, authority='east')]})
        with self.assertRaisesRegex(ValueError, 'объявленный пункт пополнения'):
            sim.add_events({'unit_orders': [dict(reinforce(), turn=6, target='переправа')]})
