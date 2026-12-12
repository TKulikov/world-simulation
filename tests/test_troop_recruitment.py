"""Разные резервы и сроки подготовки при общем штате и конкуренции за склад."""

from copy import deepcopy
import json
import unittest

from tests.support import scenario
from turns import Simulation
from world_simulation.core.persistence import checkpoint


UNIT = 'полк'
POST = 'застава'
STORE = 'склад заставы'
BOW = 'лучники'
POOL = 'обученные стрелки'
MILITIA = 'ополченцы'
REGULARS = 'профессионалы'


def recruit(troop, turn=1, unit=UNIT):
    return dict(turn=turn, unit=unit, authority='west', action='reinforce', troop=troop, target=POST)


def at_post():
    data = scenario('army_march')
    data['formations'][UNIT].update(node=POST, troops={REGULARS: 90, BOW: 35})
    data['unit_orders'] = []
    return data


def events(sim, kind):
    return [event for turn in sim.journal for event in turn['entries'] if event['kind'] == kind]


class TroopRecruitmentTest(unittest.TestCase):
    def test_legacy_batches_use_the_number_charged_even_when_capped(self):
        data = scenario('crossing_reinforcements')
        sim = Simulation(data)
        sim.run(3)
        self.assertEqual(sim.summary()['formations']['west_guard']['headcount'], 18)
        sim = Simulation.restore(sim.save())
        sim.step()
        rows = events(sim, 'unit_reinforced')
        self.assertEqual([(row['people'], row['gained']) for row in rows], [(2, 0.3), (2, 0.1)])
        self.assertEqual(sim.summary()['formations']['west_guard']['headcount'], 20)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_fractional_implicit_quality_is_exact_over_repeated_batches(self):
        data = scenario('frontline_reinforcements')
        for site in data['reinforcement_sites'].values():
            site['amount'] = 0.1
            site['recruitment']['cost'] = 3
        data['actors']['west']['resources']['volunteers'] = 7
        sim = Simulation(data)
        sim.run(5)
        resumed = Simulation.restore(sim.save())
        sim.run(4)
        resumed.run(4)
        self.assertEqual(resumed.save(), sim.save())
        form = resumed.summary()['formations']['patrol']
        self.assertEqual((form['headcount'], form['combat']), (16, 1.2))

    def test_empty_formation_waits_without_upkeep_then_recruits_into_old_slots(self):
        data = at_post()
        data['formations'][UNIT]['troops'] = {}
        data['unit_orders'] = [dict(turn=1, authority='west', unit=UNIT, action='march', target='лагерь'),
                               recruit(MILITIA, 2), dict(turn=3, authority='west', unit=UNIT, action='rest')]
        sim = Simulation(data)
        sim.step()
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertEqual(sim.depots['припасы заставы'].stock, 20)
        sim.step()
        self.assertEqual(sim.units.forms[UNIT].troops, {MILITIA: 30})
        self.assertEqual(sim.units.units[UNIT].readiness, 0)
        sim.step()
        self.assertEqual(sim.units.units[UNIT].readiness, 0.2)
        self.assertEqual(sim.depots['припасы заставы'].stock, 16)

    def test_full_staffing_with_reserves_or_militia_has_different_quality_and_cost(self):
        for kind, combat, speed, cost, arrival in ((MILITIA, 1.7, 1, 42, 16), (REGULARS, 1.8, 2, 69, 14)):
            with self.subTest(kind=kind):
                data = scenario('army_march')
                data['unit_orders'][2]['troop'] = kind
                sim = Simulation(data)
                sim.run(4)
                battle, = events(sim, 'battle')
                self.assertEqual(battle['troop_losses'][UNIT], {REGULARS: 27, BOW: 5})
                self.assertEqual(battle['branch_losses'][UNIT], {'пехота': 27, 'стрелки': 5})
                sim.run(3)
                self.assertEqual(sim.summary()['formations'][UNIT]['headcount'], 155)
                self.assertEqual(sim.units.forms[UNIT].troops[BOW], 35)
                self.assertEqual(sim.council.resources['west'][POOL], 6)
                self.assertEqual(sim.units.reinforcement_transfers[UNIT].due, 10)
                self.assertEqual(events(sim, 'unit_recruitment_blocked')[0]['reason'], 'branch_full')
                resumed = Simulation.restore(json.loads(json.dumps(sim.save())))
                resumed.run(3)
                self.assertEqual(resumed.council.resources['west'][POOL], 1)
                self.assertEqual(resumed.stores[STORE].issued, cost)
                self.assertEqual(resumed.units.units[UNIT].readiness, 1.5)
                resumed.step()
                army = resumed.summary()['formations'][UNIT]
                self.assertEqual((army['headcount'], army['combat'], army['speed']), (160, combat, speed))
                self.assertEqual(army['readiness'], combat)
                self.assertEqual(army['branches'], {'пехота': 120, 'стрелки': 40})
                resumed.run(5)
                arrivals = [row['turn'] for row in resumed.journal for entry in row['entries']
                            if entry['kind'] == 'unit_move' and entry['node'] == 'лагерь']
                self.assertEqual(arrivals, [arrival])
                totals = resumed.summary()['personnel']['west']
                self.assertEqual(totals['branches']['пехота'],
                                 dict(headcount=120, casualties=27, desertions=0, recruited=27))
                self.assertEqual(totals['troops'][REGULARS]['recruited'], 27 if kind == REGULARS else 0)
                self.assertEqual(totals['troops'][BOW], dict(headcount=40, casualties=5, desertions=0, recruited=5))
                self.assertTrue(resumed.balance_ok() and resumed.council.balance_ok())
                sim.run(9)
                self.assertEqual(resumed.save(), sim.save())
                self.assertEqual(resumed.summary()['personnel'], sim.summary()['personnel'])

    def test_peasants_are_not_the_archer_pool_and_rest_cannot_replace_people(self):
        data = at_post()
        data['actors']['west']['resources'][POOL] = 1
        data['unit_orders'] = [recruit(BOW), recruit(MILITIA, 2), recruit(MILITIA, 3),
                               dict(turn=4, unit=UNIT, authority='west', action='rest')]
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual([row['reason'] for row in events(sim, 'unit_recruitment_blocked')],
                         ['reserve', 'branch_full'])
        self.assertEqual(sim.units.forms[UNIT].troops, {REGULARS: 90, BOW: 35, MILITIA: 30})
        self.assertEqual(sim.council.resources['west'], {'крестьяне': 50, 'ветераны': 30, POOL: 1})
        self.assertEqual(sim.stores[STORE].issued, 30)
        self.assertFalse(sim.units.reinforcement_transfers)

    def test_partial_local_issue_uses_actual_people_and_only_unreserved_stock(self):
        data = at_post()
        data['stores'][STORE]['grain'] = 6
        data['offers']['бронь'] = dict(source=STORE, amount=4, price=1)
        data['caravans']['повозка'] = dict(owner='east', node='лагерь', destination='приёмник',
                                           supply_nodes=[], permits={'тракт': None}, allowed_routes=['тракт'],
                                           reserve=16, capacity=16, toll_limit=0)
        data['wallets']['east'] = 4
        data['stores']['приёмник'] = dict(owner='east', node='лагерь', resource='снаряжение',
                                         grain=0, minimum=4)
        data['unit_orders'] = [recruit(MILITIA)]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.trade.reserved_stock(STORE), 4)
        event, = events(sim, 'unit_reinforced')
        self.assertEqual((event['troop'], event['people'], event['spent']), (MILITIA, 2, 2))
        self.assertEqual(sim.council.resources['west']['крестьяне'], 78)
        self.assertTrue(sim.balance_ok() and sim.council.balance_ok())

    def test_shared_pool_reserves_and_cancellation_releases_on_due_turn(self):
        data = at_post()
        second = 'смена'
        data['formations'][second] = deepcopy(data['formations'][UNIT])
        data['units'][second] = deepcopy(data['units'][UNIT])
        data['unit_orders'] = [recruit(BOW, unit=second), recruit(BOW),
                               recruit(BOW, unit=second, turn=4),
                               dict(turn=4, authority='west', unit=UNIT, action='cancel_reinforcement')]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(set(sim.units.reinforcement_transfers), {UNIT})
        self.assertEqual(sim.units.reinforcement_transfers[UNIT].people, 5)
        sim = Simulation.restore(sim.save())
        sim.run(3)
        self.assertEqual(set(sim.units.reinforcement_transfers), {second})
        self.assertEqual(sim.council.resources['west'][POOL], 6)
        self.assertEqual(sim.stores[STORE].issued, 0)
        sim.run(3)
        self.assertEqual(sim.units.forms[UNIT].troops[BOW], 35)
        self.assertEqual(sim.units.forms[second].troops[BOW], 40)
        self.assertEqual(sim.council.resources['west'][POOL], 1)
        self.assertEqual(sim.stores[STORE].issued, 15)

    def test_loss_of_route_stock_supply_or_position_cancels_without_spending(self):
        for reason in ('closed', 'stock', 'supply', 'depart', 'control', 'pf2e'):
            with self.subTest(reason=reason):
                data = at_post()
                data['unit_orders'] = [recruit(BOW)]
                if reason == 'closed':
                    data['events'] = [dict(turn=3, edge='дорога на заставу', open=False)]
                elif reason == 'stock':
                    data['stores'][STORE]['grain'] = 14
                elif reason == 'supply':
                    data['depots']['припасы заставы']['stock'] = 2
                    data['units'][UNIT]['reserve'] = 0
                elif reason == 'depart':
                    data['unit_orders'].append(dict(turn=2, unit=UNIT, authority='west',
                                                    action='march', target='лагерь'))
                elif reason == 'control':
                    data['units'][UNIT]['readiness'] = 0
                    data['unit_orders'].append(dict(turn=2, unit='охрана', authority='east',
                                                    action='attack', target=POST, opponent='west'))
                else:
                    data['scale_events'] = [dict(turn=2, node=POST, scale='pf2e')]
                sim = Simulation(data)
                sim.step()
                self.assertIn(UNIT, sim.units.reinforcement_transfers)
                sim.run(3)
                self.assertFalse(sim.units.reinforcement_transfers)
                self.assertEqual(len(events(sim, 'unit_reinforcement_cancelled')), 1)
                self.assertFalse(events(sim, 'unit_reinforced'))
                self.assertEqual(sim.council.resources['west'][POOL], 6)
                self.assertEqual(sim.stores[STORE].issued, 0)
                self.assertTrue(sim.balance_ok() and sim.council.balance_ok())

    def test_detour_delays_arrival_without_restarting_training(self):
        data = at_post()
        data['unit_orders'] = [recruit(BOW)]
        data['events'] = [dict(turn=2, edge='дорога на заставу', open=False)]
        data['edges']['обход'] = dict(nodes=['развилка', POST], cost=6)
        data['routes']['тракт']['edges'].append('обход')
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.units.reinforcement_transfers[UNIT].due, 6)
        self.assertEqual(len(events(sim, 'unit_reinforcement_delayed')), 1)
        sim = Simulation.restore(sim.save())
        sim.run(3)
        self.assertEqual(sim.units.forms[UNIT].troops[BOW], 35)
        sim.step()
        self.assertEqual(sim.units.forms[UNIT].troops[BOW], 40)

    def test_old_untyped_site_cannot_fill_specialist_vacancies(self):
        data = at_post()
        data['reinforcement_sites'][POST] = dict(store=STORE, cost=2, amount=1, max_combat=3)
        data['unit_orders'] = [dict(turn=1, unit=UNIT, authority='west', action='reinforce', target=POST)]
        sim = Simulation(data)
        sim.step()
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertEqual(sim.stores[STORE].issued, 0)

    def test_reject_unavailable_source_wrong_troop_fields_and_inconsistent_save(self):
        for change in (dict(amount=False), dict(cost=0), dict(store='missing'), dict(actor='east'),
                       dict(resource='крестьяне'), dict(speed=-1), dict(origin='missing')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                data = at_post()
                data['reinforcement_sites'][POST]['troops'][BOW].update(change)
                Simulation(data)
        sim = Simulation(at_post())
        for changes in (dict(troop='unknown'), dict(troop=None), dict(action='move'),
                        dict(authority='east'), dict(troop=['крестьяне'])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                sim.add_events({'unit_orders': [dict(recruit(BOW), **changes)]})
        sim.add_events({'unit_orders': [recruit(BOW)]})
        sim.step()
        for change in (dict(people=0), dict(people=6), dict(people=True), dict(due=2),
                       dict(troop=MILITIA), dict(owner='east')):
            data = sim.save()
            del data['checksum']
            for state in (data['state'], data['journal'][-1]['state']):
                state['units']['reinforcement_transfers'][UNIT].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                Simulation.restore(checkpoint(data))
