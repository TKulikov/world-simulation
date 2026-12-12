import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT, scenario
from turns import Simulation
from world_simulation.actors.choices import Choice, unavailable


class ActorsTest(unittest.TestCase):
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
        script = ROOT / 'turns.py'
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
