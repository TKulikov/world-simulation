"""Этап 5.2 и 5.3: исходы лечения раненых и болезни."""

from copy import deepcopy
import json
import unittest

from tests.support import scenario
from tests.test_field_war import mapped_battle
from tests.test_wars import crossing_map
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.strategy.campaign import CampaignAgent


def troops_data(base=None):
    data = deepcopy(base) if base is not None else mapped_battle()
    data['troop_types'] = {'копейщики': {'branch': 'пехота', 'quality': 100, 'speed': 1, 'recruit_from': 'люди'}}
    data['actors']['west']['resources'] = {'люди': 300}
    data['actors']['east']['resources'] = {'люди': 300}
    for name in ('west_guard', 'east_guard'):
        data['formations'][name]['troops'] = {'копейщики': 100}
        data['formations'][name].pop('combat', None)
        data['formations'][name]['branch_limits'] = {'пехота': 200}
        data['units'][name]['readiness'] = 4
        data['units'][name]['upkeep'] = 1
        data['units'][name]['speed'] = 1
    return data


def journal_events(sim, kind):
    return [e for row in sim.journal for e in row['entries'] if e['kind'] == kind]


def disease_base(camp_units=4, disease=None, seasons=None, campaign=False):
    data = scenario('node_battle')
    data['wallets'] = {'west': 50, 'east': 0}
    data['nodes'] = ['лагерь', 'госпиталь', 'дальний']
    data['edges'] = {
        'e1': {'nodes': ['лагерь', 'госпиталь'], 'cost': 1},
        'e2': {'nodes': ['госпиталь', 'дальний'], 'cost': 1},
    }
    data['routes'] = {'r1': {'edges': ['e1', 'e2'], 'authority': 'west'}}
    data['stores'] = {'склад': {'owner': 'west', 'node': 'госпиталь', 'resource': 'grain',
                               'grain': 200, 'minimum': 1, 'issue_per_turn': 0}}
    data['depots'] = {'dep': {'owner': 'west', 'node': 'госпиталь', 'profile': 'пехота',
                              'stock': 200, 'field_issue_per_turn': 50}}
    data['actors'] = {
        'west': {'provenance': 'example', 'resources': {'люди': 500}, 'goals': [], 'actions': []},
        'east': {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': []},
    }
    data['troop_types'] = {'пехота': {'branch': 'пехота', 'quality': 100, 'speed': 1, 'recruit_from': 'люди'}}
    data['formations'], data['units'] = {}, {}
    for i in range(camp_units):
        k = f'u{i}'
        node = 'лагерь' if i < 2 else 'дальний'
        data['formations'][k] = {'owner': 'west', 'node': node, 'control': 2, 'scale': 'ordinary',
                                 'provenance': 'example', 'troops': {'пехота': 40},
                                 'branch_limits': {'пехота': 100}}
        data['units'][k] = {'role': 'пехота', 'profile': 'пехота', 'speed': 1,
                            'reserve': 0 if i < 2 else 20, 'capacity': 40, 'readiness': 2,
                            'upkeep': 2, 'routes': ['r1']}
    data['map'] = {
        'scale': 'regional',
        'places': {
            'лагерь': {'label': 'Л', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'west'},
            'госпиталь': {'label': 'Г', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'west'},
            'дальний': {'label': 'Д', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'west'},
        },
        'links': {name: {'nodes': edge['nodes'], 'source': 'т', 'provenance': 'hypothesis', 'edge': name}
                  for name, edge in data['edges'].items()},
    }
    data['wars'] = {'w': {'parties': ['west', 'east'], 'initial': 'war'}}
    data['wounded'] = {'percent': 50, 'heal_turns': 3, 'hospitals': {'госпиталь': 20}}
    if seasons is not None:
        data['seasons'] = seasons
    data['disease'] = {
        'crowd_threshold': 50, 'cold_seasons': ['зима'] if seasons else [],
        'base_risk': 0.03, 'crowd_bonus': 0.12, 'cold_bonus': 0.05, 'shortage_bonus': 0.15,
        'severe_after': 2, 'severe_rate': 0.35, 'severe_death_share': 0.5,
        **(disease or {}),
    }
    data['unit_orders'] = []
    return data


class WoundedOutcomeTests(unittest.TestCase):
    def test_hospital_beats_field_and_captured_probs_conserve_people(self):
        outcomes = {
            'field': {'full': 0.2, 'limited': 0.3, 'disabled': 0.5},
            'hospital': {'full': 0.8, 'limited': 0.15, 'disabled': 0.05},
            'captured': {'full': 0.3, 'limited': 0.3, 'disabled': 0.4},
        }
        shares = {}
        for label, hosp in (('hospital', {'западный пост': 500}), ('field', {'восточный лагерь': 500})):
            data = troops_data()
            data['wounded'] = {'percent': 100, 'heal_turns': 2, 'field_heal_turns': 4,
                               'hospitals': hosp, 'outcomes': outcomes}
            sim = Simulation(data)
            sim.run(14)
            rows = [e for e in journal_events(sim, 'care_outcome')
                    if e['owner'] == 'west' and e['setting'] == label]
            self.assertTrue(rows, (label, [e for e in journal_events(sim, 'care_outcome')]))
            heavy = sum(e['disabled'].get('копейщики', 0) + e['limited'].get('копейщики', 0) for e in rows)
            disabled = sum(e['disabled'].get('копейщики', 0) for e in rows)
            total = sum(e['people'] for e in rows)
            shares[label] = (disabled / total, heavy / total, total)
            self.assertTrue(sim.balance_ok())
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertLess(shares['hospital'][0], shares['field'][0])
        self.assertLess(shares['hospital'][1], shares['field'][1])

        # Чужой, но не враждебный стационар даёт настройку captured.
        foreign = troops_data()
        foreign['map']['places']['переправа']['owner'] = 'observer'
        foreign['wars'] = {'river': {'parties': ['west', 'east'], 'initial': 'peace'}}
        foreign['wounded'] = {'percent': 100, 'heal_turns': 1, 'hospitals': {'переправа': 100},
                              'outcomes': outcomes}
        fsim = Simulation(foreign)
        fsim.care.batches['b1'] = {'id': 'b1', 'node': 'переправа', 'owner': 'west',
                                   'troops': {'копейщики': 40}, 'progress': 0, 'ward': False,
                                   'captured_by': None, 'homes': {'западный пост': 40}}
        fsim.step()
        out = journal_events(fsim, 'care_outcome')
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['setting'], 'captured')
        self.assertEqual(sum(out[0]['full'].values()) + sum(out[0]['limited'].values())
                         + sum(out[0]['disabled'].values()), out[0]['people'])
        self.assertEqual(fsim.save(), Simulation.restore(fsim.save()).save())

    def test_limited_pool_assault_march_and_disabled_labor_with_mobilization_and_war_cost(self):
        data = troops_data()
        data['wounded'] = {
            'percent': 100, 'heal_turns': 2, 'field_heal_turns': 5,
            'hospitals': {'западный пост': 300, 'переправа': 100},
            'outcomes': {'field': {'full': 0.2, 'limited': 0.4, 'disabled': 0.4},
                         'hospital': {'full': 0.2, 'limited': 0.5, 'disabled': 0.3},
                         'captured': {'full': 0.2, 'limited': 0.2, 'disabled': 0.6},
                         'limited_assault_factor': 0.5, 'limited_march_factor': 0.5,
                         'disabled_work_factor': 0.5},
        }
        data['stores']['w_store'] = {'owner': 'west', 'node': 'западный пост', 'resource': 'grain',
                                     'grain': 200, 'minimum': 1, 'issue_per_turn': 0}
        data['reinforcement_sites'] = {'западный пост': {'troops': {'копейщики': {
            'actor': 'west', 'store': 'w_store', 'cost': 1, 'amount': 30}}}}
        data['mobilization'] = {'sites': {'западный пост': {'troop': 'копейщики', 'workers': 10}}}
        data['war_cost'] = {'peace_threshold': 50}
        data['formations']['west_reserve'] = deepcopy(data['formations']['west_guard'])
        data['formations']['west_reserve']['node'] = 'западный пост'
        data['formations']['west_reserve']['troops'] = {'копейщики': 20}
        data['units']['west_reserve'] = deepcopy(data['units']['west_guard'])
        data['units']['west_reserve']['readiness'] = 2
        base_orders = list(data['unit_orders'])
        data['unit_orders'] = base_orders + [
            {'turn': t, 'authority': 'west', 'unit': 'west_reserve', 'action': 'reinforce',
             'target': 'западный пост', 'troop': 'копейщики'} for t in range(2, 16)]
        sim = Simulation(data)
        sim.run(18)
        outcomes = journal_events(sim, 'care_outcome')
        self.assertTrue(outcomes)
        self.assertTrue(any(e['limited'] for e in outcomes))
        self.assertTrue(any(e['disabled'] for e in outcomes))
        self.assertTrue(sim.disabled_pool.summary()['people'] > 0)
        self.assertTrue(sim.disabled_pool.summary()['produced'] > 0)
        self.assertTrue(sim.mobilization.balanced())
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        # Пополнение из ограниченного пула помечает людей в отряде.
        drawn = [e for e in journal_events(sim, 'unit_reinforced') if e.get('limited', 0) > 0]
        if sim.care.limited_pool or drawn:
            self.assertTrue(drawn)

        # Прямая проверка коэффициентов строя: оборона не режется, штурм и марш режутся.
        care = sim.care
        care.unit_limited = {'west_guard': {'копейщики': 40}}
        points = care.assault_points('west_guard', 400, True)
        self.assertLess(points, 400)
        self.assertEqual(care.assault_points('west_guard', 400, False), 400)
        cost_before = sim.war_cost.scores('river')
        sim.care.batches = {}
        self.assertEqual(sim.war_cost.scores('river'), cost_before)
        total_steps = sum(care.march_step('west_guard', 1) for _ in range(20))
        self.assertLess(total_steps, 20)

    def test_no_double_count_with_settlement_aftermath_and_pf2e(self):
        data = troops_data()
        data['settlements'] = {'переправа': {
            'store': 'store_x', 'population': 20, 'people_per_unit': 5,
            'morale': {'initial': 80, 'crisis_at': 40, 'siege_loss': 5, 'isolation_loss': 5,
                       'civilian_shortage_loss': 10, 'garrison_shortage_loss': 5, 'recovery': 10},
            'aftermath': {'wounded_divisor': 2, 'heal_per_turn': 5, 'refuge_nodes': [],
                          'refuge_per_turn': 0,
                          'ruin_per_battle': 1, 'rebuild_cost': 1, 'rebuild_amount': 1},
        }}
        data['stores']['store_x'] = {'owner': 'east', 'node': 'переправа', 'resource': 'grain',
                                     'grain': 20, 'minimum': 1, 'issue_per_turn': 4}
        data['wounded'] = {'percent': 50, 'heal_turns': 2, 'hospitals': {'западный пост': 50},
                           'outcomes': {}}
        data['scale_events'] = [{'turn': 4, 'node': 'переправа', 'scale': 'pf2e'}]
        sim = Simulation(data)
        sim.run(8)
        self.assertFalse(journal_events(sim, 'settlement_healed'))
        self.assertTrue(all(not state.wounded for state in sim.settlements.states.values()))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


