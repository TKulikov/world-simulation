"""Расширение: нерегулярные силы — поддержка, скрытность, обнаружение и контроль узла."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from tests.support import scenario
from turns import Simulation
from world_simulation.core.persistence import checkpoint


def journal_entries(sim, kind):
    return [e for t in sim.journal for e in t['entries'] if e['kind'] == kind]


class IrregularTests(unittest.TestCase):
    def test_default_example_control_change_keeps_squads_hidden(self):
        sim = Simulation(scenario('partisans'))
        for _ in range(6):
            sim.step()
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
            self.assertTrue(sim.balance_ok())

        # Поддержка растёт в своём узле и падает в захваченном противником.
        self.assertEqual(sim.irregular.states['partisans']['support'], 90)
        # На 4-м ходу военный контроль над переправой перешёл к garrison без боя с скрытыми партизанами.
        battle4 = [e for t in sim.journal if t['turn'] == 4 for e in t['entries'] if e['kind'] == 'battle']
        self.assertEqual(len(battle4), 1)
        self.assertEqual(battle4[0].get('rolls'), {})
        self.assertEqual(sim.units.node_holder('переправа'), 'garrison')
        self.assertFalse(journal_entries(sim, 'irregular_detected'))
        self.assertEqual(sim.units.forms['лесные партизаны'].node, 'переправа')
        self.assertTrue(sim.irregular.concealed('лесные партизаны'))
        self.assertFalse(sim.irregular.visible_to('лесные партизаны', 'garrison'))
        self.assertTrue(sim.irregular.visible_to('лесные партизаны', 'community'))
        # Скрытые отряды не дают командиру гарнизона целей конфликта в занятом узле.
        opponents = sim.units.known_opponents('river_guard', 'переправа', actor='garrison')
        self.assertNotIn('community', opponents)

        gm_summary = sim.summary()['irregular']
        self.assertTrue(gm_summary['лесные партизаны']['concealed'])
        view_g = sim.inspect('garrison', False)
        self.assertNotIn('лесные партизаны', view_g['formations'])
        view_c = sim.inspect('community', False)
        self.assertIn('irregular', view_c['formations']['partisans'])
        ctx = sim.strategy.context('community', sim.strategy.evidence('community'), None, 'проверка')
        self.assertIn('irregular', json.loads(ctx.json)['units']['partisans'])
        self.assertLessEqual(len(ctx.json.encode()), 7800)

    def test_search_detection_per_side_recon_and_rehide(self):
        data = scenario('partisans')
        data['map']['places']['переправа']['owner'] = 'garrison'
        data['formations']['partisans']['node'] = 'переправа'
        data['formations']['partisans']['branch_limits'] = {'пехота': 16}
        data['wars'] = {'война с гарнизоном': {'parties': ['community', 'garrison'], 'initial': 'war'}}
        data['reconnaissance'] = {'delivery_delay': 0, 'watch_units': ['river_guard']}
        data['wallets']['observer'] = 0
        data['actors']['observer'] = {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': []}
        data['formations']['observer_unit'] = {
            'owner': 'observer', 'node': 'речной пост', 'control': 1,
            'troops': {'дозорные': 10}, 'branch_limits': {'пехота': 10}, 'scale': 'ordinary', 'provenance': 'example',
        }
        data['units']['observer_unit'] = dict(data['units']['river_guard'], role='дозор', readiness=1, routes=['тракт'])
        # observer стоит в переправе, чтобы видеть узел, но не имеет дела к войне пары community/garrison
        data['formations']['observer_unit']['node'] = 'переправа'
        data['units']['observer_unit']['routes'] = []
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'garrison', 'unit': 'river_guard', 'action': 'move', 'target': 'переправа'},
            {'turn': 2, 'authority': 'garrison', 'unit': 'river_guard', 'action': 'move', 'target': 'речной пост'},
        ]
        # garrison входит мирно в свой узел переправа; у observer нет маршрута, он стоит в переправе с начала.
        sim = Simulation(data)
        sim.step()
        state_p = sim.irregular.states['partisans']
        self.assertEqual(state_p['detected_by'], ['garrison'])
        self.assertFalse(sim.irregular.concealed('partisans'))
        self.assertTrue(sim.irregular.visible_to('partisans', 'garrison'))
        self.assertTrue(sim.irregular.visible_to('partisans', 'community'))
        self.assertFalse(sim.irregular.visible_to('partisans', 'observer'))
        self.assertEqual(sim.irregular.states['лесные партизаны']['detected_by'], [])
        self.assertTrue(sim.irregular.concealed('лесные партизаны'))
        det = journal_entries(sim, 'irregular_detected')
        self.assertEqual(len(det), 1)
        self.assertEqual(det[0]['reason'], 'search')
        self.assertEqual(det[0]['detected_by'], 'garrison')
        # Поддержка в чужом узле упала на support_step=10.
        self.assertEqual(state_p['support'], 40)

        # Разведка различает стороны: донесение garrison видит раскрытый им отряд, донесение observer — нет.
        known_g = sim.recon.known.get(('garrison', 'переправа'))
        known_o = sim.recon.known.get(('observer', 'переправа'))
        self.assertIsNotNone(known_g)
        self.assertIsNotNone(known_o)
        self.assertIn('partisans', known_g['units'])
        self.assertNotIn('partisans', known_o['units'])
        self.assertNotIn('лесные партизаны', known_g['units'])
        self.assertIn('community', sim.units.known_opponents('river_guard', 'переправа', actor='garrison'))

        # Отход обнаружителя: два тихих хода (hide_after=2) и отряд снова скрыт.
        sim.step()
        self.assertEqual(sim.irregular.states['partisans']['detected_by'], ['garrison'])
        self.assertEqual(sim.irregular.states['partisans']['quiet'], 1)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        sim.step()
        self.assertEqual(sim.irregular.states['partisans']['detected_by'], [])
        self.assertTrue(sim.irregular.concealed('partisans'))
        self.assertTrue(journal_entries(sim, 'irregular_hidden'))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertTrue(sim.balance_ok())

    def test_attack_order_exposes_irregular_unit(self):
        data = scenario('partisans')
        data['wars'] = {'война': {'parties': ['community', 'garrison'], 'initial': 'war'}}
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'community', 'unit': 'partisans', 'action': 'attack',
             'target': 'переправа', 'opponent': 'garrison'},
        ]
        sim = Simulation(data)
        sim.step()
        self.assertIn('garrison', sim.irregular.states['partisans']['detected_by'])
        det = [e for e in journal_entries(sim, 'irregular_detected') if e.get('reason') == 'attack']
        self.assertEqual(len(det), 1)
        self.assertFalse(sim.irregular.concealed('partisans'))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_irregular_tamper_and_invalid_config_rejected(self):
        sim = Simulation(scenario('partisans'))
        sim.run(3)
        broken = sim.save()
        broken.pop('checksum')
        broken['state']['irregular']['partisans']['support'] = 1
        broken['journal'][-1]['state'] = deepcopy(broken['state'])
        with self.assertRaises(ValueError):
            Simulation.restore(checkpoint(broken))

        base = scenario('partisans')
        for bad_cfg in (
            {'units': {'нет_отряда': {}}},
            {'units': {'partisans': {'concealment': 101}}},
            {'units': {'partisans': {'support': -1}}},
            {'units': {'partisans': {'hide_after': 0}}},
            {'support_step': 99, 'units': {'partisans': {}}},
        ):
            data = deepcopy(base)
            data['irregular'] = bad_cfg
            with self.assertRaises(ValueError):
                Simulation(data)


if __name__ == '__main__':
    unittest.main()
