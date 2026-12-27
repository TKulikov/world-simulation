import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import scenario
from world_simulation.core.model import combat_value
from world_simulation.core.persistence import checkpoint
from world_simulation.core.simulation import Simulation


ROOT = Path(__file__).resolve().parents[1]


def sw_data():
    return scenario('spatial_works')


def run_mock(sw_data_dict, profile_name='spatial_works_mock', turns=8):
    from world_simulation.strategy.providers import configure_strategy
    prof = json.loads((ROOT / 'profiles' / f'{profile_name}.json').read_text(encoding='utf-8'))
    sim = Simulation(sw_data_dict)
    configure_strategy(sim, prof, False, None)
    sim.run(turns)
    return sim


def graph_has_edge(sim, a, b):
    return any({e.nodes[0], e.nodes[1]} == {a, b} for e in sim.edges.values())


class SpaceHierarchyTest(unittest.TestCase):
    def test_layers_places_scale_and_idempotent_expansion(self):
        sim = Simulation(sw_data())
        self.assertEqual(len(sim.nodes), 10)
        self.assertEqual(len(sim.map['places']), 10)
        self.assertEqual(sim.map['scale'], 'макро')
        self.assertEqual(sim.space.layer_of['север'], 'макро')
        self.assertEqual(sim.space.layer_of['н-3'], 'микро')
        self.assertEqual(sim.space.parent_of('н-3'), 'север')
        self.assertEqual(len(sim.space.leaves_under('юг')), 4)
        # Повторная инициализация из sim.scenario не удваивает узлы.
        again = Simulation(sim.scenario)
        self.assertEqual(len(again.nodes), 10)
        self.assertEqual(again.save(), sim.save())

    def test_projection_position_and_macro_aggregation(self):
        sim = Simulation(sw_data())
        self.assertEqual(sim.space.project('н-2', 'макро'), 'север')
        self.assertEqual(sim.space.position_in_layer('северный лучники', 'макро'), 'север')
        self.assertEqual(sim.space.position_in_layer('северный лучники', 'микро'), 'н-4')
        # При закрытом главном мосте путь идёт через объезд дороже, чем после моста.
        before_cost = sim.space.aggregate_cost('север', 'юг')
        self.assertIsNotNone(before_cost)
        sim2 = run_mock(sw_data(), turns=3)
        self.assertNotIn('cross_main', sim2.closed)
        self.assertEqual(sim2.edges['cross_main'].cost, 1)
        after_cost = sim2.space.aggregate_cost('север', 'юг')
        self.assertLess(after_cost, before_cost)
        # Полное перекрытие всех переходов между слоями делает маршрут непроходимым.
        sim2.closed.update({'cross_main', 'bypass_a'})
        self.assertIsNone(sim2.space.aggregate_cost('север', 'юг'))
        self.assertFalse(sim2.space.can_pass('macro_road'))
        self.assertEqual(sim2.space.expand_route(['север', 'юг']), [])

        # Открытый мост: развёртывание маршрута даёт связную цепочку детальных узлов с реальными рёбрами.
        sim2.closed.clear()
        expanded = sim2.space.expand_route(['север', 'юг'])
        self.assertGreaterEqual(len(expanded), 2)
        self.assertIn(expanded[0], sim2.space.leaves_under('север'))
        self.assertIn(expanded[-1], sim2.space.leaves_under('юг'))
        for a, b in zip(expanded, expanded[1:]):
            self.assertTrue(graph_has_edge(sim2, a, b), f'{a}->{b} не ребро')

    def test_scale_switch_via_scale_events_and_position_kept(self):
        sim = Simulation(sw_data())
        start_node = sim.units.forms['северный лучники'].node
        sim.run(2)
        self.assertEqual(sim.scales.focus.get('север'), 'микро')
        self.assertEqual(sim.space.active_layer('север'), 'микро')
        self.assertEqual(sim.units.forms['северный лучники'].node, start_node)
        self.assertEqual(sim.space.position_in_layer('северный лучники', 'макро'), 'север')

    def test_three_levels_and_invalid_trees(self):
        from world_simulation.world.spaces import parse_space_layers
        ordered, layer_of, levels, root = parse_space_layers(
            {'levels': ['a', 'b', 'c'], 'children': {'top1': ['mid1'], 'mid1': ['leaf1', 'leaf2']}},
            ['top1'],
        )
        self.assertEqual(layer_of, {'top1': 'a', 'mid1': 'b', 'leaf1': 'c', 'leaf2': 'c'})
        self.assertEqual(len(ordered), 4)
        with self.assertRaises(ValueError):
            parse_space_layers({'levels': ['a', 'b'], 'children': {'top1': ['c1'], 'ghost': ['c2']}}, ['top1'])
        with self.assertRaises(ValueError):
            parse_space_layers({'levels': ['a', 'b'], 'children': {'top1': ['c1'], 'mid_other': ['c2']}}, ['top1'])


