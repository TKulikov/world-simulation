"""Военные действия при смене отношений, нейтралитете и прекращении огня."""

from copy import deepcopy
import unittest

from tests.support import scenario, stage
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.forces.battles import DISPUTE_OBJECTIVE, OCCUPATION
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent


def pair(left='west', right='east', initial='war'):
    return {'river': dict(parties=[left, right], initial=initial)}


def change(turn, status, **extra):
    return dict(turn=turn, war='river', status=status, cause='Решение сторон', **extra)


def events(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


class WarTest(unittest.TestCase):
    def test_summary_separates_fights_unopposed_control_and_reports(self):
        for name, rules, expected in (
                ('node_battle', pair(), (2, 0, 0, {'west': 6, 'east': 5})),
                ('production_under_occupation', pair(), (0, 2, 0, {'west': 0, 'east': 0})),
                ('formations_at_crossing', pair('workshop', 'academy'),
                 (0, 0, 2, {'workshop': 5, 'academy': 6}))):
            with self.subTest(scenario=name):
                sim = Simulation(dict(scenario(name), wars=rules))
                sim.run(6)
                total = sim.summary()['wars']['river']['totals']
                self.assertEqual((total['battles'], total['unopposed'], total['contacts'],
                                  total['troop_losses']), expected)
                self.assertNotIn('totals', sim.snapshot()['wars']['river'])
                self.assertEqual(sim.summary(), Simulation.restore(sim.save()).summary())

    def test_restore_rejects_wrong_war_and_reassigned_losses(self):
        sim = Simulation(dict(scenario('node_battle'), wars=pair()))
        sim.run(2)
        for mutation in ('unknown', 'omitted', 'swapped', 'duplicate'):
            with self.subTest(mutation=mutation):
                saved = sim.save()
                saved.pop('checksum')
                battle = next(row for row in saved['journal'][0]['entries'] if row['kind'] == 'battle')
                sides = battle['sides']
                if mutation == 'unknown':
                    battle['war'] = 'другая война'
                elif mutation == 'omitted':
                    del battle['war']
                elif mutation == 'swapped':
                    sides['east'], sides['west'] = sides['west'], sides['east']
                else:
                    sides['east'].append('east_guard')
                with self.assertRaisesRegex(ValueError, 'войн'):
                    Simulation.restore(checkpoint(saved))

    def test_only_the_faster_column_meets_the_opponent_this_turn(self):
        data = scenario('formations_at_crossing')
        data['wars'] = pair('workshop', 'academy')
        data['edges']['переправа']['cost'] = 3
        for name in ('fast_a', 'fast_b'):
            data['formations'][name] = deepcopy(data['formations']['guild_watch'])
            data['units'][name] = dict(data['units']['guild_watch'], speed=2)
            data['unit_orders'].append(dict(data['unit_orders'][0], unit=name))
        sim = Simulation(data)
        sim.step()
        battle, = events(sim, 'contact')
        self.assertEqual(battle['sides']['workshop'], ['fast_a', 'fast_b'])
        self.assertEqual(sim.units.units['guild_watch'].progress, 1)
        self.assertNotIn('guild_watch', battle['troop_losses'])
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_crossing_needs_war_only_in_explicit_mode_and_skips_neutral_bystanders(self):
        data = scenario('formations_at_crossing')
        original = Simulation(data)
        original.step()
        self.assertNotIn('wars', original.snapshot())
        self.assertTrue(events(original, 'contact'))
        for rules in ({}, pair('workshop', 'academy', 'peace')):
            sim = Simulation(dict(data, wars=rules))
            rng = sim.contacts.rng.getstate()
            sim.run(2)
            self.assertEqual(sim.units.forms['guild_watch'].node, 'А')
            self.assertEqual(sim.units.forms['academy_watch'].node, 'Б')
            self.assertEqual(sim.contacts.rng.getstate(), rng)
            self.assertFalse(sim.contacts.claims)
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        data['wars'] = pair('workshop', 'academy')
        data['wallets']['guest'] = 0
        data['formations']['visitor'] = dict(data['formations']['academy_watch'], owner='guest')
        data['units']['visitor'] = deepcopy(data['units']['academy_watch'])
        data['unit_orders'].append(dict(data['unit_orders'][1], authority='guest', unit='visitor'))
        sim = Simulation(data)
        sim.step()
        contact, = events(sim, 'contact')
        self.assertEqual(contact['war'], 'river')
        self.assertEqual(contact['sides'], {'academy': ['academy_watch'], 'workshop': ['guild_watch']})
        self.assertEqual({k: v for k, v in contact.items() if k not in ('war', 'sides')},
                         events(original, 'contact')[0])
        self.assertEqual(sim.units.units['visitor'].progress, 1)
        sim.step()
        self.assertEqual(sim.units.forms['visitor'].node, 'Б')
        self.assertEqual(sim.units.forms['visitor'].troops, {'standard': 20})

    def test_crossing_checks_the_turn_of_contact_in_both_directions(self):
        for initial, status in (('war', 'peace'), ('peace', 'war')):
            with self.subTest(initial=initial):
                data = scenario('formations_at_crossing')
                data['edges']['переправа']['cost'] = 4
                data['wars'] = pair('academy', 'workshop', initial)
                data['war_events'] = [change(2, status)]
                sim = Simulation(data)
                sim.step()
                self.assertFalse(events(sim, 'contact'))
                resumed = Simulation.restore(sim.save())
                resumed.step()
                self.assertEqual(bool(events(resumed, 'contact')), status == 'war')
                sim.step()
                self.assertEqual(resumed.save(), sim.save())

    def test_declaration_does_not_reopen_a_crossing_already_passed_in_peace(self):
        data = scenario('formations_at_crossing')
        data['edges']['переправа']['cost'] = 3
        data['wars'] = pair('workshop', 'academy', 'peace')
        data['war_events'] = [change(3, 'war')]
        sim = Simulation(data)
        sim.run(2)
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertFalse(events(sim, 'contact'))
        self.assertEqual(len(events(sim, 'unit_move')), 2)

    def test_opposing_assaults_meet_before_nodes_regardless_of_node_names(self):
        data = scenario('formations_at_crossing')
        data['wars'] = pair('workshop', 'academy')
        data['edges']['переправа']['cost'] = 1
        for order in data['unit_orders']:
            opponent = next(actor for actor in data['actors'] if actor != order['authority'])
            order.update(action='attack', opponent=opponent, committed=True)
        for reverse in (False, True):
            if reverse:
                for row in [*data['formations'].values(), *data['unit_orders']]:
                    field = 'node' if 'node' in row else 'target'
                    row[field] = 'А' if row[field] == 'Б' else 'Б'
                data['unit_orders'].reverse()
            sim = Simulation(data)
            sim.step()
            crossing, = events(sim, 'contact')
            self.assertEqual((crossing['winner'], crossing['war']), ('workshop', 'river'))
            self.assertEqual(events(sim, 'assault_delayed')[0]['subject'], 'guild_watch')
            self.assertFalse(events(sim, 'battle'))
            self.assertFalse(events(sim, 'battle_pending'))
            self.assertEqual(list(sim.units.battles.assaults), ['guild_watch'])
            restored = Simulation.restore(sim.save())
            restored.step()
            battle, = events(restored, 'battle')
            self.assertEqual(battle['subject'], data['formations']['academy_watch']['node'])
            self.assertEqual(battle['war'], 'river')
            self.assertEqual(battle['winner'], 'academy')
            sim.step()
            self.assertEqual(sim.save(), restored.save())
            self.assertTrue(sim.balance_ok())

    def test_two_independent_crossings_and_a_three_party_standoff(self):
        data = scenario('formations_at_crossing')
        data['wars'] = {**pair('workshop', 'academy'), 'lake': dict(parties=['a', 'b'], initial='war')}
        for side, template in zip(('a', 'b'), list(data['unit_orders'])):
            data['wallets'][side] = 0
            data['formations'][side] = dict(data['formations'][template['unit']], owner=side)
            data['units'][side] = deepcopy(data['units'][template['unit']])
            data['unit_orders'].append(dict(template, authority=side, unit=side))
        sim = Simulation(data)
        sim.step()
        self.assertEqual({row['war'] for row in events(sim, 'contact')}, {'river', 'lake'})
        self.assertEqual([row['totals']['contacts'] for row in sim.summary()['wars'].values()], [1, 1])
        self.assertFalse(sim.summary()['gm_requests'])
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        data['unit_orders'].pop()
        data['wars']['lake']['parties'] = ['a', 'academy']
        sim = Simulation(data)
        rng = sim.contacts.rng.getstate()
        sim.step()
        self.assertFalse(events(sim, 'contact'))
        self.assertEqual(len(events(sim, 'crossing_standoff')), 1)
        self.assertFalse(sim.summary()['gm_requests'])
        self.assertTrue(all(unit.target is None for unit in sim.units.units.values()))
        self.assertEqual(sim.contacts.rng.getstate(), rng)

    def test_no_attack_or_siege_against_a_neutral_target_or_through_a_false_opponent(self):
        for action in ('attack', 'besiege'):
            for opponent, rules in (('garrison', {}), ('other', pair('wardens', 'other'))):
                with self.subTest(action=action, opponent=opponent):
                    data = scenario('fort_siege')
                    data['wallets']['other'] = 0
                    data['wars'] = rules
                    data['unit_orders'] = [dict(data['unit_orders'][0], action=action, opponent=opponent)]
                    sim = Simulation(data)
                    sim.step()
                    self.assertFalse(events(sim, 'unit_order')[0]['applied'])
                    self.assertEqual(events(sim, 'unit_blocked')[0]['opponent'], opponent)
                    self.assertFalse(events(sim, 'battle'))
                    self.assertFalse(sim.units.sieges.active)
                    self.assertFalse(sim.contacts.claims)

    def test_ground_moves_and_ongoing_transit_obey_current_hostility(self):
        for action in ('move', 'march', 'retreat'):
            with self.subTest(action=action):
                data = scenario('fort_siege')
                data['unit_orders'] = [dict(turn=1, authority='wardens', unit='approach_guard',
                                            action=action, target='запасной пост')]
                data['wars'] = pair('wardens', 'garrison')
                sim = Simulation(data)
                self.assertFalse(sim.units.known_moves('wardens'))
                sim.step()
                self.assertFalse(events(sim, 'unit_order')[0]['applied'])
                data['wars'] = pair('wardens', 'garrison', 'peace')
                data['edges']['дорога к посту']['cost'] = 2
                data['war_events'] = [change(2, 'war')]
                sim = Simulation(data)
                sim.step()
                self.assertEqual(sim.units.units['approach_guard'].progress, 1)
                sim = Simulation.restore(sim.save())
                sim.step()
                self.assertEqual(sim.units.forms['approach_guard'].node, 'тракт')
                self.assertIsNone(sim.units.units['approach_guard'].target)
                self.assertFalse(sim.units.marches)
                self.assertTrue(events(sim, 'unit_blocked'))

    def test_truce_cancels_committed_attack_permanently_and_preserves_control(self):
        data = scenario('node_battle')
        data['wars'] = pair()
        data['edges']['западная дорога']['cost'] = 3
        sim = Simulation(data)
        sim.step()
        self.assertIn('west_guard', sim.units.battles.assaults)
        sim.add_events({'war_events': [change(2, 'truce', duration=1)]})
        resumed = Simulation.restore(sim.save())
        resumed.step()
        self.assertFalse(resumed.units.battles.assaults)
        self.assertEqual(events(resumed, 'unit_blocked')[0]['cancelled'], 'attack')
        self.assertEqual(resumed.units.units['west_guard'].progress, 0)
        resumed.run(3)
        self.assertTrue(resumed.wars.hostile('east', 'west'))
        self.assertEqual(resumed.units.forms['west_guard'].node, 'западный пост')
        self.assertFalse(resumed.contacts.claims)
        sim.run(4)
        self.assertEqual(sim.save(), resumed.save())

        data = scenario('production_under_occupation')
        data['wars'] = pair()
        data['war_events'] = [change(2, 'peace')]
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(sim.units.node_holder('главный посёлок'), 'west')
        self.assertEqual(sim.stores['главный склад'].owner, 'east')
        self.assertTrue(events(sim, 'production_blocked'))
        self.assertFalse(events(sim, 'battle'))

    def test_committed_assault_ends_on_loss_of_readiness_even_without_crisis_rules(self):
        for enabled in (False, True):
            data = scenario('node_battle')
            if enabled:
                data['wars'] = pair()
            data['edges']['западная дорога']['cost'] = 4
            data['units']['west_guard'].update(reserve=1, readiness=1, review_after=1)
            sim = Simulation(data)
            sim.step()
            self.assertTrue(sim.units.battles.assaults)
            sim.step()
            self.assertFalse(sim.units.battles.assaults)
            self.assertEqual(sim.units.units['west_guard'].readiness, 0)
            self.assertIsNone(sim.units.units['west_guard'].target)
            self.assertEqual(events(sim, 'unit_blocked')[-1]['cancelled'], 'attack')
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_truce_lifts_blockades_before_delivery_and_ends_pockets(self):
        data = scenario('fort_siege')
        data['wars'] = pair('wardens', 'garrison')
        data['war_events'] = [change(2, 'truce', duration=2)]
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.caravans['обоз'].node, 'речные ворота')
        self.assertFalse(sim.units.sieges.active)
        self.assertTrue(events(sim, 'siege_ended'))

        data = scenario('river_pocket')
        data['wars'] = pair('wardens', 'garrison')
        data['war_events'] = [change(2, 'peace')]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(len(sim.pockets.active), 1)
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertFalse(sim.pockets.active)
        self.assertEqual(len(events(sim, 'siege_ended')), 2)
        self.assertEqual(len(events(sim, 'pocket_ended')), 1)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_neutral_caravan_and_ground_supply_are_not_blockaded(self):
        data = scenario('fort_siege')
        data['wallets']['other'] = 0
        data['formations']['fort_guard']['owner'] = 'other'
        data['map']['places']['речные ворота']['owner'] = 'other'
        data['wars'] = pair('wardens', 'other')
        data['unit_orders'][0]['opponent'] = 'other'
        data['ground_supply_anchors'] = {'garrison': ['тракт'], 'other': ['тракт']}
        data['formations']['guests'] = dict(data['formations']['fort_guard'], owner='garrison')
        data['units']['guests'] = deepcopy(data['units']['fort_guard'])
        sim = Simulation(data)
        sim.run(2)
        self.assertTrue(sim.units.sieges.active)
        self.assertEqual(sim.caravans['обоз'].node, 'речные ворота')
        self.assertEqual([pocket.actor for pocket in sim.pockets.active.values()], ['other'])
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_ceasefire_folds_park_without_firing_or_charging_materials(self):
        data = scenario('fort_siege_park')
        data['wars'] = pair('wardens', 'garrison')
        data['war_events'] = [change(7, 'peace')]
        sim = Simulation(data)
        sim.step()
        sim.add_events(scenario('fort_siege_park/wait_for_park'))
        sim.run(5)
        self.assertTrue(sim.siege_parks.active)
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertEqual(len(events(sim, 'park_folded')), 1)
        self.assertFalse(sim.units.sieges.active)
        self.assertFalse(sim.siege_parks.active)
        self.assertFalse(events(sim, 'park_used'))
        self.assertEqual(sim.stores['запас осады'].issued, 0)
        sim.step()
        self.assertFalse(events(sim, 'battle'))
        self.assertTrue(sim.balance_ok())

    def test_military_contacts_require_war_and_open_scenes_end_on_peace(self):
        data = scenario('local_dispute')
        data['wars'] = {}
        sim = Simulation(data)
        sim.step()
        self.assertTrue(events(sim, 'contact'))
        sim.run(4)
        self.assertTrue(events(sim, 'contact_blocked'))
        self.assertFalse(events(sim, 'contact'))
        self.assertFalse(sim.contacts.pending)

        data['wars'] = pair('workshop', 'academy')
        data['scale_events'] = [dict(turn=5, node='переправа', scale='pf2e'),
                                dict(turn=6, node='переправа', scale='regional')]
        data['war_events'] = [change(6, 'peace')]
        data['scene_resolutions'] = [dict(turn=6, node='переправа', objective='местный контакт', winner='academy')]
        sim = Simulation(data)
        sim.run(5)
        self.assertTrue(sim.contacts.pending_combat)
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertTrue(events(sim, 'contact_cancelled'))
        self.assertTrue(events(sim, 'scene_rejected'))
        self.assertFalse(sim.contacts.pending)
        self.assertFalse(sim.summary()['gm_requests'])
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        data.pop('war_events')
        sim = Simulation(data)
        sim.run(5)
        sim = Simulation.restore(sim.save())
        sim.step()
        outcome, = events(sim, 'contact')
        self.assertEqual((outcome['decision_source'], outcome['war']), ('gm', 'river'))
        self.assertEqual(sim.summary()['wars']['river']['totals']['contacts'], 1)
        self.assertFalse(sim.contacts.pending_combat)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_military_control_cannot_override_a_third_party_even_during_a_scene(self):
        data = scenario('production_under_occupation')
        node = 'главный посёлок'
        data['wallets']['guest'] = 0
        data['wars'] = pair()
        data['formations']['guest_guard'] = dict(data['formations']['west_patrol'], owner='guest')
        data['units']['guest_guard'] = deepcopy(data['units']['west_patrol'])
        data['formations']['west_patrol']['node'] = node
        data['contacts'] = [dict(turn=1, node=node, objective=OCCUPATION, metric='control',
                                 sides={'west': ['west_patrol'], 'east': ['east_guard']})]
        data['map']['places'][node]['owner'] = 'guest'
        sim = Simulation(dict(data, unit_orders=[]))
        rng = sim.contacts.rng.getstate()
        sim.step()
        self.assertTrue(events(sim, 'contact_blocked'))
        self.assertEqual(sim.units.node_holder(node), 'guest')
        self.assertEqual(sim.contacts.rng.getstate(), rng)

        data['map']['places'][node]['owner'] = 'east'
        data['wars']['other'] = dict(parties=['guest', 'east'], initial='war')
        data['unit_orders'] = [dict(data['unit_orders'][0], turn=2, unit='guest_guard', authority='guest'),
                               dict(data['unit_orders'][1], turn=2)]
        data['scale_events'] = [dict(turn=1, node=node, scale='pf2e'), dict(turn=2, node=node, scale='regional')]
        data['scene_resolutions'] = [dict(turn=2, node=node, objective=OCCUPATION, winner='west')]
        sim = Simulation(data)
        sim.step()
        self.assertIn((node, OCCUPATION), sim.contacts.pending_combat)
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertEqual(events(sim, 'contact_cancelled')[0]['holder'], 'guest')
        self.assertTrue(events(sim, 'scene_rejected'))
        self.assertEqual(sim.units.node_holder(node), 'guest')
        self.assertEqual(sim.summary()['wars']['other']['totals']['unopposed'], 1)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_peace_closes_only_military_scenes_and_notifies_the_contest_parties(self):
        data = scenario('local_dispute')
        node = 'переправа'
        data['wars'] = pair('workshop', 'academy')
        data['war_events'] = [change(2, 'peace')]
        data['units'] = {key: dict(role='дозор', profile='пехота', speed=1, reserve=4, capacity=4, routes=[])
                         for key in data['formations']}
        data['political_regions'] = {'округ': dict(nodes=[node], locals=['workshop', 'academy'],
                                                   partners=[], authority='workshop')}
        data['political_jurisdictions'] = {node: dict(controller='workshop', depots=[], contest='местный контакт')}
        data['contacts'] = [data['contacts'][0], dict(data['contacts'][-1], turn=1)]
        data['scale_events'] = [dict(turn=1, node=node, scale='pf2e'), dict(turn=2, node=node, scale='regional')]
        data['scene_resolutions'] = [dict(turn=3, node=node, objective='контроль переправы', winner='academy')]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(len(sim.contacts.pending), 2)
        bad = sim.save()
        bad.pop('checksum')
        for state in (bad['state'], bad['journal'][-1]['state']):
            state['contacts'].pop('pending_combat')
            state['contacts']['pending'].pop()
        with self.assertRaisesRegex(ValueError, 'сцены'):
            Simulation.restore(checkpoint(bad))
        sim = Simulation.restore(sim.save())
        sim.step()
        request, = sim.summary()['gm_requests']
        self.assertEqual(request['objective'], 'контроль переправы')
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertFalse(sim.summary()['gm_requests'])
        self.assertEqual(sim.contacts.claims[node], {'контроль переправы': 'academy'})
        self.assertEqual(sim.summary()['wars']['river']['totals']['contacts'], 0)
        for actor in data['actors']:
            self.assertTrue(any(entry['id'].startswith('contact_cancelled/')
                                for entry in sim.strategy.evidence(actor)))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_events_are_atomic_duration_is_inclusive_and_history_is_checked(self):
        sim = Simulation(dict(scenario('node_battle'), wars=pair(), unit_orders=[]))
        sim.step()
        pause = change(2, 'truce', duration=3)
        for other in (change(1, 'war'), change(2, 'peace'), change(3, 'truce', duration=0)):
            with self.assertRaises(ValueError):
                sim.add_events({'war_events': [pause, other]})
            self.assertFalse(sim.wars.events)
            self.assertNotIn('war_events', sim.scenario)
        sim.add_events({'war_events': [pause, change(3, 'truce', duration=1), change(6, 'peace')]})
        statuses = []
        for _ in range(6):
            sim = Simulation.restore(sim.save())
            sim.step()
            state = sim.summary()['wars']['river']
            statuses.append((state['status'], state['since']))
        self.assertEqual(statuses, [('truce', 2)] * 3 + [('war', 5)] + [('peace', 6)] * 2)
        for mutate in ('past', 'current', 'event', 'initial'):
            with self.subTest(mutate=mutate):
                saved = sim.save()
                saved.pop('checksum')
                if mutate == 'past':
                    saved['journal'][1]['state']['wars']['river']['truce_until'] = 2
                elif mutate == 'current':
                    for state in (saved['state'], saved['journal'][-1]['state']):
                        state['wars']['river']['since'] = True
                elif mutate == 'event':
                    saved['journal'][1]['entries'][0]['cause'] = 'Другая причина'
                else:
                    saved['scenario']['wars']['river']['initial'] = 'peace'
                with self.assertRaisesRegex(ValueError, 'войн'):
                    Simulation.restore(checkpoint(saved))


