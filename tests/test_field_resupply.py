"""Выдача в дорогу после содержания и работа с приказами контроллера."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import ROOT, scenario, stage
from turns import Simulation
from world_simulation.core.persistence import checkpoint, save_json
from world_simulation.forces.battles import OCCUPATION
from world_simulation.strategy.plans import MAX_CONTEXT_BYTES
from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.replay import ReplayAgent


NORTH = 'северная группа'
SOUTH = 'южная группа'
OWNER = 'артель'
BASE = 'склад посёлка'
SHELTER = 'приют'
PROFILE = 'походный'


def refill(unit, turn=1, target=BASE):
    return dict(turn=turn, authority=OWNER, unit=unit, action='resupply', target=target)


def at_base(stock=12, limit=5):
    data = scenario('expedition_supply')
    data['depots'][BASE].update(stock=stock, field_issue_per_turn=limit)
    for unit in data['units'].values():
        unit['reserve'] = 0
    data['unit_orders'] = [refill(SOUTH), refill(NORTH)]
    return data


def controlled():
    data = scenario('expedition_supply')
    data['unit_orders'] = data['unit_orders'][:4]
    fixtures = {OWNER: {
        '1': {'review_turn': 5},
        '5': {'steps': [stage('stock', 'resupply', dict(unit=SOUTH, depot=SHELTER), 5),
                        stage('go', 'march', dict(unit=SOUTH, node='озеро'), 6, ['stock'])]},
    }}
    return data, fixtures


def events(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


class FieldResupplyTest(unittest.TestCase):
    def test_shared_limit_follows_upkeep_and_resets_after_save(self):
        data = at_base()
        data['unit_orders'].extend((refill(NORTH, 2), refill(SOUTH, 2)))
        sim = Simulation(data)
        sim.step()
        self.assertEqual([(row['subject'], row['amount']) for row in events(sim, 'unit_resupplied')],
                         [(NORTH, 4), (SOUTH, 1)])
        self.assertEqual(sim.consumed_supply, {PROFILE: 2})
        self.assertEqual(sim.depots[BASE].stock, 5)
        restored = Simulation.restore(sim.save())
        sim.step()
        restored.step()
        self.assertEqual(restored.save(), sim.save())
        self.assertEqual(events(sim, 'unit_resupply_blocked')[0]['reason'], 'full')
        self.assertEqual(events(sim, 'unit_resupplied')[0]['amount'], 3)
        self.assertEqual(sim.consumed_supply, {PROFILE: 4})
        self.assertEqual(sim.depots[BASE].stock, 0)
        self.assertTrue(sim.balance_ok())

    def test_no_transfer_beyond_stock_limit_or_before_feeding_the_second_group(self):
        for stock, limit, first, reason in ((12, 2, 2, 'limit'), (5, 9, 3, 'stock'), (2, 9, 0, 'stock')):
            with self.subTest(stock=stock, limit=limit):
                sim = Simulation(at_base(stock, limit))
                sim.step()
                self.assertEqual(sim.units.units[NORTH].reserve, first)
                self.assertEqual(sim.units.units[SOUTH].reserve, 0)
                self.assertEqual(sim.depots[BASE].stock, stock - 2 - first)
                self.assertEqual(events(sim, 'unit_resupply_blocked')[-1]['reason'], reason)
                self.assertFalse(events(sim, 'unit_shortage'))
                self.assertTrue(sim.balance_ok())

    def test_owner_or_free_authorization_and_local_access_required(self):
        for reason in ('free', 'not_authorized', 'price', 'profile', 'elsewhere', 'pf2e', 'occupied'):
            with self.subTest(reason=reason):
                data = at_base()
                data['wallets']['хозяин'] = 0
                data['depots'][BASE].update(owner='хозяин', authorized=[OWNER])
                if reason == 'not_authorized':
                    data['depots'][BASE]['authorized'] = []
                if reason == 'price':
                    data['depots'][BASE]['price'] = 1
                if reason == 'profile':
                    data['depots'][BASE]['profile'] = 'другой'
                if reason == 'elsewhere':
                    data['depots'][BASE]['node'] = 'озеро'
                if reason == 'pf2e':
                    data['scale_events'] = [dict(turn=1, node='посёлок', scale='pf2e')]
                sim = Simulation(data)
                if reason == 'occupied':
                    sim.contacts.claims['посёлок'] = {OCCUPATION: 'третья сторона'}
                sim.step()
                self.assertEqual(bool(events(sim, 'unit_resupplied')), reason == 'free')
                self.assertEqual(all(row['applied'] for row in events(sim, 'unit_order')), reason == 'free')
                fields = sim.inspect(OWNER, False)['formations'][NORTH].get('field_issue_per_turn', {})
                self.assertEqual(fields, {BASE: 5} if reason == 'free' else {})
                self.assertTrue(sim.balance_ok())

    def test_missed_issue_bars_loading_until_a_full_issue_is_available(self):
        data = at_base(stock=1)
        data['rations_per_supply'][PROFILE] = 5
        data['units'][NORTH]['reserve'] = 1
        sim = Simulation(data)
        sim.step()
        self.assertEqual(len(events(sim, 'unit_shortage')), 2)
        self.assertEqual(sim.depots[BASE].stock, 1)
        self.assertEqual(sim.units.units[NORTH].reserve, 1)
        self.assertFalse(events(sim, 'unit_resupplied'))
        self.assertTrue(sim.balance_ok())

    def test_march_in_progress_cannot_draw_from_last_node(self):
        data = at_base()
        data['edges']['подъём']['cost'] = 3
        data['units'][NORTH]['reserve'] = 3
        data['unit_orders'] = [dict(turn=1, authority=OWNER, unit=NORTH, action='march', target='озеро'),
                               refill(NORTH, 2)]
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.units.units[NORTH].progress, 2)
        self.assertEqual(sim.units.units[NORTH].reserve, 1)
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertNotIn('field_issue_per_turn', sim.summary()['formations'][NORTH])

    def test_validation_and_saved_limit(self):
        for value in (True, -1, 2.5, None, '0'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'field_issue_per_turn'):
                Simulation(at_base(limit=value))
        sim = Simulation(scenario('expedition_supply'))
        for change in (dict(target=BASE), dict(target='нет'), dict(target=[]), dict(authority='чужой'),
                       dict(troop='пешие'), dict(share={}), dict(when={'supply_crisis': True})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                sim.add_events({'unit_orders': [dict(refill(NORTH, 7, SHELTER), **change)]})
        sim.run(3)
        self.assertNotIn('field_issue_per_turn', sim.snapshot()['depots'][BASE])
        for fields, value, message in (
                (('depots', SHELTER, 'field_issue_per_turn'), 100, 'лимит'),
                (('depots', SHELTER, 'node'), 'озеро', 'узел'),
                (('depots', SHELTER, 'profile'), 'другой', 'профиль'),
                (('units', 'units', SOUTH, 'profile'), 'другой', 'профиль')):
            save = sim.save()
            del save['checksum']
            for state in (save['state'], save['journal'][-1]['state']):
                for field in fields[:-1]:
                    state = state[field]
                state[fields[-1]] = value
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, message):
                Simulation.restore(checkpoint(save))

    def test_strategic_order_and_scenario_compete_after_all_regular_issues(self):
        data = at_base(limit=4)
        data['unit_orders'] = [refill(NORTH)]
        agent = MockAgent({OWNER: {'1': {'steps': [stage('get', 'resupply', dict(unit=SOUTH, depot=BASE), 1)]}}})
        sim = Simulation(data)
        sim.strategy.configure({OWNER: agent}, 'wait')
        sim.step()
        self.assertEqual(sim.strategy.plans[OWNER]['status'], {'get': 'failed'})
        self.assertEqual(events(sim, 'unit_resupplied')[0]['subject'], NORTH)
        self.assertEqual(events(sim, 'unit_resupply_blocked')[0]['reason'], 'limit')
        self.assertEqual(sim.consumed_supply, {PROFILE: 2})
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_controller_only_uses_local_options_and_explicit_orders_take_priority(self):
        for case in ('unknown', 'other_unit', 'explicit'):
            with self.subTest(case=case):
                data, fixtures = controlled()
                data['actors']['наблюдатель'] = dict(provenance='example', goals=[], resources={}, actions=[])
                args = fixtures[OWNER]['5']['steps'][0]['args']
                if case == 'unknown':
                    args['depot'] = BASE
                elif case == 'other_unit':
                    args['unit'] = NORTH
                else:
                    data['unit_orders'].append(dict(turn=5, unit=SOUTH, authority=OWNER, action='stop'))
                sim = Simulation(data)
                sim.strategy.configure({OWNER: MockAgent(fixtures)}, 'wait')
                sim.run(5)
                self.assertFalse(events(sim, 'unit_resupplied'))
                self.assertEqual(sim.units.units[SOUTH].reserve, 0)
                self.assertEqual(sim.depots[SHELTER].stock, 4)
                record = sim.strategy.records[sim.strategy.plans[OWNER]['record']]
                if case == 'explicit':
                    self.assertEqual(sim.strategy.plans[OWNER]['status']['stock'], 'failed')
                else:
                    self.assertEqual(record['metadata']['diagnostic']['path'], 'steps[0].args.depot')
                observer = json.loads(sim.strategy.context('наблюдатель', [], None, 'проверка').json)
                self.assertNotIn('resupply', observer['operations'])
                self.assertNotIn('troop_types', observer)
                self.assertFalse(observer['units'])

    def test_planned_refill_can_unlock_a_march_on_the_next_turn_and_replay(self):
        data, fixtures = controlled()
        sim = Simulation(data)
        agent = MockAgent(fixtures)
        sim.strategy.configure({OWNER: agent}, 'wait')
        sim.run(5)
        self.assertEqual(sim.strategy.plans[OWNER]['status'], {'stock': 'done', 'go': 'ready'})
        record = sim.strategy.records[sim.strategy.plans[OWNER]['record']]
        view = json.loads(record['context'][3])
        self.assertEqual(view['units'][SOUTH]['field_issue_per_turn'], {SHELTER: 4})
        self.assertEqual(view['units'][SOUTH]['upkeep'], 2)
        self.assertEqual(view['units'][SOUTH]['reserve_turns'], 0)
        self.assertEqual(view['troop_types']['верховые']['rations'], 3)
        self.assertEqual(view['troop_types']['пешие']['rations'], 1)
        resumed = Simulation.restore(sim.save())
        resumed.strategy.configure({OWNER: agent}, 'wait')
        resumed.run(3)
        sim.run(3)
        self.assertEqual(sim.units.forms[SOUTH].node, 'озеро')
        self.assertEqual(resumed.save(), sim.save())
        for record in sim.strategy.records.values():
            self.assertLessEqual(len(record['context'][3].encode()), MAX_CONTEXT_BYTES)
        replay = Simulation(data)
        replay.strategy.configure({OWNER: ReplayAgent(sim.strategy.records.values())}, 'wait')
        replay.run(8)
        self.assertEqual(replay.save(), sim.save())

    def test_cli_resume_and_byte_replay(self):
        data, fixtures = controlled()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            save_json(root / 'expedition.json', data)
            save_json(root / 'profile.json', {'provider': 'mock', 'mock': fixtures})

            def cli(*args):
                result = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *args],
                                        cwd=root, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            cli('validate', 'expedition.json')
            log = cli('run', 'expedition.json', '--turns', '4', '--strategy', 'profile.json', '--save', 'start')
            self.assertIn('пайков 14 · расход 2', log)
            view = json.loads(cli('inspect', 'start', '--actor', OWNER))
            self.assertEqual(view['formations'][SOUTH]['field_issue_per_turn'], {SHELTER: 4})
            log = cli('resume', 'start', '--turns', '4', '--strategy', 'profile.json', '--save', 'end')
            self.assertIn('приют · получено 4', log)
            for flag, path in (('--strategy', 'profile.json'), ('--replay', 'end')):
                cli('run', 'expedition.json', '--turns', '8', flag, path, '--save', 'check')
                self.assertEqual((root / 'check').read_bytes(), (root / 'end').read_bytes())
