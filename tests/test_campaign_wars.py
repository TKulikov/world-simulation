"""Этап 2: цели войны, разведка, согласованные приказы, союзники и встроенная кампания."""

from copy import deepcopy
import json
import unittest

from tests.support import scenario, stage
from tests.test_wars import crossing_map, events, pair
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.forces.battles import OCCUPATION
from world_simulation.forces.records import UnitOrder
from world_simulation.strategy.campaign import CampaignAgent
from world_simulation.strategy.providers import MockAgent, configure_strategy
from world_simulation.strategy.replay import ReplayAgent


def war_entry(left='west', right='east', initial='war', **extra):
    return {**pair(left, right, initial), 'river': {'parties': [left, right], 'initial': initial, **extra}}


def act_stage(name, turn, args=None):
    return {'steps': [stage(name, 'action', {'action': name}, turn)] if args is None else
            [stage(name, name, args, turn)]}


class WarGoalTests(unittest.TestCase):
    def test_hold_loss_truce_peace_rewar_and_visibility(self):
        data = scenario('node_battle')
        data['map'] = crossing_map('west')
        data['formations']['west_guard']['node'] = 'переправа'
        data['formations']['east_guard']['node'] = 'восточный лагерь'
        data['unit_orders'] = []
        data['wars'] = war_entry(goals={
            'hold_crossing': {'side': 'west', 'node': 'переправа', 'state': 'control', 'hold': 2},
            'open_route': {'side': 'west', 'route': 'долина', 'state': 'open'},
        })
        data['scale_events'] = [dict(turn=1, node='переправа', scale='pf2e')]
        data['contacts'] = [dict(turn=turn, node='переправа', objective=OCCUPATION, metric='control',
                                 sides={'west': ['west_guard'], 'east': ['east_guard']})
                            for turn in (1, 3)]
        data['scene_resolutions'] = [
            dict(turn=2, node='переправа', objective=OCCUPATION, winner='east'),
            dict(turn=4, node='переправа', objective=OCCUPATION, winner='west'),
        ]
        data['war_events'] = [
            dict(turn=5, war='river', status='truce', duration=1, cause='Перемирие'),
            dict(turn=7, war='river', status='peace', cause='Мир'),
            dict(turn=8, war='river', status='war', cause='Новая война той же пары'),
        ]
        sim = Simulation(data)
        expected = {
            1: (1, None), 2: (0, None), 3: (0, None), 4: (1, None), 5: (1, None), 6: (2, 6),
            7: (0, None), 8: (1, None), 9: (2, 9),
        }
        for turn in range(1, 10):
            sim = Simulation.restore(sim.save()) if turn > 1 else sim
            sim.step()
            row = sim.summary()['wars']['river']['goals']['hold_crossing']
            self.assertEqual((row['streak'], row['achieved']), expected[turn], f'ход {turn}')
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        achieved_turns = [row for turn in sim.journal for row in turn['entries']
                          if row['kind'] == 'war_goal_achieved' and row.get('goal') == 'hold_crossing']
        self.assertEqual([row['subject'] for row in achieved_turns], ['river', 'river'])
        self.assertEqual(len(achieved_turns), 2)
        self.assertTrue(any(row['id'].startswith('war_goal/') for row in sim.strategy.evidence('west')))
        self.assertIn('goals', sim.inspect('west', False)['wars']['river'])
        self.assertNotIn('river', sim.inspect('observer', False).get('wars', {}))
        self.assertIn('goals', sim.inspect('east', False)['wars']['river'])

    def test_route_goal_deadline_and_settlement_goal(self):
        data = scenario('node_battle')
        data['map'] = crossing_map('west')
        data['unit_orders'] = []
        data['wars'] = war_entry(goals={
            'road': {'side': 'west', 'route': 'долина', 'state': 'open', 'deadline': 2},
        })
        data['wars']['river']['goals']['road']['hold'] = 2
        data['events'] = [dict(turn=1, edge='западная дорога', open=False, notify={}),
                          dict(turn=2, edge='западная дорога', open=True, notify={})]
        sim = Simulation(data)
        sim.run(3)
        road = sim.summary()['wars']['river']['goals']['road']
        self.assertEqual((road['streak'], road['achieved'], road['status']), (2, None, 'expired'))

        harbor = scenario('harbor_settlement')
        owner = harbor['map']['places']['гавань']['owner']
        other = next(actor for actor in harbor['actors'] if actor != owner)
        harbor['wars'] = {other + '-' + owner: {'parties': [other, owner], 'initial': 'war',
                                                'goals': {'город': {'side': owner, 'settlement': 'гавань',
                                                                     'state': 'control', 'hold': 1}}}}
        harbor['unit_orders'] = []
        hsim = Simulation(harbor)
        hsim.run(2)
        goal = next(iter(hsim.summary()['wars'][other + '-' + owner]['goals'].values()))
        self.assertEqual((goal['status'], goal['achieved'], goal['state']), ('achieved', 1, 'control'))

    def test_invalid_and_tampered_goals_rejected(self):
        base = scenario('node_battle')
        for goals in (
            {'g': {'side': 'observer', 'node': 'переправа'}},
            {'g': {'side': 'west', 'node': 'переправа', 'route': 'долина'}},
            {'g': {'side': 'west', 'route': 'долина', 'state': 'control'}},
            {'g': {'side': 'west', 'node': 'переправа', 'state': 'open'}},
            {'g': {'side': 'west', 'node': 'переправа', 'hold': 0}},
            {'g': {'side': 'west', 'settlement': 'переправа'}},
            {'g': {'side': 'west', 'node': 'неизвестный узел'}},
        ):
            with self.subTest(goals=goals), self.assertRaises(ValueError):
                Simulation(dict(base, wars=war_entry(goals=goals)))

        data = dict(base, wars=war_entry(goals={'g': {'side': 'west', 'route': 'долина'}}))
        sim = Simulation(data)
        sim.run(2)
        saved = sim.save()
        saved.pop('checksum')
        for state in (saved['state'], saved['journal'][-1]['state']):
            state['war_goals']['river']['g']['streak'] = 99
        with self.assertRaisesRegex(ValueError, 'прогресс целей войны'):
            Simulation.restore(checkpoint(saved))