def crossing_map(center_owner='east'):
    def place(label, owner=None):
        row = {'label': label, 'source': 'Учебный сценарий', 'provenance': 'hypothesis'}
        if owner is not None:
            row['owner'] = owner
        return row
    return {
        'scale': 'regional',
        'places': {'западный пост': place('Западный пост', 'west'),
                   'переправа': place('Переправа', center_owner),
                   'восточный лагерь': place('Восточный лагерь', 'east')},
        'links': {name: {'nodes': edge['nodes'], 'source': 'Учебный сценарий',
                         'provenance': 'hypothesis', 'edge': name}
                  for name, edge in scenario('node_battle')['edges'].items()},
    }


def raid_fixture(turns, action_id='raid'):
    rows = {}
    for turn in range(1, max(turns) + 1):
        steps = [stage('raid', 'action', {'action': action_id}, turn)] if turn in turns else []
        rows[str(turn)] = {'steps': steps, 'review_turn': turn + 1}
    return rows


def raiding_crossing():
    data = scenario('node_battle')
    data['map'] = crossing_map()
    data['wars'] = pair()
    data['unit_orders'] = []
    data['formations']['west_guard']['node'] = 'переправа'
    data['food_reserves'] = {'east': {'resource': 'запас', 'loss_per_turn': 1}}
    data['actors']['east']['resources'] = {'запас': 10}
    data['actors']['west']['resources'] = {'время': 20}
    data['actors']['west']['actions'] = [dict(
        id='raid', kind='raid', amount=2, target='east', resource='запас',
        cost={'время': 1}, station={'unit': 'west_guard', 'node': 'переправа'}, period=1)]
    return data


