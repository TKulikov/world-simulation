"""Строительные смены, состояние узла и участие гарнизона в бою."""

from copy import deepcopy
import unittest

from tests.support import ROOT, scenario
from turns import Simulation, read_json
from world_simulation.core.persistence import checkpoint
from world_simulation.forces.battles import OCCUPATION


NODE = 'пристань'
OWNER = 'община'
STORE = 'мастерская'
FORT = 'речные ворота'
PARK = 'siege_park'


def work(turn, unit='дозор', action='build_fort'):
    return dict(turn=turn, unit=unit, authority=OWNER, action=action, target=NODE)


def events(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


def works(level=0):
    data = scenario('fortification_works')
    data['fortifications'][NODE]['level'] = level
    data['unit_orders'] = []
    return data


def fort(**changes):
    data = scenario('fort_siege_park')
    level = dict(name='Ворота', defense_bonus=4, durability=8, resistance=0,
                 garrison_capacity=20, garrison_minimum=2)
    level.update(changes)
    data['fortifications'] = {FORT: dict(levels=[level])}
    return data


def with_park(data):
    plan = ROOT / 'scenarios' / 'fort_siege_park' / 'wait_for_park.json'
    data['unit_orders'].extend(read_json(plan)['unit_orders'])
    return Simulation(data)


class ConstructionTest(unittest.TestCase):
    def test_paid_shifts_survive_a_pause_and_level_changes_only_on_completion(self):
        data = works()
        data['unit_orders'] = [work(1), work(3), work(4), work(5), work(6)]
        sim = Simulation(data)
        self.assertEqual(sim.summary()['fortifications'][NODE]['defense'], 0)
        expected = [
            (0, 1, 0, 10), (0, 1, 0, 10), (1, 0, 1.5, 8),
            (1, 1, 1.5, 5), (2, 0, 2, 2), (2, 0, 2, 1),
        ]
        for level, progress, defense, stock in expected:
            resumed = Simulation.restore(sim.save())
            sim.step()
            resumed.step()
            self.assertEqual(sim.save(), resumed.save())
            row = sim.summary()['fortifications'][NODE]
            self.assertEqual((row['level'], row['progress'], row['defense'], sim.stores[STORE].grain),
                             (level, progress, defense, stock))
            self.assertTrue(sim.balance_ok())
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertEqual([t['turn'] for t in sim.journal for e in t['entries']
                          if e['kind'] == 'fortification_built'], [3, 5])

    def test_one_shift_per_site_in_unit_id_order_and_no_reservation_by_failed_orders(self):
        for first_ready in (True, False):
            with self.subTest(first_ready=first_ready):
                data = works()
                data['formations']['смена']['node'] = NODE
                data['unit_orders'] = [work(1, 'смена'), work(1)]
                if not first_ready:
                    data['units']['дозор']['readiness'] = 0.3
                sim = Simulation(data)
                sim.step()
                shift, = events(sim, 'fortification_work')
                blocked, = events(sim, 'fortification_work_blocked')
                self.assertEqual(shift['unit'], 'дозор' if first_ready else 'смена')
                self.assertEqual(blocked['reason'], 'busy' if first_ready else 'workers')
                self.assertEqual(sim.stores[STORE].issued, 2)
                self.assertEqual(sim.summary()['fortifications'][NODE]['progress'], 1)

    def test_control_store_scale_location_and_supplies_are_checked_at_execution(self):
        for reason in ('control', 'store', 'absent', 'flight', 'pf2e', 'stock', 'supply', 'workers'):
            with self.subTest(reason=reason):
                data = works()
                data['wallets']['соседи'] = 0
                data['unit_orders'] = [work(1)]
                unit = data['units']['дозор']
                if reason == 'store':
                    data['stores'][STORE]['owner'] = 'соседи'
                if reason == 'absent':
                    data['formations']['дозор']['node'] = 'посёлок'
                if reason == 'flight':
                    unit['mobility'] = 'flight'
                if reason == 'pf2e':
                    data['scale_events'] = [dict(turn=1, node=NODE, scale='pf2e')]
                if reason == 'stock':
                    data['stores'][STORE]['grain'] = 1
                if reason == 'supply':
                    unit['reserve'] = 0
                if reason == 'workers':
                    unit['readiness'] = 0.3
                sim = Simulation(data)
                if reason == 'control':
                    sim.contacts.claims[NODE] = {OCCUPATION: 'соседи'}
                sim.step()
                self.assertFalse(events(sim, 'unit_order')[0]['applied'])
                self.assertFalse(events(sim, 'fortification_work'))
                self.assertEqual(sim.stores[STORE].issued, 0)
                self.assertEqual(sim.summary()['fortifications'][NODE]['progress'], 0)
                if reason in ('stock', 'supply', 'workers'):
                    self.assertEqual(events(sim, 'fortification_work_blocked')[0]['reason'], reason)

    def test_upgrade_waits_for_repairs_and_cannot_replace_existing_damage(self):
        data = works(1)
        data['fortifications'][NODE]['damage'] = 0.7
        data['formations']['смена']['node'] = NODE
        data['unit_orders'] = [work(1), work(2), work(2, 'смена', 'repair_fort')]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(events(sim, 'fortification_work_blocked')[0]['reason'], 'damaged')
        self.assertEqual(sim.stores[STORE].issued, 0)
        sim.step()
        self.assertEqual(events(sim, 'fortification_repaired')[0]['repaired'], 0.7)
        self.assertEqual(sim.stores['кладовая'].issued, 1)
        self.assertEqual(sim.stores[STORE].issued, 3)
        self.assertEqual(sim.summary()['fortifications'][NODE]['progress'], 1)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_wear_is_bounded_and_independent_of_resistance_and_suspends_in_detail(self):
        data = works(2)
        data['fortifications'][NODE]['damage'] = 10
        data['fortifications'][NODE]['levels'][1]['resistance'] = 100
        data['stores'][STORE]['grain'] = 0
        data['scale_events'] = [dict(turn=1, node=NODE, scale='pf2e'),
                                dict(turn=2, node=NODE, scale='regional')]
        data['unit_orders'] = [work(5, action='repair_fort')]
        sim = Simulation(data)
        for lost in (None, 1.5, 0.5, None, None):
            sim.step()
            self.assertEqual([e['damage'] for e in events(sim, 'fortification_wear')],
                             [] if lost is None else [lost])
            sim = Simulation.restore(sim.save())
        self.assertEqual(sim.summary()['fortifications'][NODE]['durability'], 3)
        self.assertTrue(sim.balance_ok())

    def test_owner_change_does_not_spend_another_owners_store(self):
        data = works(2)
        data['wallets']['соседи'] = 0
        sim = Simulation(data)
        sim.contacts.claims[NODE] = {OCCUPATION: 'соседи'}
        sim.step()
        self.assertEqual(sim.stores[STORE].issued, 0)
        self.assertEqual(events(sim, 'fortification_wear')[0]['reason'], 'control')
        self.assertEqual(sim.summary()['fortifications'][NODE]['defense'], 0)
        self.assertNotIn('fortifications', sim.inspect(OWNER, False))
        self.assertNotIn('materials', sim.fortifications.summary('соседи')[NODE])

    def test_reserved_materials_cannot_be_spent_on_work_or_maintenance(self):
        for level in (0, 2):
            with self.subTest(level=level):
                data = works(level)
                data['wallets']['гости'] = 1
                data['stores']['склад'] = dict(node='посёлок', owner='гости',
                                               resource='материалы', grain=0, minimum=12)
                data['offers']['партия'] = dict(source=STORE, amount=12, price=1)
                data['edges']['дорога']['cost'] = 2
                data['caravans']['обоз'] = dict(owner='гости', node='посёлок', destination='склад',
                                                permits={'тракт': None}, allowed_routes=['тракт'],
                                                supply_nodes=[], reserve=10, capacity=10, toll_limit=0)
                data['unit_orders'] = [work(1)] if not level else []
                sim = Simulation(data)
                sim.step()
                self.assertEqual(sim.trade.reserved_stock(STORE), 12)
                self.assertEqual(sim.stores[STORE].issued, 0)
                self.assertEqual(sim.summary()['fortifications'][NODE]['materials']['available'], 0)
                kind = 'fortification_wear' if level else 'fortification_work_blocked'
                self.assertEqual(events(sim, kind)[0]['reason'], 'stock')
                self.assertTrue(sim.balance_ok())


class GarrisonTest(unittest.TestCase):
    def test_minimum_capacity_readiness_and_one_rounding_for_the_combined_effect(self):
        # 4 × (8 − 1,1) / 8 × (10 / 20) = 1,725. Округление до учёта гарнизона дало бы 1,8.
        for number, ready, bonus in ((0, 0, 0), (1, 0.1, 0), (2, 0.2, 0.3), (10, 1, 1.7),
                                     (20, 1, 1.7), (20, 2, 3.5), (30, 3, 3.5)):
            with self.subTest(number=number, ready=ready):
                data = fort()
                data['fortifications'][FORT]['damage'] = 1.1
                data['formations']['fort_guard']['combat'] = number / 10
                data['units']['fort_guard']['readiness'] = ready
                data['unit_orders'] = [dict(turn=1, unit='approach_guard', action='attack',
                                            authority='wardens', opponent='garrison', target=FORT)]
                sim = Simulation(data)
                self.assertEqual(sim.summary()['fortifications'][FORT]['defense'], bonus)
                sim.step()
                battle, = events(sim, 'battle')
                self.assertEqual(battle.get('position_bonus', {}).get('garrison', 0), bonus)
                if number:
                    self.assertEqual(battle['fortification']['garrison'], round(ready * 10))
                    self.assertEqual(battle['fortification']['durability'], 6.9)
                else:
                    self.assertEqual(battle['winner'], 'wardens')
                for report in events(sim, 'battle_report'):
                    self.assertNotIn('fortification', report)

    def test_only_supplied_stationary_ground_units_staff_the_site(self):
        for variant, people in [('together', 12), ('flight', 6), ('unsupplied', 6),
                                ('leaving', 6), ('not_ready', 6), ('partial', 9)]:
            with self.subTest(variant=variant):
                data = works(1)
                data['formations']['смена']['node'] = NODE
                unit = data['units']['смена']
                if variant == 'flight':
                    unit['mobility'] = 'flight'
                if variant == 'unsupplied':
                    unit['reserve'] = 0
                if variant == 'leaving':
                    data['edges']['дорога']['cost'] = 2
                    data['unit_orders'] = [dict(turn=1, authority=OWNER, unit='смена',
                                                action='move', target='посёлок')]
                if variant in ('not_ready', 'partial'):
                    unit['readiness'] = 0 if variant == 'not_ready' else 0.3
                sim = Simulation(data)
                sim.step()
                row = sim.summary()['fortifications'][NODE]
                self.assertEqual((row['garrison'], row['vacancies']), (people, 12 - people))
                self.assertEqual(row['defense'], {6: 1.5, 9: 2.3, 12: 3}[people])

    def test_resistance_and_durability_independently_change_the_same_battle(self):
        rolls = []
        for hp, resistance, overrides, loss, bonus, winner in [
                (4, 0, {}, 3, 1, 'wardens'),
                (4, 50, {}, 1.5, 2.5, 'wardens'),
                (8, 50, {}, 1.5, 3.3, 'garrison'),
                (8, 0, {PARK: 100}, 0, 4, 'garrison'),
                (8, 100, {PARK: 0}, 3, 2.5, 'wardens'),
                (2, 0, {}, 2, 0, 'wardens')]:
            with self.subTest(hp=hp, resistance=resistance, overrides=overrides):
                sim = with_park(fort(durability=hp, resistance=resistance, resistance_by_park=overrides))
                sim.run(7)
                damage, = events(sim, 'fortification_damage')
                used, = events(sim, 'park_used')
                self.assertEqual(damage['resistance'], overrides.get(PARK, resistance))
                self.assertEqual((damage['damage'], used['damage']), (loss, loss))
                self.assertEqual(sim.stores['запас осады'].issued, 2)
                self.assertEqual(sim.summary()['fortifications'][FORT]['durability'], hp - loss)
                self.assertEqual(bool(events(sim, 'fortification_report')), bool(loss))
                resumed = Simulation.restore(sim.save())
                sim.step()
                resumed.step()
                self.assertEqual(resumed.save(), sim.save())
                self.assertTrue(sim.balance_ok())
                battle, = events(sim, 'battle')
                rolls.append(battle['rolls'])
                self.assertEqual(battle['winner'], winner)
                self.assertEqual(battle.get('position_bonus', {}).get('garrison', 0), bonus)
                self.assertEqual(sim.summary()['fortifications'][FORT]['durability'], hp - loss)
        self.assertTrue(all(roll == rolls[0] for roll in rolls))

    def test_preparation_is_capped_by_staffed_bonus_and_does_not_damage_the_structure(self):
        data = fort(garrison_capacity=40)
        data['fortifications'][FORT]['damage'] = 2
        data['unit_orders'] += [
            dict(turn=2, authority='wardens', unit='approach_guard', action='prepare_siege', target=FORT),
            dict(turn=3, authority='wardens', unit='approach_guard', action='attack',
                 opponent='garrison', target=FORT)]
        sim = Simulation(data)
        sim.run(2)
        sim = Simulation.restore(sim.save())
        sim.step()
        battle, = events(sim, 'battle')
        self.assertEqual(battle['fortification']['defense'], 1.5)
        self.assertEqual(battle['siege_reduction'], 1.5)
        self.assertEqual(battle['position_bonus'], {'garrison': 0})
        self.assertEqual(sim.summary()['fortifications'][FORT]['durability'], 6)

    def test_repair_after_battle_depends_on_new_control(self):
        for resistance, repaired in [(0, False), (75, True)]:
            with self.subTest(resistance=resistance):
                sim = with_park(fort(durability=4, resistance=resistance))
                sim.add_events({'unit_orders': [dict(turn=8, authority='garrison', unit='fort_guard',
                                                     action='repair_fort', target=FORT)]})
                sim.run(8)
                self.assertEqual(bool(events(sim, 'fortification_repaired')), repaired)
                self.assertEqual(sim.stores['запас ремонта'].issued, int(repaired))
                if repaired:
                    self.assertEqual(events(sim, 'battle')[0]['position_bonus']['garrison'], 3.2)
                    self.assertEqual(sim.summary()['fortifications'][FORT]['durability'], 4)
                else:
                    self.assertEqual(sim.units.node_holder(FORT), 'wardens')
                    self.assertEqual(sim.inspect('wardens', False)['fortifications'][FORT]['durability'], 1)
                    self.assertNotIn('fortifications', sim.inspect('garrison', False))
                self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())


