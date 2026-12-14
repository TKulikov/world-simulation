"""Потребности жителей, мораль гарнизона и смена контроля в вымышленном мире."""

from copy import deepcopy
import unittest

from tests.support import scenario
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.forces.battles import OCCUPATION


NODE = 'гавань'
STORE = 'амбар'
GUARD = 'гарнизон'
OWNER = 'совет'
OTHER = 'союз'


def harbor():
    return scenario('harbor_settlement')


def events(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


def surrender(turn):
    return dict(turn=turn, authority=OWNER, unit=GUARD, action='surrender',
                target=NODE, opponent=OTHER, when={'morale_crisis': True})


def add_road(data):
    data['nodes'].append('порт')
    data['map']['places']['порт'] = dict(data['map']['places']['перевал'], label='Порт')
    nodes = ['порт', NODE]
    data['edges']['путь'] = dict(nodes=nodes, cost=1)
    data['routes']['тракт']['edges'].append('путь')
    data['map']['links']['путь'] = dict(data['map']['links']['дорога'], nodes=nodes, edge='путь')


def second_siege(data, owner, turn=1):
    add_road(data)
    data['actors'][owner] = deepcopy(data['actors'][OTHER])
    data['units']['пост'] = deepcopy(data['units']['дозор'])
    data['formations']['пост'] = dict(data['formations']['дозор'], node='порт', owner=owner)
    data['unit_orders'].append(dict(data['unit_orders'][0], authority=owner, turn=turn, unit='пост'))


class CivilianSupplyTest(unittest.TestCase):
    def test_population_sets_one_demand_and_counts_people_not_missing_packages(self):
        for explicit in (None, 0, 3):
            with self.subTest(explicit=explicit):
                data = harbor()
                if explicit is not None:
                    data['stores'][STORE]['issue_per_turn'] = explicit
                original = deepcopy(data)
                sim = Simulation(data)
                self.assertEqual(original, sim.scenario)
                self.assertEqual(sim.stores[STORE].issue_per_turn, 3)
                self.assertFalse(sim.fleet.planner.needs_delivery(STORE, 1, {}))
                self.assertTrue(sim.fleet.planner.needs_delivery(STORE, 2, {}))
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
                for issued, missed, unserved, streak, cumulative in (
                        (3, 0, 0, 0, 0), (6, 0, 0, 0, 0), (8, 1, 1, 1, 1),
                        (8, 4, 9, 2, 10), (11, 4, 0, 0, 10)):
                    sim.step()
                    record, = events(sim, 'issue')
                    store = sim.stores[STORE]
                    self.assertEqual((store.issued, store.missed), (issued, missed))
                    self.assertEqual(record['civilians'], dict(node=NODE, population=9, unserved=unserved,
                                                               shortage_turns=streak))
                    state = sim.summary()['settlements'][NODE]
                    self.assertEqual((state['unserved_person_turns'], state['shortage_turns']),
                                     (cumulative, streak))
                    self.assertTrue(sim.balance_ok())
                    self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
                self.assertEqual(original, data)

    def test_shared_source_serves_residents_then_replenishes_profile_depot(self):
        for grain, expected in ((2, (1, 0, 10)), (3, (0, 0, 10)), (4, (0, 1, 0))):
            with self.subTest(grain=grain):
                data = harbor()
                data['stores'][STORE]['grain'] = grain
                data['units'][GUARD]['reserve'] = 0
                data['depots']['станция'] = dict(owner=OWNER, node=NODE, profile='обычный', stock=0)
                data['depot_replenishment'] = {'станция': dict(store=STORE, amount=2, cost=1)}
                data['rations_per_supply'] = {'обычный': 5}
                sim = Simulation(data)
                sim.step()
                row = sim.summary()['settlements'][NODE]
                self.assertEqual((row['unserved'], sim.depot_supply.batches['станция'], row['unsupplied']), expected)
                self.assertEqual((sim.stores[STORE].grain, sim.stores[STORE].issued), (0, grain))
                self.assertEqual(sim.depots['станция'].stock, 0)
                self.assertEqual(sim.consumed_supply['обычный'], 4 if grain == 4 else 2)
                self.assertEqual(row['morale'], {2: 82, 3: 85, 4: 100}[grain])
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_trade_reservations_are_not_used_to_feed_residents(self):
        data = harbor()
        data['unit_orders'] = []
        data['edges']['дорога']['cost'] = 2
        data['wallets'][OTHER] = 1
        data['stores']['склад'] = dict(owner=OTHER, node='перевал', grain=0, minimum=6, resource='провизия')
        data['offers']['партия'] = dict(source=STORE, amount=6, price=1)
        data['caravans']['обоз'] = dict(owner=OTHER, node='перевал', destination='склад',
                                        permits={'тракт': None}, allowed_routes=['тракт'],
                                        supply_nodes=[], reserve=10, capacity=10, toll_limit=0)
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.trade.reserved_stock(STORE), 6)
        self.assertEqual((sim.stores[STORE].grain, sim.stores[STORE].issued), (6, 2))
        row = sim.inspect(OWNER, False)['settlements'][NODE]
        self.assertEqual((row['available'], row['unserved']), (0, 1))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_delayed_caravan_unloads_before_daily_issue(self):
        data = scenario('fort_siege')
        node, store = 'речные ворота', 'склад крепости'
        data['settlements'] = {node: dict(harbor()['settlements'][NODE], store=store,
                                          population=5, people_per_unit=5)}
        del data['stores'][store]['issue_per_turn']
        sim = Simulation(data)
        sim.run(5)
        self.assertEqual(sim.settlements.states[node].unserved_person_turns, 15)
        resumed = Simulation.restore(sim.save())
        resumed.step()
        self.assertEqual((resumed.stores[store].grain, resumed.stores[store].missed), (2, 3))
        self.assertEqual(resumed.settlements.states[node].unserved, 0)
        sim.step()
        self.assertEqual(resumed.save(), sim.save())