class ReconTests(unittest.TestCase):
    def intel_scenario(self, recon):
        data = scenario('node_battle')
        data['map'] = crossing_map(None)
        data['wars'] = pair()
        data['reconnaissance'] = recon
        data['posts'] = {'дозорный пост': {'owner': 'west', 'node': 'западный пост',
                                           'roster': ['west_guard']}}
        data['unit_orders'] = [
            dict(turn=2, authority='east', unit='east_guard', action='move', target='восточный лагерь'),
        ]
        return data

    def test_only_delivered_intel_used_and_unobserved_retreat_keeps_targets(self):
        data = self.intel_scenario({'delivery_delay': 1})
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.units.conflict_options('west_guard', 'west')[0], {})
        self.assertEqual(sim.inspect('west', False)['reconnaissance'], {})
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        sim = Simulation.restore(sim.save())
        sim.step()
        form = sim.units.forms['east_guard']
        self.assertEqual(form.node, 'восточный лагерь')
        self.assertEqual(sim.units.conflict_options('west_guard', 'west')[0], {'переправа': ['east']})
        info = sim.inspect('west', False)['reconnaissance']['переправа']
        self.assertEqual((info['observed'], info['due'], info['reliability']), (1, 2, 85))
        self.assertEqual(info['sources'], ['post:дозорный пост', 'unit:west_guard'])
        self.assertEqual(info['sides'], {'east': ['east_guard']})
        self.assertEqual(sim.inspect('east', False)['reconnaissance'], {})
        self.assertEqual(sim.inspect('observer', False)['reconnaissance'], {})
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_battle_source_newer_replaces_and_stale_delivery_ignored(self):
        data = self.intel_scenario({'delivery_delay': 1, 'delays': {'patrol': 3, 'battle': 1}})
        data.pop('posts')
        data['unit_orders'] = [
            dict(turn=2, authority='west', unit='west_guard', action='attack', target='переправа',
                 opponent='east', committed=True),
        ]
        sim = Simulation(data)
        sim.step()
        self.assertIsNone(sim.recon.known.get(('west', 'переправа')))
        sim.run(2)
        self.assertEqual(sim.recon.known[('west', 'переправа')]['observed'], 2)
        sim.step()
        known_row = sim.recon.known[('west', 'переправа')]
        stale = [row for row in sim.current if row['kind'] == 'actor_recon' and not row['accepted']]
        self.assertTrue(stale)
        self.assertTrue(all(row['report']['observed'] < known_row['observed'] for row in stale))
        self.assertTrue(any(source.startswith('battle:') for source in known_row['sources']))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        forged = sim.save()
        forged.pop('checksum')
        for state in (forged['state'], forged['journal'][-1]['state']):
            state['recon']['known'] = [row for row in state['recon']['known']
                                       if row['node'] != 'переправа']
        with self.assertRaisesRegex(ValueError, 'разведданные'):
            Simulation.restore(checkpoint(forged))

    def test_peace_keeps_enemies_out_of_targets_even_with_intel(self):
        data = self.intel_scenario({'delivery_delay': 0})
        data['wars'] = pair(initial='peace')
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.units.conflict_options('west_guard', 'west')[0], {})
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


