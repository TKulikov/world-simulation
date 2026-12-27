import copy
import dataclasses
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import scenario
from world_simulation.actors.choices import Choice
from world_simulation.core.persistence import checkpoint
from world_simulation.core.simulation import Simulation
from world_simulation.forces.battles import OCCUPATION
from world_simulation.strategy.context import ContextBuilder


ROOT = Path(__file__).resolve().parents[1]


def fog_scenario():
    return scenario('fog_front')


def run_mock_profile(scenario_data, turns):
    from world_simulation.strategy.providers import configure_strategy
    profile = json.loads(Path(ROOT / 'profiles' / 'fog_front_mock.json').read_text(encoding='utf-8'))
    sim = Simulation(scenario_data)
    configure_strategy(sim, profile, False, None)
    sim.run(turns)
    return sim


class FogRoadsTest(unittest.TestCase):
    def test_unknown_closure_hidden_until_observed_and_delivered(self):
        sim = Simulation(fog_scenario())
        sim.run(2)
        self.assertIn('e_mp', sim.closed)
        ctx_turn3 = json.loads(sim.strategy.briefing.context('west', [], None, 'т').json)
        self.assertNotIn('e_mp', ctx_turn3['closed_edges'])
        self.assertIn('map_edges', ctx_turn3)

        sim.run(2)
        self.assertIn('e_mp', sim.recon.known_closed_edges('west'))
        ctx_later = json.loads(sim.strategy.briefing.context('west', [], None, 'т').json)
        self.assertIn('e_mp', ctx_later['closed_edges'])
        self.assertIn('e_mp', ctx_later['road_knowledge'])
        self.assertFalse(ctx_later['road_knowledge']['e_mp']['open'])

    def test_legacy_recon_without_fog_roads_keeps_live_closed_edges(self):
        data_legacy = scenario('war_campaign')
        sim = Simulation(data_legacy)
        sim.closed.add(next(iter(data_legacy['edges'])))
        ctx = json.loads(sim.strategy.briefing.context('west', [], None, 'т').json)
        self.assertEqual(ctx['closed_edges'], sorted(sim.closed))

    def test_closed_edge_blocks_movement_even_when_unknown(self):
        data = fog_scenario()
        sim = Simulation(data)
        sim.closed.add('e_bm')
        # Дозор в базе не получил донесение, но фактическое движение закрыто.
        from world_simulation.forces.records import UnitOrder
        self.assertFalse(sim.units.issue(
            'west_scout', UnitOrder(1, 'west', 'west_scout', 'move', 'мост'), sim.note))
        self.assertNotIn('e_bm', sim.recon.known_closed_edges('west'))

    def test_roads_restore_and_tamper_rejected(self):
        sim = run_mock_profile(fog_scenario(), 6)
        doc = json.loads(json.dumps(sim.save()))
        self.assertEqual(Simulation.restore(doc).save(), doc)
        bad = copy.deepcopy(doc)
        bad['state']['recon']['roads_known'].setdefault('west', {}).setdefault('e_mp', {})['open'] = True
        bad = checkpoint(bad)
        with self.assertRaises(ValueError):
            Simulation.restore(bad)


