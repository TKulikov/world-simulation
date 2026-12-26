"""Этап 5.4: опыт, ветераны, выслуга, старение и кадры."""

from copy import deepcopy
import unittest

from tests.test_field_war import mapped_battle
from tests.test_long_war import mob_base
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.strategy.campaign import CampaignAgent


def journal_events(sim, kind):
    return [e for row in sim.journal for e in row['entries'] if e['kind'] == kind]


def probe_combat(data, counts):
    from world_simulation.forces.troops import Troops
    return Troops(data).combat(counts)


class ServiceTests(unittest.TestCase):
    def test_long_war_headcount_restored_but_mean_experience_falls(self):
        data = mob_base()
        data['mobilization']['sites']['застава'].pop('settlement', None)
        data['mobilization']['sites']['застава'].pop('service_turns', None)
        data['reinforcement_sites']['застава']['troops']['ополченцы']['amount'] = 30
        data['actors']['village']['resources']['крестьяне'] = 400
        data['stores']['склад заставы']['grain'] = 2000
        data['service'] = {'initial': 80, 'recruit_experience': 5, 'battle_gain': 0}
        data['unit_orders'] = [
            {'turn': t, 'authority': 'west', 'unit': 'полк', 'action': 'reinforce',
             'target': 'застава', 'troop': 'ополченцы'} for t in range(1, 6)]
        sim = Simulation(data)
        head_initial = sum(sim.units.forms['полк'].troops.values())
        for t in range(5):
            sim.step()
            self.assertTrue(sim.mobilization.balanced())
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        head_final = sum(sim.units.forms['полк'].troops.values())
        self.assertGreater(head_final, head_initial)
        self.assertLess(sim.service.describe('полк')['experience'], 80)

    def test_split_merge_weighted_and_no_people_drift(self):
        data = mob_base()
        probe = Simulation(mob_base())
        kind = next(iter(data['formations']['полк']['troops']))
        take = max(1, data['formations']['полк']['troops'][kind] // 4)
        detached_combat = probe.units.troops.combat({kind: take})
        share = {'control': 1, 'readiness': detached_combat, 'reserve': 5, 'capacity': 5,
                 'upkeep': 1, 'troops': {kind: take}}
        data['formations']['полк']['branch_limits'][data['troop_types'][kind]['branch']] = 500
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'полк', 'action': 'split',
             'target': 'отделение', 'share': share},
            {'turn': 2, 'authority': 'west', 'unit': 'полк', 'action': 'merge', 'target': 'отделение'},
        ]
        data['service'] = {'initial': 20, 'initial_values': {'полк': 40}, 'demobilize_tenure': 50}
        sim = Simulation(data)
        n0 = sum(sim.units.forms['полк'].troops.values())
        sim.run(1)
        self.assertEqual(sim.service.exp['отделение'], sim.service.exp['полк'])
        sim.run(2)
        self.assertNotIn('отделение', sim.service.exp)
        self.assertEqual(sum(sim.units.forms['полк'].troops.values()), n0)
        self.assertTrue(sim.contacts.balance.matches())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        d3 = mob_base()
        d3['service'] = {'initial': 10, 'initial_values': {'полк': 80, 'полк2': 20}, 'demobilize_tenure': 50}
        d3['formations']['полк2']['node'] = d3['formations']['полк']['node']
        d3['unit_orders'] = [{'turn': 1, 'authority': 'west', 'unit': 'полк',
                              'action': 'merge', 'target': 'полк2'}]
        s3 = Simulation(d3)
        n_t = sum(s3.units.forms['полк'].troops.values())
        n_o = sum(s3.units.forms['полк2'].troops.values())
        s3.run(1)
        exp_expected = (80 * n_t + 20 * n_o) / (n_t + n_o)
        self.assertAlmostEqual(s3.service.describe('полк')['experience'], round(exp_expected, 3), places=3)
        self.assertEqual(sum(s3.units.forms['полк'].troops.values()), n_t + n_o)

    def test_experience_quality_bonus_and_aging_not_fatigue_double(self):
        strengths = {}
        for exp in (0, 100):
            data = mapped_battle()
            data['service'] = {'initial': exp, 'quality_bonus': 0.5}
            sim = Simulation(data)
            sim.run(1)
            battle = next(e for e in journal_events(sim, 'battle') if e['subject'] == 'переправа')
            strengths[exp] = battle['strength']['west']
        self.assertGreater(strengths[100], strengths[0])

        # Ступень старения снижает переносимость марша и сопротивление болезни, не режет очки удара напрямую.
        data = mob_base()
        data['service'] = {
            'initial': 10, 'tenure_step': 1, 'demobilize_tenure': 20,
            'aging': [{'tenure': 2, 'march_factor': 0.5, 'disease_factor': 1.5}],
        }
        data['disease'] = {}
        data['unit_orders'] = []
        sim = Simulation(data)
        sim.run(2)
        key = 'полк'
        self.assertEqual(sim.service.describe(key)['aging'], 2)
        self.assertEqual(sim.service.disease_multiplier(key), 1_500_000)
        self.assertGreater(sim.service.quality_points(key, 1000), 1000)
        self.assertTrue(sim.disease)
        risk_rows = [e for e in journal_events(sim, 'disease_state')][-1]['rows']
        self.assertTrue(any(r['components']['aging_mult'] == 1_500_000 for r in risk_rows.values()))
        clone = Simulation.restore(sim.save())
        steps = [clone.service.march_step(key, 1) for _ in range(4)]
        self.assertEqual(sum(steps), 2)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_demobilize_veteran_return_cadre_and_preserve_controller(self):
        data = mob_base()
        data['service'] = {
            'initial': 70, 'recruit_experience': 0, 'demobilize_tenure': 1,
            'return_experience': 0.5, 'veteran_share': 1.0, 'cadre_min_experience': 10,
            'cadre_exp_bonus': 25, 'preserve_experience': 40,
        }
        data['mobilization']['sites']['застава'].pop('settlement', None)
        data['stores']['склад заставы']['grain'] = 2000
        data['actors']['village']['resources']['крестьяне'] = 1000
        data['formations']['ополчение'] = deepcopy(data['formations']['полк2'])
        data['formations']['ополчение']['node'] = 'застава'
        data['formations']['ополчение']['troops'] = {'ополченцы': 30}
        data['formations']['ополчение']['branch_limits'] = {'пехота': 200}
        data['units']['ополчение'] = deepcopy(data['units']['полк2'])
        data['units']['ополчение']['readiness'] = probe_combat(data, {'ополченцы': 30})
        data['unit_orders'] = [
            {'turn': 2, 'authority': 'west', 'unit': 'ополчение', 'action': 'demobilize'},
            {'turn': 3, 'authority': 'west', 'unit': 'ополчение', 'action': 'reinforce',
             'target': 'застава', 'troop': 'ополченцы'},
        ]
        sim = Simulation(data)
        sim.run(5)
        dem = journal_events(sim, 'service_demobilized')
        self.assertTrue(dem)
        reinf = [e for e in journal_events(sim, 'unit_reinforced') if e.get('veteran_people', 0) > 0]
        self.assertTrue(reinf)
        self.assertGreater(sim.service.describe('ополчение')['experience'], 0)
        self.assertLess(sim.service.describe('ополчение')['experience'], 70)
        self.assertTrue(sim.balance_ok())
        self.assertTrue(sim.mobilization.balanced())

        # Кадр ограничивает доступность в поле и ускоряет опыт новобранцев; stop снимает назначение.
        cadre_data = mob_base()
        cadre_data['service'] = {
            'initial': 60, 'recruit_experience': 0, 'cadre_exp_bonus': 30,
            'cadre_min_experience': 20, 'demobilize_tenure': 50,
        }
        cadre_data['formations']['полк2']['node'] = 'застава'
        cadre_data['mobilization']['sites']['застава'].pop('settlement', None)
        cadre_data['stores']['склад заставы']['grain'] = 2000
        cadre_data['actors']['village']['resources']['крестьяне'] = 1000
        cadre_data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'полк2', 'action': 'cadre', 'target': 'застава'},
            {'turn': 2, 'authority': 'west', 'unit': 'полк2', 'action': 'attack',
             'target': 'переправа', 'opponent': 'east'},
        ]
        cs = Simulation(cadre_data)
        cs.run(2)
        self.assertIn('полк2', cs.service.cadre)
        self.assertFalse(cs.units.battles.ready('полк2'))
        orders = [e for e in journal_events(cs, 'unit_order') if e['subject'] == 'полк2']
        self.assertTrue(any(e['action'] == 'attack' and not e['applied'] for e in orders))
        self.assertEqual(cs.service.march_step('полк2', 4), 4)  # ступени старения нет — кадр режет доступность боя

        # Сравнение роста новобранцев с кадром и без него.
        boost = []
        for with_cadre in (False, True):
            d2 = mob_base()
            d2['service'] = {'initial': 60, 'recruit_experience': 0, 'cadre_exp_bonus': 30,
                             'cadre_min_experience': 20}
            d2['formations']['полк2']['node'] = 'застава'
            d2['mobilization']['sites']['застава'].pop('settlement', None)
            d2['stores']['склад заставы']['grain'] = 2000
            d2['actors']['village']['resources']['крестьяне'] = 1000
            d2['unit_orders'] = [
                {'turn': t, 'authority': 'west', 'unit': 'полк', 'action': 'reinforce',
                 'target': 'застава', 'troop': 'ополченцы'} for t in (2, 3)]
            if with_cadre:
                d2['unit_orders'].insert(0, {'turn': 1, 'authority': 'west', 'unit': 'полк2',
                                             'action': 'cadre', 'target': 'застава'})
            s = Simulation(d2)
            s.run(3)
            boost.append(s.service.describe('полк')['experience'])
        self.assertGreater(boost[1], boost[0])

        # Бережное использование: CampaignAgent назначает ветеранов кадром вместо штурма.
        p_data = mob_base()
        p_data['service'] = {'initial': 70, 'preserve_experience': 40, 'cadre_min_experience': 20}
        p_data['formations']['полк']['node'] = 'застава'
        p_sim = Simulation(p_data)
        p_sim.strategy.configure({'west': CampaignAgent()}, 'campaign')
        p_sim.run(1)
        proposals = [r['proposal'] for r in p_sim.strategy.records.values() if r.get('proposal')]
        self.assertTrue(any(p['steps'] and p['steps'][0]['op'] == 'cadre' for p in proposals),
                        [p['steps'] for p in proposals])

    def test_tamper_and_no_wars_and_pause_resume(self):
        for wars_mode in ('absent', 'empty'):
            data = mob_base()
            if wars_mode == 'absent':
                data.pop('wars', None)
            else:
                data['wars'] = {}
            data['service'] = {'initial': 45, 'demobilize_tenure': 2}
            data['unit_orders'] = [{'turn': 3, 'authority': 'west', 'unit': 'полк', 'action': 'demobilize'}]
            sim = Simulation(data)
            sim.run(5)
            self.assertTrue(sim.balance_ok())
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        # Ручная пауза и продолжение с пересчитанной контрольной суммой.
        data = mob_base()
        data['service'] = {'initial': 45, 'demobilize_tenure': 2}
        sim = Simulation(data)
        sim.run(2)
        doc = sim.save()
        doc.pop('checksum')
        doc['state']['service']['exp']['полк'] = 99_000
        doc['journal'][-1]['state']['service']['exp']['полк'] = 99_000
        with self.assertRaises(ValueError):
            Simulation.restore(checkpoint(doc))

        # Ручная пауза через HumanAgent: сохранение во время ожидания и продолжение после restore.
        from world_simulation.strategy.plans import Paused
        from world_simulation.strategy.providers import HumanAgent, MockAgent
        pdata = mob_base()
        pdata['service'] = {'initial': 40, 'demobilize_tenure': 1}
        direct = Simulation(pdata)
        direct.strategy.configure({'west': MockAgent()}, 'pause')
        direct.run(3)
        ps = Simulation(pdata)
        ps.strategy.configure({'west': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            ps.step()
        self.assertTrue(ps.strategy.paused)
        paused_doc = ps.save()
        ps_restored = Simulation.restore(paused_doc)
        self.assertEqual(ps_restored.save(), paused_doc)
        ps_restored.strategy.configure({'west': MockAgent()}, 'pause')
        ps_restored.run(3)
        self.assertEqual(ps_restored.save(), direct.save())


if __name__ == '__main__':
    unittest.main()
