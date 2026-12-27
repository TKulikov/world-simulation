import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import scenario
from world_simulation.actors.choices import Choice
from world_simulation.core.dispatcher import OrderBudget, PlannedOrder
from world_simulation.core.model import combat_value
from world_simulation.core.persistence import checkpoint
from world_simulation.core.simulation import Simulation
from world_simulation.forces.records import UnitOrder


ROOT = Path(__file__).resolve().parents[1]


def cmd_scenario():
    return scenario('command_network')


def cmd_profile():
    with open(ROOT / 'profiles' / 'command_network_mock.json', encoding='utf-8') as f:
        return json.load(f)


def run_strategy(scenario_data, profile, turns):
    from world_simulation.strategy.providers import configure_strategy
    sim = Simulation(scenario_data)
    configure_strategy(sim, profile, False, None)
    sim.run(turns)
    return sim


class CommandBudgetTest(unittest.TestCase):
    def test_parallel_orders_and_category_caps_in_scenario(self):
        data = cmd_scenario()
        sim = run_strategy(data, cmd_profile(), 1)
        stages = [e for e in sim.current if e['kind'] == 'actor_stage']
        west_stages = {e['stage']: (e['operation'], e['status']) for e in stages if e['subject'] == 'west'}
        self.assertEqual(set(west_stages), {'m1', 'm2', 'd1'})
        self.assertEqual(west_stages['m1'], ('move', 'delayed'))
        self.assertEqual(west_stages['m2'][1], 'done')
        self.assertEqual(west_stages['d1'][1], 'done')
        blocked = [e for e in sim.current if e['kind'] == 'actor_blocked']
        self.assertTrue(any(e['text'] == 'Превышен бюджет командования на ход' for e in blocked))
        order_ids = [e['order_id'] for e in sim.current if e['kind'] == 'actor_stage']
        self.assertEqual(len(order_ids), len(set(order_ids)))

    def test_legacy_without_command_still_one_new_business_per_actor(self):
        data = scenario('war_campaign')
        profile = {
            'provider': 'mock', 'fallback': 'wait',
            'mock': {'west': {'1': {
                'reason': 'несколько приказов', 'objective': 'тест',
                'steps': [
                    {'id': 'a', 'op': 'move', 'args': {'unit': 'west_forward', 'node': 'западный стан'}, 'earliest': 1, 'after': []},
                    {'id': 'b', 'op': 'defend', 'args': {'unit': 'west_reserve', 'node': 'западный стан'}, 'earliest': 1, 'after': []},
                ],
            }}},
        }
        sim = run_strategy(data, profile, 1)
        self.assertEqual(len([e for e in sim.current if e['kind'] == 'actor_stage']), 1)

    def test_parallel_selector_skips_conflicts_and_respects_after(self):
        from world_simulation.strategy.providers import MockAgent
        data = cmd_scenario()
        data.pop('delegates', None)
        if 'command' in data:
            data['command'].pop('delegates', None)
        data['command']['budget'] = {'limit': 6, 'categories': {'military': 5}}
        sim = Simulation(data)
        agent = MockAgent({'west': {'1': {
            'steps': [
                {'id': 's1', 'op': 'move', 'args': {'unit': 'west_reserve', 'node': 'обход'}, 'earliest': 1, 'after': []},
                {'id': 's2', 'op': 'defend', 'args': {'unit': 'west_reserve', 'node': 'западный стан'}, 'earliest': 1, 'after': []},
                {'id': 's3', 'op': 'move', 'args': {'unit': 'west_second', 'node': 'обход'}, 'earliest': 1, 'after': ['s1']},
            ],
        }}})
        sim.strategy.enabled = True
        sim.strategy.agents = {'west': agent}
        sim.strategy.actors = {'west'}
        sim.strategy.fallback = 'wait'
        sim.run(1)
        stages = [e['stage'] for e in sim.current if e['kind'] == 'actor_stage']
        self.assertEqual(stages, ['s1'])

    def test_order_budget_group_cost_and_legacy_compatibility(self):
        legacy = OrderBudget()
        p1 = PlannedOrder('1', 'a', 'a', type('P', (), {'kind': 'x'})(), True)
        p2 = PlannedOrder('2', 'a', 'a', type('P', (), {'kind': 'x'})(), True)
        seen = []
        legacy.dispatch(p1, lambda o: seen.append(1) or True, lambda o: seen.append(-1))
        legacy.dispatch(p2, lambda o: seen.append(2) or True, lambda o: seen.append(-2))
        self.assertEqual(seen, [1, -2])

        group_budget = OrderBudget({'categories': {'military': 2}, 'group_per_unit': True, 'group_cost': 1})
        self.assertTrue(group_budget.can_group('a', 2))
        group_budget.consume_group('a', 2)
        self.assertFalse(group_budget.can_group('a', 1))