class EstimateReconTest(unittest.TestCase):
    def test_estimate_ranges_and_independent_combat_rng(self):
        data = fog_scenario()
        sim_est = Simulation(copy.deepcopy(data))
        sim_est.run(6)
        sample_infos = [
            info for row in sim_est.recon.known.values() for info in row['units'].values()
        ]
        self.assertTrue(sample_infos)
        self.assertTrue(any('low' in info and 'high' in info for info in sample_infos))
        for info in sample_infos:
            self.assertTrue(info['low'] <= info['headcount'] <= info['high'] and info['low'] >= 1)

        exact_data = copy.deepcopy(data)
        exact_data['reconnaissance']['mode'] = 'exact'
        sim_exact = Simulation(exact_data)
        sim_est2 = Simulation(copy.deepcopy(data))
        for _ in range(6):
            sim_exact.step()
            sim_est2.step()
            self.assertEqual(sim_exact.contacts.rng.getstate(), sim_est2.contacts.rng.getstate())

    def test_reliability_100_keeps_exact_headcount(self):
        data = fog_scenario()
        data['reconnaissance']['channels'] = {}
        data['reconnaissance']['reliability'] = {'patrol': 100, 'post': 100, 'battle': 100}
        sim = Simulation(data)
        sim.run(4)
        facts = []
        for row in sim.recon.known.values():
            for info in row['units'].values():
                facts.append(info)
                self.assertNotIn('low', info)
        self.assertTrue(facts)

    def test_estimate_context_and_known_opponents_work(self):
        data = fog_scenario()
        data['reconnaissance']['reliability'] = {'patrol': 40, 'post': 40, 'battle': 40}
        sim = Simulation(data)
        sim.run(5)
        ctx = json.loads(sim.strategy.briefing.context('west', [], None, 'т').json)
        self.assertIsInstance(ctx['reconnaissance'], dict)
        self.assertTrue(sim.balance_ok())


class ObservationChannelsTest(unittest.TestCase):
    def test_station_channel_radius_cost_and_exhaustion(self):
        sim = Simulation(fog_scenario())
        sim.run(12)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.council.resources['west']['материал'], 0)
        costs = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'recon_channel_cost']
        skipped = [e for t in sim.journal for e in t['entries']
                   if e['kind'] == 'recon_channel_skipped' and e.get('channel') == 'маячки']
        self.assertEqual(len(costs), 10)
        self.assertTrue(skipped and skipped[0]['reason'] == 'cost')
        # Канал со стации база радиусом 2 наблюдает переправу (вне соседей базы).
        sources_seen = [e['report']['sources'] for t in sim.journal for e in t['entries']
                        if e['kind'] == 'actor_recon' and e['report']['node'] == 'переправа']
        self.assertTrue(any('channel:маячки@база' in src for src in sources_seen))

    def test_channel_source_cost_and_lost_station_control(self):
        data = fog_scenario()
        data['reconnaissance']['channels']['питание_эфира'] = {
            'roles': ['дозор'], 'radius': 0, 'delay': 1, 'reliability': 90,
            'source_cost': {'резерв энергии': 2},
        }
        sim = Simulation(data)
        before = sim.resources.sources['резерв энергии'].available
        sim.run(8)
        after = sim.resources.sources['резерв энергии'].available
        self.assertLess(after, before)
        skipped = [e for t in sim.journal for e in t['entries']
                   if e['kind'] == 'recon_channel_skipped' and e.get('reason') == 'source_cost']
        self.assertTrue(skipped)
        self.assertTrue(sim.resources.balance_ok())

        # Захват стации базы врагом переносит канал станции к новому держателю: у west больше нет новых наблюдений с этой станции.
        sim.units.contacts.claims.setdefault('база', {})[OCCUPATION] = 'east'
        turn_change = sim.turn + 1
        sim.run(3)
        west_new_station_reports = [
            s for r in sim.journal if r['turn'] >= turn_change for e in r['entries']
            if e['kind'] == 'recon_observed' and e['report']['actor'] == 'west'
            for s in e['report']['sources'] if s.startswith('channel:маячки@база')
        ]
        self.assertEqual(west_new_station_reports, [])


