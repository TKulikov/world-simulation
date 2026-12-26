"""Приказы командира при потере позиции, ручной выбор и повтор решений."""

from copy import deepcopy
import json
import unittest

from tests.support import ROOT, scenario, stage
from tests.test_retreats import WAR, SURVIVORS, crossing, field_war, pocket, relieve, valley_surrender
from tests.test_war_plans import action, choose, configure, view
from tests.test_wars import events
from turns import Simulation, read_json
from world_simulation.strategy.plans import MAX_CONTEXT_BYTES, Paused, decision_template
from world_simulation.strategy.providers import HumanAgent
from world_simulation.strategy.replay import ReplayAgent


def plan(op, unit='стража', actor='долина', **args):
    return {actor: {'2': {'steps': [stage('choice', op, dict(unit=unit, **args), 2)]}}}


class RetreatPlanTest(unittest.TestCase):
    def assert_replay(self, sim):
        replay = Simulation(sim.scenario)
        recorded = ReplayAgent(sim.strategy.records.values())
        replay.strategy.configure(dict.fromkeys(sim.strategy.actors, recorded), sim.strategy.fallback)
        replay.run(sim.turn)
        self.assertEqual(sim.save(), replay.save())

    def test_rescue_plan_resumes_each_turn_and_replays(self):
        fixtures = read_json(ROOT / 'profiles' / 'valley_retreat_mock.json')['mock']
        sim = Simulation(scenario('valley_retreat'))
        configure(sim, fixtures, 'pause')
        for turn in range(1, 7):
            resumed = Simulation.restore(sim.save())
            configure(resumed, fixtures, 'pause')
            resumed.step()
            sim.step()
            self.assertEqual(resumed.save(), sim.save())
            self.assertFalse(sim.summary()['prisoners'])
            self.assertTrue(sim.balance_ok())
            if turn == 1:
                unit = view(sim, 'долина')['units']['стража']
                self.assertEqual(unit['withdrawal']['exits'], [])
                self.assertEqual(unit['surrender_to'], 'кряж')
                self.assertNotIn('conflict_targets', unit)
            if turn == 2:
                state = sim.inspect('долина', False)['formations']['стража']
                self.assertNotIn('surrender_to', state)
                self.assertEqual(state['withdrawal']['exits'], ['развилка'])
            if turn in (3, 4):
                status = sim.strategy.plans['долина']['status']
                self.assertEqual(status['withdraw'], 'moving' if turn == 3 else 'done')
        self.assertEqual(sim.units.forms['стража'].node, 'развилка')
        self.assertEqual(sim.units.forms['стража'].troops, SURVIVORS)
        self.assertEqual(sim.units.units['стража'].reserve, 2)
        self.assertEqual(sim.summary()['wars'][WAR]['totals']['withdrawals']['долина'], 1)
        self.assertTrue(all(len(row['context'][3].encode()) <= MAX_CONTEXT_BYTES
                            for row in sim.strategy.records.values()))
        self.assert_replay(sim)

    def test_field_surrender_rechecks_help_and_scenario_order_priority(self):
        for case in ('surrender', 'rescue', 'override'):
            with self.subTest(case=case):
                data = scenario('valley_retreat')
                if case == 'rescue':
                    data['unit_orders'].append(relieve(2))
                if case == 'override':
                    data['unit_orders'].append(valley_surrender())
                sim = Simulation(data)
                configure(sim, plan('surrender_unit', opponent='кряж'), 'pause')
                sim.run(2)
                status = sim.strategy.plans['долина']['status']['choice']
                self.assertEqual(status, 'done' if case == 'surrender' else 'failed')
                self.assertEqual(len(events(sim, 'unit_captured')), int(case != 'rescue'))
                self.assertFalse(events(sim, 'siege_surrender'))
                self.assertEqual(sim.units.node_holder('луг'), 'кряж')
                self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
                self.assert_replay(sim)

    def test_controller_cannot_choose_another_captor_or_order_a_new_attack(self):
        for op, args in (
            ('surrender_unit', dict(opponent='соседи')), ('move', dict(node='развилка')),
            ('retreat', dict(node='склон')), ('rest', {}),
            ('attack', dict(node='луг', opponent='кряж')),
        ):
            with self.subTest(op=op):
                sim = Simulation(scenario('valley_retreat'))
                configure(sim, plan(op, **args))
                sim.run(2)
                # При недопустимом ответе остаётся прежний план первого хода.
                decision, = [row for row in sim.strategy.records.values() if row['turn'] == 2]
                self.assertIn('invalid', decision)
                self.assertFalse(events(sim, 'actor_stage'))
                self.assertFalse(sim.summary()['prisoners'])
                self.assertFalse(events(sim, 'battle'))
                self.assertEqual(sim.units.retreats.active['стража'].blocked_turns, 2)

    def test_commander_can_prefer_a_longer_exit_to_the_automatic_choice(self):
        data = crossing()
        data['nodes'].append('запасная позиция')
        data['edges']['обход'] = dict(nodes=['переправа', 'запасная позиция'], cost=2)
        data['routes']['долина']['edges'].append('обход')
        for explicit in (False, True):
            sim = Simulation(data)
            if explicit:
                configure(sim, plan('retreat', unit='east_guard', actor='east', node='запасная позиция'), 'pause')
            sim.step()
            exits = view(sim, 'east')['units']['east_guard']['withdrawal']['exits']
            self.assertEqual(exits, ['восточный лагерь', 'запасная позиция'])
            sim.run(2)
            self.assertEqual(sim.units.forms['east_guard'].node, exits[int(explicit)])
            if explicit:
                self.assertEqual(sim.strategy.plans['east']['status']['choice'], 'done')
                self.assert_replay(sim)

    def test_prisoner_details_are_private_and_new_reports_reach_only_participants(self):
        data = scenario('valley_retreat')
        data['actors']['соседи'] = dict(provenance='example', resources={}, goals=[], actions=[])
        sim = Simulation(data)
        sim.run(4)
        for actor, expected in (('долина', {'own': SURVIVORS}), ('кряж', {'held': 14})):
            body = view(sim, actor)
            self.assertEqual(body['prisoners'], {WAR: expected})
            self.assertEqual(body['prisoners'], sim.inspect(actor, False)['prisoners'])
            notices = [row for row in body['evidence'] if row.get('kind') == 'field_report']
            self.assertTrue(notices)
            if actor == 'кряж':
                self.assertNotIn('unit', notices[0])
                self.assertNotIn('troops', notices[0])
        self.assertNotIn('prisoners', sim.inspect('соседи', False))
        self.assertNotIn('prisoners', view(sim, 'соседи'))
        self.assertFalse(sim.strategy.evidence('соседи'))
        sim.run(2)
        self.assertNotIn('prisoners', view(sim, 'долина'))
        sim.step()
        released, = [event for event in sim.strategy.evidence('долина') if event.get('kind') == 'prisoners_released']
        self.assertEqual(released['reserves'], {'ополчение': 8})
        report, = [event for event in sim.strategy.evidence('кряж') if 'released' in event]
        self.assertEqual(report['released'], 14)
        self.assertNotIn('reserves', report)
        self.assertNotIn('troops', report)
        self.assertFalse(sim.strategy.evidence('соседи'))

    def test_delegated_commander_can_lead_a_withdrawal_but_cannot_surrender_the_unit(self):
        data = scenario('valley_retreat')
        data['actors']['посредник'] = dict(resources={}, goals=[], actions=[], provenance='example')
        data['political_regions'] = {'округ': dict(nodes=data['nodes'], locals=['посредник', 'долина'],
                                                   partners=[], authority='посредник')}
        data['political_garrisons'] = ['стража']
        data['actors']['долина']['actions'] = [dict(action('поддержать', 'pledge_support', 'стража'),
                                                    target='посредник')]
        data['unit_orders'].extend([valley_surrender(), relieve(3)])
        sim = Simulation(data)
        configure(sim, {'долина': {'1': choose('поддержать', 1)}}, 'pause')
        sim.run(2)
        self.assertNotIn('стража', view(sim, 'долина')['units'])
        guard = view(sim, 'посредник')['units']['стража']
        self.assertEqual(guard['owner'], 'долина')
        self.assertNotIn('surrender_to', guard)
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        sim.run(3)
        self.assertEqual(sim.units.forms['стража'].node, 'развилка')
        self.assertFalse(sim.summary()['prisoners'])
        self.assert_replay(sim)

    def test_pocket_report_allows_waiting_and_surrender_without_changing_control(self):
        for op in ('hold', 'surrender_unit'):
            sim = Simulation(pocket())
            args = {'opponent': 'wardens'} if op == 'surrender_unit' else {}
            configure(sim, plan(op, 'upper_guard', 'garrison', **args), 'pause')
            sim.run(2)
            decision = sim.strategy.plans['garrison']
            self.assertEqual(decision['status'], {'choice': 'done'})
            body = json.loads(sim.strategy.records[decision['record']]['context'][3])
            self.assertEqual(body['units']['upper_guard']['pocket'], ['wardens'])
            self.assertEqual(body['units']['upper_guard']['surrender_to'], 'wardens')
            self.assertTrue(any(event.get('isolated') for event in body['evidence']))
            self.assertEqual(bool(events(sim, 'unit_pocket_hold')), op == 'hold')
            self.assertFalse(sim.contacts.claims)
            self.assert_replay(sim)

    def test_no_surrender_to_one_of_two_blockading_owners(self):
        data = pocket()
        data['actors']['external'] = deepcopy(data['actors']['wardens'])
        data['wars']['other'] = field_war('garrison', 'external')['river']
        data['formations']['south_watch']['owner'] = 'external'
        for order in data['unit_orders']:
            if order['unit'] == 'south_watch':
                order['authority'] = 'external'
        data['unit_orders'].append(dict(turn=2, authority='garrison', unit='upper_guard',
                                        action='surrender_unit', target='верхняя слобода', opponent='wardens'))
        sim = Simulation(data)
        sim.step()
        state = view(sim, 'garrison')['units']['upper_guard']
        self.assertEqual(state['pocket'], ['external', 'wardens'])
        self.assertNotIn('surrender_to', state)
        sim.step()
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertFalse(sim.summary()['prisoners'])

    def test_pause_before_surrender_or_after_release_does_not_repeat_effects(self):
        for stop in (2, 6):
            with self.subTest(turn=stop):
                sim = Simulation(scenario('valley_retreat'))
                configure(sim, {'долина': {}}, 'pause')
                sim.run(stop - 1)
                sim.strategy.configure({'долина': HumanAgent()}, 'pause')
                with self.assertRaises(Paused):
                    sim.step()
                resumed = Simulation.restore(sim.save())
                self.assertEqual(resumed.save(), sim.save())
                actor, turn, digest, body = resumed.strategy.waiting
                self.assertEqual(turn, stop)
                response = decision_template(actor, turn, digest)
                if stop == 2:
                    self.assertIn('surrender_unit', json.loads(body)['operations'])
                    response['steps'] = plan('surrender_unit', opponent='кряж')[actor]['2']['steps']
                else:
                    self.assertEqual(json.loads(body)['resources'], {'ополчение': 8})
                    self.assertFalse(resumed.summary()['prisoners'])
                    self.assertEqual(resumed.summary()['wars'][WAR]['totals']['released']['долина'], 0)
                resumed.strategy.configure({'долина': HumanAgent()}, 'pause')
                resumed.strategy.submit(response)
                resumed.step()
                if stop == 2:
                    self.assertEqual(len(events(resumed, 'unit_captured')), 1)
                else:
                    self.assertEqual(len(events(resumed, 'prisoners_released')), 1)
                    self.assertEqual(resumed.council.resources['долина']['ополчение'], 8)
                self.assert_replay(resumed)


if __name__ == '__main__':
    unittest.main()