class StaffsAndCommsTest(unittest.TestCase):
    def test_staff_delay_schedule_delivery_and_restore_tamper(self):
        data = scenario('war_campaign')
        data['command'] = {
            'staffs': {'west': ['обход']},
            'comms': {'hop_delay': 1, 'free_hops': 1, 'delay_schedule': True},
        }
        data['formations']['west_forward'] = dict(data['formations']['west_forward'], node='передний пост')
        data['unit_orders'] = [{'turn': 1, 'authority': 'west', 'unit': 'west_forward',
                                'action': 'move', 'target': 'западный стан'}]
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.forms['west_forward'].node, 'передний пост')
        self.assertTrue(sim.units.has_pending_delayed('west_forward', 'западный стан'))
        mid = sim.save()
        r = Simulation.restore(mid)
        self.assertEqual(r.save(), mid)

        bad = copy.deepcopy(mid)
        bad['state']['units']['command_orders']['pending'][0]['due'] = 9
        bad = checkpoint(bad)
        with self.assertRaises(ValueError):
            Simulation.restore(bad)

        sim.run(2)
        r.run(2)
        self.assertEqual(sim.units.forms['west_forward'].node, 'западный стан')
        self.assertEqual(r.save(), sim.save())

    def test_schedule_orders_not_delayed_by_default_and_distance_counts(self):
        data = scenario('war_campaign')
        data['command'] = {'staffs': {'west': ['обход']}, 'comms': {'hop_delay': 2, 'free_hops': 1}}
        data['formations']['west_forward'] = dict(data['formations']['west_forward'], node='передний пост')
        data['unit_orders'] = [{'turn': 1, 'authority': 'west', 'unit': 'west_forward',
                                'action': 'move', 'target': 'западный стан'}]
        sim = Simulation(data)
        self.assertEqual(sim.command.staff_delay('west_forward', 'west'), 2)
        sim.run(1)
        self.assertEqual(len(sim.units.command_pending), 0)
        self.assertEqual(sim.units.forms['west_forward'].node, 'западный стан')

    def test_captured_staff_node_lost_for_delay_and_strategy_stage_delayed(self):
        data = scenario('war_campaign')
        data['command'] = {'staffs': {'west': ['обход']}, 'comms': {'hop_delay': 1, 'free_hops': 1}}
        data['formations']['west_forward'] = dict(data['formations']['west_forward'], node='передний пост')
        sim = Simulation(data)
        sim.units.contacts.claims.setdefault('обход', {})['военный контроль'] = 'east'
        # нейтральный holder по map owner у обход нет, проверим потерю штаба через map owner
        self.assertEqual(sim.units.node_holder('обход'), 'east')
        self.assertEqual(sim.command.active_staff_nodes('west'), [])
        self.assertEqual(sim.command.staff_delay('west_forward', 'west'), 0)

        profile = cmd_profile()
        data2 = cmd_scenario()
        sim2 = run_strategy(data2, profile, 1)
        self.assertTrue(sim2.units.has_pending_delayed('west_forward', 'западный стан'))
        delayed_events = [e for t in sim2.journal for e in t['entries'] if e['kind'] == 'unit_order_delayed']
        self.assertEqual(len(delayed_events), 1)
        sim2.run(3)
        delivered = [e for t in sim2.journal for e in t['entries'] if e['kind'] == 'unit_order' and e.get('delivered')]
        self.assertEqual(len(delivered), 1)
        self.assertEqual(sim2.units.forms['west_forward'].node, 'западный стан')
        self.assertTrue(sim2.balance_ok())