class TrimHistoryTest(unittest.TestCase):
    def test_trim_history_never_drops_map_edges(self):
        body = {
            'map_edges': {f'e{i}': ['n0', f'n{i + 1}'] for i in range(30)},
            'closed_edges': ['e1'],
            'reconnaissance': {f'n{i}': {'observed': 3, 'holder': 'west', 'sides': {'east': ['u1']},
                                         'sources': ['unit:' + 'x' * 50], 'kind': 'patrol', 'reliability': 70}
                               for i in range(30)},
            'evidence': [{'id': f'ev{i}', 'turn': 1, 'text': 'x' * 300} for i in range(30)],
            'order_history': [{'turn': i, 'entries': [{'text': 'y' * 300}]} for i in range(6)],
            'decision_history': [{'turn': i, 'reason': 'z' * 300} for i in range(4)],
            'unit_history': [{'turn': i, 'entries': [{'text': 'w' * 300}]} for i in range(4)],
            'older_evidence': 0,
        }
        ContextBuilder._trim_history(body, set())
        self.assertIn('map_edges', body)
        self.assertEqual(len(body['map_edges']), 30)
        self.assertIn('closed_edges', body)


class CovertOpsTest(unittest.TestCase):
    def test_full_scenario_covert_program_and_visibility(self):
        sim = run_mock_profile(fog_scenario(), 12)
        self.assertTrue(sim.balance_ok())
        doc = sim.save()
        self.assertEqual(Simulation.restore(doc).save(), doc)
        kinds = {}
        for r in sim.journal:
            for e in r['entries']:
                kinds[e['kind']] = kinds.get(e['kind'], 0) + 1
        self.assertEqual(kinds.get('covert_applied'), 5)
        self.assertEqual(kinds.get('covert_disinfo'), 1)
        self.assertNotIn('e_op', sim.closed)

        east_inspect = sim.inspect('east', False)
        obhod = east_inspect['reconnaissance'].get('обход')
        self.assertIsNotNone(obhod)
        self.assertEqual(obhod['sides'].get('west'), ['contact-ложный слух-8-0', 'contact-ложный слух-8-1'])
        east_with_journal = sim.inspect('east', True)
        leaked = [i['kind'] for rec in east_with_journal.get('journal', []) for i in rec['entries']
                  if i['kind'].startswith('covert_')]
        self.assertEqual(leaked, [])
        # У агента-владельца свои агенты видны, у чужого актора чужие агенты не показываются.
        self.assertIn('агент_а', sim.inspect('west', False).get('covert', {}))
        self.assertNotIn('агент_а', sim.inspect('east', False).get('covert', {}))

    def test_refusals_have_no_side_effects_and_failed_roll_costs_nothing(self):
        data = fog_scenario()
        data['covert']['operations']['обречённая'] = {
            'agent': 'агент_а', 'kind': 'sabotage', 'target_kind': 'store', 'amount': 5,
            'chance': 0, 'cooldown': 1, 'cost': {'золото': 4},
        }
        sim = Simulation(data)
        sim.run(1)
        by_id = {a.id: a for a in sim.council.actions['west']}
        # Актор east не владеет агентом: нет действия у east, проверим прямой apply от чужого имени.
        self.assertFalse(sim.covert.apply_action('east', by_id['поджог склада']))
        self.assertEqual(sim.council.resources['west']['золото'], 20)
        self.assertEqual(sim.stores['переправный склад'].grain, 30)

        # Создадим действие на заведомо провальную операцию (chance 0) через Action напрямую.
        doomed = dataclasses.replace(by_id['поджог склада'], resource='обречённая', cost={'золото': 4},
                                     target='западный склад', id='обречённое действие')
        before_gold = sim.council.resources['west']['золото']
        self.assertFalse(sim.covert.apply_action('west', doomed))
        self.assertEqual(sim.council.resources['west']['золото'], before_gold)
        self.assertEqual(sim.stores['западный склад'].grain, 30)
        self.assertTrue(any(e['kind'] == 'covert_failed' for e in sim.current))

        # Неверная стоимость действия — отказ.
        wrong_cost = dataclasses.replace(by_id['поджог склада'], cost={'золото': 1})
        self.assertFalse(sim.covert.apply_action('west', wrong_cost))
        self.assertTrue(any(e['kind'] == 'covert_blocked' for e in sim.current))

    def test_production_source_and_edge_sabotage_expire_and_resume(self):
        data = fog_scenario()
        data['covert']['agents']['агент_б'] = {'owner': 'west', 'node': 'стан', 'skill': 90}
        data['covert']['operations']['диверсия цеха'] = {
            'agent': 'агент_б', 'kind': 'sabotage', 'target_kind': 'production', 'target': 'стан_склад',
            'duration': 2, 'chance': 100, 'cooldown': 1,
        }
        data['covert']['operations']['слив источника'] = {
            'agent': 'агент_а', 'kind': 'sabotage', 'target_kind': 'source', 'target': 'резерв энергии',
            'amount': 3, 'chance': 100, 'cooldown': 1,
        }
        data['actors']['west']['actions'].extend([
            {'id': 'действие слива', 'kind': 'covert', 'resource': 'слив источника', 'amount': 1, 'cost': {}},
            {'id': 'действие цеха', 'kind': 'covert', 'resource': 'диверсия цеха', 'amount': 1, 'cost': {}},
        ])
        from world_simulation.strategy.providers import MockAgent, configure_strategy
        profile = {'provider': 'mock', 'fallback': 'wait', 'mock': {'west': {'1': {
            'reason': 'две диверсии по очереди', 'objective': 'саботаж источника и цеха', 'review_turn': 4,
            'steps': [
                {'id': 's1', 'op': 'action', 'args': {'action': 'действие слива'}, 'earliest': 1, 'after': []},
                {'id': 's2', 'op': 'action', 'args': {'action': 'действие цеха'}, 'earliest': 2, 'after': []},
            ],
        }}}}
        sim = Simulation(data)
        configure_strategy(sim, profile, False, None)
        sim.run(3)
        self.assertFalse(sim.covert.blocked_sites == {})
        sim.run(3)
        self.assertEqual(sim.covert.blocked_sites, {})
        prod_blocks = [e for t in sim.journal for e in t['entries']
                       if e['kind'] == 'production_blocked' and e.get('reason') == 'sabotage']
        self.assertTrue(prod_blocks)
        self.assertTrue(sim.balance_ok())
        doc = sim.save()
        self.assertEqual(Simulation.restore(doc).save(), doc)

    def test_restore_tamper_covert_rejected(self):
        sim = run_mock_profile(fog_scenario(), 9)
        doc = json.loads(json.dumps(sim.save()))
        bad = copy.deepcopy(doc)
        bad['state']['covert']['agents']['агент_а']['ready_turn'] = 99
        bad = checkpoint(bad)
        with self.assertRaises(ValueError):
            Simulation.restore(bad)