class DiseaseTests(unittest.TestCase):
    def test_crowded_hungry_winter_vs_spread_supplied_and_separate_balance(self):
        seasons = {'periods': [{'from': 1, 'to': 30, 'name': 'зима'}]}
        winter = Simulation(disease_base(4, seasons=seasons))
        spread = Simulation(disease_base(4, seasons=seasons, disease={
            'crowd_bonus': 0, 'base_risk': 0.01, 'contagion_bonus': 0.01}))
        # Отдельно: рассредоточенный обеспеченный вариант с отрядами по одному в разных узлах.
        spread_data = disease_base(2, seasons=seasons, disease={'base_risk': 0.03, 'cold_bonus': 0.05})
        spread_data['formations']['u1']['node'] = 'дальний'
        spread = Simulation(spread_data)
        winter.run(5)
        spread.run(5)
        w_new = sum(e['people'] for e in journal_events(winter, 'unit_sick'))
        s_new = sum(e['people'] for e in journal_events(spread, 'unit_sick'))
        self.assertGreater(w_new, s_new)
        # Больные не в раненых боя и не меняют fatigue; видны отдельной строкой баланса.
        self.assertEqual(winter.care.batches, {})
        self.assertFalse(journal_events(winter, 'unit_fatigue'))
        self.assertTrue(journal_events(winter, 'unit_sick'))
        self.assertTrue(winter.balance_ok())
        self.assertEqual(winter.save(), Simulation.restore(winter.save()).save())
        self.assertIn('sick', winter.summary()['personnel']['west']['troops']['пехота'])
        # Заражение передаётся соседям по узлу, но не в дальний узел мгновенно.
        rows = [e for e in journal_events(winter, 'disease_state')]
        self.assertTrue(any(rows[0]['rows'][k]['components']['contagion'] == 0 for k in ('u2', 'u3')))

    def test_hospital_relief_severe_outcomes_epidemic_production_and_resume(self):
        data = disease_base(2, seasons={'periods': [{'from': 1, 'to': 30, 'name': 'зима'}]})
        data['formations']['u0']['node'] = 'госпиталь'
        data['formations']['u1']['node'] = 'госпиталь'
        data['units']['u0']['reserve'] = 20
        data['units']['u1']['reserve'] = 20
        data['disease'].update({'initial_epidemics': ['госпиталь'], 'epidemic_blocks_production': True,
                                'hospital_relief': 0.6, 'hospitals': {'госпиталь': 200}})
        # Склад и производство поселения в госпитале для блокировки выпуска эпидемией.
        data['settlements'] = {'госпиталь': {
            'store': 'склад', 'population': 20, 'people_per_unit': 5,
            'morale': {'initial': 80, 'crisis_at': 40, 'siege_loss': 5, 'isolation_loss': 5,
                       'civilian_shortage_loss': 10, 'garrison_shortage_loss': 5, 'recovery': 10},
        }}
        data['production_sites'] = {'склад': {'amount': 5, 'interval': 1, 'starts': 1}}
        sim = Simulation(data)
        sim.run(10)
        self.assertTrue(journal_events(sim, 'unit_sick_invalid'))
        self.assertTrue(journal_events(sim, 'unit_disease_death'))
        self.assertIn('госпиталь', sim.disease.initial_epidemics)
        blocked = [e for e in journal_events(sim, 'production_blocked') if e.get('reason') == 'disease']
        self.assertTrue(blocked)
        self.assertTrue(sim.balance_ok())

        direct = Simulation(data)
        direct.run(10)
        part = Simulation(data)
        part.run(4)
        saved = part.save()
        self.assertEqual(Simulation.restore(saved).save(), saved)
        resumed = Simulation.restore(saved)
        resumed.run(6)
        self.assertEqual(resumed.save(), direct.save())

    def test_controller_dispersal_and_hospital_path_without_enemy_sick_leak(self):
        data = disease_base(2)
        data['formations']['u0']['node'] = 'лагерь'
        data['units']['u0']['reserve'] = 20
        data['disease']['initial_epidemics'] = []
        sim = Simulation(data)
        # Заражаем отряд вручную в начальный реестр через состояние хода.
        sim.disease.sick = {'u0': {'пехота': 12}}
        sim.disease.risk = {'u0': 0.15}
        # Отражаем sick в формировании? Болезнь вступает в силу в advance; для контекста сначала проведём ход.
        sim.strategy.configure({'west': CampaignAgent()}, 'campaign')
        sim.run(4)
        records = [r for r in sim.strategy.records.values() if r.get('actor') == 'west' and r.get('proposal')]
        proposals = [r['proposal'] for r in records if r['proposal']['steps']]
        reasons = ' '.join(p['reason'] for p in proposals)
        self.assertTrue(any('больн' in p['reason'] or 'рассредоточ' in p['reason']
                            for p in proposals for p in [p] ), reasons)

        # Чужие болезни не попадают в inspect --actor и контекст стороны.
        view = sim.inspect('east', False)
        self.assertNotIn('u0', view['formations'])
        blob = json.dumps(view, ensure_ascii=False)
        self.assertNotIn('"disease_risk"', blob)

    def test_without_wars_and_empty_wars_and_tamper(self):
        for wars_mode in ('absent', 'empty'):
            data = disease_base(2)
            if wars_mode == 'absent':
                data.pop('wars')
            else:
                data['wars'] = {}
            data['wounded']['outcomes'] = {}
            sim = Simulation(data)
            sim.run(5)
            self.assertTrue(sim.balance_ok())
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
            doc = sim.save()
            doc['state']['disease']['sick'] = {'u0': {'пехота': 999}}
            doc = checkpoint(doc)
            with self.assertRaises(ValueError):
                Simulation.restore(doc)


if __name__ == '__main__':
    unittest.main()