class DisputedRulesTest(unittest.TestCase):
    def test_devastation_keeps_truce_and_peace_food_until_a_new_raid(self):
        for status, extra in (('war', {}), ('truce', {'duration': 2}), ('peace', {})):
            with self.subTest(status=status):
                data = raiding_crossing()
                if status != 'war':
                    data['war_events'] = [change(2, status, **extra)]
                sim = Simulation(data)
                sim.strategy.configure({'west': MockAgent({'west': raid_fixture({1, 5})})}, 'wait')
                sim.run(1)
                self.assertEqual(sim.council.resources['east']['запас'], 8)
                checkpoint_one = sim.save()
                sim.run(3)
                self.assertEqual(sim.council.resources['east']['запас'],
                                 {'war': 5, 'truce': 8, 'peace': 8}[status])
                self.assertEqual(bool(sim.allegiances.devastation.active), status == 'war')
                if status != 'war':
                    pruned = [row for row in sim.journal[1]['entries']
                              if row['kind'] == 'devastation' and 'reason' in row]
                    self.assertEqual(len(pruned), 1)
                    self.assertEqual(pruned[0]['reason'], status)
                sim.step()
                self.assertEqual(sim.council.resources['east']['запас'],
                                 {'war': 2, 'truce': 6, 'peace': 8}[status])
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
                resumed = Simulation.restore(checkpoint_one)
                resumed.strategy.configure({'west': MockAgent({'west': raid_fixture({1, 5})})}, 'wait')
                resumed.run(4)
                self.assertEqual(resumed.save(), sim.save())

    def test_devastation_in_other_war_continues_independently(self):
        data = raiding_crossing()
        data['wallets']['north'] = 0
        data['actors']['north'] = {
            'provenance': 'example', 'resources': {'время': 10}, 'goals': [], 'actions': [dict(
                id='raid_north', kind='raid', amount=2, target='east', resource='запас',
                cost={'время': 1}, station={'unit': 'north_guard', 'node': 'переправа'}, period=1)]}
        data['formations']['north_guard'] = dict(data['formations']['west_guard'], owner='north')
        data['units']['north_guard'] = dict(data['units']['west_guard'])
        data['wars']['north-war'] = dict(parties=['north', 'east'], initial='war')
        data['war_events'] = [change(2, 'truce', duration=3)]
        sim = Simulation(data)
        fixtures = {'west': raid_fixture({1}), 'north': raid_fixture({1})}
        fixtures['north'] = raid_fixture({1}, action_id='raid_north')
        sim.strategy.configure({actor: MockAgent(fixtures) for actor in ('west', 'north')}, 'wait')
        sim.run(1)
        self.assertEqual(sim.council.resources['east']['запас'], 6)
        self.assertEqual(len(sim.allegiances.devastation.active), 2)
        sim.run(2)
        self.assertEqual(sim.council.resources['east']['запас'], 4)
        self.assertEqual(list(sim.allegiances.devastation.active), ['north_guard'])
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_arrivals_in_neutral_node_fight_once_and_leave_control_unchanged(self):
        for action in ('move', 'march'):
            for reverse in (False, True):
                with self.subTest(action=action, reverse=reverse):
                    data = scenario('node_battle')
                    data['map'] = crossing_map(None)
                    data['map']['places']['переправа']['owner'] = 'observer'
                    data['wars'] = pair()
                    data['formations']['east_guard']['node'] = 'восточный лагерь'
                    data['unit_orders'] = [
                        dict(turn=1, authority='west', unit='west_guard', action=action, target='переправа'),
                        dict(turn=1, authority='east', unit='east_guard', action='move', target='переправа'),
                    ]
                    if reverse:
                        data['unit_orders'].reverse()
                    sim = Simulation(data)
                    sim.run(2)
                    meetings = [row for row in sim.journal[0]['entries'] + sim.journal[1]['entries']
                                if row['kind'] == 'contact']
                    self.assertEqual(len(meetings), 1)
                    contact = meetings[0]
                    self.assertEqual((contact['objective'], contact['war'], contact.get('crossing')),
                                     ('встреча', 'river', None))
                    self.assertEqual(set(contact['sides']), {'west', 'east'})
                    self.assertEqual(sim.contacts.claims, {})
                    self.assertEqual(sim.units.node_holder('переправа'), 'observer')
                    self.assertFalse(events(sim, 'contact'))
                    self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
                    peace = deepcopy(data)
                    peace['wars'] = pair(initial='peace')
                    quiet = Simulation(peace)
                    quiet_rng = quiet.contacts.rng.getstate()
                    quiet.run(2)
                    self.assertFalse([row for row in quiet.journal[-1]['entries'] if row['kind'] == 'contact'])
                    self.assertEqual(quiet.contacts.rng.getstate(), quiet_rng)
                    self.assertEqual(quiet.contacts.claims, {})

    def test_meeting_skips_assault_scenario_scene_and_occupied_units(self):
        data = scenario('node_battle')
        data['map'] = crossing_map(None)
        data['wars'] = pair()
        data['formations']['east_guard']['node'] = 'восточный лагерь'
        data['unit_orders'] = [dict(turn=1, authority='west', unit='west_guard', action='move',
                                    target='переправа')]
        data['contacts'] = [dict(turn=1, node='переправа', objective='местный спор', metric='control',
                                 sides={'west': ['west_guard'], 'east': ['east_guard']})]
        data['formations']['east_guard']['node'] = 'переправа'
        data['formations']['west_guard']['node'] = 'переправа'
        sim = Simulation(dict(data, unit_orders=[]))
        sim.step()
        self.assertTrue(events(sim, 'contact'))
        self.assertFalse([row for row in events(sim, 'contact') if row.get('objective') == 'встреча'])

        assault = scenario('node_battle')
        assault['map'] = crossing_map(None)
        assault['wars'] = pair()
        asim = Simulation(assault)
        asim.run(3)
        contacts = [row for turn in asim.journal for row in turn['entries']
                    if row['kind'] == 'contact' and row.get('objective') == 'встреча']
        self.assertEqual(contacts, [])

    def disputed_setup(self):
        data = scenario('node_battle')
        data['wars'] = {'w1': {'parties': ['west', 'east'], 'initial': 'war'},
                        'w2': {'parties': ['observer', 'east'], 'initial': 'war'}}
        data['formations']['third_guard'] = dict(data['formations']['west_guard'],
                                                owner='observer', node='восточный лагерь')
        data['units']['third_guard'] = deepcopy(data['units']['west_guard'])
        data['unit_orders'] = [
            dict(turn=1, authority='west', unit='west_guard', action='attack', target='переправа',
                 opponent='east', committed=True),
            dict(turn=1, authority='observer', unit='third_guard', action='attack', target='переправа',
                 opponent='east', committed=True),
        ]
        return data

    def test_dispute_keeps_one_request_and_applies_one_gm_decision(self):
        data = self.disputed_setup()
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(len(sim.summary()['gm_requests']), 1)
        request = sim.summary()['gm_requests'][0]
        self.assertEqual((request['objective'], request['since']), (DISPUTE_OBJECTIVE, 1))
        self.assertEqual(request['outcomes'], ['observer', 'west', None])
        dispute_count = sum(row['kind'] == 'assault_dispute' for turn in sim.journal for row in turn['entries'])
        self.assertEqual(dispute_count, 1)
        self.assertFalse(any(row['kind'] == 'battle_pending' for turn in sim.journal for row in turn['entries']))
        checkpoint_two = sim.save()

        reversed_data = self.disputed_setup()
        reversed_data['unit_orders'].reverse()
        other = Simulation(reversed_data)
        other.run(2)
        self.assertEqual(other.units.battles.disputes_snapshot(), sim.units.battles.disputes_snapshot())

        resolution = {'turn': 3, 'node': 'переправа', 'objective': DISPUTE_OBJECTIVE, 'winner': 'observer'}
        sim.add_events({'scene_resolutions': [resolution]})
        with self.assertRaises(ValueError):
            sim.add_events({'scene_resolutions': [resolution]})
        sim.add_events({'scene_resolutions': [
            {'turn': 4, 'node': 'переправа', 'objective': DISPUTE_OBJECTIVE, 'winner': 'west'}]})
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertEqual(sim.summary()['gm_requests'], [])
        self.assertEqual(sim.units.node_holder('переправа'), 'observer')
        self.assertEqual(sim.units.forms['third_guard'].node, 'переправа')
        self.assertNotIn('west_guard', sim.units.battles.assaults)
        self.assertNotIn('third_guard', sim.units.battles.assaults)
        sim.step()
        self.assertTrue(events(sim, 'scene_rejected'))
        self.assertEqual(sim.units.node_holder('переправа'), 'observer')
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        resumed = Simulation.restore(checkpoint_two)
        resumed.add_events({'scene_resolutions': [
            resolution,
            {'turn': 4, 'node': 'переправа', 'objective': DISPUTE_OBJECTIVE, 'winner': 'west'},
        ]})
        resumed.run(2)
        self.assertEqual(resumed.save(), sim.save())

    def test_dispute_rejects_wrong_winner_and_rechecks_pause_and_tampering(self):
        data = self.disputed_setup()
        sim = Simulation(data)
        sim.step()
        sim.add_events({'scene_resolutions': [
            {'turn': 2, 'node': 'переправа', 'objective': DISPUTE_OBJECTIVE, 'winner': 'east'},
            {'turn': 3, 'node': 'переправа', 'objective': DISPUTE_OBJECTIVE, 'winner': None},
        ]})
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertTrue(events(sim, 'scene_rejected'))
        self.assertIn('переправа', sim.units.battles.disputes)
        self.assertIsNone(sim.units.node_holder('переправа'))
        sim.step()
        self.assertEqual(sim.summary()['gm_requests'], [])
        self.assertIsNone(sim.units.node_holder('переправа'))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        forged = sim.save()
        forged.pop('checksum')
        forged['journal'][0]['entries'] = [
            row for row in forged['journal'][0]['entries'] if row['kind'] != 'assault_dispute']
        with self.assertRaises(ValueError):
            Simulation.restore(checkpoint(forged))

        direct = Simulation(data)
        direct.strategy.configure({'west': MockAgent()}, 'pause')
        direct.run(2)
        paused = Simulation(data)
        paused.strategy.configure({'west': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            paused.step()
        paused = Simulation.restore(paused.save())
        paused.strategy.configure({'west': MockAgent()}, 'pause')
        paused.run(2)
        self.assertEqual(paused.save(), direct.save())

    def test_dispute_closes_on_order_withdrawal_and_truce(self):
        data = self.disputed_setup()
        sim = Simulation(data)
        sim.step()
        sim.add_events({'unit_orders': [
            {'turn': 2, 'authority': 'observer', 'unit': 'third_guard', 'action': 'stop',
             'target': 'переправа'}]})
        sim.step()
        self.assertEqual(sim.summary()['gm_requests'], [])
        self.assertTrue(events(sim, 'assault_dispute_closed'))
        battle, = events(sim, 'battle')
        self.assertEqual(sim.units.node_holder('переправа'), battle['winner'])
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        truce = self.disputed_setup()
        truce['war_events'] = [dict(change(2, 'truce', duration=2), war='w2')]
        tsim = Simulation(truce)
        tsim.run(2)
        self.assertEqual(tsim.summary()['gm_requests'], [])
        battles = events(tsim, 'battle')
        self.assertEqual(len(battles), 1)
        self.assertEqual(tsim.units.node_holder('переправа'), battles[0]['winner'])
        closed = [row for row in tsim.current if row['kind'] == 'assault_dispute_closed']
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]['reason'], 'ceasefire')
        tsim.add_events({'scene_resolutions': [
            {'turn': 3, 'node': 'переправа', 'objective': DISPUTE_OBJECTIVE, 'winner': 'west'}]})
        tsim = Simulation.restore(tsim.save())
        tsim.step()
        self.assertTrue(events(tsim, 'scene_rejected'))
        self.assertFalse(events(tsim, 'assault_decided'))
        plain = Simulation(truce)
        plain.run(3)
        self.assertEqual(tsim.units.node_holder('переправа'), plain.units.node_holder('переправа'))
        self.assertEqual({k: f.node for k, f in tsim.units.forms.items()},
                         {k: f.node for k, f in plain.units.forms.items()})
        self.assertEqual(sim.save()['scenario'].get('scene_resolutions'), None)
        self.assertEqual(tsim.save(), Simulation.restore(tsim.save()).save())


if __name__ == '__main__':
    unittest.main()