class DynamicGroupOrdersTest(unittest.TestCase):
    def test_create_fire_cancel_and_refusal_without_side_effects(self):
        data = cmd_scenario()
        data['group_order_templates']['отложенная группа'] = {
            'units': ['west_reserve', 'west_second'], 'action': 'defend', 'duration': 5, 'delay': 2,
        }
        data['actors']['west']['resources'] = {'очки': 5}
        create = next(a for a in data['actors']['west']['actions'] if a['kind'] == 'group_order')
        create['cost'] = {'очки': 1}
        data['actors']['west']['actions'].append({
            'id': 'создать отложенную', 'kind': 'group_order', 'resource': 'отложенная группа', 'amount': 1, 'cost': {},
        })
        sim2 = Simulation(data)
        sim2.strategy.enabled = True
        from world_simulation.strategy.providers import MockAgent
        sim2.strategy.agents = {'west': MockAgent({'west': {'1': {
            'review_turn': 5,
            'steps': [
                {'id': 'g', 'op': 'action', 'args': {'action': 'приказ группе'}, 'earliest': 1, 'after': []},
                {'id': 'g2', 'op': 'action', 'args': {'action': 'создать отложенную'}, 'earliest': 1, 'after': []},
            ],
        }}})}
        sim2.strategy.actors = {'west'}
        sim2.strategy.fallback = 'wait'
        sim2.run(1)
        # В параллельном режиме оба эффекта групп созданы: одна исполнилась сразу, отложенная осталась активной.
        self.assertEqual(len([e for e in sim2.journal[-1]['entries'] if e['kind'] == 'group_order_created']), 2)
        self.assertTrue(any(e['kind'] == 'group_order_deferred' for e in sim2.current))
        self.assertEqual(len(sim2.units.coordination.active), 2)
        active_gid = next(g for g in sim2.units.coordination.active if g.startswith('отложенная группа@'))
        self.assertTrue(active_gid.startswith('отложенная группа@'))
        doc = sim2.save()
        restored = Simulation.restore(doc)
        self.assertEqual(restored.save(), doc)
        self.assertFalse(restored.units.coordination.cancel('east', active_gid, restored.note))
        self.assertTrue(restored.units.coordination.cancel('west', active_gid, restored.note))

        # Исполнение отложенной группы в срок при отсутствии отмены
        sim2.run(2)
        self.assertFalse(sim2.units.coordination.active)
        issued = [e for t in sim2.journal for e in t['entries'] if e['kind'] == 'group_order_issued']
        self.assertTrue(issued)

        bad = copy.deepcopy(doc)
        bad['state']['units']['group_orders'][active_gid]['action'] = 'attack'
        bad = checkpoint(bad)
        with self.assertRaises(ValueError):
            Simulation.restore(bad)

    def test_issue_template_refusal_no_mutation_and_action_cancel_via_council(self):
        data = cmd_scenario()
        data['actors']['west']['resources'] = {'очки': 3}
        data['actors']['east']['resources'] = {'очки': 4}
        data['actors']['east']['actions'].append({
            'id': 'чужой приказ группе', 'kind': 'group_order', 'resource': 'совместная оборона',
            'amount': 1, 'cost': {'очки': 2},
        })
        sim = Simulation(data)
        sim.step()
        east_action = next(a for a in sim.council.actions['east'] if a.kind == 'group_order')
        self.assertFalse(sim.council.execute('east', Choice('group_order', 'тест', action=east_action)))
        self.assertEqual(sim.council.resources['east']['очки'], 4)
        self.assertEqual(sim.units.coordination.created_ids - set(sim.units.coordination.initial), set())
        self.assertFalse(sim.council.execute('east', Choice('group_order', 'тест', action=east_action)))

        # Отмена через динамический Action group_order_cancel с resource активного gid
        create_action = next(a for a in sim.council.actions['west'] if a.kind == 'group_order')
        self.assertTrue(sim.council.execute('west', Choice('group_order', 'тест', action=create_action)))
        gid = f'совместная оборона@{sim.turn}'
        import dataclasses
        cancel_action = dataclasses.replace(
            next(a for a in sim.council.actions['west'] if a.kind == 'group_order_cancel'), resource=gid)
        self.assertTrue(sim.council.execute('west', Choice('group_order_cancel', 'тест', action=cancel_action)))
        self.assertNotIn(gid, sim.units.coordination.active)
        self.assertEqual(sim.council.resources['east']['очки'], 4)
        self.assertTrue(sim.balance_ok())