class GarrisonMoraleTest(unittest.TestCase):
    def test_crisis_is_reported_once_and_recovery_is_capped(self):
        sim = Simulation(harbor())
        for turn, expected in enumerate((100, 80, 57, 10, 20, 30, 40, 50, 60, 70, 80, 90), 1):
            sim.step()
            state = sim.settlements.states[NODE]
            self.assertEqual(state.morale, expected)
            self.assertEqual(state.siege_turns, turn - 1 if turn <= 4 else 0)
            self.assertEqual(state.isolation_turns, state.siege_turns)
            self.assertEqual(state.crisis, turn in (3, 4))
            self.assertEqual(len(events(sim, 'morale_crisis')), int(turn == 3))
            self.assertEqual(sim.units.node_holder(NODE), OWNER)
        data = harbor()
        data['units'][GUARD].update(reserve=20, capacity=20)
        sim = Simulation(data)
        sim.run(15)
        self.assertEqual(sim.settlements.states[NODE].morale, 100)

    def test_siege_and_isolation_have_separate_clocks_and_multiple_roads_count_once(self):
        for case in ('open', 'closed', 'same_side', 'other_side', 'late'):
            with self.subTest(case=case):
                data = harbor()
                if case in ('open', 'closed'):
                    add_road(data)
                    if case == 'closed':
                        data['events'] = [dict(turn=2, edge='путь', open=False),
                                          dict(turn=3, edge='путь', open=True)]
                else:
                    second_siege(data, OTHER if case == 'same_side' else 'гости', 2 if case == 'late' else 1)
                sim = Simulation(data)
                sim.run(2)
                first = case not in ('open', 'late')
                row, = events(sim, 'garrison_morale')
                self.assertEqual((row['morale'], row['siege_turns'], row['isolation_turns']),
                                 (80 if first else 88, 1, int(first)))
                sim = Simulation.restore(sim.save())
                sim.step()
                second = case not in ('open', 'closed')
                row, = events(sim, 'garrison_morale')
                self.assertEqual(row['losses'], dict(siege=12, isolation=8 if second else 0, civilians=3, garrison=0))
                self.assertEqual(row['isolation_turns'], 1 + int(first) if second else 0)
                self.assertEqual(row['siege_turns'], 2)

    def test_shortage_counts_people_and_excludes_air_and_travel(self):
        data = harbor()
        data['units'][GUARD]['reserve'] = 0
        for key in ('смена', 'вестник', 'путники'):
            data['formations'][key] = deepcopy(data['formations'][GUARD])
            data['units'][key] = dict(data['units'][GUARD], reserve=10)
        data['units']['вестник']['mobility'] = 'flight'
        data['edges']['дорога']['cost'] = 2
        data['unit_orders'] = [dict(turn=1, unit='путники', authority=OWNER, action='move', target='перевал')]
        sim = Simulation(data)
        sim.step()
        row, = events(sim, 'garrison_morale')
        self.assertEqual((row['garrison'], row['unsupplied']), (20, 10))
        self.assertEqual((row['losses']['garrison'], row['morale']), (8, 92))
        self.assertEqual(sim.summary()['fortifications'][NODE]['garrison'], 10)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_zero_morale_does_not_transfer_control_or_destroy_the_fort(self):
        data = harbor()
        data['unit_orders'].pop()
        sim = Simulation(data)
        sim.run(6)
        self.assertEqual(sim.units.node_holder(NODE), OWNER)
        self.assertTrue(sim.settlements.crisis_for(GUARD))
        self.assertEqual(sim.settlements.states[NODE].morale, 0)
        fort = sim.summary()['fortifications'][NODE]
        self.assertEqual((fort['durability'], fort['defense']), (10, 0))
        self.assertFalse(events(sim, 'morale_crisis'))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_morale_scales_only_position_and_rounds_once_before_battle(self):
        for kind, bonus in (('site', 1.6), ('plain', 3.6), ('legacy', 3.6)):
            with self.subTest(kind=kind):
                data = harbor()
                data['unit_orders'][0]['action'] = 'attack'
                data['settlements'][NODE]['morale']['initial'] = 90
                if kind == 'site':
                    site = data['fortifications'][NODE]
                    site.update(damage=1.1)
                    site['levels'][0].update(durability=8, garrison_capacity=20)
                else:
                    del data['fortifications']
                    data['map']['places'][NODE]['defense_bonus'] = 4
                    if kind == 'legacy':
                        data['fortification_repairs'] = {}
                sim = Simulation(data)
                sim.step()
                battle, = events(sim, 'battle')
                self.assertEqual(battle['position_bonus'][OWNER], bonus)
                self.assertEqual(battle['strength'][OWNER], 1)
                if kind == 'site':
                    self.assertEqual(battle['fortification']['defense'], bonus)
                for report in events(sim, 'battle_report'):
                    self.assertNotIn('morale', report)
                    self.assertNotIn('unserved', report)

    def test_absent_garrison_and_halted_scene_have_no_automatic_morale_loss(self):
        for case in ('absent', 'empty', 'pf2e'):
            with self.subTest(case=case):
                data = harbor()
                if case == 'absent':
                    data['formations'][GUARD]['node'] = 'перевал'
                elif case == 'empty':
                    data['formations'][GUARD]['troops'] = {}
                else:
                    data['scale_events'] = [dict(turn=2, node=NODE, scale='pf2e'),
                                            dict(turn=4, node=NODE, scale='regional')]
                sim = Simulation(data)
                sim.run(3)
                state = sim.settlements.states[NODE]
                self.assertEqual((state.morale, state.crisis, state.unserved), (100, False, 1))
                self.assertFalse(sim.settlements.crisis_for(GUARD))
                self.assertEqual(state.siege_turns, 0 if case == 'pf2e' else 2)
                restored = Simulation.restore(sim.save())
                restored.step()
                self.assertEqual(restored.settlements.states[NODE].morale, 53 if case == 'pf2e' else 100)


