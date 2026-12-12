import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from tests.support import ROOT, scenario
from turns import Simulation, read_json


class SimulationTest(unittest.TestCase):
    def test_three_turn_delivery(self):
        sim = Simulation(scenario('delivery'))
        sim.run(3)
        store = sim.stores['приёмный склад']
        self.assertEqual((store.grain, store.issued, store.missed), (2, 3, 0))
        self.assertEqual(sim.wallets, {'ФКО': 1, 'СТД': 2, 'ТР': 0})
        self.assertEqual(sim.caravans['СТ3'].reserve, 3)

    def test_custom_store_resource_preserves_cargo_and_balance_on_resume(self):
        data = scenario('delivery')
        for store in data['stores'].values():
            store['resource'] = 'salt'
        data['stores']['зерно'] = {'owner': 'ФКО', 'node': 'А', 'grain': 3}
        data['offers']['дешёвая партия'] = {'source': 'зерно', 'amount': 3, 'price': 0}

        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.caravans['СТ3'].cargo, 3)
        self.assertEqual(sim.wallets['ФКО'], 1)
        self.assertEqual(sim.stores['зерно'].grain, 3)
        self.assertEqual(next(row for row in sim.journal[0]['entries'] if row['kind'] == 'load')['resource'], 'salt')

        resumed = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(2)
        resumed.run(2)
        self.assertEqual(resumed.save(), sim.save())
        self.assertEqual(resumed.inventory_totals(), {'salt': 8, 'grain': 3})
        store = resumed.stores['приёмный склад']
        self.assertEqual((store.resource, store.grain, store.issued), ('salt', 2, 3))

    def test_store_resource_requires_nonblank_id(self):
        for resource in (None, 1, [], '', '   '):
            with self.subTest(resource=resource), self.assertRaisesRegex(ValueError, 'исходный склад'):
                data = scenario('delivery')
                data['stores']['ФК2']['resource'] = resource
                Simulation(data)

    def test_calendar_rejects_invalid_turn_duration(self):
        for days in (None, 0, -1, True, 1.5, '3'):
            with self.subTest(days=days), self.assertRaisesRegex(ValueError, 'days_per_turn'):
                Simulation({**scenario('delivery'), 'days_per_turn': days})

    def test_detour_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            save = Path(directory) / 'save.json'
            direct = Path(directory) / 'direct.json'
            script = [sys.executable, str(ROOT / 'turns.py')]
            source = str(ROOT / 'scenarios' / 'closed_road.json')
            subprocess.run([*script, 'run', source, '--turns', '2', '--save', str(save)],
                           check=True, capture_output=True)
            subprocess.run([*script, 'resume', str(save), '--turns', '3', '--save', str(save)],
                           check=True, capture_output=True)
            subprocess.run([*script, 'run', source, '--turns', '5', '--save', str(direct)],
                           check=True, capture_output=True)
            checkpoint = json.loads(save.read_text(encoding='utf-8'))
            self.assertEqual(checkpoint, read_json(direct))
            state = checkpoint['state']
            store = state['stores']['приёмный склад']
            self.assertEqual((store['grain'], store['issued'], store['missed']), (2, 3, 2))
            self.assertEqual(state['wallets'], {'ФКО': 1, 'СТД': 1, 'ТР': 1})
            self.assertEqual(state['caravans']['СТ3']['reserve'], 2)

    def test_shared_offer_is_sold_once(self):
        data = scenario('delivery')
        data['wallets']['второй покупатель'] = 3
        data['stores']['второй склад'] = {
            **data['stores']['приёмный склад'], 'owner': 'второй покупатель',
        }
        data['caravans']['второй обоз'] = {
            **data['caravans']['СТ3'], 'owner': 'второй покупатель', 'destination': 'второй склад',
        }
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.stores['ФК2'].grain, 3)
        self.assertEqual(sim.wallets['ФКО'], 1)
        self.assertEqual(sorted(caravan.cargo for caravan in sim.caravans.values()), [0, 3])

    def test_checkpoint_keeps_in_flight_message_and_partial_crossing(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 2
        data['events'] = [{'turn': 2, 'edge': 'А–В', 'open': False, 'notify': {'СТ3': 2}}]
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.caravans['СТ3'].progress, 1)
        self.assertEqual(len(sim.queue), 1)
        document = json.loads(json.dumps(sim.save()))
        with patch.object(Simulation, 'run', side_effect=AssertionError('replay')):
            resumed = Simulation.restore(document)
        sim.run(3)
        resumed.run(3)
        self.assertEqual(resumed.save(), sim.save())
        self.assertEqual(resumed.caravans['СТ3'].blocked, ['А–В'])

    def test_checkpoint_keeps_actor_transfer_and_rejects_modified_save(self):
        sim = Simulation(scenario('exchange_and_patrol'))
        sim.run(4)
        self.assertEqual(sim.council.queue[0][2], 'grant')
        document = json.loads(json.dumps(sim.save()))
        resumed = Simulation.restore(document)
        resumed.run(1)
        self.assertEqual(resumed.council.resources['guard']['grain'], 2)
        document['state']['council']['resources']['guard']['grain'] = 99
        with self.assertRaisesRegex(ValueError, 'целостность'):
            Simulation.restore(document)

    def test_new_events_survive_checkpoint_and_cannot_rewrite_past(self):
        sim = Simulation(scenario('delivery'))
        sim.run(1)
        sim = Simulation.restore(sim.save())
        sim.add_events({'events': [{'turn': 2, 'edge': 'А–Б', 'open': False, 'notify': {'СТ3': 0}}]})
        sim = Simulation.restore(sim.save())
        with self.assertRaisesRegex(ValueError, 'Повторное событие'):
            sim.add_events({'events': [{'turn': 2, 'edge': 'А–Б', 'open': True}]})
        sim.run(1)
        self.assertEqual(sim.caravans['СТ3'].node, 'А')
        with self.assertRaisesRegex(ValueError, 'позже'):
            sim.add_events({'events': [{'turn': 2, 'edge': 'А–Б', 'open': True}]})

    def test_scenario_rejects_unknown_fields_and_duplicate_json_keys(self):
        data = scenario('delivery')
        data['roads'] = []
        with self.assertRaisesRegex(ValueError, 'Неизвестные поля'):
            Simulation(data)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'scenario.json'
            source.write_text('{"nodes": [], "nodes": []}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'повторный ключ'):
                read_json(source)

    def test_orders_link_decision_and_execution_with_distinct_subject_ids(self):
        sim = Simulation(scenario('negotiated_passage'))
        sim.run(1)
        matched = {e['kind']: e['order_id'] for e in sim.current if e['subject'] == 'СТД'}
        self.assertEqual(matched['actor_decision'], matched['actor_action'])
        caravan = next(e for e in sim.current if e['kind'] == 'order' and e['subject'] == 'СТ3')
        self.assertNotEqual(caravan['order_id'], matched['actor_action'])
        sim.run(2)
        booking = next(e for e in sim.current if e['kind'] == 'load')
        order = next(e for e in sim.current if e['kind'] == 'order')
        self.assertEqual(booking['order_id'], order['order_id'])

    def test_commitments_respect_recipient_knowledge_and_ownership(self):
        data = scenario('agreement_and_preparation')
        data['actors']['guild']['resources']['grain'] = 3
        sim = Simulation(data)
        sim.run(2)
        self.assertFalse(any(c['kind'] == 'treaty' for c in sim.commitments('guard')))
        self.assertTrue(any(c['kind'] == 'treaty' for c in sim.commitments('guild')))
        sim.run(3)
        self.assertFalse(any(c['kind'] == 'treaty' for c in sim.commitments()))
        reported = next(c for c in sim.commitments('guard') if c['kind'] == 'treaty')
        self.assertEqual(reported['due'], 5)
        sim.run(1)
        self.assertFalse(any(c['kind'] == 'treaty' for c in sim.commitments('guard')))


class ScenarioContinuityTest(unittest.TestCase):
    def test_bundled_scenarios_resume_after_json_round_trip(self):
        scenarios = sorted((ROOT / 'scenarios').glob('*.json'))
        self.assertTrue(scenarios)
        for path in scenarios:
            with self.subTest(scenario=path.stem):
                direct = Simulation(read_json(path))
                direct.run(3)
                resumed = Simulation.restore(json.loads(json.dumps(direct.save())))
                direct.run(7)
                resumed.run(7)
                self.assertEqual(resumed.save(), direct.save())