class InfrastructureTest(unittest.TestCase):
    def test_bridge_build_opens_edge_and_reduces_cost_and_restore(self):
        sim = run_mock(sw_data(), turns=3)
        self.assertTrue(sim.balance_ok())
        self.assertNotIn('cross_main', sim.closed)
        self.assertEqual(sim.edges['cross_main'].cost, 1)
        self.assertEqual(sim.council.resources['west']['золото'], 0)
        pids = list(sim.infrastructure.projects)
        self.assertEqual(sim.infrastructure.projects[pids[0]]['status'], 'done')
        doc = sim.save()
        restored = Simulation.restore(doc)
        self.assertEqual(restored.save(), doc)
        self.assertEqual(restored.edges['cross_main'].cost, 1)

        bad = copy.deepcopy(doc)
        pid = next(iter(bad['state']['infrastructure']['projects']))
        bad['state']['infrastructure']['projects'][pid]['done'] = 0
        bad = checkpoint(bad)
        with self.assertRaises(ValueError):
            Simulation.restore(bad)

    def test_funding_interruption_pauses_and_resumes_project(self):
        data = sw_data()
        data['actors']['west']['resources']['золото'] = 4
        # Эффект досрочного финансирования ходом 3 (идёт после стадии инфраструктуры хода 3).
        data['effects'] = {
            'дотация': {
                'target': None, 'cost': {},
                'primitives': [{'op': 'actor_resource', 'resource': 'золото', 'delta': 6}],
            }
        }
        data['effect_events'] = [{'turn': 3, 'effect': 'дотация', 'actor': 'west'}]
        sim = run_mock(data, turns=6)
        self.assertTrue(sim.balance_ok())
        paused = [t['turn'] for t in sim.journal for e in t['entries'] if e['kind'] == 'infrastructure_paused']
        progress = [(t['turn'], e['done']) for t in sim.journal for e in t['entries'] if e['kind'] == 'infrastructure_progress']
        completed = [t['turn'] for t in sim.journal for e in t['entries'] if e['kind'] == 'infrastructure_completed']
        self.assertEqual(paused, [2, 3])
        self.assertEqual(progress, [(4, 1), (5, 2)])
        self.assertEqual(completed, [5])
        # Деньги: 4 - 2 (первый взнос) + 6 (дотация) - 3 - 3 (работы) = 2
        self.assertEqual(sim.council.resources['west']['золото'], 2)
        self.assertNotIn('cross_main', sim.closed)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_store_issue_and_capacity_results_and_revert_on_destroy(self):
        data = sw_data()
        data['actors']['west']['resources']['золото'] = 30
        data['infrastructure']['templates']['мост через брод']['result']['capacity_limit'] = 6
        # Запустим оба проекта через встроенный исполнитель на фазе планирования последовательно.
        sim = Simulation(data)
        sim.strategy.enabled = True
        from world_simulation.strategy.providers import MockAgent
        sim.strategy.agents = {'west': MockAgent({'west': {'1': {
            'reason': 'два проекта', 'objective': 'построить и расширить', 'review_turn': 9,
            'steps': [
                {'id': 'p1', 'op': 'action', 'args': {'action': 'строить мост'}, 'earliest': 1, 'after': []},
                {'id': 'p2', 'op': 'action', 'args': {'action': 'укрепить склад'}, 'earliest': 2, 'after': []},
            ],
        }}})}
        sim.strategy.actors = {'west'}
        sim.strategy.fallback = 'wait'
        sim.run(8)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.capacity.limits['cross_main'].limit, 6)
        self.assertEqual(sim.stores['северный амбар'].issue_per_turn, 2)
        self.assertIn('улучшенный_амбар', sim.infrastructure.node_tags.get('н-1', []))
        restored = Simulation.restore(sim.save())
        self.assertEqual(restored.save(), sim.save())
        self.assertEqual(restored.capacity.limits['cross_main'].limit, 6)
        self.assertEqual(restored.stores['северный амбар'].issue_per_turn, 2)

        # Разрушение обоих объектов событием demolish откатывает стоимость ребра, пропускную способность, выдачу и открытость.
        data2 = copy.deepcopy(sim.scenario)
        data2['infrastructure']['demolish'] = [
            {'turn': 6, 'target': 'cross_main', 'reason': 'наводнение'},
            {'turn': 7, 'target': 'н-1', 'reason': 'налёт'},
        ]
        sim2 = Simulation(data2)
        sim2.strategy.enabled = True
        sim2.strategy.agents = sim.strategy.agents
        sim2.strategy.actors = {'west'}
        sim2.strategy.fallback = 'wait'
        sim2.run(8)
        self.assertIn('cross_main', sim2.closed)
        self.assertEqual(sim2.edges['cross_main'].cost, 5)
        self.assertEqual(sim2.capacity.limits['cross_main'].limit, 4)
        self.assertEqual(sim2.stores['северный амбар'].issue_per_turn, 0)
        self.assertNotIn('н-1', sim2.infrastructure.node_tags)
        self.assertEqual(Simulation.restore(sim2.save()).save(), sim2.save())

    def test_sabotage_destroys_built_bridge_and_reroutes_march(self):
        data = sw_data()
        data['actors']['west']['resources']['золото'] = 20
        data['covert'] = {
            'agents': {'сапёр': {'owner': 'west', 'node': 'н-4', 'skill': 90}},
            'operations': {
                'взорвать мост': {
                    'agent': 'сапёр', 'kind': 'sabotage', 'target_kind': 'edge', 'target': 'cross_main',
                    'duration': 2, 'chance': 100, 'cooldown': 1, 'cost': {},
                }
            },
        }
        data['actors']['west']['actions'].append({
            'id': 'подрыв моста', 'kind': 'covert', 'resource': 'взорвать мост', 'amount': 1, 'cost': {},
        })
        sim = Simulation(data)
        sim.strategy.enabled = True
        from world_simulation.strategy.providers import MockAgent
        sim.strategy.agents = {'west': MockAgent({'west': {
            '1': {'reason': 'мост, затем подрыв', 'objective': 'построить и разрушить', 'review_turn': 9,
                  'steps': [
                      {'id': 'b', 'op': 'action', 'args': {'action': 'строить мост'}, 'earliest': 1, 'after': []},
                      {'id': 'c', 'op': 'action', 'args': {'action': 'подрыв моста'}, 'earliest': 4, 'after': ['b']},
                  ]},
        }})}
        sim.strategy.actors = {'west'}
        sim.strategy.fallback = 'wait'
        sim.run(5)
        self.assertIn('cross_main', sim.closed)
        statuses = [p['status'] for p in sim.infrastructure.projects.values()]
        self.assertIn('destroyed', statuses)
        self.assertEqual(sim.edges['cross_main'].cost, 5)
        # Марш не проходит по разрушенному мосту cross_main.
        plan = sim.units.movement.march_path('северный лучники', 'ю-4')
        if plan is not None:
            _, steps = plan
            self.assertNotIn('cross_main', [edge for _, edge in steps])
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_actor_sees_only_own_projects_in_context(self):
        sim = run_mock(sw_data(), turns=2)
        ctx_west = json.loads(sim.strategy.briefing.context('west', [], None, 'т').json)
        self.assertIn('infrastructure', ctx_west)
        self.assertTrue(all(p['owner'] == 'west' for p in ctx_west['infrastructure'].values()))