class SettlementControlTest(unittest.TestCase):
    def test_conditional_surrender_runs_after_current_supply_and_before_recovery(self):
        data = harbor()
        data['fortifications'][NODE]['damage'] = 2
        data['unit_orders'].extend([surrender(2), surrender(3)])
        sim = Simulation(data)
        sim.run(2)
        result, = events(sim, 'unit_order')
        self.assertFalse(result['condition_met'])
        sim = Simulation.restore(sim.save())
        sim.step()
        result, = events(sim, 'unit_order')
        self.assertTrue(result['applied'] and result['condition_met'])
        self.assertEqual(events(sim, 'garrison_morale')[0]['morale'], 57)
        self.assertFalse(events(sim, 'morale_crisis'))
        state = sim.settlements.states[NODE]
        self.assertEqual((state.holder, state.morale, state.occupied_since), (OTHER, 100, 3))
        self.assertEqual((state.unserved, state.displaced, state.siege_turns), (1, 4, 0))
        self.assertEqual(sim.stores[STORE].owner, OWNER)
        self.assertEqual(sim.map['places'][NODE]['owner'], OWNER)
        self.assertEqual(sim.units.forms[GUARD].owner, OWNER)
        self.assertEqual(sim.summary()['fortifications'][NODE]['damage'], 2)
        self.assertFalse(sim.units.sieges.active)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_orders_require_persistent_siege_and_one_recipient(self):
        for case in ('different', 'withdrawn', 'no_supply', 'same', 'pf2e'):
            with self.subTest(case=case):
                data = harbor()
                if case in ('same', 'different'):
                    second_siege(data, OTHER if case == 'same' else 'гости')
                if case == 'withdrawn':
                    data['unit_orders'][1]['turn'] = 4
                if case == 'no_supply':
                    data['units']['дозор']['reserve'] = 3
                if case == 'pf2e':
                    data['scale_events'] = [dict(turn=4, node=NODE, scale='pf2e')]
                sim = Simulation(data)
                sim.run(3)
                sim.add_events({'unit_orders': [surrender(4)]})
                sim = Simulation.restore(sim.save())
                sim.step()
                result, = [e for e in events(sim, 'unit_order') if e['subject'] == GUARD]
                self.assertEqual(result['applied'], case == 'same')
                self.assertEqual(sim.units.node_holder(NODE), OTHER if case == 'same' else OWNER)
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_hold_and_retreat_use_the_previous_crisis_and_normal_movement_rules(self):
        for action, open_road in (('hold', True), ('retreat', True), ('retreat', False)):
            with self.subTest(action=action, open_road=open_road):
                data = harbor()
                add_road(data)
                data['settlements'][NODE]['morale']['crisis_at'] = 75
                if not open_road:
                    data['events'] = [dict(turn=4, edge='путь', open=False)]
                order = dict(turn=4, authority=OWNER, unit=GUARD, action=action, when={'morale_crisis': True})
                if action == 'retreat':
                    order['target'] = 'порт'
                data['unit_orders'].append(order)
                sim = Simulation(data)
                sim.run(4)
                result, = events(sim, 'unit_order')
                self.assertTrue(result['condition_met'])
                self.assertEqual(result['applied'], open_road)
                self.assertEqual(bool(events(sim, 'unit_morale_hold')), action == 'hold')
                self.assertEqual(sim.units.forms[GUARD].node,
                                 'порт' if open_road and action == 'retreat' else NODE)
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_capture_release_and_return_are_distinct_and_population_is_preserved(self):
        data = scenario('production_under_occupation')
        node = 'главный посёлок'
        data['settlements'] = {node: dict(harbor()['settlements'][NODE], store='главный склад',
                                          population=15, people_per_unit=4,
                                          occupation=dict(displaced=6, return_per_turn=2))}
        sim = Simulation(data)
        for turn, (since, displaced, unserved) in enumerate((
                (1, 6, 0), (1, 4, 0), (1, 4, 7), (None, 4, 15), (None, 2, 0), (None, 0, 0)), 1):
            sim.step()
            row = sim.summary()['settlements'][node]
            self.assertEqual((row['occupied_since'], row['displaced'], row['unserved']),
                             (since, displaced, unserved))
            self.assertEqual((row['population'], row['demand']), (15, 4))
            self.assertEqual(row['holder'], 'west' if since else 'east')
            self.assertEqual(len(events(sim, 'settlement_control')), int(turn in (1, 4)))
            self.assertEqual(len(events(sim, 'settlement_return')), int(turn in (2, 5, 6)))
            self.assertTrue(sim.balance_ok())
            sim = Simulation.restore(sim.save())
        self.assertEqual(sim.settlements.states[node].unserved_person_turns, 22)

    def test_manual_scene_resolution_also_updates_the_holder(self):
        data = harbor()
        data['unit_orders'] = []
        data['formations']['дозор']['node'] = NODE
        data['scale_events'] = [dict(turn=1, node=NODE, scale='pf2e')]
        data['contacts'] = [dict(turn=1, node=NODE, objective=OCCUPATION, metric='control',
                                 sides={OWNER: [GUARD], OTHER: ['дозор']})]
        sim = Simulation(data)
        sim.step()
        sim = Simulation.restore(sim.save())
        sim.add_events({'scene_resolutions': [dict(turn=2, node=NODE, objective=OCCUPATION, winner=OTHER)]})
        sim.step()
        row, = events(sim, 'settlement_control')
        self.assertEqual((row['previous'], row['holder'], row['displaced']), (OWNER, OTHER, 4))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


