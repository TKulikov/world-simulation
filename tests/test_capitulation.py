"""Проверки передачи военного контроля в ходе осады."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import unittest

from tests.test_wars import change
from turns import Simulation, read_json
from world_simulation.core.persistence import checkpoint
from world_simulation.forces.battles import OCCUPATION
from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.replay import ReplayAgent


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'fort_siege.json'
FORT = 'речные ворота'


def surrender(turn, recipient='wardens'):
    return dict(turn=turn, authority='garrison', unit='fort_guard', action='surrender',
                target=FORT, opponent=recipient)


class CapitulationTest(unittest.TestCase):
    def test_surrender_transfers_military_control_and_replays(self):
        data = read_json(SCENARIO)
        data['unit_orders'] = [data['unit_orders'][0], surrender(2), surrender(3)]
        data['actors']['observer'] = {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': []}
        actors = dict.fromkeys(data['actors'], MockAgent())
        sim = Simulation(data)
        sim.strategy.configure(actors, 'wait')
        sim.step()
        checkpoint = sim.save()
        sim.step()
        self.assertEqual(sim.contacts.claims[FORT][OCCUPATION], 'wardens')
        self.assertEqual(sim.map['places'][FORT]['owner'], 'garrison')
        self.assertEqual(sim.units.forms['fort_guard'].owner, 'garrison')
        self.assertEqual(sim.units.forms['fort_guard'].node, FORT)
        self.assertEqual(sim.units.forms['fort_guard'].combat, 2)
        self.assertNotIn('sieges', sim.snapshot()['units'])
        self.assertIn('siege_surrender', {event['kind'] for event in sim.summary()['changes']})
        self.assertFalse(any(entry['kind'] == 'siege_report' for entry in sim.strategy.evidence('garrison')))
        sim.step()
        for actor in ('garrison', 'wardens'):
            self.assertTrue(any(entry['kind'] == 'siege_report' for entry in sim.strategy.evidence(actor)))
        self.assertFalse(any(entry['kind'] == 'siege_report' for entry in sim.strategy.evidence('observer')))
        repeated, = [entry for entry in sim.current if entry['kind'] == 'unit_order']
        self.assertFalse(repeated['applied'])
        resumed = Simulation.restore(checkpoint)
        resumed.strategy.configure(actors, 'wait')
        resumed.run(2)
        self.assertEqual(resumed.save(), sim.save())
        replay = Simulation(data)
        replay.strategy.configure(dict.fromkeys(actors, ReplayAgent(sim.strategy.records.values())), 'wait')
        replay.run(3)
        self.assertEqual(replay.save(), sim.save())

    def test_surrender_requires_an_established_and_live_siege(self):
        fixture = read_json(SCENARIO)
        variants = (
            ('без осады', [surrender(2)]),
            ('осада в тот же ход', [fixture['unit_orders'][0], surrender(1)]),
            ('осада снята', [*fixture['unit_orders'], surrender(3)]),
        )
        for case, orders in variants:
            with self.subTest(case=case):
                data = {**fixture, 'unit_orders': orders}
                sim = Simulation(data)
                sim.run(orders[-1]['turn'])
                self.assertNotIn(FORT, sim.contacts.claims)
                result, = [row for row in sim.current
                           if row['kind'] == 'unit_order' and row['action'] == 'surrender']
                self.assertFalse(result['applied'])

    def test_competing_besiegers_prevent_surrender(self):
        data = read_json(SCENARIO)
        data['actors']['rivals'] = deepcopy(data['actors']['wardens'])
        data['formations']['rival_guard'] = dict(data['formations']['approach_guard'],
                                                 owner='rivals', node='запасной пост')
        data['units']['rival_guard'] = deepcopy(data['units']['approach_guard'])
        edge = 'западные ворота'
        endpoints = ['запасной пост', FORT]
        data['edges'][edge] = {'nodes': endpoints, 'cost': 1}
        data['routes']['дорога к крепости']['edges'].append(edge)
        data['map']['links'][edge] = dict(nodes=endpoints, source='Учебный сценарий',
                                         provenance='hypothesis', edge=edge)
        second_siege = dict(data['unit_orders'][0], authority='rivals', unit='rival_guard')
        data['unit_orders'] = [data['unit_orders'][0], second_siege, surrender(2)]
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(set(sim.units.sieges.active), {'approach_guard', 'rival_guard'})
        self.assertNotIn(FORT, sim.contacts.claims)
        result, = [row for row in sim.current if row['kind'] == 'unit_order']
        self.assertFalse(result['applied'])


def rule_fixture(garrison='stay', supplies='keep', fallback='capture', order_turns=True):
    data = read_json(SCENARIO)
    data['wars'] = {'river': {'parties': ['wardens', 'garrison'], 'initial': 'war',
                              'surrender': {'garrison': garrison, 'supplies': supplies,
                                            'fallback': fallback}}}
    data['depots']['гарнизонный склад'] = {
        'owner': 'garrison', 'node': FORT, 'profile': 'гарнизон',
        'stock': 12, 'field_issue_per_turn': 2,
    }
    data['units']['fort_guard']['reserve'] = 4
    data['unit_orders'] = ([data['unit_orders'][0], surrender(2)] if order_turns
                           else [data['unit_orders'][0]])
    return data


def add_exit_road(data):
    edge = 'северная тропа'
    endpoints = [FORT, 'запасной пост']
    data['edges'][edge] = {'nodes': endpoints, 'cost': 1}
    data['routes']['дорога к крепости']['edges'].append(edge)
    data['map']['links'][edge] = dict(nodes=endpoints, source='Учебный сценарий',
                                     provenance='hypothesis', edge=edge)


def add_watcher(data):
    data['formations']['watcher'] = dict(data['formations']['approach_guard'], node=FORT)
    data['units']['watcher'] = dict(data['units']['approach_guard'], reserve=0, capacity=8)


class CapitulationRulesTest(unittest.TestCase):
    def run_with_replay(self, data, turns):
        sim = Simulation(data)
        sim.run(turns)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        return sim

    def test_default_rule_without_surrender_block_is_unchanged(self):
        configured = rule_fixture('stay', 'keep')
        plain_data = deepcopy(configured)
        del plain_data['wars']['river']['surrender']
        configured_sim, plain_sim = Simulation(configured), Simulation(plain_data)
        configured_sim.run(3)
        plain_sim.run(3)
        self.assertEqual(configured_sim.snapshot(), plain_sim.snapshot())
        self.assertEqual(configured_sim.journal, plain_sim.journal)
        self.assertEqual(configured_sim.units.node_holder(FORT), 'wardens')

    def test_exit_disarm_and_capture_modes_and_exit_fallbacks(self):
        data = rule_fixture('exit', fallback='capture')
        add_exit_road(data)
        sim = self.run_with_replay(data, 3)
        self.assertEqual(sim.units.node_holder(FORT), 'wardens')
        self.assertEqual(sim.units.forms['fort_guard'].node, 'запасной пост')
        self.assertTrue(sim.units.forms['fort_guard'].troops)
        self.assertEqual(sim.units.retreats.prisoners.held, {})

        no_road = self.run_with_replay(rule_fixture('exit', fallback='disarm'), 2)
        self.assertEqual(no_road.units.forms['fort_guard'].node, FORT)
        self.assertEqual(no_road.units.forms['fort_guard'].troops, {})
        self.assertIn('unit_disarmed', {row['kind'] for row in no_road.current})

        captured = rule_fixture('capture')
        sim = Simulation(captured)
        sim.add_events({'war_events': [change(3, 'peace')]})
        sim.strategy.configure(dict.fromkeys(sim.scenario['actors'], MockAgent()), 'wait')
        sim.run(2)
        held = sim.summary()['prisoners']['river']['garrison']
        people = sum(held.values())
        self.assertGreater(people, 0)
        total = sim.summary()['wars']['river']['totals']
        self.assertEqual((total['captured']['garrison'], total['released']['garrison']), (people, 0))
        checkpoint_two = sim.save()
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertEqual(sim.summary()['prisoners'], {})
        self.assertEqual(sim.summary()['wars']['river']['totals']['released']['garrison'], people)
        self.assertIn('prisoners_released', {row['kind'] for row in sim.current})
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        replay = Simulation(sim.scenario)
        replay.strategy.configure(
            dict.fromkeys(captured['actors'], ReplayAgent(sim.strategy.records.values())), 'wait')
        replay.run(3)
        self.assertEqual(replay.save(), sim.save())

        disarmed_data = rule_fixture('disarm', 'transfer')
        disarmed_data['unit_orders'].append(
            dict(turn=3, authority='garrison', unit='fort_guard', action='rest', target=FORT))
        disarmed_data['unit_orders'].append(
            dict(turn=4, authority='garrison', unit='fort_guard', action='resupply',
                 target='гарнизонный склад'))
        sim = Simulation(disarmed_data)
        sim.run(4)
        form = sim.units.forms['fort_guard']
        self.assertEqual((form.node, form.troops), (FORT, {}))
        self.assertEqual(sim.units.units['fort_guard'].readiness, 0)
        orders = {entry['action']: entry['applied'] for turn in sim.journal
                  for entry in turn['entries'] if entry['kind'] == 'unit_order'
                  and entry['subject'] == 'fort_guard' and entry['action'] in ('rest', 'resupply')}
        self.assertEqual(orders, {'rest': False, 'resupply': False})
        personnel = sim.summary()['personnel']['garrison']['branches']
        demobilized = sum(row.get('demobilized', 0) for row in personnel.values())
        self.assertEqual(demobilized, 20)
        self.assertEqual(sim.summary()['wars']['river']['totals']['surrenders'], 1)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_supply_access_modes_and_post_rotation_after_surrender(self):
        for supplies, rest_ok, reserve_after, watcher_ok in (
                ('keep', True, 4, False),
                ('transfer', False, 3, True),
                ('shared', True, 4, True)):
            with self.subTest(supplies=supplies):
                data = rule_fixture('stay', supplies)
                add_watcher(data)
                data['unit_orders'] += [
                    dict(turn=3, authority='garrison', unit='fort_guard', action='rest', target=FORT),
                    dict(turn=4, authority='garrison', unit='fort_guard', action='resupply',
                         target='гарнизонный склад'),
                    dict(turn=3, authority='wardens', unit='watcher', action='resupply',
                         target='гарнизонный склад'),
                ]
                sim = self.run_with_replay(data, 4)
                orders = {(turn['turn'], entry['subject'], entry['action']): entry['applied']
                          for turn in sim.journal for entry in turn['entries']
                          if entry['kind'] == 'unit_order'}
                self.assertEqual(orders[(3, 'fort_guard', 'rest')], rest_ok)
                self.assertEqual(orders[(4, 'fort_guard', 'resupply')], supplies == 'shared')
                self.assertEqual(orders[(3, 'watcher', 'resupply')], watcher_ok)
                reserve_at_three = sim.journal[2]['state']['units']['units']['fort_guard']['reserve']
                self.assertEqual(reserve_at_three, reserve_after)
                expected_owner = 'garrison' if supplies == 'keep' else 'wardens'
                self.assertEqual(sim.depots['гарнизонный склад'].owner, expected_owner)

        post_data = rule_fixture('exit', 'keep')
        add_exit_road(post_data)
        post_data['formations']['fort_relief'] = dict(post_data['formations']['fort_guard'])
        post_data['units']['fort_relief'] = dict(post_data['units']['fort_guard'])
        post_data['posts'] = {'пост ворот': {'owner': 'garrison', 'node': FORT,
                                           'roster': ['fort_guard', 'fort_relief']}}
        action = SimpleNamespace(resource='пост ворот')
        fresh = Simulation(post_data)
        self.assertTrue(fresh.contacts.rotate('garrison', action))
        sim = self.run_with_replay(post_data, 2)
        self.assertIsNone(sim.contacts.holders['пост ворот'])
        self.assertFalse(sim.contacts.rotate('garrison', action))
        self.assertIn('post_vacated', {row['kind'] for row in sim.journal[1]['entries']})

    def test_pf2e_and_invalid_rules_and_restore_tampering(self):
        data = rule_fixture('stay', 'transfer')
        data['scale_events'] = [dict(turn=2, node=FORT, scale='pf2e')]
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.units.node_holder(FORT), 'garrison')
        self.assertEqual(sim.depots['гарнизонный склад'].owner, 'garrison')
        self.assertNotIn('siege_surrender', {row['kind'] for row in sim.current})
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        for bad in ({'garrison': 'fly'}, {'supplies': 'burn'}, {'fallback': 'fly'},
                    {'garrison': 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Simulation(rule_fixture(**bad))

        sim = Simulation(rule_fixture('stay', 'transfer'))
        sim.run(2)
        saved = sim.save()
        saved.pop('checksum')
        saved['state']['depots']['гарнизонный склад']['owner'] = 'garrison'
        saved['journal'][-1]['state']['depots']['гарнизонный склад']['owner'] = 'garrison'
        with self.assertRaisesRegex(ValueError, 'складам|баланс|журнал'):
            Simulation.restore(checkpoint(saved))

        disarm = Simulation(rule_fixture('disarm'))
        disarm.run(2)
        broken = disarm.save()
        broken.pop('checksum')
        broken['journal'][-1]['entries'] = [
            row for row in broken['journal'][-1]['entries'] if row['kind'] != 'unit_disarmed']
        with self.assertRaisesRegex(ValueError, 'баланс|численности|формирован'):
            Simulation.restore(checkpoint(broken))


if __name__ == '__main__':
    unittest.main()
