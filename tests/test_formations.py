import json
import unittest

from tests.support import scenario
from turns import Simulation


class FormationsTest(unittest.TestCase):
    def test_mobile_formations_meet_on_edge_and_only_winner_continues(self):
        sim = Simulation(scenario('formations_at_crossing'))
        sim.run(1)
        contact = next(e for e in sim.current if e['kind'] == 'contact')
        self.assertEqual(contact['rolls'], {'academy': 2, 'workshop': 5})
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'А')
        self.assertEqual(sim.units.units['guild_watch'].progress, 1)
        restored = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        restored.run(1)
        self.assertEqual(sim.save(), restored.save())
        self.assertEqual(restored.contacts.formations['guild_watch'].node, 'А')
        self.assertTrue(restored.balance_ok())

    def test_local_retreat_resumes_both_on_the_road_and_at_a_waypoint(self):
        data = scenario('local_march')
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.forms['дозор'].node, 'передовой пост')
        self.assertEqual(sim.units.units['дозор'].progress, 1)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertEqual(sim.units.forms['дозор'].node, 'брод')
        self.assertIsNone(sim.units.units['дозор'].target)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(2)
        self.assertEqual(sim.units.forms['дозор'].node, 'тыловой лагерь')
        self.assertEqual(sim.units.units['дозор'].reserve, 0)
        self.assertFalse(sim.units.marches)
        self.assertTrue(sim.balance_ok())
        replay = Simulation(data)
        replay.run(4)
        self.assertEqual(sim.save(), replay.save())

    def test_local_retreat_stops_when_the_next_road_is_closed(self):
        sim = Simulation(scenario('local_march'))
        sim.run(2)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.add_events({'events': [
            dict(turn=3, edge='к заставе', open=False, notify={}),
            dict(turn=4, edge='к заставе', open=True, notify={}),
        ]})
        sim.run(1)
        self.assertTrue(any(row['kind'] == 'unit_blocked' for row in sim.current))
        self.assertFalse(sim.units.marches)
        sim.run(1)
        self.assertEqual(sim.units.forms['дозор'].node, 'брод')
        self.assertTrue(sim.balance_ok())

    def test_local_march_rejects_cross_region_and_nonadjacent_waypoints(self):
        data = scenario('local_march')
        data['map']['places']['тыловой лагерь']['region'] = 'другой район'
        with self.assertRaisesRegex(ValueError, 'смежных узлов одного региона'):
            Simulation(data)
        data = scenario('local_march')
        data['unit_orders'][0]['via'] = ['застава']
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.forms['дозор'].node, 'передовой пост')
        self.assertFalse(next(row for row in sim.current if row['kind'] == 'unit_order')['applied'])

    def test_added_local_march_can_be_stopped_at_a_waypoint(self):
        data = scenario('local_march')
        march = data.pop('unit_orders')[0]
        march['action'] = 'move'
        sim = Simulation(data)
        sim.add_events({'unit_orders': [march]})
        sim.run(2)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.add_events({'unit_orders': [dict(turn=3, authority='совет', unit='дозор', action='stop')]})
        sim.run(2)
        self.assertEqual(sim.units.forms['дозор'].node, 'брод')
        self.assertFalse(sim.units.marches)
        self.assertTrue(sim.balance_ok())

    def test_committed_assault_retries_after_defeat_and_replays(self):
        data = scenario('node_battle')
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.contacts.claims['переправа']['военный контроль'], 'east')
        self.assertEqual(sim.units.forms['west_guard'].node, 'западный пост')
        self.assertEqual(sim.units.forms['west_guard'].combat, 1.6)
        self.assertEqual(sim.units.units['west_guard'].readiness, 1.6)
        self.assertFalse(any(row.get('kind') == 'battle_report' for row in sim.strategy.evidence('west')))
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertEqual(sim.contacts.claims['переправа']['военный контроль'], 'west')
        self.assertEqual(sim.units.forms['west_guard'].node, 'переправа')
        self.assertEqual(sim.units.units['east_guard'].readiness, 1.5)
        self.assertEqual(sim.units.forms['west_guard'].combat, 1.4)
        battle = next(row for row in sim.current if row['kind'] == 'battle')
        self.assertEqual(battle['combat_losses'], {'west_guard': 0.2, 'east_guard': 0.3})
        self.assertFalse(sim.units.battles.assaults)
        report, = sim.strategy.evidence('west')
        self.assertEqual((report['turn'], report['observed'], report['winner']), (2, 1, 'east'))
        self.assertEqual((report['combat_lost'], report['combat'], report['readiness']), (0.4, 1.6, 1.6))
        self.assertFalse(sim.strategy.evidence('observer'))
        self.assertTrue(sim.balance_ok())
        replay = Simulation(data)
        replay.run(2)
        self.assertEqual(sim.save(), replay.save())

    def test_uncommitted_assault_ends_after_defeat(self):
        data = scenario('node_battle')
        del data['unit_orders'][0]['committed']
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.contacts.claims['переправа']['военный контроль'], 'east')
        self.assertFalse(any(row['kind'] == 'battle' for row in sim.current))
        self.assertFalse(sim.units.battles.assaults)

    def test_supply_rest_recovers_readiness_but_not_combat_losses(self):
        data = scenario('node_battle')
        data['formations']['west_guard']['combat'] = 3
        data['units']['west_guard']['readiness'] = 1
        data['unit_orders'][0]['committed'] = False
        data['wallets']['west'] = 0
        data['depots']['западное снабжение'] = dict(
            owner='west', node='западный пост', profile='гарнизон', stock=2)
        data['unit_orders'].extend(dict(turn=turn, authority='west', unit='west_guard', action='rest')
                                   for turn in (2, 3))
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.forms['west_guard'].combat, 2.7)
        self.assertEqual(sim.units.units['west_guard'].readiness, 1)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(2)
        self.assertEqual(sim.units.forms['west_guard'].combat, 2.7)
        self.assertEqual(sim.units.units['west_guard'].readiness, 2.7)
        self.assertTrue(sim.balance_ok())

    def test_committed_assault_blocks_retreat_until_cancelled(self):
        data = scenario('node_battle')
        data['seed'] = 5
        data['formations']['west_guard']['combat'] = 0.2
        data['units']['west_guard']['readiness'] = 0.2
        sim = Simulation(data)
        sim.add_events({'unit_orders': [
            dict(turn=2, authority='west', unit='west_guard', action='retreat', target='переправа'),
        ]})
        sim.run(2)
        self.assertFalse(next(row for row in sim.current if row['kind'] == 'unit_order')['applied'])
        self.assertEqual(sim.units.units['west_guard'].readiness, 0)
        self.assertFalse(sim.units.battles.assaults)

        cancelled = Simulation(data)
        cancelled.run(1)
        cancelled.add_events({'unit_orders': [dict(turn=2, authority='west', unit='west_guard', action='stop')]})
        cancelled.run(1)
        self.assertEqual(cancelled.units.units['west_guard'].readiness, 0.1)
        self.assertFalse(cancelled.units.battles.assaults)
        self.assertFalse(any(row['kind'] == 'battle' for row in cancelled.current))

    def test_committed_assault_waits_for_closed_road_to_reopen(self):
        sim = Simulation(scenario('node_battle'))
        sim.add_events({'events': [
            dict(turn=2, edge='западная дорога', open=False, notify={}),
            dict(turn=3, edge='западная дорога', open=True, notify={}),
        ]})
        sim.run(2)
        self.assertIn('west_guard', sim.units.battles.assaults)
        self.assertFalse(any(row['kind'] == 'battle' for row in sim.current))
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertEqual(sim.units.forms['west_guard'].node, 'переправа')
        self.assertFalse(sim.units.battles.assaults)

    def test_withdrawal_allows_capture_without_a_battle(self):
        data = scenario('node_battle')
        data['unit_orders'][1].update(action='retreat', target='восточный лагерь')
        sim = Simulation(data)
        sim.run(1)
        battle = next(row for row in sim.current if row['kind'] == 'battle')
        self.assertEqual(battle['rolls'], {})
        self.assertEqual(battle['combat_losses'], {})
        self.assertEqual(battle['winner'], 'west')
        self.assertEqual(sim.units.forms['east_guard'].node, 'восточный лагерь')
        self.assertEqual(sim.units.units['east_guard'].readiness, 2)

    def test_draw_causes_losses_on_both_sides_without_changing_control(self):
        data = scenario('node_battle')
        data['seed'] = 0
        sim = Simulation(data)
        sim.run(1)
        battle = next(row for row in sim.current if row['kind'] == 'battle')
        self.assertIsNone(battle['winner'])
        self.assertEqual(battle['combat_losses'], {'west_guard': 0.3, 'east_guard': 0.3})
        self.assertNotIn('переправа', sim.contacts.claims)
        self.assertIn('west_guard', sim.units.battles.assaults)

    def test_split_merge_preserves_strength_reserve_and_combined_supply(self):
        data = scenario('formations_at_crossing')
        data['unit_orders'] = [
            dict(turn=1, authority='academy', unit='academy_watch', action='split', target='reserve',
                 share=dict(control=1, combat=1, reserve=4, capacity=4, readiness=1, upkeep=1)),
            dict(turn=2, authority='academy', unit='academy_watch', action='merge', target='reserve'),
        ]
        sim = Simulation(data)
        sim.contacts.losses = {'А': {'пост': {'academy_watch': 1}}}
        sim.run(1)
        self.assertEqual(sum(f.combat for f in sim.contacts.formations.values() if f.owner == 'academy'), 2)
        self.assertEqual(sum(sim.units.units[k].reserve for k in ('academy_watch', 'reserve')), 6)
        self.assertEqual(sim.contacts.losses['А']['пост'], {'academy_watch': 1})
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertNotIn('reserve', sim.units.units)
        self.assertEqual(sim.units.units['academy_watch'].reserve, 4)
        self.assertEqual(sim.units.units['academy_watch'].upkeep, 2)
        self.assertEqual(sim.contacts.losses['А']['пост'], {'academy_watch': 1})
        self.assertTrue(sim.balance_ok())

    def test_retreat_requires_permitted_edge_and_stationary_unit_cannot_march(self):
        data = scenario('formations_at_crossing')
        data['unit_orders'][0]['action'] = 'retreat'
        data['routes']['округ']['authorized'] = ['workshop']
        data['units']['guild_watch']['speed'] = 0
        sim = Simulation(data)
        sim.run(1)
        self.assertTrue(all(not row['applied'] for row in sim.current if row['kind'] == 'unit_order'))
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'А')
        self.assertEqual(sim.contacts.formations['guild_watch'].node, 'Б')
        self.assertFalse(any(row['kind'] == 'contact' for row in sim.current))

    def test_autonomous_deployment_uses_known_route_then_checks_actual_access(self):
        data = scenario('formations_at_crossing')
        data['unit_orders'] = []
        data['actors']['academy']['goals'] = []
        data['actors']['academy']['actions'] = [
            dict(id='reposition', kind='deploy', resource='academy_watch', target='Б',
                 amount=1, cost={}, period=1),
        ]
        data['events'] = [{'turn': 1, 'edge': 'переправа', 'open': False},
                          {'turn': 2, 'edge': 'переправа', 'open': True}]
        sim = Simulation(data)
        sim.run(1)
        self.assertTrue(any(row['kind'] == 'actor_deploy' and not row['applied'] for row in sim.current))
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'А')
        sim.run(2)
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'Б')

    def test_three_sided_contact_goes_to_gm_without_random_draw(self):
        data = scenario('local_dispute')
        data['actors']['third'] = {'provenance':'example', 'resources':{}, 'goals':[], 'actions':[]}
        data['formations']['third_unit'] = {**data['formations']['academy_watch'], 'owner':'third'}
        data['contacts'][0]['sides']['third'] = ['third_unit']
        sim = Simulation(data)
        initial = sim.contacts.rng.getstate()
        sim.run(1)
        self.assertEqual(initial, sim.contacts.rng.getstate())
        self.assertEqual(len(sim.summary()['gm_requests']), 1)

    def test_isolated_formation_loses_readiness_on_review_after_reload(self):
        data = scenario('formations_at_crossing')
        data['units']['academy_watch'].update(reserve=0, review_after=2)
        data['unit_orders'] = []
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.units['academy_watch'].readiness, 2)
        self.assertEqual(sim.units.units['academy_watch'].missed_streak, 1)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertEqual(sim.units.units['academy_watch'].readiness, 1)
        self.assertEqual(sim.units.forms['academy_watch'].combat, 2)
        self.assertEqual(sim.units.units['academy_watch'].missed_streak, 2)
        self.assertTrue(sim.balance_ok())

    def test_occupied_node_blocks_peaceful_entry_without_fortifications(self):
        data = scenario('node_battle')
        data['formations']['east_reserve'] = {
            **data['formations']['east_guard'], 'node': 'восточный лагерь'}
        data['units']['east_reserve'] = dict(data['units']['east_guard'])
        data['unit_orders'].append(
            dict(turn=3, authority='east', unit='east_reserve', action='move', target='переправа'))
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.contacts.claims['переправа']['военный контроль'], 'west')
        sim = Simulation.restore(sim.save())
        sim.step()
        order, = [row for row in sim.current if row['kind'] == 'unit_order']
        self.assertFalse(order['applied'])
        self.assertTrue(any(row['kind'] == 'unit_blocked' and row['subject'] == 'east_reserve'
                            for row in sim.current))
        self.assertEqual(sim.units.forms['east_reserve'].node, 'восточный лагерь')
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
        replay = Simulation(data)
        replay.run(3)
        self.assertEqual(sim.save(), replay.save())

    def test_march_allows_peaceful_third_party_node_like_move(self):
        data = scenario('fort_siege')
        data['unit_orders'].append(
            dict(turn=4, authority='garrison', unit='fort_guard', action='march', target='тракт'))
        sim = Simulation(data)
        for _ in range(4):
            sim = Simulation.restore(sim.save())
            sim.step()
        self.assertEqual(sim.units.forms['fort_guard'].node, 'тракт')
        self.assertFalse(sim.units.marches)
        self.assertTrue(sim.balance_ok())
        replay = Simulation(data)
        replay.run(4)
        self.assertEqual(sim.save(), replay.save())

    def test_move_stops_in_transit_when_target_falls_under_occupation(self):
        data = scenario('army_march')
        data['seed'] = 0
        data['unit_orders'] = [dict(turn=1, authority='west', unit='полк', action='move', target='развилка')]
        data['edges']['лесная дорога']['cost'] = 9
        data['formations']['east_scout'] = {
            **data['formations']['охрана'], 'node': 'развилка',
            'troops': {'профессионалы': 500}, 'branch_limits': {'пехота': 500}, 'combat': 5}
        data['units']['east_scout'] = {**data['units']['охрана'], 'readiness': 5}
        data['formations']['west_scout'] = {
            **data['formations']['охрана'], 'owner': 'west', 'node': 'развилка',
            'troops': {'профессионалы': 20}, 'branch_limits': {'пехота': 20}, 'combat': 0.2}
        data['units']['west_scout'] = {**data['units']['охрана'], 'readiness': 0.2}
        data['contacts'] = [dict(turn=2, node='развилка', objective='военный контроль', metric='combat',
                                 sides={'east': ['east_scout'], 'west': ['west_scout']})]
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.contacts.claims['развилка']['военный контроль'], 'east')
        self.assertEqual(sim.units.units['полк'].progress, 4)
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertEqual(sim.units.forms['полк'].node, 'лагерь')
        self.assertIsNone(sim.units.units['полк'].target)
        self.assertTrue(any(row['kind'] == 'unit_blocked' and row['subject'] == 'полк'
                            for row in sim.current))
        self.assertTrue(sim.balance_ok())