class ClimateTest(unittest.TestCase):
    def test_fertility_drought_harvest_and_balance(self):
        sim = Simulation(sw_data())
        turn2_n = turn2_s = turn5_n = turn5_s = None
        for turn in range(1, 9):
            sim.step()
            self.assertTrue(sim.balance_ok(), f'баланс на ходу {turn}')
        for record in sim.journal:
            for e in record['entries']:
                if e['kind'] == 'grain_harvest':
                    if record['turn'] == 2 and e['subject'] == 'северный амбар':
                        turn2_n = e['amount']
                    if record['turn'] == 2 and e['subject'] == 'южный амбар':
                        turn2_s = e['amount']
                    if record['turn'] == 5 and e['subject'] == 'северный амбар':
                        turn5_n = e['amount']
                    if record['turn'] == 5 and e['subject'] == 'южный амбар':
                        turn5_s = e['amount']
        self.assertEqual((turn2_n, turn2_s), (15, 8))
        self.assertEqual((turn5_n, turn5_s), (6, 8))
        self.assertEqual(sim.climate.carrying_capacity('н-1'), 200)
        self.assertEqual(sim.climate.carrying_capacity('ю-1'), 80)
        self.assertEqual(sim.climate.carrying_capacity('неизвестный', default=42), 42)
        statuses = [(t['turn'], e['status']) for t in sim.journal for e in t['entries'] if e['kind'] == 'climate_hazard']
        self.assertEqual(statuses, [(5, 'started'), (6, 'ended')])
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        bad = copy.deepcopy(sim.save())
        bad['state']['climate']['active'] = ['засуха_н-1']
        bad = checkpoint(bad)
        with self.assertRaises(ValueError):
            Simulation.restore(bad)

    def test_climate_disease_multiplier_components_and_restore(self):
        data = sw_data()
        data['disease'] = {'base_risk': 0.05, 'crowd_threshold': 10}
        data['climate']['nodes'].setdefault('н-4', {})['disease_mult'] = 2.0
        sim = Simulation(data)
        sim.run(3)
        self.assertTrue(sim.balance_ok())
        states = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'disease_state']
        self.assertTrue(states)
        sample_row = next(row for row in states[-1]['rows'].values() if row['node'] == 'н-4')
        self.assertEqual(sample_row['components']['climate_mult'], 2_000_000)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_disaster_via_effects_alongside_climate(self):
        data = sw_data()
        data['effects'] = {
            'паводок': {
                'target': None, 'cost': {},
                'primitives': [{'op': 'close_edge', 'edge': 'n12', 'duration': 2}],
            }
        }
        data['effect_events'] = [{'turn': 3, 'effect': 'паводок', 'actor': 'west'}]
        sim = Simulation(data)
        sim.run(3)
        self.assertIn('n12', sim.closed)
        sim.run(3)
        self.assertNotIn('n12', sim.closed)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())


