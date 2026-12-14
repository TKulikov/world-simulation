"""Видимость кризиса, полномочия контроллера и воспроизведение решений."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import ROOT, stage
from tests.test_settlements import GUARD, NODE, OTHER, OWNER, STORE, events, harbor, second_siege
from turns import Simulation, read_json
from world_simulation.strategy.plans import Context, MAX_CONTEXT_BYTES, Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent
from world_simulation.strategy.replay import ReplayAgent


PROFILE = ROOT / 'profiles' / 'harbor_settlement_mock.json'


def view(sim, actor):
    return json.loads(sim.strategy.context(actor, sim.strategy.evidence(actor), None, 'проверка').json)


def configure(sim, fixtures=None):
    agent = MockAgent(read_json(PROFILE)['mock'] if fixtures is None else fixtures)
    sim.strategy.configure({OWNER: agent}, 'wait')


class SettlementPlanTest(unittest.TestCase):
    def test_review_next_turn_and_actor_visibility_before_and_after_surrender(self):
        data = harbor()
        data['actors']['гости'] = deepcopy(data['actors'][OTHER])
        sim = Simulation(data)
        configure(sim)
        sim.run(3)
        self.assertFalse(sim.strategy.evidence(OWNER))
        self.assertNotIn('settlements', view(sim, OTHER))
        self.assertNotIn('settlements', sim.inspect(OTHER, False))
        self.assertFalse(sim.units.supply_crises.active(sim.units.units[GUARD]))
        mark = sim.save()
        sim.step()
        plan = sim.strategy.plans[OWNER]
        self.assertEqual(plan['status'], {'transfer': 'done'})
        decision = sim.strategy.records[plan['record']]
        self.assertEqual(decision['cause'], 'доставлено новое донесение')
        context = json.loads(decision['context'][3])
        unit = context['units'][GUARD]
        self.assertTrue(unit['morale_crisis'])
        self.assertNotIn('supply_crisis', unit)
        self.assertEqual(unit['besiegers'], [OTHER])
        self.assertIn('surrender', context['operations'])
        self.assertEqual(context['settlements'][NODE]['morale'], 57)
        self.assertEqual(context['settlements'][NODE]['available'], 0)
        self.assertEqual({row['kind'] for row in context['evidence']}, {'settlement_report', 'morale_crisis'})
        self.assertTrue(all((row['observed'], row['turn']) == (3, 4) for row in context['evidence']))
        new = sim.inspect(OTHER, False)['settlements'][NODE]
        old = sim.inspect(OWNER, False)['settlements'][NODE]
        self.assertEqual((new['holder'], new['occupied_since'], new['displaced']), (OTHER, 4, 4))
        self.assertNotIn('available', new)
        self.assertNotIn('store', new)
        self.assertNotIn('morale', old)
        self.assertNotIn('garrison', old)
        self.assertIn('available', old)
        self.assertNotIn('surrender', view(sim, OWNER)['operations'])
        sim.run(3)
        for actor in (OWNER, OTHER):
            reports = sim.inspect(actor, False)['evidence']
            self.assertTrue(any(row.get('holder') == OTHER and row['observed'] == 4 for row in reports))
        self.assertFalse(any(row.get('kind') == 'morale_crisis' for row in sim.strategy.evidence(OTHER)))
        self.assertNotIn('settlements', view(sim, 'гости'))
        self.assertFalse(sim.strategy.evidence('гости'))
        self.assertTrue(all(len(row['context'][3].encode()) <= MAX_CONTEXT_BYTES
                            for row in sim.strategy.records.values()))
        resumed = Simulation.restore(mark)
        configure(resumed)
        resumed.run(4)
        self.assertEqual(sim.save(), resumed.save())
        replay = Simulation(data)
        replay.strategy.configure({OWNER: ReplayAgent(sim.strategy.records.values())}, 'wait')
        replay.run(7)
        self.assertEqual(replay.save(), sim.save())

    def test_surrender_is_not_completed_if_conditions_change_later_in_the_turn(self):
        for case in ('stopped', 'no_supply', 'new_claimant', 'scenario'):
            with self.subTest(case=case):
                data = harbor()
                if case == 'stopped':
                    data['unit_orders'][1]['turn'] = 4
                elif case == 'no_supply':
                    data['units']['дозор']['reserve'] = 3
                elif case == 'new_claimant':
                    second_siege(data, 'гости', 4)
                    data['settlements'][NODE]['morale']['crisis_at'] = 75
                elif case == 'scenario':
                    data['unit_orders'].append(dict(turn=4, authority=OWNER, unit=GUARD, action='hold'))
                sim = Simulation(data)
                configure(sim)
                sim.run(4)
                self.assertTrue(sim.strategy.plans[OWNER]['accepted'])
                self.assertEqual(sim.strategy.plans[OWNER]['status'], {'transfer': 'failed'})
                self.assertEqual(sim.units.node_holder(NODE), OWNER)
                self.assertFalse(events(sim, 'siege_surrender'))
                self.assertEqual(bool(events(sim, 'unit_morale_hold')), case == 'scenario')
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_controller_cannot_surrender_for_a_remote_unit_or_with_two_claimants(self):
        for case in ('remote', 'two', 'wrong_recipient', 'hold'):
            with self.subTest(case=case):
                data = harbor()
                fixtures = read_json(PROFILE)['mock']
                decision = fixtures[OWNER]['4']
                if case == 'remote':
                    data['units']['смена'] = deepcopy(data['units'][GUARD])
                    data['formations']['смена'] = dict(data['formations'][GUARD], node='перевал')
                    decision['steps'][0]['args']['unit'] = 'смена'
                elif case == 'two':
                    second_siege(data, 'гости')
                elif case == 'wrong_recipient':
                    decision['steps'][0]['args']['opponent'] = 'гости'
                elif case == 'hold':
                    decision['steps'] = [stage('wait_here', 'hold', {'unit': GUARD}, 4)]
                sim = Simulation(data)
                configure(sim, fixtures)
                sim.run(4)
                decision, = [record for record in sim.strategy.records.values() if record['turn'] == 4]
                self.assertEqual('invalid' in decision, case != 'hold')
                self.assertEqual(sim.units.node_holder(NODE), OWNER)
                self.assertEqual(bool(events(sim, 'unit_morale_hold')), case == 'hold')

    def test_manual_pause_does_not_advance_the_siege_or_duplicate_issues(self):
        sim = Simulation(harbor())
        configure(sim)
        sim.run(3)
        sim.strategy.configure({OWNER: HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        self.assertEqual(sim.settlements.states[NODE].siege_turns, 2)
        self.assertEqual(sim.stores[STORE].missed, 1)
        saved = sim.save()
        restored = Simulation.restore(saved)
        self.assertEqual(saved, restored.save())
        restored.strategy.configure({OWNER: HumanAgent()}, 'pause')
        answer = MockAgent(read_json(PROFILE)['mock']).decide(Context(*restored.strategy.waiting)).proposal
        restored.strategy.submit(answer)
        restored.step()
        self.assertEqual(restored.stores[STORE].missed, 4)
        self.assertEqual(len(events(restored, 'issue')), 1)
        self.assertEqual(len(events(restored, 'garrison_morale')), 1)
        self.assertEqual(restored.units.node_holder(NODE), OTHER)
        self.assertEqual(restored.save(), Simulation.restore(restored.save()).save())

    def test_large_map_preserves_local_choices_and_full_inspection(self):
        data = harbor()
        for i in range(36):
            node = f'село {i}'
            data['nodes'].append(node)
            data['map']['places'][node] = dict(data['map']['places'][NODE], label=node)
            data['stores'][node] = dict(data['stores'][STORE], node=node, grain=3)
            data['settlements'][node] = dict(data['settlements'][NODE], store=node)
        sim = Simulation(data)
        sim.run(3)
        context = sim.strategy.context(OWNER, sim.strategy.evidence(OWNER), None, 'проверка')
        self.assertLessEqual(len(context.json.encode()), MAX_CONTEXT_BYTES)
        body = json.loads(context.json)
        self.assertEqual(body['other_settlements'], 36)
        self.assertEqual(set(body['settlements']), {NODE})
        self.assertTrue(body['units'][GUARD]['morale_crisis'])
        self.assertEqual(body['evidence'][0]['unserved_by_node'], {f'село {i}': 9 for i in range(36)})
        self.assertEqual(len(sim.inspect(OWNER, False)['settlements']), 37)
        self.assertFalse(sim.strategy.evidence(OTHER))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_cli_summary_resume_and_replay(self):
        source = ROOT / 'scenarios' / 'harbor_settlement.json'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def cli(*args):
                result = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *args],
                                        cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            cli('validate', source)
            normal = json.loads(cli('run', source, '--turns', '5', '--summary'))
            self.assertEqual(normal['settlements'][NODE]['morale'], 20)
            log = cli('run', source, '--turns', '3', '--strategy', PROFILE, '--save', 'start')
            self.assertIn('без припасов 1 из 9 жителей', log)
            self.assertIn('мораль 80 → 57', log)
            log = cli('resume', 'start', '--turns', '4', '--strategy', PROFILE, '--save', 'end')
            self.assertIn('совет → союз', log)
            new = json.loads(cli('inspect', 'end', '--actor', OTHER))
            self.assertEqual(new['settlements'][NODE]['displaced'], 4)
            for flag, value in [('--strategy', PROFILE), ('--replay', 'end')]:
                cli('run', source, '--turns', '7', flag, value, '--save', 'check')
                self.assertEqual((root / 'check').read_bytes(), (root / 'end').read_bytes())


if __name__ == '__main__':
    unittest.main()