class FortControlTest(unittest.TestCase):
    def test_foreign_entry_requires_a_contest_only_for_profiled_forts(self):
        for action in ('move', 'march', 'retreat', 'attack'):
            with self.subTest(action=action):
                data = fort()
                order = dict(turn=1, unit='approach_guard', authority='wardens', action=action, target=FORT)
                if action == 'attack':
                    order['opponent'] = 'garrison'
                data['unit_orders'] = [order]
                sim = Simulation(data)
                sim.step()
                self.assertEqual(events(sim, 'unit_order')[0]['applied'], action == 'attack')
                self.assertEqual(bool(events(sim, 'battle')), action == 'attack')
                self.assertEqual(sim.units.forms['approach_guard'].node, 'тракт')
                if action == 'move':
                    del data['fortifications']
                    old = Simulation(data)
                    old.step()
                    self.assertEqual(old.units.forms['approach_guard'].node, FORT)

    def test_control_is_rechecked_in_transit_after_construction_and_resume(self):
        data = fort(build=dict(turns=1, cost=1, workers=5))
        data['fortifications'][FORT].update(level=0, store='запас ремонта')
        del data['map']['places'][FORT]['defense_bonus']
        data['edges']['дорога к воротам']['cost'] = 2
        data['unit_orders'] = [
            dict(turn=1, authority='wardens', unit='approach_guard', action='move', target=FORT),
            dict(turn=1, authority='garrison', unit='fort_guard', action='build_fort', target=FORT)]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.units.units['approach_guard'].progress, 1)
        self.assertEqual(sim.units.fort_holder(FORT), 'garrison')
        resumed = Simulation.restore(sim.save())
        resumed.step()
        sim.step()
        self.assertEqual(sim.save(), resumed.save())
        self.assertEqual(sim.units.forms['approach_guard'].node, 'тракт')
        self.assertIsNone(sim.units.units['approach_guard'].target)
        self.assertEqual(events(sim, 'unit_blocked')[0]['subject'], 'approach_guard')

    def test_military_control_takes_precedence_over_map_ownership(self):
        data = fort()
        data['unit_orders'] = [
            dict(turn=1, authority='wardens', unit='approach_guard', action='move', target=FORT)]
        sim = Simulation(data)
        sim.contacts.claims[FORT] = {OCCUPATION: 'wardens'}
        sim.step()
        self.assertEqual(sim.units.forms['approach_guard'].node, FORT)
        self.assertEqual(sim.summary()['fortifications'][FORT]['garrison'], 20)
        self.assertEqual(sim.map['places'][FORT]['owner'], 'garrison')

    def test_naming_an_unrelated_side_does_not_grant_control(self):
        data = fort()
        data['unit_orders'] = [
            dict(turn=1, authority='wardens', unit='approach_guard', action='attack',
                 target=FORT, opponent='merchants')]
        sim = Simulation(data)
        sim.step()
        self.assertTrue(events(sim, 'battle_pending'))
        self.assertEqual(sim.units.node_holder(FORT), 'garrison')
        self.assertEqual(sim.units.forms['approach_guard'].node, 'тракт')