class SpatialCliTest(unittest.TestCase):
    def test_cli_run_resume_replay_and_legacy_byte(self):
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / 'f.json'
            part = Path(tmp) / 'p.json'
            res = Path(tmp) / 'r.json'
            rep = Path(tmp) / 'rp.json'
            profile = 'profiles/spatial_works_mock.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', 'turns.py', *map(str, args)],
                                      cwd=ROOT, capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return proc.stdout

            cli('run', 'scenarios/spatial_works.json', '--turns', '8', '--strategy', profile, '--save', full)
            cli('run', 'scenarios/spatial_works.json', '--turns', '3', '--strategy', profile, '--save', part)
            cli('resume', part, '--turns', '5', '--strategy', profile, '--save', res)
            self.assertEqual(full.read_bytes(), res.read_bytes())
            cli('resume', part, '--turns', '5', '--replay', full, '--save', rep)
            self.assertEqual(full.read_bytes(), rep.read_bytes())

            plain_f = Path(tmp) / 'pf.json'
            plain_p = Path(tmp) / 'pp.json'
            plain_r = Path(tmp) / 'pr.json'
            cli('run', 'scenarios/spatial_works.json', '--turns', '8', '--save', plain_f)
            cli('run', 'scenarios/spatial_works.json', '--turns', '4', '--save', plain_p)
            cli('resume', plain_p, '--turns', '4', '--save', plain_r)
            self.assertEqual(plain_f.read_bytes(), plain_r.read_bytes())


if __name__ == '__main__':
    unittest.main()
