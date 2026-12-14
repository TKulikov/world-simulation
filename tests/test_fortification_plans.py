"""Видимость, полномочия и воспроизведение строительства через контроллер."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import ROOT, scenario, stage
from turns import Simulation, read_json
from world_simulation.strategy.plans import MAX_CONTEXT_BYTES, Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent
from world_simulation.strategy.replay import ReplayAgent


PROFILE = ROOT / 'profiles' / 'fortification_works_mock.json'
NODE = 'пристань'
OWNER = 'община'
GUARD = 'дозор'


def view(sim, actor):
    return json.loads(sim.strategy.context(actor, sim.strategy.evidence(actor), None, 'проверка').json)


class FortificationPlanTest(unittest.TestCase):
    def test_large_map_keeps_current_work_and_full_actor_inspection(self):
        data = scenario('fortification_works')
        for i in range(40):
            node = f'пост {i}'
            data['nodes'].append(node)
            data['map']['places'][node] = dict(data['map']['places'][NODE], label=node)
            data['fortifications'][node] = dict(levels=[
                dict(name='Пост', defense_bonus=2, durability=5, garrison_capacity=15)])
        sim = Simulation(data)
        context = sim.strategy.context(OWNER, [], None, 'проверка')
        self.assertLessEqual(len(context.json.encode()), MAX_CONTEXT_BYTES)
        body = json.loads(context.json)
        self.assertEqual(body['other_fortifications'], 40)
        self.assertEqual(set(body['fortifications']), {NODE})
        self.assertEqual(body['units'][GUARD]['fort_orders'], ['build_fort'])
        inspection = sim.inspect(OWNER, False)
        self.assertEqual(set(inspection['fortifications']), set(data['fortifications']))
        self.assertEqual(inspection['formations'][GUARD]['fort_orders'], ['build_fort'])

    def test_controller_upgrades_and_repairs_after_damage_report(self):
        data = scenario('fortification_works')
        data['actors']['наблюдатель'] = dict(resources={}, actions=[], goals=[], provenance='example')
        sim = Simulation(data)
        agent = MockAgent(read_json(PROFILE)['mock'])
        sim.strategy.configure({OWNER: agent}, 'wait')
        sim.run(3)
        self.assertEqual(sim.strategy.plans[OWNER]['status'], {'start': 'done', 'finish': 'ready'})
        self.assertEqual(sim.inspect(OWNER, False)['fortifications'][NODE]['progress'], 1)
        resumed = Simulation.restore(sim.save())
        resumed.strategy.configure({OWNER: agent}, 'wait')
        resumed.run(5)
        for expected in (2, 4, 4, 3.5, 4):
            sim.step()
            self.assertEqual(sim.summary()['fortifications'][NODE]['defense'], expected)
            if sim.turn == 7:
                self.assertFalse(sim.strategy.evidence(OWNER))
        self.assertEqual(sim.strategy.plans[OWNER]['status'], {'repair': 'done'})
        record = sim.strategy.records[sim.strategy.plans[OWNER]['record']]
        self.assertEqual(record['cause'], 'доставлено новое донесение')
        context = json.loads(record['context'][3])
        self.assertEqual(context['fortifications'][NODE]['damage'], 1.5)
        self.assertEqual(context['units'][GUARD]['fort_orders'], ['repair_fort'])
        self.assertEqual(context['evidence'][-1]['kind'], 'fortification_report')
        self.assertEqual(context['evidence'][-1]['observed'], 7)
        self.assertTrue(all(len(r['context'][3].encode()) <= MAX_CONTEXT_BYTES
                            for r in sim.strategy.records.values()))
        observer = view(sim, 'наблюдатель')
        self.assertNotIn('fortifications', observer)
        self.assertNotIn('build_fort', observer['operations'])
        self.assertNotIn('repair_fort', observer['operations'])
        self.assertEqual(observer['evidence'], [])
        self.assertNotIn('fortifications', sim.inspect('наблюдатель', False))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), resumed.save())
        replay = Simulation(data)
        replay.strategy.configure({OWNER: ReplayAgent(sim.strategy.records.values())}, 'wait')
        replay.run(8)
        self.assertEqual(sim.save(), replay.save())

    def test_only_local_orders_are_allowed_and_results_follow_actual_work(self):
        for case in ('remote', 'wrong_unit', 'override', 'stock', 'success'):
            with self.subTest(case=case):
                data = scenario('fortification_works')
                data['unit_orders'] = []
                args = dict(unit=GUARD, node=NODE)
                if case == 'remote':
                    args['node'] = 'посёлок'
                if case == 'wrong_unit':
                    args['unit'] = 'смена'
                if case == 'override':
                    data['unit_orders'] = [dict(turn=1, unit=GUARD, authority=OWNER, action='stop')]
                if case == 'stock':
                    data['stores']['мастерская']['grain'] = 1
                fixtures = {OWNER: {'1': {'steps': [stage('work', 'build_fort', args, 1)]}}}
                sim = Simulation(data)
                sim.strategy.configure({OWNER: MockAgent(fixtures)}, 'wait')
                sim.step()
                active = sim.strategy.plans[OWNER]
                if case in ('wrong_unit', 'remote'):
                    self.assertFalse(active['accepted'])
                    record = sim.strategy.records[active['record']]
                    self.assertEqual(record['metadata']['diagnostic']['code'], 'mandate')
                else:
                    self.assertEqual(active['status']['work'], 'done' if case == 'success' else 'failed')
                self.assertEqual(sim.stores['мастерская'].issued, 2 if case == 'success' else 0)
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_human_pause_does_not_advance_work_or_charge_twice(self):
        sim = Simulation(scenario('fortification_works'))
        sim.step()
        sim.strategy.configure({OWNER: HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        saved = sim.save()
        self.assertEqual(sim.stores['мастерская'].issued, 2)
        restored = Simulation.restore(saved)
        restored.strategy.configure({OWNER: HumanAgent()}, 'pause')
        restored.strategy.submit(MockAgent().decide(restored.strategy.context(
            OWNER, [], None, 'инициализация')).proposal)
        restored.step()
        self.assertEqual(restored.stores['мастерская'].issued, 4)
        self.assertEqual(restored.summary()['fortifications'][NODE]['level'], 1)
        self.assertEqual(restored.save(), Simulation.restore(restored.save()).save())

    def test_cli_and_replay_keep_identical_files(self):
        source = ROOT / 'scenarios' / 'fortification_works.json'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def cli(*args):
                result = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *args],
                                        cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            cli('validate', source)
            text = cli('run', source, '--turns', '3', '--strategy', PROFILE, '--save', 'start')
            self.assertIn('Форт · смена 1/2', text)
            state = json.loads(cli('inspect', 'start', '--actor', OWNER))
            self.assertEqual(state['fortifications'][NODE]['materials']['available'], 5)
            cli('resume', 'start', '--turns', '5', '--strategy', PROFILE, '--save', 'end')
            for flag, value in [('--strategy', PROFILE), ('--replay', 'end')]:
                cli('run', source, '--turns', '8', flag, value, '--save', 'check')
                self.assertEqual((root / 'check').read_bytes(), (root / 'end').read_bytes())


if __name__ == '__main__':
    unittest.main()