class DelegationTest(unittest.TestCase):
    def test_exclusive_delegate_blocks_owner_and_allows_delegate_move(self):
        data = cmd_scenario()
        sim = Simulation(data)
        self.assertTrue(sim.command.order_permitted('west_third', 'west', 'commander', 'move'))
        self.assertFalse(sim.command.order_permitted('west_third', 'west', 'west', 'move'))
        self.assertTrue(sim.command.order_permitted('west_third', 'west', 'west', 'stop'))
        sim.strategy.enabled = True
        from world_simulation.strategy.context import ContextBuilder
        builder = ContextBuilder(sim.strategy)
        self.assertIn('west_third', builder.commanded_units('commander'))
        self.assertNotIn('west_third', builder.commanded_units('west'))
        self.assertTrue(sim.units.issue('west_third', UnitOrder(1, 'commander', 'west_third', 'defend', 'западный стан'), sim.note))
        self.assertFalse(sim.units.issue('west_third', UnitOrder(1, 'commander', 'west_third', 'split', 'часть', share={
            'control': 1, 'reserve': 1, 'capacity': 1, 'readiness': 1, 'upkeep': 1, 'combat': 1,
        }), sim.note))

    def test_auto_delegate_moves_along_open_route_and_stops_when_closed(self):
        data = cmd_scenario()
        data['command']['delegates'].append({
            'authority': 'west', 'delegate': 'commander', 'units': ['west_second'],
            'actions': ['move'], 'auto': True, 'mission': {'action': 'move', 'target': 'обход'},
        })
        sim = Simulation(data)
        start = sim.units.forms['west_second'].node
        self.assertEqual(start, 'западный стан')
        sim.run(2)
        self.assertEqual(sim.units.forms['west_second'].node, 'обход')
        self.assertTrue(sim.balance_ok())
        mid = sim.save()
        self.assertEqual(Simulation.restore(mid).save(), mid)

        # Закрытый путь: отряд не получает маршрут и стоит на месте
        data2 = cmd_scenario()
        data2['command']['delegates'].append({
            'authority': 'west', 'delegate': 'commander', 'units': ['west_second'],
            'actions': ['move'], 'auto': True, 'mission': {'action': 'move', 'target': 'обход'},
        })
        data2['events'] = [{'turn': 1, 'edge': 'дорога на обход', 'open': False}]
        sim2 = Simulation(data2)
        sim2.run(2)
        self.assertEqual(sim2.units.forms['west_second'].node, 'западный стан')
        self.assertTrue(sim2.balance_ok())


class CommandCliTest(unittest.TestCase):
    def test_cli_run_resume_replay_and_manual_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            full, part, cont, rep = [Path(tmp) / name for name in ('f.json', 'p.json', 'c.json', 'r.json')]
            profile = ROOT / 'profiles' / 'command_network_mock.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', 'turns.py', *map(str, args)],
                                      cwd=ROOT, capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return proc.stdout

            cli('run', 'scenarios/command_network.json', '--turns', '8', '--strategy', profile, '--save', full)
            cli('run', 'scenarios/command_network.json', '--turns', '3', '--strategy', profile, '--save', part)
            cli('resume', part, '--turns', '5', '--strategy', profile, '--save', cont)
            self.assertEqual(full.read_bytes(), cont.read_bytes())
            cli('resume', part, '--turns', '5', '--replay', full, '--save', rep)
            self.assertEqual(full.read_bytes(), rep.read_bytes())
            doc = json.loads(full.read_text(encoding='utf-8'))
            self.assertEqual(doc['state']['wars']['перевал']['status'], 'peace')

        data = cmd_scenario()
        sim = Simulation(data)
        sim.strategy.enabled = True
        from world_simulation.strategy.providers import MockAgent
        sim.strategy.agents = {}
        sim.strategy.actors = {'west'}
        sim.strategy.fallback = 'pause'
        from world_simulation.strategy.plans import Paused, decision_template
        with self.assertRaises(Paused):
            sim.run(1)
        item = decision_template('west', sim.turn, sim.strategy.waiting[2])
        item.update(reason='пауза', objective='ждать', review_turn=sim.turn + 4,
                    steps=[{'id': 'w', 'op': 'wait', 'args': {}, 'earliest': sim.turn, 'after': []}])
        sim.strategy.submit(item)
        sim.run(1)
        self.assertFalse(sim.strategy.paused)
        self.assertTrue(sim.balance_ok())


if __name__ == '__main__':
    unittest.main()
