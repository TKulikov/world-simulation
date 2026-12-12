"""Проверки расчёта и продолжения партии."""

import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from world_simulation.actors.choices import Choice, unavailable
from turns import Simulation, read_json

HERE = Path(__file__).resolve().parents[1]


def scenario(name):
    return read_json(HERE / 'scenarios' / f'{name}.json')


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
            script = [sys.executable, str(HERE / 'turns.py')]
            source = str(HERE / 'scenarios' / 'closed_road.json')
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

    def test_late_closure_does_not_replace_newer_report(self):
        data = scenario('closed_road')
        data['events'][0]['notify']['СТ3'] = 2
        data['events'].append({'turn': 3, 'edge': 'А–Б', 'open': True, 'notify': {'СТ3': 0}})
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.caravans['СТ3'].blocked, [])
        self.assertEqual(sim.wallets['ТР'], 0)
        self.assertEqual(sim.stores['приёмный склад'].missed, 1)

    def test_partial_crossing_and_pass_expiry(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 2
        data['caravans']['СТ3']['permits']['основной'] = 2
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.caravans['СТ3'].cargo, 0)
        data['caravans']['СТ3']['permits']['основной'] = 3
        sim = Simulation(data)
        sim.run(2)
        caravan = sim.caravans['СТ3']
        self.assertEqual((caravan.node, caravan.progress, caravan.reserve), ('А', 1, 2))
        sim.run(2)
        self.assertEqual(sim.stores['приёмный склад'].missed, 1)
        self.assertEqual(caravan.node, 'Б')

    def test_purchase_rejects_insufficient_reserve_for_return(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 3
        data['caravans']['СТ3']['reserve'] = 2
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.caravans['СТ3'].cargo, 0)
        self.assertEqual(sim.wallets['ФКО'], 0)

    def test_purchase_counts_outward_travel_and_loading_outside_supply(self):
        data = scenario('delivery')
        data['stores']['ФК2']['node'] = 'В'
        data['routes']['основной']['edges'] += ['А–В', 'В–Б']
        data['caravans']['СТ3']['reserve'] = 2
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.caravans['СТ3'].node, 'А')
        data['caravans']['СТ3']['reserve'] = 3
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.caravans['СТ3'].reserve, 1)
        self.assertEqual(sim.stores['приёмный склад'].grain, 2)

    def test_hidden_closure_isolates_caravan_and_triggers_help(self):
        data = scenario('closed_road')
        caravan = data['caravans']['СТ3']
        caravan.update(reserve=2, supply_nodes=['Б'])
        data['events'][0]['notify'] = {}
        sim = Simulation(data)
        sim.run(3)
        self.assertEqual((sim.caravans['СТ3'].cargo, sim.caravans['СТ3'].reserve), (3, 0))
        self.assertEqual(sim.caravans['СТ3'].node, 'А')
        self.assertTrue({'help', 'shortage'} <= {entry['kind'] for entry in sim.current})

    def test_path_prefers_feasible_supply_stops_over_shorter_route(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 2
        data['edges']['В–Б']['cost'] = 1
        data['routes']['основной']['edges'] += ['А–В', 'В–Б']
        data['caravans']['СТ3'].update(reserve=1, supply_nodes=['А', 'В', 'Б'])
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual((sim.caravans['СТ3'].node, sim.caravans['СТ3'].reserve), ('В', 1))

    def test_stationary_profile_does_not_start_a_delivery(self):
        data = scenario('delivery')
        data['caravans']['СТ3']['speed'] = 0
        sim = Simulation(data)
        sim.run(3)
        self.assertEqual((sim.caravans['СТ3'].node, sim.caravans['СТ3'].cargo), ('А', 0))

    def test_paid_authorized_supply_restores_zero_reserve(self):
        data = scenario('delivery')
        caravan = data['caravans']['СТ3']
        caravan.update(reserve=0, capacity=2, supply_nodes=[], profile='полевой')
        data.update(version=2, depots={
            'местный': dict(owner='ТР', node='А', profile='полевой', stock=2,
                            authorized=['СТД'], price=1),
            'чужой': dict(owner='ФКО', node='А', profile='полевой', stock=5),
        })
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.caravans['СТ3'].reserve, 1)
        self.assertEqual((sim.depots['местный'].stock, sim.depots['чужой'].stock), (0, 5))
        self.assertEqual(sim.wallets, {'ФКО': 0, 'СТД': 1, 'ТР': 2})
        sim.run(1)
        self.assertEqual(sim.caravans['СТ3'].reserve, 0)
        self.assertEqual(sim.consumed_supply['полевой'], 2)

    def test_shared_supply_stock_and_profile_are_enforced(self):
        data = scenario('delivery')
        caravan = data['caravans']['СТ3']
        caravan.update(reserve=0, capacity=1, supply_nodes=[], profile='полевой')
        data['caravans']['СТ4'] = dict(caravan)
        data['caravans']['СТ5'] = dict(caravan, profile='вьючный')
        data.update(version=2, depots={
            'база': dict(owner='СТД', node='А', profile='полевой', stock=2),
        })
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual([c.reserve for c in sim.caravans.values()], [1, 0, 0])
        self.assertEqual(sim.depots['база'].stock, 0)
        self.assertEqual(sum(entry['kind'] == 'shortage' for entry in sim.current), 2)

    def test_empty_caravan_requests_access_to_supplier(self):
        data = scenario('delivery')
        caravan = data['caravans']['СТ3']
        caravan.update(node='Б', permits={})
        data['routes']['основной'].update(grant_delay=1, duration=4)
        sim = Simulation(data)
        sim.run(5)
        self.assertEqual([e['action'] for e in sim.journal[0]['entries']
                          if e['kind'] == 'order'], ['request'])
        self.assertEqual(sim.wallets['ФКО'], 1)
        self.assertEqual(sim.caravans['СТ3'].node, 'Б')
        self.assertEqual(sim.caravans['СТ3'].cargo, 0)
        self.assertEqual(sim.stores['приёмный склад'].issued, 3)

    def test_buyer_orders_ahead_of_next_issue_and_counts_cargo(self):
        data = scenario('delivery')
        data['stores']['приёмный склад']['grain'] = 4
        data['stores']['ФК2']['grain'] = 9
        data['caravans']['СТ4'] = dict(data['caravans']['СТ3'])
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sum(c.cargo for c in sim.caravans.values()), 3)
        sim.run(1)
        self.assertEqual(sum(c.cargo for c in sim.caravans.values()), 3)
        self.assertEqual(sim.wallets['ФКО'], 1)

    def test_autonomous_exchange_delivers_after_recipient_decision(self):
        sim = Simulation(scenario('exchange_and_patrol'))
        council = sim.council
        sim.run(1)
        self.assertEqual(council.reports['guild'], [])
        self.assertEqual(council.resources['guild']['grain'], 1)
        sim.run(2)
        self.assertEqual(council.resources['guard']['readiness'], 2)
        self.assertEqual(council.inboxes['guild'][0].sender, 'guard')
        sim.run(1)
        self.assertEqual(council.resources['guild']['grain'], 1)
        self.assertEqual(council.resources['guard']['grain'], 0)
        self.assertEqual(council.totals()['grain'], 3)
        sim.run(1)
        self.assertEqual(council.resources['guard']['grain'], 2)
        self.assertEqual(council.pending['guard'], set())

    def test_autonomous_refusal_and_unaffordable_action(self):
        data = scenario('workshop_and_academy')
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.council.resources['academy'], {'tools': 0, 'notes': 3, 'time': 0})
        self.assertIn(('workshop', 'tools'), sim.council.declined['academy'])
        decision = next(e for e in sim.journal[0]['entries']
                        if e['kind'] == 'actor_decision' and e['subject'] == 'academy')
        self.assertTrue(any(c['kind'] == 'reject' and c['action']['id'] == 'impossible'
                            for c in decision['considered']))
        data['actors']['academy']['resources']['time'] = 4
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.council.resources['academy']['tools'], 1)
        self.assertFalse(sim.council.queue)

    def test_autonomous_turns_share_calendar_with_transport(self):
        data = scenario('exchange_and_patrol')
        transport = scenario('delivery')
        for field in ('nodes', 'edges', 'routes', 'wallets', 'stores', 'offers', 'caravans'):
            data[field] = transport[field]
        data['caravans']['СТ3'].update(capacity=3, supply_nodes=[])
        sim = Simulation(data)
        sim.run(5)
        self.assertEqual(sim.wallets['ФКО'], 1)
        self.assertEqual(sim.caravans['СТ3'].cargo, 0)
        self.assertEqual(sim.council.resources['guard']['grain'], 2)
        self.assertEqual(sim.journal[-1]['turn'], 5)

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

    def test_permit_authority_can_decline_or_leave_a_request_unanswered(self):
        for delay, expected in ((None, 'Ответ на запрос не получен'), (1, 'В разрешении отказано')):
            with self.subTest(reply_delay=delay):
                data = scenario('closed_road')
                data['routes']['обход'].update(authorized=[], reply_delay=delay)
                sim = Simulation(data)
                sim.run(4)
                caravan = sim.caravans['СТ3']
                self.assertIsNone(caravan.pending)
                self.assertNotIn('обход', caravan.permits)
                self.assertEqual(caravan.denied_passes, ['обход'])
                self.assertEqual(sim.wallets['ТР'], 0)
                self.assertTrue(any(expected in entry['text'] for entry in sim.current))

    def test_caravan_checks_reopened_road_before_departing(self):
        data = scenario('closed_road')
        data['routes']['обход']['grant_delay'] = None
        data['events'].append({'turn': 3, 'edge': 'А–Б', 'open': True})
        sim = Simulation(data)
        sim.run(3)
        self.assertIn('А–Б', sim.caravans['СТ3'].blocked)
        sim.run(1)
        self.assertNotIn('А–Б', sim.caravans['СТ3'].blocked)
        self.assertEqual(sim.caravans['СТ3'].node, 'А')
        sim.run(1)
        self.assertEqual(sim.caravans['СТ3'].node, 'Б')

    def test_conflicting_report_does_not_replace_equal_turn_observation(self):
        sim = Simulation(scenario('delivery'))
        caravan = sim.caravans['СТ3']
        sim.observe_road('СТ3', caravan, 'А–Б', False, 2, direct=True)
        sim.observe_road('СТ3', caravan, 'А–Б', True, 2)
        self.assertEqual(caravan.blocked, ['А–Б'])
        self.assertIn('Противоречивое сообщение', sim.current[-1]['text'])

    def test_seller_priority_wins_even_when_caravan_ids_change(self):
        for preferred_id in ('А', 'Я'):
            with self.subTest(preferred_id=preferred_id):
                data = scenario('delivery')
                data['wallets']['покупатель'] = 3
                data['stores']['второй склад'] = {
                    **data['stores']['приёмный склад'], 'owner': 'покупатель',
                }
                data['caravans'][preferred_id] = {
                    **data['caravans']['СТ3'], 'owner': 'покупатель', 'destination': 'второй склад',
                }
                data['offers']['зерно ФК2']['buyer_priority'] = {'покупатель': 1}
                sim = Simulation(data)
                sim.run(1)
                self.assertEqual(sim.caravans[preferred_id].cargo, 3)
                self.assertEqual(sim.caravans['СТ3'].cargo, 0)
                self.assertEqual(sim.wallets['ФКО'], 1)

    def test_owner_priority_allocates_shared_treasury_to_urgent_order(self):
        data = scenario('delivery')
        data['wallets']['СТД'] = 1
        data['stores']['ФК2']['grain'] = 9
        data['caravans']['Я'] = dict(data['caravans']['СТ3'], priority=2)
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.caravans['Я'].cargo, 3)
        self.assertEqual(sim.caravans['СТ3'].cargo, 0)
        self.assertEqual(sim.wallets['СТД'], 0)

    def test_field_help_moves_real_reserve_then_trade_resumes(self):
        sim = Simulation(scenario('field_aid'))
        sim.run(1)
        self.assertEqual(sim.caravans['СТ3'].help_since, 1)
        self.assertEqual(sim.caravans['помощь'].node, 'А')
        resumed = Simulation.restore(sim.save())
        resumed.run(1)
        self.assertEqual(resumed.caravans['помощь'].node, 'В')
        self.assertEqual(resumed.caravans['СТ3'].reserve, 0)
        resumed.run(1)
        self.assertEqual(resumed.caravans['СТ3'].reserve, 4)
        self.assertEqual(resumed.caravans['помощь'].reserve, 1)
        self.assertIsNone(resumed.caravans['СТ3'].help_since)
        resumed.run(4)
        self.assertEqual(resumed.caravans['помощь'].node, 'А')
        self.assertEqual(resumed.wallets['ФКО'], 1)
        self.assertEqual(resumed.stores['приёмный склад'].issued, 3)
        sim.run(6)
        self.assertEqual(sim.save(), resumed.save())

    def test_field_carrier_requires_mandate_and_a_safe_return(self):
        for alteration in ({'aid_recipients': []}, {'reserve': 3, 'capacity': 3}):
            with self.subTest(alteration=alteration):
                data = scenario('field_aid')
                data['caravans']['помощь'].update(alteration)
                sim = Simulation(data)
                sim.run(3)
                self.assertEqual(sim.caravans['помощь'].node, 'А')
                self.assertEqual(sim.caravans['СТ3'].reserve, 0)

    def test_hidden_revocation_stops_partial_crossing_and_preserves_cargo(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 2
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.caravans['СТ3'].progress, 1)
        sim.add_events({'permit_events': [
            dict(turn=3, route='основной', caravan='СТ3', authority='ТР', active=False, notify_delay=3),
            dict(turn=4, route='основной', caravan='СТ3', authority='ТР', active=True),
        ]})
        sim = Simulation.restore(sim.save())
        sim.run(1)
        caravan = sim.caravans['СТ3']
        self.assertEqual((caravan.node, caravan.progress, caravan.cargo), ('А', 0, 3))
        self.assertNotIn('основной', caravan.permits)
        self.assertIn('основной', caravan.denied_passes)
        sim = Simulation.restore(sim.save())
        sim.run(3)
        self.assertNotIn('основной', sim.caravans['СТ3'].denied_passes)

    def test_reopening_permission_does_not_restore_revoked_grant(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 2
        data['permit_events'] = [
            dict(turn=2, route='основной', caravan='СТ3', authority='ТР', active=False, notify_delay=5),
            dict(turn=3, route='основной', caravan='СТ3', authority='ТР', active=True, notify_delay=5),
        ]
        sim = Simulation(data)
        sim.run(3)
        self.assertEqual(sim.caravans['СТ3'].node, 'А')
        self.assertEqual(sim.caravans['СТ3'].cargo, 3)
        self.assertNotIn('основной', sim.caravans['СТ3'].permits)

    def test_revoked_offer_cannot_be_charged(self):
        data = scenario('closed_road')
        data['routes']['обход']['reply_delay'] = 1
        data['permit_events'] = [
            dict(turn=4, route='обход', caravan='СТ3', authority='ТР', active=False, notify_delay=2),
        ]
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.wallets['ТР'], 0)
        self.assertEqual(sim.caravans['СТ3'].node, 'А')
        self.assertIn('обход', sim.caravans['СТ3'].denied_passes)

    def market_scenario(self):
        data = scenario('field_aid')
        del data['caravans']['помощь']
        buyer = data['caravans']['СТ3']
        buyer.update(node='Б', reserve=6, capacity=6)
        data['wallets']['СТД'] = 1
        data['stores']['ФК2']['issue_per_turn'] = 4
        return data

    def test_return_permit_can_be_requested_after_reaching_seller(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 2
        data['caravans']['СТ3'].update(node='Б', reserve=4, permits={'основной': 2})
        data['routes']['обход']['duration'] = 4
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.caravans['СТ3'].node, 'А')
        self.assertEqual(sim.wallets['ФКО'], 0)
        sim.run(1)
        self.assertEqual(sim.caravans['СТ3'].pending, 'обход')
        sim.run(5)
        self.assertEqual(sim.caravans['СТ3'].node, 'Б')
        self.assertEqual(sim.caravans['СТ3'].cargo, 0)
        self.assertTrue(any(e['kind'] == 'unload' for e in sim.current))

    def test_failed_competing_order_leaves_owner_slot_open(self):
        data = scenario('delivery')
        data['wallets'].update({'покупатель': 3, 'запасной продавец': 0})
        data['stores']['второй склад'] = {'owner': 'покупатель', 'node': 'Б', 'grain': 0, 'minimum': 3}
        data['stores']['запас'] = {'owner': 'запасной продавец', 'node': 'В', 'grain': 6, 'minimum': 3}
        data['offers']['запасной'] = {'source': 'запас', 'amount': 3, 'price': 1}
        data['offers']['зерно ФК2']['buyer_priority'] = {'покупатель': 3}
        data['routes']['основной']['edges'].append('В–Б')
        data['caravans']['СТ3'].update(priority=2)
        data['caravans']['первый'] = {
            **data['caravans']['СТ3'], 'owner': 'покупатель', 'destination': 'второй склад',
        }
        data['caravans']['запасной'] = {**data['caravans']['СТ3'], 'node': 'В', 'priority': 1}
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.caravans['первый'].cargo, 3)
        self.assertEqual(sim.caravans['СТ3'].cargo, 0)
        self.assertEqual(sim.caravans['запасной'].cargo, 3)

    def test_owner_retargets_during_edge_without_reusing_progress(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 2
        data['stores']['новый склад'] = {'owner': 'СТД', 'node': 'В', 'grain': 0}
        data['routes']['основной']['edges'].append('В–Б')
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual((sim.caravans['СТ3'].node, sim.caravans['СТ3'].progress), ('А', 1))
        sim.add_events({'destination_events': [
            dict(turn=3, caravan='СТ3', authority='СТД', destination='новый склад'),
        ]})
        sim = Simulation.restore(sim.save())
        sim.run(1)
        self.assertEqual((sim.caravans['СТ3'].node, sim.caravans['СТ3'].cargo), ('Б', 3))
        self.assertFalse(any(e['kind'] == 'unload' for e in sim.current))
        sim.run(2)
        self.assertEqual(sim.stores['новый склад'].grain, 3)
        self.assertEqual(sim.caravans['СТ3'].node, 'В')

    def test_downstream_closure_does_not_cancel_valid_current_edge(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 3
        data['edges']['А–В']['cost'] = 2
        data['routes']['основной']['edges'] = ['А–В', 'В–Б']
        data['events'] = [{'turn': 3, 'edge': 'В–Б', 'open': False, 'notify': {'СТ3': 0}}]
        sim = Simulation(data)
        sim.run(3)
        self.assertEqual((sim.caravans['СТ3'].node, sim.caravans['СТ3'].cargo), ('В', 3))
        self.assertIsNone(sim.caravans['СТ3'].edge)

    def test_seeded_contact_continues_from_checkpoint_and_changes_control(self):
        sim = Simulation(scenario('local_dispute'))
        sim.run(1)
        contact = next(e for e in sim.current if e['kind'] == 'contact')
        self.assertEqual(contact['rolls'], {'academy': 2, 'workshop': 5})
        self.assertEqual(sim.contacts.claims['переправа']['контроль переправы'], 'workshop')
        resumed = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(4)
        resumed.run(4)
        self.assertEqual(sim.save(), resumed.save())
        self.assertEqual(sim.contacts.claims['переправа']['контроль переправы'], 'academy')

    def test_unknown_scale_defers_to_gm_without_using_dice(self):
        data = scenario('local_dispute')
        data['formations']['academy_watch']['scale'] = 'unknown'
        sim = Simulation(data)
        initial = sim.contacts.rng.getstate()
        sim.run(5)
        self.assertEqual(initial, sim.contacts.rng.getstate())
        self.assertFalse(sim.contacts.claims)
        self.assertTrue(any(e['kind'] == 'contact_pending' for e in sim.current))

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

    def test_paid_evacuation_boards_and_moves_with_carrier_across_turns(self):
        sim = Simulation(scenario('paid_transport'))
        sim.run(4)
        self.assertIn('помощь', sim.evacuations)
        self.assertEqual(sim.wallets['СТД'], 3)
        self.assertEqual(sim.available_funds('СТД'), 1)
        sim.run(1)
        self.assertEqual(sim.caravans['помощь'].progress, 1)
        self.assertEqual(sim.caravans['СТ3'].node, 'В')
        resumed = Simulation.restore(sim.save())
        resumed.run(1)
        self.assertEqual(resumed.caravans['СТ3'].node, 'А')
        self.assertEqual(resumed.wallets['помощь'], 2)
        self.assertEqual(resumed.wallets['СТД'], 1)
        self.assertFalse(resumed.evacuations)
        sim.run(1)
        self.assertEqual(sim.save(), resumed.save())

    def test_failed_evacuation_releases_fare_and_does_not_move_passenger(self):
        data = scenario('paid_transport')
        data['events'] = [{'turn': 5, 'edge': 'А–В', 'open': False}]
        sim = Simulation(data)
        sim.run(6)
        self.assertEqual(sim.caravans['СТ3'].node, 'В')
        self.assertEqual(sim.available_funds('СТД'), 3)
        self.assertEqual(sim.wallets['помощь'], 0)
        self.assertFalse(sim.evacuations)

    def test_treaty_and_continuing_project_share_the_calendar(self):
        sim = Simulation(scenario('agreement_and_preparation'))
        sim.run(2)
        council = sim.council
        self.assertIn(('guard', 'practice'), council.projects)
        self.assertEqual(council.resources['guard']['readiness'], 0)
        self.assertEqual(next(iter(council.agreements.values())).status, 'active')
        resumed = Simulation.restore(sim.save())
        resumed.run(4)
        self.assertEqual(resumed.council.resources['guild']['grain'], 2)
        self.assertEqual(resumed.council.resources['guard']['grain'], 2)
        self.assertEqual(resumed.council.resources['guard']['readiness'], 2)
        self.assertEqual(next(iter(resumed.council.agreements.values())).status, 'fulfilled')
        self.assertFalse(resumed.council.pending['guard'])
        sim.run(4)
        self.assertEqual(sim.save(), resumed.save())

    def test_breach_changes_only_known_direction_after_notice(self):
        data = scenario('agreement_and_preparation')
        data['actors']['guild']['resources']['grain'] = 3
        sim = Simulation(data)
        sim.run(5)
        self.assertEqual(next(iter(sim.council.agreements.values())).status, 'breached')
        self.assertEqual(sim.council.relations['guard']['guild']['diplomacy'], 50)
        self.assertTrue(sim.council.pending['guard'])
        sim.run(1)
        self.assertEqual(sim.council.relations['guard']['guild'], {'diplomacy': 20, 'economy': None})
        self.assertFalse(sim.council.relations['guild'])
        self.assertEqual(sim.council.resources['guard']['grain'], 1)

    def test_calendar_opens_an_initiative_without_a_goal_or_crisis(self):
        data = scenario('workshop_and_academy')
        workshop = data['actors']['workshop']
        workshop.update(resources={'tools': 2, 'notes': 0, 'time': 2}, retain={})
        workshop['actions'] = [dict(id='inspect', kind='produce', resource='notes', amount=1,
                                    cost={'time': 1}, starts=2, period=2, duration=2)]
        sim = Simulation(data)
        sim.run(2)
        self.assertIn(('workshop', 'inspect'), sim.council.projects)
        self.assertEqual(sim.council.resources['workshop']['notes'], 0)
        sim.run(3)
        self.assertEqual(sim.council.resources['workshop']['notes'], 2)
        self.assertFalse(sim.council.projects)

    def test_public_observation_changes_request_only_after_delivery(self):
        data = scenario('exchange_and_patrol')
        guild = data['actors']['guild']
        guild.update(resources={'grain': 3}, goals=[], actions=[], public_resources=['grain'])
        guard = data['actors']['guard']
        guard['actions'] = [guard['actions'][0], dict(id='inspect', kind='observe', target='guild',
                            resource='grain', amount=1, cost={}, starts=1, period=3)]
        guard['actions'][0]['evidence'] = dict(target='guild', resource='grain', minimum=2, max_age=1)
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.council.queue[0][2], 'observation')
        self.assertFalse(sim.council.observations['guard'])
        resumed = Simulation.restore(sim.save())
        resumed.run(1)
        self.assertEqual(resumed.council.queue[0][2], 'request')
        self.assertEqual(resumed.council.observations['guard'][('guild', 'grain')].amount, 3)
        resumed.run(2)
        self.assertEqual(resumed.council.resources['guard']['grain'], 2)
        guild['public_resources'] = []
        with self.assertRaises(ValueError):
            Simulation(data)

    def test_inspect_cli_only_shows_selected_actor_reports(self):
        sim = Simulation(scenario('agreement_and_preparation'))
        sim.run(4)
        script = HERE / 'turns.py'
        with tempfile.TemporaryDirectory() as directory:
            saved = Path(directory) / 'save.json'
            saved.write_text(json.dumps(sim.save(), ensure_ascii=False), encoding='utf-8')
            result = subprocess.run(
                [sys.executable, '-B', str(script), 'inspect', str(saved), '--actor', 'guard', '--journal'],
                check=True, capture_output=True, text=True,
            )
        view = json.loads(result.stdout)
        self.assertEqual(view['resources']['grain'], 1)
        self.assertTrue(any(report['kind'] == 'treaty_signed' for report in view['reports']))
        self.assertNotIn('state', view)
        self.assertTrue(all(entry['subject'] == 'guard'
                            for turn in view['journal'] for entry in turn['entries']))

    def test_treaty_opens_trade_route_and_expires_after_fulfillment(self):
        sim = Simulation(scenario('negotiated_passage'))
        sim.run(2)
        caravan = sim.caravans['СТ3']
        self.assertEqual(caravan.cargo, 0)
        self.assertFalse(sim.treaty_permits(caravan, known=True))
        restored = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(3)
        restored.run(3)
        self.assertEqual(sim.save(), restored.save())
        self.assertEqual(caravan.node, 'Б')
        self.assertEqual(sim.wallets['ФКО'], 1)
        self.assertEqual(sim.wallets['ТР'], 0)
        self.assertEqual(sim.treaty_permits(caravan, known=True), {'основной': 6})
        sim.run(2)
        self.assertFalse(sim.treaty_permits(caravan, known=True))

    def test_breach_invalidates_pass_before_notice_arrives(self):
        data = scenario('negotiated_passage')
        data['actors']['ТР']['resources']['ration'] = 1
        sim = Simulation(data)
        sim.run(4)
        caravan = sim.caravans['СТ3']
        self.assertEqual((caravan.node, caravan.cargo), ('А', 3))
        self.assertEqual(sim.treaty_permits(caravan, known=True), {'основной': 6})
        self.assertFalse(sim.treaty_permits(caravan, known=False))
        self.assertTrue(any(e['kind'] == 'blocked' for e in sim.current))
        sim.run(1)
        self.assertFalse(sim.treaty_permits(caravan, known=True))

    def test_treaty_access_must_cover_whole_crossing_and_match_authority(self):
        data = scenario('negotiated_passage')
        data['edges']['А–Б']['cost'] = 2
        data['actors']['СТД']['actions'][0]['transit_turns'] = 2
        sim = Simulation(data)
        sim.run(5)
        self.assertEqual(sim.wallets['ФКО'], 0)
        data['routes']['основной']['authority'] = 'ФКО'
        with self.assertRaisesRegex(ValueError, 'владелец маршрута'):
            Simulation(data)

    def test_route_authority_can_suspend_treaty_access_for_one_caravan(self):
        data = scenario('negotiated_passage')
        data['permit_events'] = [
            dict(turn=4, route='основной', caravan='СТ3', authority='ТР', active=False, notify_delay=2),
        ]
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.caravans['СТ3'].node, 'А')
        self.assertFalse(sim.treaty_permits(sim.caravans['СТ3'], known=True))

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

    def test_calendar_rotation_assigns_a_real_formation_and_resumes(self):
        sim = Simulation(scenario('post_rotation'))
        sim.run(1)
        self.assertEqual(sim.contacts.holders['переправа'], 'academy_watch')
        sim.run(1)
        self.assertEqual(sim.contacts.holders['переправа'], 'academy_relief')
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'переправа')
        self.assertEqual(sim.council.resources['academy']['time'], 2)
        resumed = Simulation.restore(json.loads(json.dumps(sim.save())))
        self.assertEqual(resumed.inspect('academy', False)['posts'], {'переправа': 'academy_relief'})
        resumed.run(2)
        self.assertEqual(resumed.contacts.holders['переправа'], 'academy_watch')
        sim.run(2)
        self.assertEqual(resumed.save(), sim.save())

    def test_post_cannot_rotate_without_free_relief_or_authority(self):
        data = scenario('post_rotation')
        data['posts']['второй пост'] = dict(owner='academy', node='переправа', roster=['academy_relief'])
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.contacts.holders['переправа'], 'academy_watch')
        self.assertEqual(sim.council.resources['academy']['time'], 3)
        data['actors']['workshop']['actions'] = data['actors']['academy']['actions']
        data['actors']['workshop']['resources']['time'] = 1
        with self.assertRaisesRegex(ValueError, 'нет полномочий'):
            Simulation(data)

    def test_market_announcement_is_delayed_and_does_not_authorize_empty_stock(self):
        data = scenario('negotiated_passage')
        data['actors'] = {}
        data['caravans']['СТ3']['permits'] = {'основной': None}
        data['market_delay'] = 1
        data['stores']['ФК2'].update(grain=6, minimum=3, issue_per_turn=3)
        sim = Simulation(data)
        sim.run(1)
        self.assertFalse(sim.market)
        resumed = Simulation.restore(json.loads(json.dumps(sim.save())))
        resumed.run(1)
        self.assertTrue(resumed.market['зерно ФК2'])
        self.assertEqual(resumed.wallets['ФКО'], 0)
        self.assertTrue(any(e['kind'] == 'blocked' for e in resumed.current))

    def test_scene_resolution_can_be_entered_after_loading(self):
        data = scenario('local_dispute')
        data['formations']['academy_watch']['scale'] = 'unknown'
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(len(sim.summary()['gm_requests']), 1)
        sim = Simulation.restore(sim.save())
        sim.add_events({'scene_resolutions': [
            dict(turn=2, node='переправа', objective='контроль переправы', winner='academy'),
        ]})
        rng = sim.contacts.rng.getstate()
        sim.run(1)
        self.assertEqual(rng, sim.contacts.rng.getstate())
        self.assertEqual(sim.contacts.claims['переправа']['контроль переправы'], 'academy')
        self.assertFalse(sim.summary()['gm_requests'])

    def test_mana_depletion_blocks_service_without_destroying_crystals(self):
        sim = Simulation(scenario('crystals_and_mana'))
        sim.run(1)
        self.assertEqual(sim.council.resources['СТД']['studies'], 1)
        self.assertEqual(sim.resources.sources['источник'].available, 1)
        sim.run(1)
        self.assertEqual(sim.resources.sources['источник'].available, 0)
        self.assertEqual(sim.council.resources['СТД']['studies'], 1)
        self.assertEqual(sim.caravans['СТ3'].cargo, 3)
        self.assertEqual(sim.stores['мёртвые'].grain, 4)
        resumed = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(3)
        resumed.run(3)
        self.assertEqual(sim.save(), resumed.save())
        self.assertEqual(resumed.resources.mines['жила'].remaining, 0)
        self.assertEqual(resumed.inventory_totals(), {'crystal': 3, 'dead_crystal': 4})
        self.assertGreater(resumed.stores['приёмный склад'].issued, 0)

    def test_mana_permission_and_competition_recheck_at_execution(self):
        data = scenario('crystals_and_mana')
        data['mana_sources']['источник']['available'] = 1
        data['crisis_orders'] = []
        import copy
        data['actors']['ТР'] = copy.deepcopy(data['actors']['СТД'])
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sum(pool['studies'] for pool in sim.council.resources.values()), 1)
        self.assertEqual(sim.resources.spent['источник'], 1)
        data['mana_sources']['источник']['access'] = []
        with self.assertRaisesRegex(ValueError, 'нет полномочий'):
            Simulation(data)

    def test_scale_changes_preserve_transit_and_inventory(self):
        data = scenario('delivery')
        data['edges']['А–Б']['cost'] = 2
        direct = Simulation(data)
        direct.run(4)
        switched = Simulation(data)
        switched.add_events({'scale_events': [
            dict(turn=2, node='А', scale='continental'),
            dict(turn=3, node='Б', scale='hex'),
            dict(turn=4, node='Б', scale='regional'),
        ]})
        switched.run(2)
        self.assertEqual(switched.caravans['СТ3'].progress, 1)
        switched = Simulation.restore(json.loads(json.dumps(switched.save())))
        switched.run(2)
        self.assertEqual(switched.inventory_totals(), direct.inventory_totals())
        self.assertEqual(switched.snapshot()['caravans'], direct.snapshot()['caravans'])
        self.assertEqual(switched.snapshot()['stores'], direct.snapshot()['stores'])

    def test_pf2e_focus_blocks_aggregation_until_scene_released(self):
        sim = Simulation(scenario('delivery'))
        sim.add_events({'scale_events': [dict(turn=2, node='Б', scale='pf2e'),
                                        dict(turn=3, node='Б', scale='regional')]})
        sim.run(2)
        self.assertEqual((sim.caravans['СТ3'].node, sim.caravans['СТ3'].cargo), ('А', 3))
        self.assertEqual(sim.summary()['gm_requests'][0]['node'], 'Б')
        sim.run(2)
        self.assertEqual((sim.caravans['СТ3'].node, sim.caravans['СТ3'].cargo), ('Б', 0))

    def test_mobile_formations_meet_on_edge_and_only_winner_continues(self):
        sim = Simulation(scenario('formations_at_crossing'))
        sim.run(1)
        contact = next(e for e in sim.current if e['kind'] == 'contact')
        self.assertEqual(contact['rolls'], {'academy': 2, 'workshop': 5})
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'А')
        self.assertEqual(sim.units.units['guild_watch'].progress, 1)
        restored = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        restored.run(1)
        self.assertEqual(sim.save(), restored.save())
        self.assertEqual(restored.contacts.formations['guild_watch'].node, 'А')
        self.assertTrue(restored.balance_ok())

    def test_local_retreat_resumes_both_on_the_road_and_at_a_waypoint(self):
        data = scenario('local_march')
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.forms['дозор'].node, 'передовой пост')
        self.assertEqual(sim.units.units['дозор'].progress, 1)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertEqual(sim.units.forms['дозор'].node, 'брод')
        self.assertIsNone(sim.units.units['дозор'].target)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(2)
        self.assertEqual(sim.units.forms['дозор'].node, 'тыловой лагерь')
        self.assertEqual(sim.units.units['дозор'].reserve, 0)
        self.assertFalse(sim.units.marches)
        self.assertTrue(sim.balance_ok())
        replay = Simulation(data)
        replay.run(4)
        self.assertEqual(sim.save(), replay.save())

    def test_local_retreat_stops_when_the_next_road_is_closed(self):
        sim = Simulation(scenario('local_march'))
        sim.run(2)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.add_events({'events': [
            dict(turn=3, edge='к заставе', open=False, notify={}),
            dict(turn=4, edge='к заставе', open=True, notify={}),
        ]})
        sim.run(1)
        self.assertTrue(any(row['kind'] == 'unit_blocked' for row in sim.current))
        self.assertFalse(sim.units.marches)
        sim.run(1)
        self.assertEqual(sim.units.forms['дозор'].node, 'брод')
        self.assertTrue(sim.balance_ok())

    def test_local_march_rejects_cross_region_and_nonadjacent_waypoints(self):
        data = scenario('local_march')
        data['map']['places']['тыловой лагерь']['region'] = 'другой район'
        with self.assertRaisesRegex(ValueError, 'смежных узлов одного региона'):
            Simulation(data)
        data = scenario('local_march')
        data['unit_orders'][0]['via'] = ['застава']
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.forms['дозор'].node, 'передовой пост')
        self.assertFalse(next(row for row in sim.current if row['kind'] == 'unit_order')['applied'])

    def test_added_local_march_can_be_stopped_at_a_waypoint(self):
        data = scenario('local_march')
        march = data.pop('unit_orders')[0]
        march['action'] = 'move'
        sim = Simulation(data)
        sim.add_events({'unit_orders': [march]})
        sim.run(2)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.add_events({'unit_orders': [dict(turn=3, authority='совет', unit='дозор', action='stop')]})
        sim.run(2)
        self.assertEqual(sim.units.forms['дозор'].node, 'брод')
        self.assertFalse(sim.units.marches)
        self.assertTrue(sim.balance_ok())

    def test_committed_assault_retries_after_defeat_and_replays(self):
        data = scenario('node_battle')
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.contacts.claims['переправа']['военный контроль'], 'east')
        self.assertEqual(sim.units.forms['west_guard'].node, 'западный пост')
        self.assertEqual(sim.units.forms['west_guard'].combat, 1.6)
        self.assertEqual(sim.units.units['west_guard'].readiness, 1.6)
        self.assertFalse(any(row.get('kind') == 'battle_report' for row in sim.strategy.evidence('west')))
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertEqual(sim.contacts.claims['переправа']['военный контроль'], 'west')
        self.assertEqual(sim.units.forms['west_guard'].node, 'переправа')
        self.assertEqual(sim.units.units['east_guard'].readiness, 1.5)
        self.assertEqual(sim.units.forms['west_guard'].combat, 1.4)
        battle = next(row for row in sim.current if row['kind'] == 'battle')
        self.assertEqual(battle['combat_losses'], {'west_guard': 0.2, 'east_guard': 0.3})
        self.assertFalse(sim.units.battles.assaults)
        report, = sim.strategy.evidence('west')
        self.assertEqual((report['turn'], report['observed'], report['winner']), (2, 1, 'east'))
        self.assertEqual((report['combat_lost'], report['combat'], report['readiness']), (0.4, 1.6, 1.6))
        self.assertFalse(sim.strategy.evidence('observer'))
        self.assertTrue(sim.balance_ok())
        replay = Simulation(data)
        replay.run(2)
        self.assertEqual(sim.save(), replay.save())

    def test_uncommitted_assault_ends_after_defeat(self):
        data = scenario('node_battle')
        del data['unit_orders'][0]['committed']
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.contacts.claims['переправа']['военный контроль'], 'east')
        self.assertFalse(any(row['kind'] == 'battle' for row in sim.current))
        self.assertFalse(sim.units.battles.assaults)

    def test_supply_rest_recovers_readiness_but_not_combat_losses(self):
        data = scenario('node_battle')
        data['formations']['west_guard']['combat'] = 3
        data['units']['west_guard']['readiness'] = 1
        data['unit_orders'][0]['committed'] = False
        data['wallets']['west'] = 0
        data['depots']['западное снабжение'] = dict(
            owner='west', node='западный пост', profile='гарнизон', stock=2)
        data['unit_orders'].extend(dict(turn=turn, authority='west', unit='west_guard', action='rest')
                                   for turn in (2, 3))
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.forms['west_guard'].combat, 2.7)
        self.assertEqual(sim.units.units['west_guard'].readiness, 1)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(2)
        self.assertEqual(sim.units.forms['west_guard'].combat, 2.7)
        self.assertEqual(sim.units.units['west_guard'].readiness, 2.7)
        self.assertTrue(sim.balance_ok())

    def test_committed_assault_blocks_retreat_until_cancelled(self):
        data = scenario('node_battle')
        data['seed'] = 5
        data['formations']['west_guard']['combat'] = 0.2
        data['units']['west_guard']['readiness'] = 0.2
        sim = Simulation(data)
        sim.add_events({'unit_orders': [
            dict(turn=2, authority='west', unit='west_guard', action='retreat', target='переправа'),
        ]})
        sim.run(2)
        self.assertFalse(next(row for row in sim.current if row['kind'] == 'unit_order')['applied'])
        self.assertEqual(sim.units.units['west_guard'].readiness, 0)
        self.assertFalse(sim.units.battles.assaults)

        cancelled = Simulation(data)
        cancelled.run(1)
        cancelled.add_events({'unit_orders': [dict(turn=2, authority='west', unit='west_guard', action='stop')]})
        cancelled.run(1)
        self.assertEqual(cancelled.units.units['west_guard'].readiness, 0.1)
        self.assertFalse(cancelled.units.battles.assaults)
        self.assertFalse(any(row['kind'] == 'battle' for row in cancelled.current))

    def test_committed_assault_waits_for_closed_road_to_reopen(self):
        sim = Simulation(scenario('node_battle'))
        sim.add_events({'events': [
            dict(turn=2, edge='западная дорога', open=False, notify={}),
            dict(turn=3, edge='западная дорога', open=True, notify={}),
        ]})
        sim.run(2)
        self.assertIn('west_guard', sim.units.battles.assaults)
        self.assertFalse(any(row['kind'] == 'battle' for row in sim.current))
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertEqual(sim.units.forms['west_guard'].node, 'переправа')
        self.assertFalse(sim.units.battles.assaults)

    def test_withdrawal_allows_capture_without_a_battle(self):
        data = scenario('node_battle')
        data['unit_orders'][1].update(action='retreat', target='восточный лагерь')
        sim = Simulation(data)
        sim.run(1)
        battle = next(row for row in sim.current if row['kind'] == 'battle')
        self.assertEqual(battle['rolls'], {})
        self.assertEqual(battle['combat_losses'], {})
        self.assertEqual(battle['winner'], 'west')
        self.assertEqual(sim.units.forms['east_guard'].node, 'восточный лагерь')
        self.assertEqual(sim.units.units['east_guard'].readiness, 2)

    def test_draw_causes_losses_on_both_sides_without_changing_control(self):
        data = scenario('node_battle')
        data['seed'] = 0
        sim = Simulation(data)
        sim.run(1)
        battle = next(row for row in sim.current if row['kind'] == 'battle')
        self.assertIsNone(battle['winner'])
        self.assertEqual(battle['combat_losses'], {'west_guard': 0.3, 'east_guard': 0.3})
        self.assertNotIn('переправа', sim.contacts.claims)
        self.assertIn('west_guard', sim.units.battles.assaults)

    def test_split_merge_preserves_strength_reserve_and_combined_supply(self):
        data = scenario('formations_at_crossing')
        data['unit_orders'] = [
            dict(turn=1, authority='academy', unit='academy_watch', action='split', target='reserve',
                 share=dict(control=1, combat=1, reserve=4, capacity=4, readiness=1, upkeep=1)),
            dict(turn=2, authority='academy', unit='academy_watch', action='merge', target='reserve'),
        ]
        sim = Simulation(data)
        sim.contacts.losses = {'А': {'пост': {'academy_watch': 1}}}
        sim.run(1)
        self.assertEqual(sum(f.combat for f in sim.contacts.formations.values() if f.owner == 'academy'), 2)
        self.assertEqual(sum(sim.units.units[k].reserve for k in ('academy_watch', 'reserve')), 6)
        self.assertEqual(sim.contacts.losses['А']['пост'], {'academy_watch': 1})
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertNotIn('reserve', sim.units.units)
        self.assertEqual(sim.units.units['academy_watch'].reserve, 4)
        self.assertEqual(sim.units.units['academy_watch'].upkeep, 2)
        self.assertEqual(sim.contacts.losses['А']['пост'], {'academy_watch': 1})
        self.assertTrue(sim.balance_ok())

    def test_retreat_requires_permitted_edge_and_stationary_unit_cannot_march(self):
        data = scenario('formations_at_crossing')
        data['unit_orders'][0]['action'] = 'retreat'
        data['routes']['округ']['authorized'] = ['workshop']
        data['units']['guild_watch']['speed'] = 0
        sim = Simulation(data)
        sim.run(1)
        self.assertTrue(all(not row['applied'] for row in sim.current if row['kind'] == 'unit_order'))
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'А')
        self.assertEqual(sim.contacts.formations['guild_watch'].node, 'Б')
        self.assertFalse(any(row['kind'] == 'contact' for row in sim.current))

    def test_autonomous_deployment_uses_known_route_then_checks_actual_access(self):
        data = scenario('formations_at_crossing')
        data['unit_orders'] = []
        data['actors']['academy']['goals'] = []
        data['actors']['academy']['actions'] = [
            dict(id='reposition', kind='deploy', resource='academy_watch', target='Б',
                 amount=1, cost={}, period=1),
        ]
        data['events'] = [{'turn': 1, 'edge': 'переправа', 'open': False},
                          {'turn': 2, 'edge': 'переправа', 'open': True}]
        sim = Simulation(data)
        sim.run(1)
        self.assertTrue(any(row['kind'] == 'actor_deploy' and not row['applied'] for row in sim.current))
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'А')
        sim.run(2)
        self.assertEqual(sim.contacts.formations['academy_watch'].node, 'Б')

    def test_three_sided_contact_goes_to_gm_without_random_draw(self):
        data = scenario('local_dispute')
        data['actors']['third'] = {'provenance':'example', 'resources':{}, 'goals':[], 'actions':[]}
        data['formations']['third_unit'] = {**data['formations']['academy_watch'], 'owner':'third'}
        data['contacts'][0]['sides']['third'] = ['third_unit']
        sim = Simulation(data)
        initial = sim.contacts.rng.getstate()
        sim.run(1)
        self.assertEqual(initial, sim.contacts.rng.getstate())
        self.assertEqual(len(sim.summary()['gm_requests']), 1)

    def test_isolated_formation_loses_readiness_on_review_after_reload(self):
        data = scenario('formations_at_crossing')
        data['units']['academy_watch'].update(reserve=0, review_after=2)
        data['unit_orders'] = []
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.units.units['academy_watch'].readiness, 2)
        self.assertEqual(sim.units.units['academy_watch'].missed_streak, 1)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        sim.run(1)
        self.assertEqual(sim.units.units['academy_watch'].readiness, 1)
        self.assertEqual(sim.units.forms['academy_watch'].combat, 2)
        self.assertEqual(sim.units.units['academy_watch'].missed_streak, 2)
        self.assertTrue(sim.balance_ok())

    def test_ultimatum_refusal_leads_to_treaty_termination(self):
        sim = Simulation(scenario('schism'))
        sim.run(3)
        agreement = next(iter(sim.council.agreements.values()))
        self.assertEqual((agreement.status, agreement.breached_at), ('terminated', 3))
        self.assertEqual(sim.council.ultimatum_refused['guild'], {('oaths', 'grain')})
        self.assertEqual(sim.council.relations['oaths']['guild']['diplomacy'], 30)
        self.assertEqual(sim.council.relations['guild']['oaths']['diplomacy'], 0)
        sim.run(1)
        self.assertEqual(sim.council.relations['oaths']['guild']['diplomacy'], 0)
        self.assertNotIn(('guild', 'grain'), sim.council.pending['oaths'])
        self.assertEqual(sim.council.resources['oaths']['grain'], 1)
        self.assertTrue(sim.balance_ok())

    def test_terminate_without_active_treaty_is_unavailable(self):
        sim = Simulation(scenario('schism'))
        sim.run(3)
        view = sim.council.actor_view('guild')
        action = next(item for item in view.actions if item.id == 'cut_support')
        self.assertEqual(unavailable(view, action), 'нет действующего договора с этой стороной')
        self.assertFalse(sim.council.execute('guild', Choice('terminate', 'проверка', action=action)))
        self.assertTrue(sim.balance_ok())

    def test_schism_dissolves_authority_and_heirs_act_autonomously(self):
        sim = Simulation(scenario('schism'))
        sim.run(8)
        council = sim.council
        self.assertEqual(council.goals['oaths'], ())
        self.assertEqual(council.actions['oaths'], ())
        self.assertEqual(council.resources['oaths'], {'grain': 0, 'work': 0})
        self.assertIn('oaths', council.split_parents)
        self.assertEqual(council.resources['oaths_light'], {'grain': 1, 'work': 2})
        self.assertEqual(council.resources['oaths_watch'], {'grain': 0, 'work': 2})
        self.assertEqual(sim.units.forms['СК1'].owner, 'oaths_light')
        self.assertEqual(sim.units.forms['СК2'].owner, 'oaths_watch')
        self.assertEqual(sim.units.origin['СК1'], 'oaths_light')
        splits = [entry for row in sim.journal for entry in row['entries']
                  if entry['kind'] == 'actor_split']
        self.assertEqual({entry['subject'] for entry in splits},
                         {'oaths', 'oaths_light', 'oaths_watch'})
        self.assertTrue(sim.balance_ok())

    def test_schism_resume_matches_direct_run(self):
        direct = Simulation(scenario('schism'))
        direct.run(8)
        sim = Simulation(scenario('schism'))
        sim.run(3)
        restored = Simulation.restore(json.loads(json.dumps(sim.save())))
        restored.run(5)
        self.assertEqual(restored.save(), direct.save())

    def test_split_requires_full_distribution(self):
        data = scenario('schism')
        data['splits'][0]['successors'][0]['resources'] = {'grain': 0, 'work': 0}
        sim = Simulation(data)
        with self.assertRaises(ValueError):
            sim.run(6)

    def test_split_arrives_through_events(self):
        data = scenario('schism')
        splits = data.pop('splits')
        sim = Simulation(data)
        sim.add_events({'splits': splits})
        sim.run(8)
        self.assertIn('oaths_light', sim.council.resources)
        self.assertIn('oaths', sim.council.split_parents)
        self.assertTrue(sim.balance_ok())

    def test_split_transfers_post_and_stationary_roster(self):
        data = scenario('post_rotation')
        data['splits'] = [dict(turn=2, actor='academy', person='Совет академии',
                               reason='Распад совета', successors=[
                                   dict(id='guard', provenance='example', source='post_rotation',
                                        motive='Продолжить службу', resources={'time': 3},
                                        units=['academy_watch', 'academy_relief'], posts=['переправа'],
                                        actions=data['actors']['academy']['actions']),
                                   dict(id='scholars', provenance='example', source='post_rotation',
                                        motive='Сохранить мастерскую', resources={'tools': 0, 'notes': 0}),
                               ])]
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.contacts.posts['переправа'].owner, 'guard')
        self.assertEqual(sim.contacts.holders['переправа'], 'academy_relief')
        resumed = Simulation.restore(json.loads(json.dumps(sim.save())))
        self.assertEqual(resumed.contacts.formations['academy_watch'].owner, 'guard')
        self.assertEqual(resumed.contacts.formations['academy_relief'].owner, 'guard')
        self.assertEqual(resumed.inspect('guard', False)['posts'], {'переправа': 'academy_relief'})
        resumed.run(2)
        sim.run(2)
        self.assertEqual(resumed.save(), sim.save())

if __name__ == '__main__':
    unittest.main()
