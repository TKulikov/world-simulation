"""Последствия конфликтов: раненые, беженцы и восстановление поселений."""

from copy import deepcopy
import unittest
from unittest.mock import patch

from tests.support import ROOT, scenario
from turns import Simulation, read_json
from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.replay import ReplayAgent


OWNER = 'совет'
OTHER = 'союз'
HOME = 'гавань'
REFUGE = 'перевал'


def aftermath_scenario():
    return scenario('settlement_aftermath')


def events(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


class SettlementAftermathTest(unittest.TestCase):
    def test_full_cycle_with_controller_resume_and_replay(self):
        data = aftermath_scenario()
        profile = read_json(ROOT / 'profiles' / 'settlement_aftermath_mock.json')
        agent = MockAgent(profile['mock'])
        sim = Simulation(data)
        sim.strategy.configure({OWNER: agent}, 'wait')
        sim.step()
        home = sim.summary()['settlements'][HOME]
        away = sim.summary()['settlements'][REFUGE]
        self.assertEqual((home['holder'], home['ruins'], home['away'], home['population']), (OTHER, 2, 2, 7))
        self.assertEqual((home['wounded'], sim.council.resources[OWNER]['крестьяне']), (0, 1))
        self.assertEqual((away['population'], away['demand'], away['sheltered']), (6, 2, 2))
        self.assertTrue(sim.balance_ok())

        sim.step()
        self.assertEqual(sim.summary()['settlements'][REFUGE]['sheltered'], 4)
        sim.step()
        self.assertEqual(sim.strategy.plans[OWNER]['status'], {'retake': 'done'})
        self.assertEqual(sim.units.node_holder(HOME), OWNER)
        self.assertEqual(sim.settlements.states[HOME].away, {REFUGE: 4})

        resumed = Simulation.restore(sim.save())
        resumed.strategy.configure({OWNER: agent}, 'wait')
        for _ in range(2):
            sim = Simulation.restore(sim.save())
            sim.strategy.configure({OWNER: agent}, 'wait')
            sim.step()
            resumed = Simulation.restore(resumed.save())
            resumed.strategy.configure({OWNER: agent}, 'wait')
            resumed.step()
        self.assertEqual(sim.save(), resumed.save())
        home = sim.summary()['settlements'][HOME]
        self.assertEqual((home['population'], home['away'], home['demand']), (9, 0, 3))
        self.assertEqual(sim.strategy.plans[OWNER]['status'], {'rebuild': 'done'})
        self.assertEqual((home['ruins'], sim.stores['амбар'].grain), (0, 2))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        replay = Simulation(data)
        replay.strategy.configure({OWNER: ReplayAgent(sim.strategy.records.values())}, 'wait')
        replay.run(5)
        self.assertEqual(sim.save(), replay.save())

    def test_empty_takeover_causes_no_ruins_and_shortage_pauses_healing(self):
        data = aftermath_scenario()
        data['unit_orders'] = [
            dict(turn=1, authority=OTHER, unit='дозор', action='attack', target=HOME, opponent=OWNER),
            dict(turn=1, authority=OWNER, unit='гарнизон', action='retreat', target=REFUGE),
            dict(turn=1, authority=OWNER, unit='рабочие', action='retreat', target=REFUGE),
        ]
        sim = Simulation(data)
        sim.step()
        battle, = events(sim, 'battle')
        self.assertEqual(battle['rolls'], {})
        self.assertFalse(events(sim, 'settlement_aftermath'))
        self.assertEqual(sim.settlements.states[HOME].ruins, 0)
        self.assertEqual(sim.council.resources[OWNER]['крестьяне'], 0)

        wounded = aftermath_scenario()
        wounded['settlements'][HOME]['morale']['initial'] = 40
        wounded['settlements'][HOME]['morale']['crisis_at'] = 30
        wounded['stores']['амбар']['grain'] = 1
        wounded['units']['гарнизон'].update(reserve=0)
        wounded['units']['рабочие'].update(reserve=0)
        wounded['depots'] = {}
        sim = Simulation(wounded)
        sim.step()
        self.assertGreater(sim.settlements.states[HOME].unserved, 0)
        self.assertTrue(sim.settlements.states[HOME].wounded)
        self.assertFalse(events(sim, 'settlement_healed'))

    def test_restore_work_requires_own_control_and_unreserved_stock(self):
        data = aftermath_scenario()
        data['unit_orders'] = [
            dict(turn=1, authority=OTHER, unit='дозор', action='attack', target=HOME, opponent=OWNER),
            dict(turn=2, authority=OWNER, unit='рабочие', action='restore_settlement', target=HOME),
        ]
        sim = Simulation(data)
        sim.run(2)
        denied, = [row for row in events(sim, 'unit_order') if row['action'] == 'restore_settlement']
        self.assertFalse(denied['applied'])
        self.assertEqual(sim.settlements.states[HOME].ruins, 2)

        data['unit_orders'] = [
            dict(turn=1, authority=OTHER, unit='дозор', action='attack', target=HOME, opponent=OWNER),
            dict(turn=2, authority=OTHER, unit='дозор', action='retreat', target='лагерь'),
            dict(turn=2, authority=OWNER, unit='гарнизон', action='attack', target=HOME, opponent=OTHER),
            dict(turn=3, authority=OWNER, unit='гарнизон', action='restore_settlement', target=HOME),
        ]
        data['stores']['амбар'].update(grain=10, minimum=2)
        sim = Simulation(data)
        sim.run(2)
        with patch.object(sim.trade, 'reserved_stock', return_value=5):
            sim.step()
        blocked, = [row for row in events(sim, 'unit_order') if row['action'] == 'restore_settlement']
        self.assertFalse(blocked['applied'])
        sim.add_events({'unit_orders': [dict(turn=4, authority=OWNER, unit='гарнизон',
                                             action='restore_settlement', target=HOME)]})
        sim.step()
        restored, = [row for row in events(sim, 'settlement_restored')]
        self.assertEqual((restored['cost'], restored['ruins']), (1, 0))
        self.assertTrue(sim.balance_ok())

    def test_invalid_aftermath_rules_rejected(self):
        for change in (
            dict(refuge_nodes=['нет такого узла']),
            dict(refuge_nodes=['лагерь']),
            dict(refuge_nodes=['гавань']),
            dict(refuge_nodes=['перевал', 'перевал']),
            dict(refuge_per_turn=0),
            dict(wounded_divisor=0),
            dict(rebuild_cost=0),
        ):
            with self.subTest(change=change):
                data = deepcopy(aftermath_scenario())
                data['settlements'][HOME]['aftermath'].update(change)
                with self.assertRaisesRegex(ValueError, 'aftermath'):
                    Simulation(data)

    def test_empty_harbor_has_no_phantom_shortage_and_can_receive_returnees(self):
        data = aftermath_scenario()
        data['stores']['амбар']['grain'] = 0
        data['wars'] = {'порт': dict(parties=[OWNER, OTHER], initial='war')}
        data['war_events'] = [dict(turn=7, war='порт', status='peace', cause='Окончание спора')]
        data['unit_orders'].append(dict(turn=6, authority=OWNER, unit='гарнизон',
                                        action='attack', target=HOME, opponent=OTHER))
        sim = Simulation(data)
        sim.run(5)
        self.assertEqual(sim.settlements.population(HOME), 0)
        self.assertEqual(sim.settlements.states[HOME].shortage_turns, 5)
        sim.step()
        self.assertEqual(sim.settlements.states[HOME].shortage_turns, 0)
        self.assertFalse(any(event['subject'] == 'амбар' for event in events(sim, 'issue')))
        restored = Simulation.restore(sim.save())
        for population in (2, 4, 6, 8, 9):
            restored.step()
            self.assertEqual(restored.settlements.population(HOME), population)
            self.assertEqual(restored.settlements.population(REFUGE), 13 - population)
            restored = Simulation.restore(restored.save())
        sim.run(5)
        self.assertEqual(sim.save(), restored.save())
        self.assertEqual(sim.stores['амбар'].issue_per_turn, 3)

    def test_locally_available_restoration_does_not_authorize_remote_work(self):
        data = aftermath_scenario()
        data['unit_orders'].extend([
            dict(turn=3, authority=OWNER, unit='гарнизон', action='attack', target=HOME, opponent=OTHER),
            dict(turn=4, authority=OWNER, unit='рабочие', action='restore_settlement', target=REFUGE),
        ])
        sim = Simulation(data)
        sim.run(3)
        self.assertTrue(sim.settlements.restore_options('рабочие', OWNER))
        sim.step()
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertFalse(events(sim, 'settlement_restored'))
        self.assertEqual(sim.settlements.states[HOME].ruins, 2)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_settlements_without_aftermath_keep_compact_snapshot(self):
        sim = Simulation(scenario('harbor_settlement'))
        sim.step()
        for row in sim.settlements.snapshot().values():
            self.assertTrue({'wounded', 'away', 'sheltered', 'ruins'}.isdisjoint(row))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


if __name__ == '__main__':
    unittest.main()
