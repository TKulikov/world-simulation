import json
import unittest

from tests.support import scenario
from turns import Simulation


class WorldTest(unittest.TestCase):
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