class GroupAndPlanOpsTests(unittest.TestCase):
    def flank_base(self):
        data = scenario('conditional_flank')
        data['unit_orders'] = []
        data['wars'] = {'flank': {'parties': ['road_column', 'ridge_watch'], 'initial': 'war'}}
        data['formations']['north_column'] = dict(data['formations']['column'], node='северный выступ')
        data['units']['north_column'] = dict(data['units']['column'])
        return data

    def test_group_orders_simultaneous_fallback_and_cancel(self):
        directive = {'id': 'g', 'authority': 'road_column', 'units': ['column', 'north_column'],
                     'action': 'attack', 'target': 'ложбина', 'opponent': 'ridge_watch',
                     'turn': 1, 'delay': 1, 'deadline': 2}
        data = self.flank_base()
        data['group_orders'] = [directive]
        sim = Simulation(data)
        sim.run(3)
        battles = [row for turn in sim.journal for row in turn['entries'] if row['kind'] == 'battle']
        self.assertEqual(len(battles), 1)
        self.assertEqual(battles[0]['sides']['road_column'], ['column', 'north_column'])
        self.assertIn('road_column', battles[0].get('position_bonus', {}))
        self.assertEqual(sim.units.battles.disputes, {})
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        late = self.flank_base()
        late['group_orders'] = [{**directive, 'when': {'opponent_arrived': True},
                                 'fallback': {'action': 'defend'}}]
        lsim = Simulation(late)
        lsim.run(2)
        fallback, = events(lsim, 'group_order_fallback')
        self.assertEqual((fallback['reason'], fallback['results']),
                         ('deadline', {'column': True, 'north_column': True}))
        self.assertFalse(events(lsim, 'battle'))
        self.assertEqual(lsim.units.coordination.active, {})
        self.assertEqual(lsim.save(), Simulation.restore(lsim.save()).save())

        cancel = self.flank_base()
        cancel['group_orders'] = [directive]
        cancel['unit_orders'] = [dict(turn=1, authority='road_column', unit='column',
                                      action='cancel_group', target='g')]
        csim = Simulation(cancel)
        csim.run(3)
        self.assertEqual(len(events(csim, 'group_order_cancelled')), 0)
        cancelled = [row for turn in csim.journal for row in turn['entries']
                     if row['kind'] == 'group_order_cancelled']
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0]['reason'], 'order')
        self.assertFalse([row for turn in csim.journal for row in turn['entries']
                          if row['kind'] == 'group_order_issued'])
        self.assertFalse([row for turn in csim.journal for row in turn['entries']
                          if row['kind'] == 'battle'])
        self.assertEqual(csim.save(), Simulation.restore(csim.save()).save())

    def test_group_orders_budget_delay_and_command_transfer(self):
        directive = {'id': 'g', 'authority': 'road_column', 'units': ['column', 'north_column'],
                     'action': 'attack', 'target': 'ложбина', 'opponent': 'ridge_watch',
                     'turn': 1, 'delay': 1, 'deadline': 3}
        data = self.flank_base()
        data['group_orders'] = [directive]
        data['actors']['road_column']['resources'] = {'работа': 2}
        data['actors']['road_column']['actions'] = [
            dict(id='work', kind='produce', resource='работа', amount=1, cost={}, duration=1)]
        fx = {'road_column': {'1': {'steps': [], 'review_turn': 2},
                              '2': {'steps': [stage('w', 'action', {'action': 'work'}, 2)],
                                    'review_turn': 3}}}
        sim = Simulation(data)
        sim.strategy.configure({'road_column': MockAgent(fx)}, 'wait')
        sim.run(1)
        resumed = Simulation.restore(sim.save())
        resumed.strategy.configure({'road_column': MockAgent(fx)}, 'wait')
        resumed.run(2)
        sim.run(2)
        self.assertEqual(sim.save(), resumed.save())
        self.assertTrue(any(row['kind'] == 'group_order_deferred' for row in sim.journal[1]['entries']))
        self.assertTrue(any(row['kind'] == 'group_order_issued' for row in sim.journal[2]['entries']))

        cmd_data = self.flank_base()
        cmd_directive = {**directive, 'when': {'all_at': 'тыловой пост'}, 'delay': 2, 'deadline': 6}
        cmd_data['group_orders'] = [cmd_directive]
        cmd_data['wallets']['helper'] = 0
        cmd_data['actors']['helper'] = {
            'provenance': 'example', 'resources': {}, 'goals': [],
            'actions': [{'id': 'sign_h', 'kind': 'sign_accord', 'resource': 'командование',
                         'amount': 1, 'cost': {}}]}
        cmd_data['actors']['road_column']['actions'] = [
            {'id': 'offer_h', 'kind': 'propose_accord', 'resource': 'командование', 'amount': 1, 'cost': {}}]
        cmd_data['diplomatic_accords'] = {'командование': {
            'proposer': 'road_column', 'parties': ['road_column', 'helper'], 'purpose': 'Командование',
            'duration': 10, 'command': [['road_column', 'helper']],
        }}
        cfx = {'road_column': {'1': {'steps': [stage('offer_h', 'action', {'action': 'offer_h'}, 1)],
                                    'review_turn': 2}},
               'helper': {'2': {'steps': [stage('sign_h', 'action', {'action': 'sign_h'}, 2)],
                                'review_turn': 3}}}
        csim = Simulation(cmd_data)
        csim.strategy.configure({actor: MockAgent(cfx) for actor in cfx}, 'wait')
        csim.run(3)
        self.assertEqual(csim.units.coordination.active, {})
        cancelled = [row for turn in csim.journal for row in turn['entries']
                     if row['kind'] == 'group_order_cancelled']
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0]['reason'], 'command')
        self.assertEqual(csim.save(), Simulation.restore(csim.save()).save())

    def test_plan_split_merge_defend_and_invalid_share(self):
        data = scenario('node_battle')
        data['unit_orders'] = []
        data['units']['west_guard']['upkeep'] = 4
        share = {'control': 1, 'combat': 1, 'readiness': 1, 'reserve': 2, 'capacity': 2, 'upkeep': 2}
        fixtures = {'west': {
            '1': {'steps': [stage('s', 'split', {'unit': 'west_guard', 'target': 'west_det', 'share': share}, 1)],
                  'review_turn': 2},
            '2': {'steps': [stage('m', 'merge', {'unit': 'west_guard', 'target': 'west_det'}, 2)],
                  'review_turn': 3},
            '3': {'steps': [stage('d', 'defend', {'unit': 'west_guard', 'node': 'западный пост'}, 3)],
                  'review_turn': 4},
        }}
        sim = Simulation(data)
        sim.strategy.configure({'west': MockAgent(fixtures)}, 'wait')
        sim.run(3)
        statuses = [row['status'] for turn in sim.journal for row in turn['entries']
                    if row['kind'] == 'actor_stage']
        self.assertEqual(statuses, ['done', 'done', 'done'])
        self.assertNotIn('west_det', sim.units.units)
        self.assertEqual(sum(sim.units.forms['west_guard'].troops.values()), 20)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        replay = Simulation(data)
        replay.strategy.configure({'west': ReplayAgent(sim.strategy.records.values())}, 'wait')
        replay.run(3)
        self.assertEqual(replay.save(), sim.save())

        bad = Simulation(data)
        bad_fx = {'west': {'1': {'steps': [stage('s', 'split', {
            'unit': 'west_guard', 'target': 'x', 'share': {'combat': 1}}, 1)], 'review_turn': 2}}}
        bad.strategy.configure({'west': MockAgent(bad_fx)}, 'wait')
        bad.step()
        strategy_row, = [row for row in bad.current if row['kind'] == 'actor_strategy']
        self.assertFalse(strategy_row['accepted'])
        self.assertNotIn('x', bad.units.units)

    def test_plan_deploy_and_use_park(self):
        data = scenario('fort_siege_park')
        wait = scenario('fort_siege_park/wait_for_park')
        data['unit_orders'] = [row for row in wait['unit_orders']
                               if row['action'] not in ('deploy_park', 'use_park')]
        fixtures = {'wardens': {}}
        for turn in range(1, 9):
            fixtures['wardens'][str(turn)] = {'steps': [], 'review_turn': turn + 1}
        fixtures['wardens']['4'] = {'steps': [stage('dp', 'deploy_park',
                                                  {'unit': 'siege_park', 'node': 'речные ворота'}, 4)],
                                   'review_turn': 5}
        fixtures['wardens']['7'] = {'steps': [stage('up', 'use_park',
                                                  {'unit': 'siege_park', 'node': 'речные ворота'}, 7)],
                                   'review_turn': 8}
        sim = Simulation(data)
        sim.strategy.configure({'wardens': MockAgent(fixtures)}, 'wait')
        sim.run(3)
        resumed = Simulation.restore(sim.save())
        resumed.strategy.configure({'wardens': MockAgent(fixtures)}, 'wait')
        resumed.run(5)
        sim.run(5)
        self.assertEqual(sim.save(), resumed.save())
        kinds = {(turn['turn'], row['kind']) for turn in sim.journal for row in turn['entries']
                 if row['kind'].startswith('park_')}
        self.assertIn((4, 'park_deployed'), kinds)
        self.assertIn((7, 'park_used'), kinds)


