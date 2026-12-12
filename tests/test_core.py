"""Автономный прогон нейтрального сценария без данных кампании."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest

from turns import Simulation, read_json


ROOT = Path(__file__).resolve().parents[1]


class CoreTest(unittest.TestCase):
    def test_river_crossing_runs_and_replays_from_clean_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = root / 'engine'
            engine.mkdir()
            workspace = root / 'workspace'
            workspace.mkdir()
            shutil.copyfile(ROOT / 'turns.py', engine / 'turns.py')
            shutil.copytree(ROOT / 'world_simulation', engine / 'world_simulation',
                            ignore=shutil.ignore_patterns('__pycache__'))
            scenario = workspace / 'scenario.json'
            profile = workspace / 'profile.json'
            shutil.copyfile(ROOT / 'scenarios' / 'river_crossing.json', scenario)
            shutil.copyfile(ROOT / 'profiles' / 'river_crossing_mock.json', profile)

            def cli(*args):
                result = subprocess.run(
                    [sys.executable, '-B', '-E', str(engine / 'turns.py'), *args],
                    cwd=workspace, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

            def saved(name):
                return json.loads((workspace / name).read_text(encoding='utf-8'))

            cli('validate', scenario.name)
            cli('run', scenario.name, '--days', '3', '--strategy', profile.name, '--save', 'initial.json')
            initial = saved('initial.json')
            self.assertEqual(initial['pending_days'], 1)
            self.assertEqual(initial['state']['caravans']['обоз']['cargo'], 3)
            cli('resume', 'initial.json', '--days', '9', '--strategy', profile.name, '--save', 'resumed.json')
            cli('run', scenario.name, '--turns', '6', '--replay', 'resumed.json', '--save', 'replayed.json')
            resumed = saved('resumed.json')
            self.assertEqual(saved('replayed.json'), resumed)
            self.assertEqual(resumed['journal'][-1]['end'], '0100-05-12')
            battle, = [entry for turn in resumed['journal'] for entry in turn['entries']
                       if entry['kind'] == 'battle']
            self.assertEqual(battle['sides'], {'east': ['east_guard'], 'west': ['west_patrol']})
            self.assertEqual(battle['winner'], 'east')
            self.assertTrue(battle['combat_losses'])
            state = resumed['state']
            self.assertEqual(state['caravans']['обоз']['cargo'], 0)
            self.assertEqual(state['stores']['западный амбар']['grain'], 3)
            self.assertEqual(state['stores']['восточный амбар']['grain'], 2)
            self.assertEqual(state['stores']['восточный амбар']['issued'], 3)

            script = dedent("""
                import json
                from pathlib import Path
                import sys

                sys.path.insert(0, sys.argv[1])
                from turns import Simulation
                from world_simulation import Simulation as PackageSimulation
                from world_simulation.strategy.settings import _ENV_FILE

                assert PackageSimulation is Simulation
                assert _ENV_FILE == Path(sys.argv[1]).resolve() / '.env'

                scenario = json.loads(Path('scenario.json').read_text(encoding='utf-8'))
                sim = Simulation(scenario)
                sim.run(6)
                assert sim.balance_ok()
                assert sim.inventory_totals() == {'provisions': 8}
                assert sim.stores['восточный амбар'].issued == 3
                assert sim.units.forms['west_patrol'].node == 'западный берег'
            """)
            api = subprocess.run([sys.executable, '-B', '-I', '-c', script, str(engine)],
                                 cwd=workspace, capture_output=True, text=True)
            self.assertEqual(api.returncode, 0, api.stderr)


    def test_council_uses_scenario_actors_reports_and_presence(self):
        data = read_json(ROOT / 'scenarios' / 'river_crossing.json')
        data['actors']['west']['resources'] = {'treasury': 4}
        data['government_profiles'] = {
            'west': dict(source='Устав переправы', succession='election', autonomy='forces',
                         reserve='treasury', center='Совет', local='Службы',
                         offices={'head': 'Глава', 'deputy': 'Заместитель'})
        }
        data['council_mandate'] = dict(
            version=1, actor='west', target='переправа', chair='harbor', command='harbor',
            quorum=1, majority=1, support_threshold=40, service_floor=4, report_age=2,
            report_confidence=60, emergency_vacancies=1, successor_resource='treasury',
            evidence_source='решение совета переправы',
            opportunity_facts=['crossing_clear', 'crossing_closed'],
            threat_facts=['rising_water', 'falling_water'],
            houses={'harbor': dict(name='Пристань', head='head', deputy='deputy',
                                   preference=0, opportunity=50, shortage=0, threat=30,
                                   deputy_preference=0, work='repair', motive='Удержать переправу',
                                   units=['west_patrol'])},
        )
        data['crises'] = {
            'occupation': dict(subject='west', node='переправа', source='Устав переправы',
                               mode='formation_presence', earliest=1, interval=2, effects={},
                               witnesses={'east': 1}, presence_required='Дозор ещё не прибыл'),
        }
        data['crisis_orders'] = [dict(turn=1, crisis='occupation', decision='activate')]
        data['unit_orders'] = [
            dict(turn=turn, authority='west', unit='west_patrol', action='move', target='переправа')
            for turn in (1, 2)
        ]
        sim = Simulation(data)
        report = dict(actor='west', id='sighting', turn=2, observed=2, source='Дозор',
                      statement='Переправа открыта', fact='crossing_clear', confidence=90,
                      status='observed')
        with self.assertRaisesRegex(ValueError, 'Неизвестный измеримый факт'):
            sim.add_events({'actor_reports': [dict(report, actor='east')]})
        sim.add_events({'actor_reports': [report]})
        sim.step()
        self.assertFalse(sim.politics.mandate.vote['authorized'])
        self.assertEqual(sim.units.forms['west_patrol'].node, 'западный берег')
        self.assertEqual(sim.world.fronts['occupation'].status, 'possible')
        self.assertTrue(any(entry['kind'] == 'front_blocked' for entry in sim.journal[0]['entries']))
        sim.step()
        self.assertTrue(sim.politics.mandate.vote['authorized'])
        self.assertEqual(sim.units.forms['west_patrol'].node, 'переправа')
        self.assertEqual(sim.world.fronts['occupation'].status, 'possible')
        self.assertIn('решение совета переправы', {item['source'] for item in sim.strategy.evidence('west')})
        self.assertNotIn('решение совета переправы', {item['source'] for item in sim.strategy.evidence('east')})
        resumed = Simulation.restore(sim.save())
        resumed.step()
        self.assertEqual(resumed.world.fronts['occupation'].status, 'active')
        sim.step()
        self.assertEqual(resumed.save(), sim.save())


if __name__ == '__main__':
    unittest.main()
