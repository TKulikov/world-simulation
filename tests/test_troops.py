"""Обычные формирования всегда ведут счёт людей, включая старые партии."""

import json
import unittest

from tests.support import scenario
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.forces.troops import distribute
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent
from world_simulation.strategy.replay import ReplayAgent


def entry(sim, kind):
    item, = [row for row in sim.current if row['kind'] == kind]
    return item


def round_trip(sim):
    return Simulation.restore(json.loads(json.dumps(sim.save())))


def as_old_checkpoint(sim):
    document = sim.save()
    document.pop('legacy_contacts_through', None)
    for turn in document['journal']:
        for event in turn['entries']:
            if event['kind'] in ('battle', 'battle_report', 'unit_desertion', 'unit_reinforced'):
                for field in ('troop_losses', 'branch_losses', 'headcount', 'troop', 'people'):
                    event.pop(field, None)
    for snapshot in [document['state'], *(turn['state'] for turn in document['journal'])]:
        if 'units' in snapshot:
            for row in snapshot['units']['formations'].values():
                del row['troops'], row['branch_limits']
        else:
            del snapshot['contacts']['formations']
    document['version'] = 2
    del document['checksum']
    return checkpoint(document)


class TroopsTest(unittest.TestCase):
    def test_default_strength_becomes_people_and_losses_are_permanent(self):
        sim = Simulation(scenario('node_battle'))
        key = 'west_guard'
        self.assertEqual(sim.units.forms[key].troops, {'standard': 20})
        sim.step()
        battle = entry(sim, 'battle')
        self.assertEqual(battle['troop_losses'], {key: {'standard': 4}, 'east_guard': {'standard': 2}})
        self.assertEqual(sim.units.forms[key].troops, {'standard': 16})
        self.assertEqual(sim.units.forms[key].branch_limits, {'standard': 20})
        self.assertEqual(sim.summary()['formations'][key]['quality'], 100)
        self.assertEqual(round_trip(sim).save(), sim.save())

    def test_equal_numbers_with_different_training_change_winner_on_identical_rolls(self):
        battles = []
        for kind in ('ополченцы', 'профессионалы'):
            data = scenario('army_march')
            data['seed'] = 0
            data['formations']['полк'].update(troops={kind: 200}, branch_limits={'пехота': 200},
                                             node='застава')
            data['unit_orders'] = [dict(data['unit_orders'][1], turn=1)]
            sim = Simulation(data)
            self.assertEqual(sim.summary()['formations']['полк']['headcount'], 200)
            sim.step()
            battles.append(entry(sim, 'battle'))
        self.assertEqual(battles[0]['rolls'], battles[1]['rolls'])
        self.assertEqual([e['strength']['west'] for e in battles], [1, 2])
        self.assertEqual([e['winner'] for e in battles], ['east', 'west'])
        self.assertGreater(battles[0]['branch_losses']['полк']['пехота'],
                           battles[1]['branch_losses']['полк']['пехота'])

    def test_weighted_losses_are_capped_and_have_a_stable_tie_break(self):
        for counts in ({'a': 1, 'b': 9, 'c': 9}, {'c': 9, 'b': 9, 'a': 1}):
            losses = distribute(counts, 4, {'a': 100, 'b': 9, 'c': 9})
            self.assertEqual(losses, {'a': 1, 'b': 2, 'c': 1})
        data = scenario('army_march')
        data['troop_types']['лучники']['exposure'] = 100000
        data['formations']['полк']['troops']['лучники'] = 1
        sim = Simulation(data)
        sim.run(4)
        self.assertEqual(entry(sim, 'battle')['troop_losses']['полк']['лучники'], 1)
        self.assertNotIn('лучники', sim.units.forms['полк'].troops)
        self.assertEqual(sim.units.forms['полк'].branch_limits['стрелки'], 40)
        sim.run(6)
        self.assertEqual(sim.units.forms['полк'].troops['лучники'], 5)

    def test_desertion_is_proportional_and_empty_formation_cannot_march(self):
        data = scenario('army_march')
        data['supply_crises'] = {'полевой': dict(decision_after=1, desertion_after=1, desertion_combat=0.9)}
        data['units']['полк']['reserve'] = 0
        data['unit_orders'] = []
        sim = Simulation(data)
        sim.step()
        self.assertEqual(entry(sim, 'unit_desertion')['troop_losses'], {'профессионалы': 60, 'лучники': 20})
        sim = round_trip(sim)
        sim.step()
        self.assertEqual(sim.units.forms['полк'].troops, {})
        self.assertEqual(sim.units.forms['полк'].combat, 0)
        self.assertEqual(sim.units.units['полк'].readiness, 0)
        self.assertEqual(sim.units.movement.speed('полк'), 0)
        self.assertEqual(sim.summary()['personnel']['west']['branches']['стрелки'],
                         dict(headcount=0, casualties=0, desertions=40, recruited=0))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(round_trip(sim).save(), sim.save())

    def test_combat_contact_without_mobile_units_persists_but_control_costs_no_people(self):
        sim = Simulation(scenario('local_dispute'))
        sim.run(3)
        self.assertEqual(sim.contacts.formations['academy_watch'].troops, {'standard': 20})
        sim.run(2)
        losses = entry(sim, 'contact')['troop_losses']
        self.assertTrue(losses)
        restored = round_trip(sim)
        for key, lost in losses.items():
            initial = sim.scenario['formations'][key]['combat'] * 10
            self.assertEqual(sum(restored.contacts.formations[key].troops.values()), initial - sum(lost.values()))
        self.assertEqual(restored.save(), sim.save())
        self.assertEqual(restored.summary()['personnel'], sim.summary()['personnel'])

    def test_typed_split_and_merge_conserve_people_and_vacancies(self):
        data = scenario('army_march')
        data['formations']['полк']['branch_limits']['стрелки'] = 50
        data['unit_orders'] = [
            dict(turn=1, authority='west', unit='полк', action='split', target='смена',
                 share=dict(troops={'лучники': 20}, control=1, readiness=0.3, reserve=8, capacity=8, upkeep=1)),
            dict(turn=2, authority='west', unit='полк', action='merge', target='смена'),
        ]
        sim = Simulation(data)
        original = sim.summary()['personnel']
        sim.step()
        self.assertEqual(sim.summary()['personnel'], original)
        self.assertEqual(entry(sim, 'unit_order')['share']['troops'], {'лучники': 20})
        self.assertEqual(sim.units.forms['смена'].branch_limits, {'стрелки': 20})
        self.assertEqual(sim.units.forms['полк'].branch_limits, {'стрелки': 30, 'пехота': 120})
        self.assertEqual(sim.units.forms['смена'].combat, 0.3)
        self.assertEqual(sim.units.forms['полк'].combat, 1.5)
        restored = round_trip(sim)
        sim.step()
        restored.step()
        self.assertEqual(restored.save(), sim.save())
        self.assertEqual(restored.summary()['personnel'], original)
        form = sim.units.forms['полк']
        self.assertEqual(form.troops, {'профессионалы': 120, 'лучники': 40})
        self.assertEqual(form.branch_limits, {'стрелки': 50, 'пехота': 120})
        self.assertEqual((form.combat, sim.units.units['полк'].readiness), (1.8, 1.8))
        self.assertTrue(sim.balance_ok())

        share = data['unit_orders'][0]['share']
        for invalid in (dict(troops={'лучники': 41}), dict(troops={'ополченцы': 1}),
                        dict(troops={'лучники': 20}, combat=1.5)):
            with self.subTest(invalid=invalid):
                data['unit_orders'][0]['share'] = dict(share, **invalid)
                sim = Simulation(data)
                sim.step()
                self.assertNotIn('смена', sim.units.forms)
                self.assertEqual(sim.units.forms['полк'].troops, form.troops)

    def test_reject_malformed_profiles_counts_and_limits(self):
        for changes in (dict(quality=0), dict(quality=True), dict(speed=0), dict(exposure=-1),
                        dict(training_turns=True), dict(recruit_from=''), dict(branch='standard')):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'troop_types'):
                data = scenario('army_march')
                data['troop_types']['лучники'].update(changes)
                Simulation(data)
        for changes in (dict(troops={'ополченцы': -1}), dict(troops={'лучники': 1.5}),
                        dict(troops={'лучники': True}), dict(troops={'unknown': 1}), dict(combat=2),
                        dict(branch_limits={'стрелки': 10}), dict(branch_limits={'other': 200})):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                data = scenario('army_march')
                data['formations']['полк'].update(changes)
                Simulation(data)
        for scale in (False, -10, 0, 15, 100.1):
            with self.subTest(scale=scale), self.assertRaisesRegex(ValueError, 'troop_scale'):
                Simulation(dict(scenario('army_march'), troop_scale=scale))

    def test_legacy_checkpoint_upgrades_current_state_and_history_without_replaying(self):
        sim = Simulation(scenario('node_battle'))
        sim.step()
        old = as_old_checkpoint(sim)
        resumed = Simulation.restore(old)
        self.assertNotIn('troops', old['state']['units']['formations']['west_guard'])
        self.assertEqual(resumed.snapshot(), sim.snapshot())
        self.assertEqual(resumed.journal, sim.journal)
        self.assertEqual(resumed.summary()['personnel'], sim.summary()['personnel'])
        self.assertEqual(Simulation.restore(dict(old, version=1)).journal, sim.journal)
        sim.step()
        restored = round_trip(resumed)
        restored.step()
        self.assertEqual(restored.snapshot(), sim.snapshot())
        self.assertEqual(restored.journal, sim.journal)
        local = Simulation(scenario('local_dispute'))
        local.step()
        self.assertEqual(Simulation.restore(as_old_checkpoint(local)).snapshot(), local.snapshot())

    def test_legacy_replay_only_applies_contact_losses_after_saved_turn(self):
        data = scenario('local_dispute')
        data['contacts'].append(dict(data['contacts'][-1], turn=6, objective='другая встреча'))
        original = Simulation(data)
        original.contacts.legacy_through = 5
        original.run(5)
        self.assertNotIn('troop_losses', entry(original, 'contact'))
        resumed = Simulation.restore(as_old_checkpoint(original))
        self.assertEqual(resumed.save(), original.save())
        resumed.step()
        self.assertTrue(entry(resumed, 'contact')['troop_losses'])
        self.assertTrue(resumed.balance_ok())
        replay = Simulation(data)
        replay.contacts.legacy_through = resumed.contacts.legacy_through
        replay.run(6)
        self.assertEqual(replay.save(), resumed.save())

    def test_legacy_recruits_preserve_past_strength_and_count_new_volunteers(self):
        original = Simulation(scenario('crossing_reinforcements'))
        original.contacts.legacy_through = 3
        original.run(3)
        resumed = Simulation.restore(as_old_checkpoint(original))
        self.assertEqual(resumed.save(), original.save())
        self.assertEqual(resumed.units.forms['west_guard'].troops, {'standard': 19})
        resumed.step()
        self.assertEqual(resumed.units.forms['west_guard'].troops, {'standard': 19, 'standard@50': 2})
        self.assertEqual(resumed.summary()['personnel'], round_trip(resumed).summary()['personnel'])
        self.assertTrue(resumed.balance_ok())

    def test_old_controller_keeps_open_choice_then_receives_roster_on_next_decision(self):
        data = scenario('node_battle')
        for paused in (True, False):
            with self.subTest(paused=paused):
                original = Simulation(data)
                original.strategy.context_version = 2
                original.strategy.configure({'west': HumanAgent() if paused else MockAgent()}, 'wait')
                if paused:
                    with self.assertRaises(Paused):
                        original.step()
                else:
                    original.step()
                restored = round_trip(Simulation.restore(as_old_checkpoint(original)))
                restored.strategy.configure({'west': MockAgent()}, 'wait')
                restored.run(2 if paused else 1)
                first, second = (json.loads(row['context'][3]) for row in restored.strategy.records.values())
                self.assertEqual((first['version'], second['version']), (2, 3))
                self.assertNotIn('troops', first['units']['west_guard'])
                self.assertEqual(second['units']['west_guard']['troops'], {'standard': 16})
                replay = Simulation(data)
                replay.contacts.legacy_through = restored.contacts.legacy_through
                replay.strategy.context_v2_through = restored.strategy.context_v2_through
                replay.strategy.configure({'west': ReplayAgent(restored.strategy.records.values())}, 'wait')
                replay.run(2)
                self.assertEqual(replay.save(), restored.save())

    def test_recomputed_checksum_cannot_hide_invalid_roster(self):
        for changes in (dict(troops=None), dict(troops={'лучники': 10}), dict(branch_limits={}),
                        dict(combat=3), dict(troops={'special': 100}),
                        dict(troops={'профессионалы': 94, 'лучники': 35}),
                        dict(branch_limits={'пехота': 121, 'стрелки': 40})):
            sim = Simulation(scenario('army_march'))
            sim.run(4)
            data = sim.save()
            del data['checksum']
            for snapshot in (data['state'], data['journal'][-1]['state']):
                snapshot['units']['formations']['полк'].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                Simulation.restore(checkpoint(data))
