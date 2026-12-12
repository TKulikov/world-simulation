import json
import unittest

from tests.support import scenario
from turns import Simulation


class TransportTest(unittest.TestCase):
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
