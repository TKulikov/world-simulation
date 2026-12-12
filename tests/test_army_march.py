"""Марш колонны, доступность дороги, контроллер и детерминированное продолжение."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import ROOT, scenario, stage
from turns import Simulation, read_json
from world_simulation.core.persistence import checkpoint, save_json
from world_simulation.forces.battles import OCCUPATION
from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.replay import ReplayAgent


UNIT = 'полк'
POST = 'застава'
JUNCTION = 'развилка'
ROAD = 'дорога на заставу'


def early_march():
    data = scenario('army_march')
    data['unit_orders'] = data['unit_orders'][:1]
    return data


def extra_road(data, key, a, b, cost):
    data['edges'][key] = dict(nodes=[a, b], cost=cost)
    data['routes']['тракт']['edges'].append(key)


def events(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


def controlled():
    data = scenario('army_march')
    data['unit_orders'] = data['unit_orders'][1:2]
    fixtures = {'west': {
        '1': {'steps': [stage('out', 'march', dict(unit=UNIT, node=POST), 1)]},
        '5': {'steps': [
            stage('locals', 'reinforce', dict(unit=UNIT, troop='ополченцы'), 5),
            stage('specialists', 'reinforce', dict(unit=UNIT, troop='лучники'), 6, ['locals']),
            stage('recover', 'rest', dict(unit=UNIT), 10, ['specialists']),
        ]},
        '11': {'steps': [stage('back', 'march', dict(unit=UNIT, node='лагерь'), 11)]},
    }}
    return data, fixtures


class ArmyMarchTest(unittest.TestCase):
    def test_column_replans_at_waypoint_and_survives_reload_on_either_edge(self):
        data = early_march()
        data['nodes'].append('обход')
        extra_road(data, 'на обход', JUNCTION, 'обход', 3)
        extra_road(data, 'с обхода', 'обход', POST, 2)
        data['events'] = [dict(turn=3, edge=ROAD, open=False)]
        direct = Simulation(data)
        direct.run(5)
        sim = Simulation(data)
        for turn in range(1, 6):
            sim = Simulation.restore(json.loads(json.dumps(sim.save())))
            sim.step()
            if turn == 1:
                plan, = events(sim, 'unit_march')
                self.assertEqual((plan['path'], plan['speed'], plan['turns']), ([JUNCTION, POST], 2, 3))
                self.assertEqual(sim.units.units[UNIT].progress, 2)
                self.assertEqual(sim.units.units[UNIT].reserve, 22)
            if turn == 2:
                self.assertEqual(sim.units.forms[UNIT].node, JUNCTION)
                self.assertEqual(sim.units.marches[UNIT].path, [POST])
            if turn == 3:
                plan, = events(sim, 'unit_march')
                self.assertEqual(plan['path'], ['обход', POST])
                self.assertEqual(sim.units.units[UNIT].progress, 2)
        self.assertEqual(sim.units.forms[UNIT].node, POST)
        self.assertFalse(sim.units.marches)
        self.assertEqual(sim.units.units[UNIT].reserve, 16)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), direct.save())

    def test_shortest_time_accounts_for_rounding_each_edge(self):
        data = early_march()
        # Три коротких участка стоят 3, но требуют трёх ходов. Два участка по 2 быстрее.
        data['nodes'].extend(['пост', 'брод'])
        data['edges']['лесная дорога']['cost'] = 1
        data['edges'][ROAD].update(nodes=[JUNCTION, 'брод'], cost=1)
        extra_road(data, 'от брода', 'брод', POST, 1)
        extra_road(data, 'срез', 'лагерь', 'пост', 2)
        extra_road(data, 'дальше', 'пост', POST, 2)
        extra_road(data, 'параллельный', 'лагерь', 'пост', 7)
        sim = Simulation(data)
        sim.step()
        self.assertEqual(events(sim, 'unit_march')[0]['turns'], 2)
        self.assertEqual(sim.units.forms[UNIT].node, 'пост')
        sim.step()
        self.assertEqual(sim.units.forms[UNIT].node, POST)

    def test_stop_closure_or_change_of_control_prevents_auto_resume(self):
        for obstacle in ('stop', 'closed', 'control', 'permit', 'detail', 'supply'):
            with self.subTest(obstacle=obstacle):
                data = early_march()
                if obstacle == 'stop':
                    data['unit_orders'].append(dict(turn=2, authority='west', unit=UNIT, action='stop'))
                if obstacle == 'closed':
                    data['events'] = [dict(turn=2, edge='лесная дорога', open=False),
                                      dict(turn=3, edge='лесная дорога', open=True)]
                if obstacle == 'permit':
                    data['routes']['тракт']['authorized'] = ['east']
                if obstacle == 'detail':
                    data['scale_events'] = [dict(turn=1, scale='pf2e', node=POST)]
                if obstacle == 'supply':
                    data['units'][UNIT]['reserve'] = 2
                sim = Simulation(data)
                sim.step()
                if obstacle == 'control':
                    sim.contacts.claims[JUNCTION] = {OCCUPATION: 'east'}
                sim.run(4)
                self.assertFalse(sim.units.marches)
                self.assertEqual(sim.units.forms[UNIT].node, 'лагерь')
                self.assertIsNone(sim.units.units[UNIT].target)
                self.assertEqual(sim.units.units[UNIT].progress, 0)

    def test_opposite_columns_meet_only_on_reaching_the_same_section(self):
        data = scenario('formations_at_crossing')
        data['edges']['переправа']['cost'] = 5
        for unit in data['units'].values():
            unit.update(reserve=10, capacity=10)
        sim = Simulation(data)
        rng = sim.contacts.rng.getstate()
        sim.run(2)
        self.assertFalse(events(sim, 'contact'))
        self.assertEqual(sim.contacts.rng.getstate(), rng)
        self.assertEqual(sim.units.units['academy_watch'].progress, 2)
        sim = Simulation.restore(sim.save())
        sim.step()
        contact, = events(sim, 'contact')
        self.assertEqual(contact['winner'], 'workshop')
        self.assertEqual(contact['troop_losses'], {'academy_watch': {'standard': 4},
                                                   'guild_watch': {'standard': 2}})
        self.assertIsNone(sim.units.units['academy_watch'].target)
        self.assertEqual(sim.units.units['guild_watch'].progress, 3)
        self.assertEqual(sim.units.units['guild_watch'].readiness, 1.8)
        self.assertFalse(any(row.get('kind') == 'contact_report' for row in sim.strategy.evidence('academy')))
        sim.step()
        for owner, unit, lost in (('academy', 'academy_watch', 4), ('workshop', 'guild_watch', 2)):
            report, = [row for row in sim.inspect(owner, False)['evidence'] if row.get('kind') == 'contact_report']
            self.assertEqual((report['turn'], report['observed'], report['unit']), (4, 3, unit))
            self.assertEqual(report['edge'], 'переправа')
            self.assertEqual(report['troop_losses'], {'standard': lost})
            self.assertEqual(report['headcount'], 20 - lost)
        sim.step()
        self.assertEqual(sim.units.forms['guild_watch'].node, 'А')

    def test_slowest_group_limits_assault_and_emergency_retreat(self):
        data = early_march()
        data['formations'][UNIT].update(node=POST, troops={'профессионалы': 119, 'ополченцы': 1})
        data['edges']['подход к реке']['cost'] = 2
        data['unit_orders'] = [dict(turn=1, unit=UNIT, authority='west', action='attack',
                                    target='переправа', opponent='east')]
        sim = Simulation(data)
        sim.step()
        self.assertFalse(events(sim, 'battle'))
        self.assertEqual(sim.units.units[UNIT].progress, 1)
        sim.step()
        self.assertTrue(events(sim, 'battle'))
        data['units'][UNIT]['reserve'] = 0
        data['depots'] = {}
        data['supply_crises'] = {'полевой': dict(decision_after=1, withdraw_to=[JUNCTION])}
        data['unit_orders'] = [dict(turn=2, unit=UNIT, authority='west', action='retreat', target=JUNCTION)]
        for slow in (True, False):
            if not slow:
                data['formations'][UNIT]['troops'] = {'профессионалы': 120}
            sim = Simulation(data)
            sim.run(2)
            self.assertEqual(sim.units.forms[UNIT].node, POST if slow else JUNCTION)

    def test_invalid_march_save_and_invalid_orders(self):
        sim = Simulation(early_march())
        sim.step()
        for path in ([POST], [], [JUNCTION, 'лагерь'], [JUNCTION, 'нет узла']):
            save = sim.save()
            del save['checksum']
            for state in (save['state'], save['journal'][-1]['state']):
                state['units']['marches'][UNIT]['path'] = path
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'маршрут'):
                Simulation.restore(checkpoint(save))
        for fields in (dict(authority='east'), dict(via=[JUNCTION]), dict(target='missing'), dict(share={})):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                sim.add_events({'unit_orders': [dict(early_march()['unit_orders'][0], turn=3, **fields)]})

    def test_commander_visibility_pending_stages_and_replay(self):
        data, fixtures = controlled()
        sim = Simulation(data)
        agent = MockAgent(fixtures)
        sim.strategy.configure({'west': agent}, 'wait')
        sim.run(2)
        self.assertEqual(sim.strategy.plans['west']['status']['out'], 'moving')
        sim.step()
        self.assertEqual(sim.strategy.plans['west']['status']['out'], 'done')
        sim.run(3)
        self.assertEqual(sim.strategy.plans['west']['status']['specialists'], 'recruiting')
        self.assertEqual(sim.units.reinforcement_transfers[UNIT].due, 9)
        decision, = [r for r in sim.strategy.records.values() if r['turn'] == 5]
        view = json.loads(decision['context'][3])
        self.assertEqual(set(view['units']), {UNIT})
        self.assertEqual(view['units'][UNIT]['headcount'], 128)
        self.assertEqual(view['units'][UNIT]['speed'], 2)
        self.assertEqual(view['units'][UNIT]['recruitment']['лучники']['vacancies'], 5)
        self.assertEqual(view['troop_types']['ополченцы']['speed'], 1)
        self.assertEqual(view['troop_types']['ополченцы']['quality'], 50)
        self.assertEqual(view['evidence'][0]['branch_losses'], {'пехота': 27, 'стрелки': 5})
        self.assertEqual(set(sim.inspect('east', False)['formations']), {'охрана'})
        self.assertNotIn('обученные стрелки', json.dumps(sim.inspect('east', False), ensure_ascii=False))
        resumed = Simulation.restore(sim.save())
        resumed.strategy.configure({'west': agent}, 'wait')
        resumed.run(10)
        sim.run(10)
        self.assertEqual(resumed.save(), sim.save())
        self.assertEqual(sim.units.forms[UNIT].node, 'лагерь')
        self.assertEqual(sim.units.units[UNIT].readiness, 1.7)
        replay = Simulation(data)
        replay.strategy.configure({'west': ReplayAgent(sim.strategy.records.values())}, 'wait')
        replay.run(16)
        self.assertEqual(replay.save(), sim.save())

    def test_cli_resume_and_byte_replay_with_pending_specialists(self):
        data, fixtures = controlled()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            save_json(root / 'scenario.json', data)
            save_json(root / 'orders.json', {'actors': {'west': 'mock'}, 'mock': fixtures, 'fallback': 'wait'})

            def cli(*args):
                result = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *args],
                                        cwd=root, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            cli('validate', 'scenario.json')
            output = cli('run', 'scenario.json', '--turns', '6', '--strategy', 'orders.json', '--save', 'start.json')
            self.assertIn('профессионалы −27', output)
            self.assertEqual(read_json(root / 'start.json')['turn'], 6)
            cli('resume', 'start.json', '--turns', '10', '--strategy', 'orders.json', '--save', 'final.json')
            cli('run', 'scenario.json', '--turns', '16', '--replay', 'final.json', '--save', 'replay.json')
            self.assertEqual((root / 'final.json').read_bytes(), (root / 'replay.json').read_bytes())