class AlliesTests(unittest.TestCase):
    def two_allies_setup(self, accord_extra, wars=None, orders=None):
        data = scenario('node_battle')
        data['wallets']['north'] = 0
        data['actors']['north'] = {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': [
            {'id': 'sign_ally', 'kind': 'sign_accord', 'resource': 'ally', 'amount': 1, 'cost': {}}]}
        data['actors']['west']['actions'] = [
            {'id': 'offer_ally', 'kind': 'propose_accord', 'resource': 'ally', 'amount': 1, 'cost': {}}]
        data['diplomatic_accords'] = {'ally': {
            'proposer': 'west', 'parties': ['west', 'north'], 'purpose': 'Союз', 'duration': 20,
            **accord_extra}}
        data['formations']['north_guard'] = dict(data['formations']['west_guard'],
                                                owner='north', node='восточный лагерь')
        data['units']['north_guard'] = deepcopy(data['units']['west_guard'])
        data['wars'] = wars or {'w1': {'parties': ['west', 'east'], 'initial': 'war'},
                                'w2': {'parties': ['north', 'east'], 'initial': 'war'}}
        data['unit_orders'] = orders if orders is not None else [
            dict(turn=3, authority='west', unit='west_guard', action='attack', target='переправа',
                 opponent='east'),
            dict(turn=3, authority='north', unit='north_guard', action='attack', target='переправа',
                 opponent='east', control='north'),
        ]
        fixtures = {
            'west': {'1': {'steps': [stage('offer_ally', 'action', {'action': 'offer_ally'}, 1)],
                           'review_turn': 2}},
            'north': {'2': {'steps': [stage('sign_ally', 'action', {'action': 'sign_ally'}, 2)],
                            'review_turn': 3}},
        }
        return data, fixtures

    def run_allies(self, data, fixtures, turns=3):
        sim = Simulation(data)
        agents = {actor: MockAgent(fixtures) for actor in data['actors']}
        sim.strategy.configure(agents, 'wait')
        for turn in range(1, turns + 1):
            sim.step()
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        sim.strategy.configure(agents, 'wait')
        return sim

    def test_joint_battle_recipient_losses_and_wars_pairs(self):
        data, fx = self.two_allies_setup({'cooperation': ['battle']})
        sim = self.run_allies(data, fx, 3)
        battle, = events(sim, 'battle')
        self.assertTrue(battle['coalition'])
        self.assertEqual((battle['control_recipient'], battle['winner']), ('north', 'north'))
        self.assertEqual(battle['wars'], ['w1', 'w2'])
        self.assertEqual(set(battle['sides']), {'east', 'north', 'west'})
        self.assertEqual(sim.units.node_holder('переправа'), 'north')
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        replay = Simulation(data)
        replay.strategy.configure(
            {actor: ReplayAgent(sim.strategy.records.values()) for actor in data['actors']}, 'wait')
        replay.run(3)
        self.assertEqual(replay.save(), sim.save())

        # По умолчанию получатель — первый по идентификатору владелец из союзного войска.
        default_orders = deepcopy(data['unit_orders'])
        del default_orders[1]['control']
        data2, fx2 = self.two_allies_setup({'cooperation': ['battle']}, orders=default_orders)
        sim2 = self.run_allies(data2, fx2, 3)
        battle2, = events(sim2, 'battle')
        self.assertEqual(battle2['control_recipient'], 'north')

        # Отдельный мир одной пары останавливает её участие и не выводит вторую войну из состояния war.
        separate = deepcopy(data)
        separate['war_events'] = [dict(turn=2, war='w1', status='peace', cause='Отдельный мир')]
        ssim = Simulation(separate)
        agents = {actor: MockAgent(fx) for actor in separate['actors']}
        ssim.strategy.configure(agents, 'wait')
        ssim.run(4)
        self.assertEqual(ssim.wars.states['w1'].status, 'peace')
        self.assertEqual(ssim.wars.states['w2'].status, 'war')
        self.assertFalse(ssim.wars.hostile('west', 'east'))
        self.assertTrue(ssim.wars.hostile('north', 'east'))
        self.assertNotIn('west_guard', ssim.units.battles.assaults)
        for turn in ssim.journal:
            for row in turn['entries']:
                if row['kind'] in ('battle', 'contact') and row.get('wars'):
                    self.assertNotIn('w1', row['wars'])
        self.assertEqual(ssim.save(), Simulation.restore(ssim.save()).save())

    def test_defense_command_and_supply_cooperation_and_guarantee_only(self):
        # Совместная оборона и союзное снабжение.
        data = scenario('node_battle')
        data['wallets']['north'] = 0
        data['actors']['north'] = {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': [
            {'id': 'sign_ne', 'kind': 'sign_accord', 'resource': 'ne', 'amount': 1, 'cost': {}}]}
        data['actors']['east']['actions'] = [
            {'id': 'offer_ne', 'kind': 'propose_accord', 'resource': 'ne', 'amount': 1, 'cost': {}}]
        data['diplomatic_accords'] = {'ne': {
            'proposer': 'east', 'parties': ['north', 'east'], 'purpose': 'Оборона и снабжение',
            'duration': 20, 'cooperation': ['defense', 'supply']}}
        data['formations']['north_guard'] = dict(data['formations']['east_guard'],
                                                owner='north', node='переправа')
        data['units']['north_guard'] = dict(data['units']['east_guard'], reserve=1)
        data['depots']['пост снабжения'] = {'owner': 'east', 'node': 'переправа', 'profile': 'гарнизон',
                                          'stock': 10, 'field_issue_per_turn': 4}
        data['wars'] = {'we': {'parties': ['west', 'east'], 'initial': 'war'},
                        'wn': {'parties': ['west', 'north'], 'initial': 'war'}}
        data['unit_orders'] = [
            dict(turn=4, authority='north', unit='north_guard', action='resupply', target='пост снабжения'),
            dict(turn=4, authority='west', unit='west_guard', action='attack', target='переправа',
                 opponent='east'),
        ]
        ne_fx = {'east': {'1': {'steps': [stage('offer_ne', 'action', {'action': 'offer_ne'}, 1)],
                                 'review_turn': 2}},
                 'north': {'2': {'steps': [stage('sign_ne', 'action', {'action': 'sign_ne'}, 2)],
                                 'review_turn': 3}}}
        sim = Simulation(data)
        sim.strategy.configure({actor: MockAgent(ne_fx) for actor in data['actors']}, 'wait')
        sim.run(4)
        battle, = [row for row in sim.current if row['kind'] == 'battle']
        self.assertIn('north', battle['sides'])
        self.assertEqual(battle['wars'], ['we', 'wn'])
        self.assertTrue(any(row['kind'] == 'unit_resupplied' for row in sim.current))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        # Без cooperation снабжение и оборона союзником не разрешаются.
        plain = deepcopy(data)
        plain['diplomatic_accords']['ne']['cooperation'] = []
        psim = Simulation(plain)
        psim.strategy.configure({actor: MockAgent(ne_fx) for actor in plain['actors']}, 'wait')
        psim.run(4)
        self.assertFalse([row for row in sim.current if False])
        self.assertFalse(any(row['kind'] == 'unit_resupplied' for row in psim.current))
        pbattle, = [row for row in psim.current if row['kind'] == 'battle']
        self.assertEqual(set(pbattle['sides']), {'west', 'east'})

        # Передача командования союзнику.
        cdata, cfx = self.two_allies_setup({}, wars={'w1': {'parties': ['west', 'east'], 'initial': 'peace'}},
                                           orders=[])
        cdata['diplomatic_accords']['ally']['command'] = [['north', 'west']]
        cdata['formations']['north_guard']['node'] = 'восточный лагерь'
        csim = Simulation(cdata)
        csim.strategy.configure({actor: MockAgent(cfx) for actor in cfx}, 'wait')
        csim.run(3)
        self.assertEqual(csim.allegiances.commander('north_guard', 'north'), 'west')
        ok = csim.units.issue('north_guard', UnitOrder(csim.turn, 'west', 'north_guard', 'move', 'переправа'),
                              csim.note)
        self.assertTrue(ok)
        self.assertEqual(csim.units.units['north_guard'].target, 'переправа')

        # Одна только гарантия договора не вводит войска гаранта в бой.
        gdata = scenario('node_battle')
        gdata['wallets']['north'] = 0
        gdata['actors']['north'] = {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': [
            {'id': 'sign_g', 'kind': 'sign_accord', 'resource': 'гарантия', 'amount': 1, 'cost': {}}]}
        gdata['actors']['east']['actions'] = [
            {'id': 'offer_g', 'kind': 'propose_accord', 'resource': 'гарантия', 'amount': 1, 'cost': {}}]
        gdata['formations']['north_guard'] = dict(gdata['formations']['east_guard'], owner='north')
        gdata['units']['north_guard'] = deepcopy(gdata['units']['east_guard'])
        gdata['wars'] = pair()
        gdata['diplomatic_accords'] = {'гарантия': {
            'proposer': 'east', 'parties': ['north', 'east'], 'purpose': 'Гарантия', 'duration': 10,
            'guarantees': [['north', 'east']]}}
        gdata['unit_orders'] = [dict(gdata['unit_orders'][0], turn=3)]
        gfx = {'east': {'1': {'steps': [stage('offer_g', 'action', {'action': 'offer_g'}, 1)],
                              'review_turn': 2}},
               'north': {'2': {'steps': [stage('sign_g', 'action', {'action': 'sign_g'}, 2)],
                               'review_turn': 3}}}
        gsim = Simulation(gdata)
        gsim.strategy.configure({actor: MockAgent(gfx) for actor in gfx}, 'wait')
        gsim.run(3)
        battle, = [row for row in gsim.current if row['kind'] == 'battle']
        self.assertEqual(set(battle['sides']), {'west', 'east'})
        self.assertFalse(battle.get('coalition'))
        self.assertNotIn('north_guard', battle['troop_losses'])
        self.assertEqual(sum(gsim.units.forms['north_guard'].troops.values()), 20)
        self.assertTrue(any(row['kind'] == 'diplomatic_guarantee' for turn in gsim.journal
                            for row in turn['entries']))
        self.assertFalse(gsim.wars.hostile('north', 'west'))
        self.assertEqual(gsim.save(), Simulation.restore(gsim.save()).save())