class FogCliTest(unittest.TestCase):
    def test_cli_run_resume_replay_with_and_without_strategy(self):
        with tempfile.TemporaryDirectory() as tmp:
            for suffix, extra in (('plain', []), ('mock', ['--strategy', 'profiles/fog_front_mock.json'])):
                full = Path(tmp) / f'full_{suffix}.json'
                part = Path(tmp) / f'part_{suffix}.json'
                res = Path(tmp) / f'res_{suffix}.json'
                rep = Path(tmp) / f'rep_{suffix}.json'

                def cli(*args):
                    proc = subprocess.run([sys.executable, '-B', 'turns.py', *map(str, args)],
                                          cwd=ROOT, capture_output=True, text=True, timeout=60)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    return proc.stdout

                cli('run', 'scenarios/fog_front.json', '--turns', '12', *extra, '--save', full)
                cli('run', 'scenarios/fog_front.json', '--turns', '5', *extra, '--save', part)
                cli('resume', part, '--turns', '7', *extra, '--save', res)
                self.assertEqual(full.read_bytes(), res.read_bytes(), suffix)
                if suffix == 'mock':
                    cli('resume', part, '--turns', '7', '--replay', full, '--save', rep)
                    self.assertEqual(full.read_bytes(), rep.read_bytes(), suffix + '.replay')


if __name__ == '__main__':
    unittest.main()
