"""Проигранная позиция, выход из окружения и баланс людей."""

from copy import deepcopy
import unittest

from tests.support import scenario
from tests.test_wars import change, events, pair
from turns import Simulation
from world_simulation.core.persistence import checkpoint


WAR = 'долинный тракт'
SURVIVORS = {'копейщики': 8, 'лучники': 6}


def field_war(left='west', right='east', *, limit=2, loss=0.5):
    wars = pair(left, right)
    wars['river']['retreat'] = dict(capture_after=limit, readiness_loss=loss)
    return wars


def crossing(*, seed=1, limit=2):
    return dict(scenario('node_battle'), seed=seed, wars=field_war(limit=limit))


def close(turn=1, *, opened=False):
    return dict(turn=turn, edge='восточная дорога', open=opened, notify={})


def valley_surrender(turn=2):
    return dict(turn=turn, unit='стража', authority='долина', action='surrender_unit',
                target='луг', opponent='кряж', when={'encircled': True})


def relieve(turn):
    return dict(turn=turn, unit='резерв', authority='долина',
                action='attack', target='развилка', opponent='кряж')


def pocket():
    return dict(scenario('river_pocket'), wars=field_war('wardens', 'garrison'))


class RetreatTest(unittest.TestCase):
    def assert_resume(self, sim, turns):
        for _ in range(turns):
            saved = sim.save()
            other = Simulation.restore(saved)
            self.assertEqual(saved, other.save())
            self.assertEqual(sim.summary(), other.summary())
            sim.step()
            other.step()
            self.assertTrue(other.balance_ok())
            self.assertEqual(sim.save(), other.save())

    def test_no_new_rolls_or_losses_and_only_one_move_per_turn(self):
        data = crossing()
        legacy = Simulation(dict(data, wars=pair()))
        sim = Simulation(data)
        legacy.step()
        sim.step()
        self.assertEqual(legacy.contacts.rng.getstate(), sim.contacts.rng.getstate())
        self.assertEqual(events(sim, 'battle')[0]['troop_losses'], events(legacy, 'battle')[0]['troop_losses'])
        self.assertNotIn('withdrawals', legacy.snapshot()['units'])
        self.assertNotIn('prisoners', legacy.summary())
        self.assertEqual(sim.units.forms['east_guard'].node, 'переправа')
        self.assertEqual(sim.units.units['east_guard'].readiness, 1.1)
        reports = {e['unit']: e['readiness'] for e in events(sim, 'battle_report')}
        self.assertEqual(reports, {key: unit.readiness for key, unit in sim.units.units.items()})
        self.assertEqual(sim.summary()['formations']['east_guard']['withdrawal']['exits'], ['восточный лагерь'])
        self.assertEqual(sim.consumed_supply, {'гарнизон': 2})
        self.assert_resume(sim, 1)
        self.assertEqual(sim.units.forms['east_guard'].node, 'восточный лагерь')
        self.assertEqual(sim.units.forms['east_guard'].troops, {'standard': 16})
        self.assertEqual(sim.consumed_supply, {'гарнизон': 4})
        self.assertFalse(sim.units.retreats.active)
        self.assertEqual(sim.summary()['wars']['river']['totals']['withdrawals'], {'west': 0, 'east': 1})
        self.assert_resume(sim, 2)
        legacy.step()
        self.assertEqual(legacy.units.forms['east_guard'].node, 'переправа')

    def test_defeated_attacker_breaks_off_committed_assault_but_draw_does_not(self):
        for seed, winner in ((7, 'east'), (0, None)):
            with self.subTest(seed=seed):
                sim = Simulation(crossing(seed=seed))
                sim.step()
                self.assertEqual(events(sim, 'battle')[0]['winner'], winner)
                self.assertEqual(len(events(sim, 'unit_routed')), int(bool(winner)))
                self.assertEqual(sim.units.forms['west_guard'].node, 'западный пост')
                self.assertEqual(bool(sim.units.battles.assaults), winner is None)
                self.assertFalse(sim.units.retreats.active)
                self.assert_resume(sim, 1)
                self.assertEqual(bool(events(sim, 'battle')), winner is None)

    def test_capture_truce_and_peace_count_each_survivor_once(self):
        sim = Simulation(scenario('valley_retreat'))
        self.assert_resume(sim, 3)
        self.assertEqual(sim.summary()['prisoners'], {WAR: {'долина': SURVIVORS}})
        capture, = events(sim, 'unit_captured')
        self.assertEqual((capture['people'], capture['reason']), (14, 'encirclement'))
        self.assertEqual(sim.units.forms['стража'].branch_limits, {'пехота': 12, 'стрелки': 8})
        self.assertFalse(sim.units.forms['стража'].troops)
        self.assertEqual(sim.units.units['стража'].readiness, 0)
        personnel = sim.summary()['personnel']['долина']
        self.assertEqual(personnel['branches']['стрелки'], dict(headcount=0, casualties=2,
                                                               desertions=0, recruited=0, captured=6))
        self.assertEqual(personnel['troops']['копейщики']['captured'], 8)
        self.assertEqual(sim.units.units['стража'].reserve, 5)
        self.assert_resume(sim, 2)
        self.assertEqual(sim.wars.states[WAR].status, 'truce')
        self.assertEqual(sim.units.units['стража'].reserve, 5)
        self.assertEqual(sim.summary()['prisoners'][WAR]['долина'], SURVIVORS)
        self.assert_resume(sim, 1)
        released, = events(sim, 'prisoners_released')
        self.assertEqual((released['reserves'], released['demobilized']), ({'ополчение': 8}, 6))
        self.assertFalse(sim.summary()['prisoners'])
        self.assert_resume(sim, 2)
        self.assertEqual(sim.council.resources['долина'], {'ополчение': 8})
        self.assertTrue(sim.council.balance_ok())
        totals = sim.summary()['wars'][WAR]['totals']
        self.assertEqual(totals['captured'], totals['released'])
        self.assertEqual(totals['captured']['долина'], 14)
        self.assertEqual(totals['troop_losses']['долина'], 6)
        self.assertEqual(sim.units.forms['стража'].troops, {})

    def test_reserve_arriving_on_deadline_prevents_capture_even_with_surrender_order(self):
        for voluntary in (False, True):
            data = scenario('valley_retreat')
            data['unit_orders'].append(relieve(3))
            if voluntary:
                data['unit_orders'].append(valley_surrender(3))
            sim = Simulation(data)
            self.assert_resume(sim, 3)
            self.assertFalse(sim.summary()['prisoners'])
            self.assertTrue(events(sim, 'withdrawal_open'))
            if voluntary:
                order, = [e for e in events(sim, 'unit_order') if e['action'] == 'surrender_unit']
                self.assertFalse(order['applied'])
            self.assert_resume(sim, 2)
            self.assertEqual(sim.units.forms['стража'].node, 'развилка')
            self.assertEqual(sim.units.forms['стража'].troops, SURVIVORS)

    def test_separate_peace_releases_only_prisoners_of_that_war(self):
        data = scenario('valley_retreat')
        data['actors']['берег'] = deepcopy(data['actors']['кряж'])
        data['wars']['стан'] = field_war('долина', 'берег', limit=1)['river']
        data['formations']['отряд'] = dict(data['formations']['полк'], owner='берег', node='развилка',
                                           troops={'копейщики': 100})
        data['units']['отряд'] = deepcopy(data['units']['полк'])
        data['unit_orders'].append(dict(turn=1, authority='берег', unit='отряд', action='attack',
                                        target='стан', opponent='долина'))
        data['war_events'].append(dict(turn=4, war='стан', status='peace', cause='договор'))
        sim = Simulation(data)
        self.assert_resume(sim, 3)
        self.assertEqual(sim.summary()['prisoners'],
                         {WAR: {'долина': SURVIVORS}, 'стан': {'долина': {'копейщики': 6}}})
        self.assertEqual(sim.inspect('берег', False)['prisoners'], {'стан': {'held': 6}})
        self.assert_resume(sim, 1)
        self.assertEqual(sim.summary()['prisoners'], {WAR: {'долина': SURVIVORS}})
        self.assertEqual(sim.council.resources['долина']['ополчение'], 6)
        self.assert_resume(sim, 2)
        self.assertFalse(sim.summary()['prisoners'])
        self.assertEqual(sim.council.resources['долина']['ополчение'], 14)

    def test_movement_checks_closures_and_a_reopened_road_each_turn(self):
        data = crossing()
        data['edges']['восточная дорога']['cost'] = 2
        sim = Simulation(data)
        self.assert_resume(sim, 2)
        self.assertEqual(sim.units.units['east_guard'].progress, 1)
        sim.add_events({'events': [close(3), close(4, opened=True)]})
        self.assert_resume(sim, 1)
        self.assertIsNone(sim.units.units['east_guard'].target)
        self.assertEqual(events(sim, 'unit_encircled')[0]['blocked_turns'], 1)
        self.assert_resume(sim, 1)
        self.assertEqual(sim.units.units['east_guard'].progress, 1)
        self.assertEqual(sim.units.retreats.active['east_guard'].blocked_turns, 0)
        self.assert_resume(sim, 1)
        self.assertEqual(sim.units.forms['east_guard'].node, 'восточный лагерь')

    def test_hostile_arrival_closes_exit_regardless_of_column_names(self):
        for patrol in ('advance', 'patrol'):
            with self.subTest(patrol=patrol):
                data = crossing()
                data['nodes'].append('обход')
                data['edges']['тропа'] = dict(nodes=['обход', 'восточный лагерь'], cost=1)
                data['routes']['долина']['edges'].append('тропа')
                data['formations'][patrol] = dict(data['formations']['west_guard'], node='обход')
                data['units'][patrol] = deepcopy(data['units']['west_guard'])
                data['unit_orders'].append(dict(turn=2, authority='west', unit=patrol,
                                                action='move', target='восточный лагерь'))
                sim = Simulation(data)
                self.assert_resume(sim, 2)
                self.assertEqual(sim.units.forms[patrol].node, 'восточный лагерь')
                self.assertEqual(sim.units.forms['east_guard'].node, 'переправа')
                self.assertEqual(sim.units.retreats.active['east_guard'].blocked_turns, 1)
                self.assert_resume(sim, 1)
                self.assertEqual(events(sim, 'unit_captured')[0]['people'], 16)

    def test_ceasefire_or_departure_prevents_capture_before_deadline(self):
        for reason in ('ceasefire', 'relief'):
            with self.subTest(reason=reason):
                data = crossing()
                data['events'] = [close()]
                if reason == 'ceasefire':
                    data['war_events'] = [change(2, 'truce', duration=1)]
                else:
                    data['unit_orders'].append(dict(turn=2, authority='west', unit='west_guard',
                                                    action='retreat', target='западный пост'))
                sim = Simulation(data)
                self.assert_resume(sim, 2)
                self.assertEqual(events(sim, 'withdrawal_ended')[0]['reason'], reason)
                self.assert_resume(sim, 2)
                self.assertFalse(sim.units.retreats.active)
                self.assertFalse(sim.summary()['prisoners'])
                self.assertEqual(sim.units.forms['east_guard'].troops, {'standard': 16})

    def test_no_outlet_through_the_attackers_enemy_patrol_or_inaccessible_road(self):
        for cause in ('blocked', 'enemy', 'unauthorized', 'no route', 'scale', 'stationary'):
            with self.subTest(cause=cause):
                data = crossing(limit=1)
                if cause == 'blocked':
                    data['events'] = [close()]
                elif cause == 'enemy':
                    data['formations']['patrol'] = dict(data['formations']['west_guard'], node='восточный лагерь')
                    data['units']['patrol'] = deepcopy(data['units']['west_guard'])
                elif cause == 'unauthorized':
                    data['wallets']['west'] = 0
                    data['routes']['долина']['authorized'] = ['west']
                elif cause == 'no route':
                    data['units']['east_guard']['routes'] = []
                elif cause == 'stationary':
                    data['units']['east_guard']['speed'] = 0
                else:
                    data['scale_events'] = [dict(turn=1, node='восточный лагерь', scale='pf2e')]
                sim = Simulation(data)
                sim.step()
                self.assertEqual(events(sim, 'unit_captured')[0]['people'], 16)
                self.assert_resume(sim, 1)

    def test_detailed_scene_pauses_capture_and_road_reopens_in_time(self):
        data = crossing()
        data['scale_events'] = [dict(turn=2, node='переправа', scale='pf2e'),
                                dict(turn=4, node='переправа', scale='regional')]
        data['events'] = [close(), close(4, opened=True)]
        sim = Simulation(data)
        self.assert_resume(sim, 3)
        self.assertEqual(sim.units.retreats.active['east_guard'].blocked_turns, 1)
        self.assert_resume(sim, 1)
        self.assertEqual(sim.units.forms['east_guard'].node, 'восточный лагерь')

    def test_detailed_scene_on_either_end_of_a_long_road_preserves_progress(self):
        for node in ('переправа', 'восточный лагерь'):
            with self.subTest(node=node):
                data = crossing()
                data['edges']['восточная дорога']['cost'] = 3
                data['scale_events'] = [dict(turn=3, node=node, scale='pf2e'),
                                        dict(turn=4, node=node, scale='regional')]
                sim = Simulation(data)
                self.assert_resume(sim, 3)
                self.assertEqual(sim.units.units['east_guard'].progress, 1)
                self.assertEqual(sim.units.units['east_guard'].target, 'восточный лагерь')
                self.assert_resume(sim, 2)
                self.assertEqual(sim.units.forms['east_guard'].node, 'восточный лагерь')

    def test_emergency_retreat_still_needs_a_short_road_and_supply_crisis_permission(self):
        for allowed, cost in ((False, 1), (True, 1), (True, 2)):
            with self.subTest(allowed=allowed, cost=cost):
                data = crossing()
                data['units']['east_guard']['reserve'] = 0
                data['edges']['восточная дорога']['cost'] = cost
                data['supply_crises'] = {'гарнизон': dict(decision_after=1,
                                                         withdraw_to=['восточный лагерь'] if allowed else [])}
                sim = Simulation(data)
                self.assert_resume(sim, 2)
                escaped = allowed and cost == 1
                self.assertEqual(bool(events(sim, 'unit_emergency_retreat')), escaped)
                self.assertEqual(bool(sim.summary()['prisoners']), not escaped)
                self.assertEqual(sim.units.units['east_guard'].reserve, 0)

    def test_casualties_desertions_and_captures_do_not_overlap(self):
        data = crossing()
        data['units']['east_guard']['reserve'] = 1
        data['events'] = [close()]
        data['supply_crises'] = {'гарнизон': dict(decision_after=1, desertion_after=1, desertion_combat=0.5)}
        sim = Simulation(data)
        self.assert_resume(sim, 2)
        people = sim.summary()['personnel']['east']['branches']['standard']
        self.assertEqual(people, dict(headcount=0, casualties=4, desertions=5, recruited=0, captured=11))
        self.assertEqual(sim.summary()['prisoners']['river']['east'], {'standard': 11})
        self.assert_resume(sim, 2)

    def test_defeat_cancels_a_pending_recruitment_without_spending_people_or_equipment(self):
        data = scenario('valley_retreat')
        data['troop_types']['копейщики']['training_turns'] = 3
        data['actors']['долина']['resources']['ополчение'] = 4
        data['formations']['стража']['branch_limits'] = {'пехота': 16, 'стрелки': 8}
        data['stores'] = {'кладовая': dict(node='луг', owner='долина', grain=4, resource='снаряжение')}
        data['reinforcement_sites'] = {'луг': {'troops': {'копейщики': dict(actor='долина', store='кладовая',
                                                                             cost=1, amount=4)}}}
        data['unit_orders'][0]['turn'] = 2
        data['unit_orders'].append(dict(turn=1, authority='долина', unit='стража',
                                        action='reinforce', target='луг', troop='копейщики'))
        sim = Simulation(data)
        sim.step()
        self.assertIn('стража', sim.units.reinforcement_transfers)
        self.assert_resume(sim, 1)
        self.assertFalse(sim.units.reinforcement_transfers)
        self.assertEqual(events(sim, 'unit_reinforcement_cancelled')[0]['reason'], 'retreat')
        self.assert_resume(sim, 2)
        self.assertEqual(sim.stores['кладовая'].grain, 4)
        self.assertEqual(sim.council.resources['долина']['ополчение'], 4)

    def test_crossing_and_local_combat_are_distinct_from_control_disputes(self):
        data = scenario('formations_at_crossing')
        data['wars'] = field_war('workshop', 'academy')
        sim = Simulation(data)
        sim.step()
        routed, = events(sim, 'unit_routed')
        self.assertFalse(routed['withdrawal'])
        self.assertEqual((routed['subject'], routed['readiness']), ('academy_watch', 1.1))
        reports = {e['unit']: e['readiness'] for e in events(sim, 'contact_report')}
        self.assertEqual(reports['academy_watch'], routed['readiness'])
        self.assertFalse(sim.units.retreats.active)
        self.assert_resume(sim, 1)
        self.assertEqual(sim.units.forms['academy_watch'].node, 'А')
        data['unit_orders'] = []
        data['formations']['guild_watch']['node'] = 'А'
        for metric in ('combat', 'control'):
            data['contacts'] = [dict(turn=1, node='А', objective='переход', metric=metric,
                                     sides={'academy': ['academy_watch'], 'workshop': ['guild_watch']})]
            sim = Simulation(data)
            sim.step()
            self.assertEqual(bool(sim.units.retreats.active), metric == 'combat')
            self.assert_resume(sim, 2)
            self.assertEqual(sim.units.forms['academy_watch'].node, 'Б' if metric == 'combat' else 'А')

    def test_withdrawing_guard_leaves_post_and_cannot_start_another_attack(self):
        data = crossing()
        data['posts'] = {'пост': dict(owner='east', node='переправа', roster=['east_guard'])}
        data['unit_orders'].append(dict(turn=2, authority='east', unit='east_guard',
                                        action='attack', target='переправа', opponent='west'))
        sim = Simulation(data)
        sim.step()
        self.assertIsNone(sim.contacts.holders['пост'])
        self.assert_resume(sim, 1)
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertEqual(sim.units.forms['east_guard'].node, 'восточный лагерь')
        self.assertFalse(events(sim, 'battle'))

    def test_after_surrender_another_guard_can_take_the_vacant_post(self):
        data = pocket()
        data['formations']['смена'] = deepcopy(data['formations']['upper_guard'])
        data['units']['смена'] = deepcopy(data['units']['upper_guard'])
        data['posts'] = {'пост': dict(owner='garrison', node='верхняя слобода', roster=['upper_guard', 'смена'])}
        data['actors']['garrison']['actions'] = [dict(id='rotation', kind='rotate', resource='пост',
                                                      amount=1, cost={}, starts=3, period=1)]
        data['unit_orders'].append(dict(turn=2, authority='garrison', unit='upper_guard',
                                        target='верхняя слобода', action='surrender_unit', opponent='wardens'))
        sim = Simulation(data)
        self.assert_resume(sim, 2)
        self.assertIsNone(sim.contacts.holders['пост'])
        self.assert_resume(sim, 1)
        self.assertEqual(sim.contacts.holders['пост'], 'смена')
        self.assert_resume(sim, 1)

    def test_settlement_wounded_are_not_also_taken_prisoner(self):
        data = scenario('settlement_aftermath')
        data['wars'] = field_war('совет', 'союз', limit=1)
        data['events'] = [dict(close(), edge='дорога на перевал')]
        data['war_events'] = [change(2, 'peace')]
        sim = Simulation(data)
        sim.step()
        losses = sim.summary()['wars']['river']['totals']['troop_losses']['совет']
        self.assertEqual(sum(e['people'] for e in events(sim, 'unit_captured')), 18 - losses)
        self.assertEqual(events(sim, 'settlement_aftermath')[0]['wounded'], {'стражники': losses // 2})
        self.assert_resume(sim, 2)
        self.assertEqual(sim.council.resources['совет']['крестьяне'], 18 - losses + losses // 2)
        self.assertTrue(sim.council.balance_ok())

    def test_routed_guard_does_not_staff_a_fort_even_when_its_owner_retains_control(self):
        data = scenario('harbor_settlement')
        data['wars'] = field_war('совет', 'союз', limit=3, loss=0.2)
        data['formations']['дозор'].update(node='гавань', troops={'стражники': 60})
        data['unit_orders'] = []
        data['contacts'] = [dict(turn=1, node='гавань', objective='площадь', metric='combat',
                                 sides={'совет': ['гарнизон'], 'союз': ['дозор']})]
        sim = Simulation(data)
        self.assert_resume(sim, 2)
        self.assertEqual(sim.units.node_holder('гавань'), 'совет')
        self.assertEqual(sim.units.forms['гарнизон'].troops, {'стражники': 7})
        self.assertEqual(sim.units.units['гарнизон'].readiness, 0.5)
        self.assertEqual(sim.fortifications.condition('гавань')['defense'], 0)
        self.assertEqual(events(sim, 'garrison_morale')[0]['garrison'], 0)
        self.assert_resume(sim, 1)
        self.assertEqual(events(sim, 'unit_captured')[0]['people'], 7)

    def test_surrender_of_an_isolated_unit_is_cancelled_if_help_arrives(self):
        for lift in (True, False):
            data = pocket()
            if lift:
                data['unit_orders'][-1]['turn'] = 2
            data['unit_orders'].append(dict(turn=2, authority='garrison', unit='upper_guard',
                                            target='верхняя слобода', action='surrender_unit',
                                            opponent='wardens', when={'encircled': True}))
            sim = Simulation(data)
            self.assert_resume(sim, 2)
            self.assertEqual(bool(sim.summary()['prisoners']), not lift)
            self.assertEqual(sim.units.forms['lower_guard'].troops, {'standard': 20})
            self.assertFalse(sim.contacts.claims)
            if not lift:
                self.assertEqual(events(sim, 'unit_captured')[0]['reason'], 'surrender')
                self.assertTrue(events(sim, 'pocket_ended'))
            self.assert_resume(sim, 3)
            self.assertFalse(sim.summary()['pockets'])

    def test_pocket_surrenders_share_one_check_and_remaining_guards_can_hold(self):
        for together in (False, True):
            data = pocket()
            data['formations']['смена'] = deepcopy(data['formations']['upper_guard'])
            data['units']['смена'] = deepcopy(data['units']['upper_guard'])
            for key in (['upper_guard', 'lower_guard'] if together else ['upper_guard']):
                data['unit_orders'].append(dict(turn=2, authority='garrison', unit=key,
                                                target=data['formations'][key]['node'],
                                                action='surrender_unit', opponent='wardens'))
            sim = Simulation(data)
            self.assert_resume(sim, 2)
            self.assertEqual(sim.summary()['prisoners']['river']['garrison']['standard'], 40 if together else 20)
            if not together:
                self.assertEqual(sim.summary()['pockets'][0]['units'], ['lower_guard', 'смена'])
            self.assert_resume(sim, 2)
            self.assertFalse(sim.summary()['pockets'])
            self.assertEqual(sim.units.forms['смена'].troops, {'standard': 20})

    def test_rules_orders_and_malformed_fields_are_checked(self):
        for bad in (False, None, [], {}, {'capture_after': -1}, {'capture_after': True},
                    {'capture_after': 1.5}, {'capture_after': 0}, {'capture_after': 1, 'extra': True},
                    {'capture_after': 1, 'readiness_loss': -1}, {'capture_after': 1, 'readiness_loss': 0.12}):
            data = crossing()
            data['wars']['river']['retreat'] = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'retreat'):
                Simulation(data)
        for extra in (dict(when={'encircled': False}), dict(opponent='долина'),
                      dict(authority='кряж'), dict(target='нет узла'), dict(action='attack')):
            data = scenario('valley_retreat')
            data['unit_orders'].append(dict(valley_surrender(), **extra))
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                Simulation(data)
        data = scenario('valley_retreat')
        del data['wars'][WAR]['retreat']
        data['unit_orders'].append(valley_surrender())
        with self.assertRaisesRegex(ValueError, 'retreat'):
            Simulation(data)

    def test_departure_and_arrival_require_matching_journal_entries(self):
        data = crossing()
        data['posts'] = {'пост': dict(owner='east', node='переправа', roster=['east_guard'])}
        sim = Simulation(data)
        sim.run(2)
        for missing in ('battle_report', 'post_vacated', 'unit_move'):
            saved = sim.save()
            saved.pop('checksum')
            for row in saved['journal']:
                row['entries'] = [e for e in row['entries'] if e['kind'] != missing]
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                Simulation.restore(checkpoint(saved))

    def test_rehashed_checkpoint_cannot_change_encirclement_captors_or_released_people(self):
        for field, turn in [('since', 1), ('approaches', 1), ('counter', 2), ('prisoners', 3),
                            ('captor', 3), ('order', 3), ('reserves', 6), ('missing_release', 6)]:
            with self.subTest(field=field):
                sim = Simulation(scenario('valley_retreat'))
                sim.run(turn)
                saved = sim.save()
                saved.pop('checksum')
                row = saved['journal'][-1]
                for state in (saved['state'], row['state']):
                    if field in ('since', 'approaches'):
                        state['units']['withdrawals']['стража'][field] = 0 if field == 'since' else []
                    if field == 'prisoners':
                        state['units']['prisoners'][WAR]['долина']['лучники'] += 1
                for event in row['entries']:
                    if event['kind'] == 'unit_encircled' and field == 'counter':
                        event['blocked_turns'] = 1
                    if event['kind'] == 'unit_captured' and field == 'captor':
                        event['captor'] = 'долина'
                    if event['kind'] == 'unit_captured' and field == 'order':
                        event['reason'] = 'surrender'
                    if event['kind'] == 'prisoners_released' and field == 'reserves':
                        event['reserves'] = {'ополчение': 14}
                if field == 'missing_release':
                    row['entries'] = [e for e in row['entries'] if e['kind'] != 'prisoners_released']
                with self.assertRaises(ValueError):
                    Simulation.restore(checkpoint(saved))


if __name__ == '__main__':
    unittest.main()