class CampaignTests(unittest.TestCase):
    def test_full_campaign_without_orders_or_api_and_resume_replay(self):
        data = scenario('war_campaign')
        self.assertNotIn('unit_orders', data)
        sim = Simulation(data)
        configure_strategy(sim, {'provider': 'campaign', 'fallback': 'campaign'}, False, lambda row: None)
        sim.run(5)
        resumed = Simulation.restore(sim.save())
        configure_strategy(resumed, {'provider': 'campaign', 'fallback': 'campaign'}, False, lambda row: None)
        resumed.run(7)
        sim.run(7)
        self.assertEqual(resumed.save(), sim.save())
        self.assertEqual(sim.wars.states['перевал'].status, 'peace')
        total = sim.summary()['wars']['перевал']['totals']
        self.assertGreater(total['battles'] + total['unopposed'] + total['contacts'], 0)
        self.assertGreaterEqual(total['turns']['war'], 1)
        self.assertGreater(sim.summary()['strategy']['context_bytes']['max'], 0)
        self.assertLessEqual(sim.summary()['strategy']['context_bytes']['max'], 7800)
        strategies = [row for turn in sim.journal for row in turn['entries']
                      if row['kind'] == 'actor_strategy']
        self.assertTrue(strategies)
        self.assertTrue(all(row['text'] for row in strategies))
        self.assertTrue(all(record.get('proposal', {}).get('reason')
                            for record in sim.strategy.records.values()))

        replay = Simulation(data)
        configure_strategy(replay, {'provider': 'campaign', 'fallback': 'campaign'}, False, lambda row: None)
        replay.strategy.agents = {actor: ReplayAgent(sim.strategy.records.values()) for actor in data['actors']}
        replay.run(12)
        self.assertEqual(replay.save(), sim.save())

    def test_reserve_open_road_and_closed_road_detour(self):
        def variant(closed):
            data = scenario('war_campaign')
            del data['formations']['west_forward'], data['units']['west_forward']
            data['formations']['east_guard']['node'] = 'восточный лагерь'
            data['map']['places']['перевал'].pop('owner')
            data['diplomatic_accords'] = {}
            for actor in data['actors'].values():
                actor['actions'] = []
            data['wars']['перевал']['goals'] = {'держать': {'side': 'west', 'node': 'перевал', 'hold': 10}}
            if closed:
                data['events'] = [{'turn': 1, 'edge': 'путь помощи', 'open': False, 'notify': {}}]
            sim = Simulation(data)
            sim.strategy.configure({'west': CampaignAgent()}, 'campaign')
            sim.step()
            record, = [row for row in sim.strategy.records.values() if row['actor'] == 'west']
            return sim, record['proposal']['reason']

        open_sim, open_reason = variant(False)
        closed_sim, closed_reason = variant(True)
        self.assertEqual(open_sim.units.forms['west_reserve'].node, 'перевал')
        self.assertIn('по открытой дороге', open_reason)
        self.assertEqual(closed_sim.units.forms['west_reserve'].node, 'обход')
        self.assertIn('обход', closed_reason)
        self.assertEqual(open_sim.save(), Simulation.restore(open_sim.save()).save())
        self.assertEqual(closed_sim.save(), Simulation.restore(closed_sim.save()).save())

    def test_no_wars_and_empty_wars_snapshots_stay_clean(self):
        for rules in (None, {}):
            data = scenario('node_battle')
            if rules is not None:
                data['wars'] = rules
            sim = Simulation(data)
            sim.run(2)
            self.assertNotIn('war_goals', sim.snapshot())
            self.assertNotIn('recon', sim.snapshot())
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


if __name__ == '__main__':
    unittest.main()