class SiteValidationTest(unittest.TestCase):
    def test_invalid_definitions_and_references(self):
        valid = works()
        for section, change in [
                ('site', dict(level=-1)), ('site', dict(level=3)), ('site', dict(level=True)),
                ('site', dict(levels=[])), ('site', dict(levels=[None])),
                ('site', dict(store='нет')), ('site', dict(store=None)), ('site', dict(damage=0.1)),
                ('site', dict(level=1, damage=6.1)), ('site', dict(damage=True)),
                ('level', dict(unknown=True)), ('level', dict(name=' ')), ('level', dict(defense_bonus=0)),
                ('level', dict(durability=0.01)), ('level', dict(durability=True)),
                ('level', dict(resistance=101)), ('level', dict(resistance=True)),
                ('level', dict(resistance_by_park={'нет': 10})), ('level', dict(resistance_by_park=[])),
                ('level', dict(garrison_capacity=1)), ('level', dict(garrison_minimum=0)),
                ('level', dict(garrison_capacity=2.5)), ('level', dict(garrison_minimum=False)),
                ('level', dict(upkeep=1)), ('level', dict(wear=0.5)), ('level', dict(build=None)),
                ('build', dict(workers=0)), ('build', dict(cost=True)), ('build', dict(turns=0.5)),
                ('map', dict(siege_reduction=3.1)), ('map', dict(defense_bonus=3)),
                ('store', dict(node='посёлок'))]:
            with self.subTest(section=section, change=change), self.assertRaises(ValueError):
                data = deepcopy(valid)
                site = data['fortifications'][NODE]
                level = site['levels'][0]
                sections = {'site': site, 'level': level, 'build': level['build'],
                            'map': data['map']['places'][NODE], 'store': data['stores'][STORE]}
                sections[section].update(change)
                Simulation(data)
        for field in ('map', 'units'):
            with self.subTest(missing=field), self.assertRaises(ValueError):
                Simulation({key: value for key, value in valid.items() if key != field})
        for sites in ([], None, {'нет': valid['fortifications'][NODE]}):
            with self.subTest(sites=sites), self.assertRaises(ValueError):
                Simulation(dict(valid, fortifications=sites))

    def test_invalid_build_orders_are_rejected_atomically(self):
        sim = Simulation(works())
        for change in [dict(authority='чужой'), dict(target='посёлок'), dict(target=None),
                       dict(share={}), dict(committed=True), dict(when={'supply_crisis': True}),
                       dict(opponent='другая сторона'), dict(troop='стражники'), dict(via=['посёлок'])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                sim.add_events({'unit_orders': [work(1), dict(work(2), **change)]})
        self.assertEqual(sim.units.orders, [])
        sim.add_events({'unit_orders': [work(1)]})
        sim.step()
        self.assertEqual(sim.summary()['fortifications'][NODE]['progress'], 1)

    def test_inconsistent_checkpoint_is_rejected_even_with_a_recomputed_checksum(self):
        sim = Simulation(scenario('fortification_works'))
        sim.run(2)
        for key, change in [('level', True), ('level', 0), ('level', 3),
                            ('progress', -1), ('progress', 2), ('progress', 1),
                            ('damage', 1), ('damage', 61), ('damage', False), ('extra', 0)]:
            with self.subTest(key=key, change=change), self.assertRaises(ValueError):
                doc = sim.save()
                del doc['checksum']
                for state in (doc['state'], doc['journal'][-1]['state']):
                    value = state['fortifications']
                    if key == 'damage':
                        value['damage'][NODE] = change
                    else:
                        value['sites'][NODE][key] = change
                Simulation.restore(checkpoint(doc))

    def test_fort_stores_cannot_move_or_lose_recorded_expenses_on_resume(self):
        sim = Simulation(scenario('fortification_works'))
        sim.run(2)
        for key, change in ((STORE, {'node': 'посёлок'}), ('кладовая', {'node': 'посёлок'}),
                            (STORE, {'grain': 12, 'issued': 0})):
            with self.subTest(store=key, change=change), self.assertRaisesRegex(ValueError, 'склада'):
                doc = sim.save()
                del doc['checksum']
                for state in (doc['state'], doc['journal'][-1]['state']):
                    state['stores'][key].update(change)
                Simulation.restore(checkpoint(doc))

    def test_mixed_sites_preserve_legacy_damage_and_an_old_save_keeps_its_shape(self):
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                data = scenario('fort_siege_park')
                if mixed:
                    data['fortifications'] = {'тракт': {'levels': [
                        dict(name='Пост', defense_bonus=2, durability=9, garrison_capacity=6)]}}
                sim = with_park(data)
                sim.run(7)
                old = {FORT: 30}
                snapshot = sim.snapshot()['fortifications']
                self.assertEqual(snapshot['damage'] if mixed else snapshot, old)
                self.assertEqual(sim.summary()['fortifications'][FORT], {'damage': 3, 'defense': 1})
                resumed = Simulation.restore(sim.save())
                resumed.step()
                sim.step()
                self.assertEqual(sim.save(), resumed.save())
                self.assertEqual(events(sim, 'battle')[0]['position_bonus'], {'garrison': 1})


if __name__ == '__main__':
    unittest.main()
