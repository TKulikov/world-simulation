"""Расход по фактическому составу на разных стадиях хода."""

import json
import unittest

from tests.support import scenario, stage
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.strategy.providers import MockAgent


NORTH = 'северная группа'
SOUTH = 'южная группа'
PROFILE = 'походный'
BASE = 'склад посёлка'
FOOT = 'пешие'
RIDERS = 'верховые'


def expedition(counts, *, stock=0, reserve=4):
    data = scenario('expedition_supply')
    del data['formations'][SOUTH], data['units'][SOUTH]
    data['formations'][NORTH].update(troops=counts, branch_limits={'землемеры': max(10, sum(counts.values()))})
    data['units'][NORTH].update(reserve=reserve, capacity=max(reserve, 4))
    data['depots'][BASE]['stock'] = stock
    data['unit_orders'] = []
    return data


def order(action, turn=1, **options):
    return dict(authority='артель', unit=NORTH, turn=turn, action=action, **options)


def events(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


class RationsTest(unittest.TestCase):
    def test_equal_headcount_different_supply_and_arrival(self):
        data = scenario('expedition_supply')
        sim = Simulation(data)
        sim.step()
        self.assertEqual([(e['rations'], e['upkeep']) for e in events(sim, 'unit_supply')], [(8, 1), (8, 1)])
        self.assertEqual(sim.consumed_supply, {PROFILE: 2})
        groups = sim.inspect('артель', False)['formations']
        self.assertEqual([(row['headcount'], row['rations'], row['upkeep'], row['reserve_turns'])
                          for row in (groups[NORTH], groups[SOUTH])], [(10, 10, 1, 4), (10, 14, 2, 2)])
        sim.run(3)
        self.assertEqual(sim.units.forms[NORTH].node, 'озеро')
        self.assertEqual(sim.units.forms[SOUTH].node, 'перевал')
        self.assertNotIn(SOUTH, sim.units.marches)
        shortage, = events(sim, 'unit_shortage')
        self.assertEqual((shortage['subject'], shortage['rations'], shortage['upkeep']), (SOUTH, 14, 2))
        resumed = Simulation.restore(json.loads(json.dumps(sim.save())))
        resumed.step()
        issued, = events(resumed, 'unit_resupplied')
        self.assertEqual((issued['amount'], issued['reserve_turns']), (4, 2))
        self.assertEqual(resumed.depots['приют'].stock, 0)
        self.assertEqual(resumed.consumed_supply[PROFILE] - sim.consumed_supply[PROFILE], 3)
        resumed.run(2)
        self.assertEqual(resumed.units.forms[SOUTH].node, 'озеро')
        # Из 20 исходных и 6 произведённых единиц осталось по 2 у групп и 4 на станции.
        self.assertEqual(resumed.depots['станция'].stock, 4)
        self.assertEqual([u.reserve for u in resumed.units.units.values()], [2, 2])
        self.assertEqual(resumed.consumed_supply[PROFILE], 18)
        self.assertTrue(resumed.balance_ok())
        sim.run(3)
        self.assertEqual(resumed.save(), sim.save())

        data['troop_types'][RIDERS]['rations'] = 1
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.units.forms[SOUTH].node, 'озеро')
        self.assertFalse(events(sim, 'unit_shortage'))

    def test_round_only_the_sum_regardless_of_quality_readiness_and_open_slots(self):
        for count, cost in ((1, 1), (7, 1), (8, 2), (17, 2), (18, 3)):
            with self.subTest(count=count):
                data = expedition({FOOT: count, RIDERS: 1})
                data['units'][NORTH]['readiness'] = 0
                data['troop_types'][RIDERS]['quality'] = 300
                data['formations'][NORTH]['branch_limits']['землемеры'] = 1000
                sim = Simulation(data)
                sim.step()
                supply, = events(sim, 'unit_supply')
                self.assertEqual((supply['source'], supply['rations'], supply['upkeep']),
                                 ('reserve', count + 3, cost))
                self.assertEqual(sim.units.units[NORTH].reserve, 4 - cost)
                self.assertTrue(sim.balance_ok())

    def test_rest_and_regular_supply_require_a_full_issue_from_one_source(self):
        for stock, reserve, used, field, readiness, missed in (
                (2, 2, 2, 2, 1, 0), (1, 2, 2, 0, 0, 0), (1, 1, 0, 1, 0, 1)):
            with self.subTest(stock=stock, reserve=reserve):
                data = expedition({FOOT: 8, RIDERS: 2}, stock=stock, reserve=reserve)
                data['units'][NORTH]['readiness'] = 0
                data['unit_orders'] = [order('rest')]
                sim = Simulation(data)
                sim.step()
                unit = sim.units.units[NORTH]
                self.assertEqual((unit.reserve, unit.readiness, unit.missed_streak), (field, readiness, missed))
                self.assertEqual(sim.depots[BASE].stock, 0 if stock == 2 else stock)
                self.assertEqual(sim.consumed_supply.get(PROFILE, 0), used)
                self.assertEqual(len(events(sim, 'unit_supply')), int(bool(used)))
                self.assertEqual(events(sim, 'unit_order')[0]['applied'], stock == 2)
                self.assertTrue(sim.balance_ok())

    def test_desertion_reduces_the_next_issue_without_retroactive_spending(self):
        data = expedition({FOOT: 11}, stock=1, reserve=0)
        data['supply_crises'] = {PROFILE: dict(decision_after=1, desertion_after=1,
                                               desertion_combat=0.1, recovery_turns=1)}
        sim = Simulation(data)
        sim.step()
        self.assertEqual(events(sim, 'unit_shortage')[0]['upkeep'], 2)
        self.assertEqual(events(sim, 'unit_desertion')[0]['troop_losses'], {FOOT: 1})
        self.assertEqual(sim.depots[BASE].stock, 1)
        self.assertEqual(sim.units.units[NORTH].upkeep, 1)
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertEqual(sim.depots[BASE].stock, 0)
        self.assertEqual(events(sim, 'unit_recovery')[0]['remaining'], 0)
        self.assertEqual(sim.units.units[NORTH].missed_streak, 0)
        self.assertFalse(events(sim, 'unit_desertion'))

    def test_crossing_precedes_issue_but_node_battle_follows_it(self):
        for name, cost in (('formations_at_crossing', 1), ('node_battle', 2)):
            with self.subTest(name=name):
                data = scenario(name)
                data['rations_per_supply'] = {'гарнизон': 19}
                sim = Simulation(data)
                self.assertEqual([unit.upkeep for unit in sim.units.units.values()], [2, 2])
                sim.step()
                self.assertEqual([event['upkeep'] for event in events(sim, 'unit_supply')], [cost, cost])
                self.assertEqual(sim.consumed_supply, {'гарнизон': 2 * cost})
                self.assertEqual([unit.upkeep for unit in sim.units.units.values()], [1, 1])
                self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_empty_unit_uses_one_issue_only_while_recruiting(self):
        data = expedition({}, stock=3, reserve=0)
        data['rations_per_supply'][PROFILE] = 2
        data['unit_orders'] = [order('reinforce', 2, target='посёлок', troop=RIDERS)]
        sim = Simulation(data)
        sim.step()
        self.assertFalse(events(sim, 'unit_supply'))
        sim.step()
        self.assertEqual(events(sim, 'unit_supply')[0]['upkeep'], 1)
        self.assertEqual(sim.units.units[NORTH].upkeep, 3)
        sim.step()
        self.assertEqual(sim.depots[BASE].stock, 2)
        self.assertEqual(events(sim, 'unit_shortage')[0]['upkeep'], 3)

    def test_people_in_training_change_upkeep_only_after_actual_arrival(self):
        data = expedition({FOOT: 8}, stock=5, reserve=0)
        data['troop_types'][RIDERS]['training_turns'] = 2
        data['unit_orders'] = [order('reinforce', target='посёлок', troop=RIDERS)]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.units.reinforcement_transfers[NORTH].due, 3)
        sim = Simulation.restore(sim.save())
        sim.run(2)
        self.assertEqual(events(sim, 'unit_supply')[0]['upkeep'], 1)
        self.assertEqual(sim.units.units[NORTH].upkeep, 2)
        self.assertEqual(sim.units.units[NORTH].readiness, 0.8)
        sim.step()
        self.assertEqual(events(sim, 'unit_supply')[0]['upkeep'], 2)
        self.assertEqual(sim.depots[BASE].stock, 0)
        self.assertTrue(sim.balance_ok())

    def test_move_needs_one_turn_of_reserve_and_flight_needs_the_whole_trip(self):
        for mobility, supply, accepted in (('ground', 1, False), ('ground', 2, True),
                                           ('flight', 5, False), ('flight', 6, True)):
            with self.subTest(mobility=mobility, supply=supply):
                data = expedition({FOOT: 8, RIDERS: 2}, reserve=supply)
                data['units'][NORTH]['mobility'] = mobility
                target = 'озеро' if mobility == 'flight' else 'перевал'
                sim = Simulation(data)
                self.assertEqual((NORTH, target) in sim.units.known_moves('артель'), accepted)
                fixtures = {'артель': {'1': {'steps': [stage('go', 'move', dict(unit=NORTH, node=target), 1)]}}}
                sim.strategy.configure({'артель': MockAgent(fixtures)}, 'wait')
                sim.step()
                self.assertEqual(sim.strategy.plans['артель']['accepted'], accepted)
                data['unit_orders'] = [order('move', target=target)]
                fixed = Simulation(data)
                fixed.step()
                self.assertEqual(events(fixed, 'unit_order')[0]['applied'], accepted)
                self.assertEqual(fixed.snapshot(), sim.snapshot())

    def test_split_and_merge_round_separately_and_keep_the_same_reserve_total(self):
        data = expedition({FOOT: 7, RIDERS: 1})
        share = dict(troops={RIDERS: 1}, control=0, readiness=0.1, reserve=2, capacity=2)
        data['unit_orders'] = [order('split', target='смена', share=share), order('merge', 2, target='смена')]
        sim = Simulation(data)
        self.assertEqual(sim.units.units[NORTH].upkeep, 1)
        sim.step()
        self.assertEqual({k: u.upkeep for k, u in sim.units.units.items()}, {NORTH: 1, 'смена': 1})
        self.assertEqual(sim.consumed_supply, {PROFILE: 2})
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertEqual((sim.units.units[NORTH].upkeep, sim.units.units[NORTH].reserve), (1, 1))
        self.assertEqual(sim.consumed_supply, {PROFILE: 3})
        self.assertTrue(sim.balance_ok())
        share['upkeep'] = 2
        sim = Simulation(data)
        sim.step()
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertNotIn('смена', sim.units.units)

    def test_unlisted_profile_keeps_its_fixed_upkeep_and_order_schema(self):
        data = expedition({FOOT: 7, RIDERS: 1})
        del data['rations_per_supply']
        data['units'][NORTH]['upkeep'] = 3
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.consumed_supply, {PROFILE: 3})
        self.assertFalse(events(sim, 'unit_supply'))
        self.assertNotIn('rations', sim.summary()['formations'][NORTH])
        share = dict(troops={FOOT: 2}, control=0, readiness=0.2, reserve=1, capacity=1)
        with self.assertRaises(ValueError):
            sim.add_events({'unit_orders': [order('split', 2, target='смена', share=share)]})

    def test_merge_and_rest_cannot_feed_the_same_people_twice(self):
        for first in ('rest', 'merge'):
            with self.subTest(first=first):
                data = scenario('expedition_supply')
                data['depots'][BASE]['stock'] = 5
                data['unit_orders'] = [order('rest'), dict(order('merge', target=NORTH), unit=SOUTH)]
                if first == 'merge':
                    data['unit_orders'].reverse()
                sim = Simulation(data)
                sim.step()
                self.assertEqual([e['applied'] for e in events(sim, 'unit_order')], [True, False])
                self.assertEqual(sim.consumed_supply, {PROFILE: 2})
                self.assertEqual(sum(e['rations'] for e in events(sim, 'unit_supply')), 16)
                self.assertEqual(sim.depots[BASE].stock, 3)
                self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_invalid_rates_types_and_inconsistent_upkeep(self):
        for value in (0, -1, True, 1.5, '2', None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'rations_per_supply'):
                Simulation(dict(expedition({FOOT: 1}), rations_per_supply={PROFILE: value}))
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'rations'):
                data = expedition({FOOT: 1})
                data['troop_types'][FOOT]['rations'] = value
                Simulation(data)
        for rates in (None, [], {'неизвестный': 1}):
            with self.subTest(rates=rates), self.assertRaisesRegex(ValueError, 'rations_per_supply'):
                Simulation(dict(expedition({FOOT: 1}), rations_per_supply=rates))
        with self.assertRaisesRegex(ValueError, 'rations_per_supply'):
            Simulation(dict(scenario('delivery'), rations_per_supply={PROFILE: 1}))
        data = expedition({FOOT: 11})
        data['units'][NORTH]['upkeep'] = 1
        with self.assertRaisesRegex(ValueError, 'upkeep'):
            Simulation(data)
        data['units'][NORTH]['upkeep'] = 2
        sim = Simulation(data)
        sim.step()
        save = sim.save()
        del save['checksum']
        for state in (save['state'], save['journal'][-1]['state']):
            state['units']['units'][NORTH]['upkeep'] = 1
        with self.assertRaisesRegex(ValueError, 'upkeep'):
            Simulation.restore(checkpoint(save))
