"""Дезертирство, решения командира и возврат снабжения."""

from pathlib import Path
import unittest

from world_simulation.forces.battles import OCCUPATION
from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.controller import ReplayAgent
from turns import Simulation, read_json


SCENARIO = Path(__file__).resolve().parents[1] / 'scenarios' / 'field_supply_delivery.json'
GUARD = 'east_guard'
REFUGE = 'убежище'


def scenario_without_backup():
    data = read_json(SCENARIO)
    del data['offers']['резервная партия']
    return data


def entries(sim, kind):
    return [entry for row in sim.journal for entry in row['entries'] if entry['kind'] == kind]


class SupplyCrisisTest(unittest.TestCase):
    def test_hold_keeps_position_and_desertion_consumes_remaining_combat(self):
        sim = Simulation(read_json(SCENARIO))
        sim.run(10)
        report, = entries(sim, 'unit_supply_crisis')
        self.assertEqual((report['subject'], report['unit'], report['streak']), ('east', GUARD, 2))
        self.assertEqual(sim.units.forms[GUARD].combat, 2)
        resumed = Simulation.restore(sim.save())
        resumed.run(8)
        hold, = entries(resumed, 'unit_supply_hold')
        self.assertEqual(hold['subject'], GUARD)
        self.assertEqual(resumed.units.forms[GUARD].node, 'пост')
        self.assertEqual([(row['streak'], row['lost'], row['combat']) for row in entries(resumed, 'unit_desertion')],
                         [(3, 0.6, 1.4), (5, 0.6, 0.8), (7, 0.6, 0.2), (9, 0.2, 0)])
        self.assertEqual(len(entries(resumed, 'unit_supply_crisis')), 1)
        sim.run(8)
        self.assertEqual(resumed.save(), sim.save())

    def test_controller_reviews_new_crisis_and_can_withdraw_without_reserve(self):
        data = scenario_without_backup()
        agent = MockAgent({'east': {
            '1': {'review_turn': 12},
            '8': {'steps': [{'id': 'leave', 'op': 'retreat', 'args': {'unit': GUARD, 'node': REFUGE},
                             'earliest': 8, 'after': []}]},
        }})
        sim = Simulation(data)
        sim.strategy.configure({'east': agent}, 'wait')
        sim.run(7)
        saved = sim.save()
        sim.step()
        decision, = [row for row in sim.strategy.records.values() if row['turn'] == 8]
        self.assertEqual(decision['cause'], 'доставлено новое донесение')
        self.assertEqual(sim.units.forms[GUARD].node, REFUGE)
        self.assertEqual(sim.units.units[GUARD].missed_streak, 0)
        self.assertEqual(sim.units.forms[GUARD].combat, 2)
        self.assertEqual(len(entries(sim, 'unit_emergency_retreat')), 1)
        resumed = Simulation.restore(saved)
        resumed.strategy.configure({'east': agent}, 'wait')
        resumed.step()
        self.assertEqual(resumed.save(), sim.save())
        replay = Simulation(data)
        replay.strategy.configure({'east': ReplayAgent(sim.strategy.records.values())}, 'wait')
        replay.run(8)
        self.assertEqual(replay.save(), sim.save())

    def test_closed_refuge_road_and_rest_after_desertion(self):
        for blocked in (False, True):
            with self.subTest(blocked=blocked):
                data = scenario_without_backup()
                data['unit_orders'] = data['unit_orders'][:1] + [
                    dict(turn=9, authority='east', unit=GUARD, action='retreat', target=REFUGE,
                         when={'supply_crisis': True}),
                    dict(turn=10, authority='east', unit=GUARD, action='rest'),
                    dict(turn=11, authority='east', unit=GUARD, action='rest'),
                ]
                if blocked:
                    data['events'] = [dict(turn=9, edge='дорога к убежищу', open=False)]
                sim = Simulation(data)
                sim.run(10)
                self.assertEqual(sim.units.units[GUARD].readiness, 0)
                remaining = [entry['remaining'] for entry in entries(sim, 'unit_rest_blocked')]
                self.assertEqual(remaining, [2] if blocked else [1])
                resumed = Simulation.restore(sim.save())
                resumed.step()
                sim.step()
                self.assertEqual(resumed.save(), sim.save())
                self.assertEqual(sim.units.forms[GUARD].node, 'пост' if blocked else REFUGE)
                self.assertEqual(sim.units.forms[GUARD].combat, 0.8 if blocked else 1.4)
                self.assertEqual(sim.units.units[GUARD].readiness, 0 if blocked else 1)
                self.assertEqual(sim.units.units[GUARD].missed_streak, 6 if blocked else 0)
                self.assertTrue(sim.balance_ok())

    def test_fresh_shortage_restarts_recovery(self):
        data = scenario_without_backup()
        data['production_sites']['склад поста'] = dict(amount=1, starts=8, interval=2)
        data['unit_orders'] = data['unit_orders'][:1]
        sim = Simulation(data)
        sim.run(8)
        self.assertEqual(sim.units.units[GUARD].recovery_remaining, 1)
        self.assertEqual(sim.units.units[GUARD].missed_streak, 0)
        restored = Simulation.restore(sim.save())
        restored.step()
        self.assertEqual(restored.units.units[GUARD].recovery_remaining, 2)
        restored.step()
        self.assertEqual(restored.units.units[GUARD].recovery_remaining, 1)
        self.assertEqual(restored.units.units[GUARD].readiness, 0)

    def test_controller_can_surrender_to_a_live_siege(self):
        data = read_json(SCENARIO.with_name('fort_siege.json'))
        data['units']['fort_guard']['reserve'] = 0
        data['supply_crises'] = {'гарнизон': {'decision_after': 1}}
        agent = MockAgent({'garrison': {
            '2': {'steps': [{'id': 'yield', 'op': 'surrender',
                             'args': {'unit': 'fort_guard', 'opponent': 'wardens'},
                             'earliest': 2, 'after': []}]},
        }})
        sim = Simulation(data)
        sim.strategy.configure({'garrison': agent}, 'wait')
        sim.run(2)
        self.assertEqual(sim.contacts.claims['речные ворота'][OCCUPATION], 'wardens')
        self.assertEqual(len(entries(sim, 'siege_surrender')), 1)
        self.assertEqual(sim.units.forms['fort_guard'].combat, 2)
        self.assertFalse(entries(sim, 'unit_desertion'))

    def test_rejects_invalid_thresholds_and_withdrawal_targets(self):
        for changes in ({'decision_after': 0}, {'desertion_interval': False},
                        {'desertion_combat': 0}, {'desertion_after': None}, {'withdraw_to': ['missing']},
                        {'recovery_turns': -1}, {'recovery_turns': True}):
            with self.subTest(changes=changes):
                data = read_json(SCENARIO)
                data['supply_crises']['гарнизон'].update(changes)
                with self.assertRaisesRegex(ValueError, 'supply_crises'):
                    Simulation(data)