class SettlementValidationTest(unittest.TestCase):
    def test_bad_inputs_and_mismatched_demand(self):
        for section, changes in (
                ('site', dict(store='нет')), ('site', dict(population=False)), ('site', dict(people_per_unit=0)),
                ('site', dict(rate=3)), ('site', dict(morale=None)), ('site', dict(occupation=[])),
                ('morale', dict(initial=60)), ('morale', dict(crisis_at=-1)), ('morale', dict(recovery=True)),
                ('morale', dict(siege_loss=101)), ('morale', dict(isolation_loss=0.5)),
                ('occupation', dict(displaced=10)), ('occupation', dict(return_per_turn=0)),
                ('store', dict(owner=OTHER)), ('store', dict(node='перевал')), ('store', dict(issue_per_turn=2))):
            with self.subTest(section=section, changes=changes):
                data = harbor()
                site = data['settlements'][NODE]
                sections = dict(site=site, store=data['stores'][STORE],
                                morale=site['morale'], occupation=site['occupation'])
                sections[section].update(changes)
                with self.assertRaises(ValueError):
                    Simulation(data)

    def test_morale_condition_has_limited_actions_and_scope(self):
        for case in ('missing', 'target', 'hold_other', 'flag', 'ambiguous', 'action'):
            with self.subTest(case=case):
                data = harbor()
                order = surrender(4)
                if case == 'missing':
                    del data['settlements']
                if case == 'target':
                    order['target'] = 'перевал'
                if case == 'hold_other':
                    order.update(action='hold', opponent=None)
                if case == 'flag':
                    order['when']['morale_crisis'] = 1
                if case == 'ambiguous':
                    order['when']['supply_crisis'] = True
                if case == 'action':
                    order['action'] = 'attack'
                data['unit_orders'].append(order)
                with self.assertRaises(ValueError):
                    Simulation(data)

    def test_rejects_modified_state_even_with_recomputed_checksum(self):
        sim = Simulation(harbor())
        sim.run(3)
        for section, key, value in (
                ('settlements', 'holder', OTHER), ('settlements', 'morale', 58),
                ('settlements', 'crisis', 1), ('settlements', 'siege_turns', 0),
                ('settlements', 'isolation_turns', 3), ('settlements', 'unserved', True),
                ('settlements', 'unserved_person_turns', 9), ('settlements', 'occupied_since', 3),
                ('settlements', 'displaced', 2), ('stores', 'owner', OTHER), ('stores', 'node', 'перевал'),
                ('stores', 'issue_per_turn', 4), ('stores', 'missed', 0)):
            with self.subTest(section=section, key=key):
                doc = sim.save()
                del doc['checksum']
                doc['state'][section][NODE if section == 'settlements' else STORE][key] = value
                doc['journal'][-1]['state'] = deepcopy(doc['state'])
                with self.assertRaises(ValueError):
                    Simulation.restore(checkpoint(doc))

    def test_rejects_forged_or_missing_issues_and_morale(self):
        sim = Simulation(harbor())
        sim.run(3)
        for kind in ('issue', 'garrison_morale'):
            for action in ('duplicate', 'delete', 'change'):
                with self.subTest(kind=kind, action=action):
                    doc = sim.save()
                    del doc['checksum']
                    entries = doc['journal'][1]['entries']
                    event, = [e for e in entries if e['kind'] == kind]
                    if action == 'duplicate':
                        entries.append(event)
                    elif action == 'delete':
                        entries.remove(event)
                    elif kind == 'issue':
                        event['issued'] += 1
                    else:
                        event['losses']['siege'] += 1
                    with self.assertRaises(ValueError):
                        Simulation.restore(checkpoint(doc))

    def test_scenarios_without_settlements_keep_their_old_format(self):
        data = scenario('fort_siege')
        sim = Simulation(data)
        sim.run(5)
        self.assertNotIn('settlements', sim.snapshot())
        self.assertNotIn('settlements', sim.summary())
        self.assertNotIn('settlements', sim.inspect('garrison', False))
        self.assertFalse(any('civilians' in row for turn in sim.journal for row in turn['entries']))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


if __name__ == '__main__':
    unittest.main()
