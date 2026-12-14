"""Решения контроллера по конфликтам на карте: полномочия, видимость и воспроизведение."""

import json
import unittest
from unittest.mock import patch

from tests.support import scenario, stage
from turns import Simulation
from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.replay import ReplayAgent


OWNER = 'wardens'
OTHER = 'garrison'
GUARD = 'approach_guard'
FORT = 'речные ворота'


def view(sim, actor):
    return json.loads(sim.strategy.context(actor, sim.strategy.evidence(actor), None, 'проверка').json)


def assault_plan():
    return {OWNER: {
        '1': {'steps': [stage('blockade', 'besiege', dict(unit=GUARD, node=FORT, opponent=OTHER), 1)]},
        '2': {'steps': [stage('works', 'prepare_siege', dict(unit=GUARD, node=FORT), 2)]},
        '3': {'steps': [stage('assault', 'attack', dict(unit=GUARD, node=FORT, opponent=OTHER), 3)]},
    }}


def events(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


class ConflictPlanTest(unittest.TestCase):
    def test_options_follow_known_routes_siege_progress_and_observer_limits(self):
        data = scenario('fort_siege')
        data['actors']['наблюдатель'] = dict(resources={}, actions=[], goals=[], provenance='example')
        sim = Simulation(data)
        body = view(sim, OWNER)
        self.assertIn('attack', body['operations'])
        self.assertIn('besiege', body['operations'])
        self.assertNotIn('prepare_siege', body['operations'])
        self.assertEqual(body['units'][GUARD]['conflict_targets'],
                         {'запасной пост': [OTHER], FORT: [OTHER]})
        observer = view(sim, 'наблюдатель')
        self.assertFalse(observer['units'])
        for op in ('attack', 'besiege', 'prepare_siege'):
            self.assertNotIn(op, observer['operations'])

        sim.run(2)
        body = view(sim, OWNER)
        self.assertIn('prepare_siege', body['operations'])
        self.assertEqual(body['units'][GUARD]['siege_orders'], ['prepare_siege'])
        self.assertEqual(body['units'][GUARD]['siege_target'], FORT)

        with patch.object(sim.politics, 'allows_move', return_value=False):
            restricted = view(sim, OWNER)
            self.assertNotIn('conflict_targets', restricted['units'][GUARD])
            self.assertNotIn('attack', restricted['operations'])

    def test_full_besiege_prepare_assault_cycle_survives_resume_and_replay(self):
        data = scenario('fort_siege')
        data['seed'] = 3
        data['unit_orders'] = []
        agent = MockAgent(assault_plan())
        sim = Simulation(data)
        sim.strategy.configure({OWNER: agent}, 'wait')
        for turn, stage_id in ((1, 'blockade'), (2, 'works'), (3, 'assault')):
            sim = Simulation.restore(sim.save())
            sim.strategy.configure({OWNER: agent}, 'wait')
            sim.step()
            self.assertEqual(sim.strategy.plans[OWNER]['status'], {stage_id: 'done'})
        self.assertEqual(sim.units.forms[GUARD].node, FORT)
        battle, = events(sim, 'battle')
        self.assertEqual((battle['siege_reduction'], battle['position_bonus'], battle['winner']),
                         (3, {OTHER: 1}, OWNER))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        replay = Simulation(data)
        replay.strategy.configure({OWNER: ReplayAgent(sim.strategy.records.values())}, 'wait')
        replay.run(3)
        self.assertEqual(sim.save(), replay.save())

    def test_rejects_wrong_opponent_unknown_node_and_scenario_override(self):
        for case, args, code in (
            ('opponent', dict(unit=GUARD, node=FORT, opponent='наблюдатель'), 'mandate'),
            ('remote', dict(unit=GUARD, node='тыловой лагерь', opponent=OTHER), 'mandate'),
        ):
            with self.subTest(case=case):
                data = scenario('fort_siege')
                data['unit_orders'] = []
                sim = Simulation(data)
                sim.strategy.configure({OWNER: MockAgent({
                    OWNER: {'1': {'steps': [stage('bad', 'attack', args, 1)]}}})}, 'wait')
                sim.step()
                plan = sim.strategy.plans[OWNER]
                self.assertFalse(plan['accepted'])
                record = sim.strategy.records[plan['record']]
                self.assertEqual(record['metadata']['diagnostic']['code'], code)

        data = scenario('fort_siege')
        data['unit_orders'] = [dict(turn=3, authority=OWNER, unit=GUARD, action='stop')]
        sim = Simulation(data)
        sim.strategy.configure({OWNER: MockAgent(assault_plan())}, 'wait')
        sim.run(3)
        self.assertEqual(sim.strategy.plans[OWNER]['status'], {'assault': 'failed'})
        self.assertEqual(sim.units.forms[GUARD].node, 'тракт')

    def test_unsuccessful_uncommitted_assault_finishes_stage_as_failed(self):
        data = scenario('fort_siege')
        data['seed'] = 1
        data['unit_orders'] = []
        data['formations'][GUARD].update(combat=0.2, troops={'standard': 2}, branch_limits={'standard': 2})
        data['units'][GUARD]['readiness'] = 0.2
        sim = Simulation(data)
        sim.strategy.configure({OWNER: MockAgent({
            OWNER: {'1': {'steps': [stage('assault', 'attack', dict(unit=GUARD, node=FORT, opponent=OTHER), 1)]}},
        })}, 'wait')
        sim.step()
        self.assertEqual(sim.strategy.plans[OWNER]['status'], {'assault': 'failed'})
        self.assertFalse(sim.units.battles.assaults)
        self.assertEqual(sim.units.forms[GUARD].node, 'тракт')
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


if __name__ == '__main__':
    unittest.main()
