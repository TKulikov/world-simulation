"""Этап 5.5: отношение к войне, набор, удержание и мир."""

from copy import deepcopy
import json
import unittest

from tests.support import scenario
from tests.test_wars import crossing_map
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.strategy.campaign import CampaignAgent


def ws_base(ws=None, war_support_initial=None):
    data = scenario('node_battle')
    data['wallets'] = {'west': 100, 'east': 100, 'observer': 0}
    data['nodes'] = ['западный пост', 'переправа', 'восточный лагерь', 'тыл']
    data['edges'] = {
        'западная дорога': {'nodes': ['западный пост', 'переправа'], 'cost': 1},
        'восточная дорога': {'nodes': ['переправа', 'восточный лагерь'], 'cost': 1},
        'тыловая дорога': {'nodes': ['тыл', 'западный пост'], 'cost': 1},
        'тыл-фронт': {'nodes': ['тыл', 'переправа'], 'cost': 2},
    }
    data['routes'] = {'долина': {'edges': list(data['edges']), 'authority': 'west'}}
    data['map'] = crossing_map('east')
    data['map']['places']['тыл'] = {'label': 'Тыл', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'west'}
    data['map']['links'] = {name: {'nodes': edge['nodes'], 'source': 'т', 'provenance': 'hypothesis', 'edge': name}
                           for name, edge in data['edges'].items()}
    data['map']['links']['тыл-фронт'] = {'nodes': ['тыл', 'переправа'], 'source': 'т', 'provenance': 'hypothesis', 'edge': 'тыл-фронт'}
    data['troop_types'] = {'копейщики': {'branch': 'пехота', 'quality': 100, 'speed': 1, 'recruit_from': 'люди'}}
    data['actors'] = {
        'west': {'provenance': 'example', 'resources': {'люди': 400}, 'goals': [], 'actions': []},
        'east': {'provenance': 'example', 'resources': {'люди': 400}, 'goals': [], 'actions': []},
        'observer': {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': []},
    }
    data['formations'] = {
        'u_a': {'owner': 'west', 'node': 'западный пост', 'control': 2, 'scale': 'ordinary',
                'provenance': 'example', 'troops': {'копейщики': 20}, 'branch_limits': {'пехота': 100}},
        'u_b': {'owner': 'west', 'node': 'тыл', 'control': 2, 'scale': 'ordinary',
                'provenance': 'example', 'troops': {'копейщики': 20}, 'branch_limits': {'пехота': 100}},
        'enemy': {'owner': 'east', 'node': 'переправа', 'control': 2, 'scale': 'ordinary',
                  'provenance': 'example', 'troops': {'копейщики': 20}, 'branch_limits': {'пехота': 100}},
    }
    data['units'] = {
        k: {'role': 'пехота', 'profile': 'пехота', 'speed': 1, 'reserve': 20, 'capacity': 30,
            'readiness': 2, 'upkeep': 1, 'routes': ['долина']} for k in data['formations']
    }
    data['stores'] = {
        'склад A': {'owner': 'west', 'node': 'западный пост', 'resource': 'grain', 'grain': 300,
                    'minimum': 1, 'issue_per_turn': 0},
        'склад Б': {'owner': 'west', 'node': 'тыл', 'resource': 'grain', 'grain': 300,
                    'minimum': 1, 'issue_per_turn': 0},
    }
    data['reinforcement_sites'] = {
        'западный пост': {'troops': {'копейщики': {
            'actor': 'west', 'store': 'склад A', 'cost': 1, 'amount': 20}}},
        'тыл': {'troops': {'копейщики': {
            'actor': 'west', 'store': 'склад Б', 'cost': 1, 'amount': 20}}},
    }
    data['mobilization'] = {'sites': {
        'западный пост': {'troop': 'копейщики'},
        'тыл': {'troop': 'копейщики'},
    }}
    data['wars'] = {'river': {'parties': ['west', 'east'], 'initial': 'war'}}
    data['unit_orders'] = []
    data['war_support'] = {
        'wars': {'river': {
            'west': {'initial': 70}, 'east': {'initial': 70},
        }},
        'nodes': {'тыл': {'initial': 70}, 'западный пост': {'initial': 70}},
        **(ws or {}),
    }
    return data


def jevents(sim, kind):
    return [e for row in sim.journal for e in row['entries'] if e['kind'] == kind]


class WarSupportTests(unittest.TestCase):
    def test_defense_vs_conquest_exhaustion_recruitment_cap_and_character_from_goals(self):
        results = {}
        for label, character, supply_tyl in (('defense', 'defense', 300), ('conquest', 'conquest', 0)):
            data = ws_base(ws={
                'initial': 70,
                'wars': {'river': {'west': {'initial': 70, 'character': character},
                                  'east': {'initial': 70, 'character': 'defense'}}},
                'weights': {'defense_turn': 1.0, 'conquest_turn': -6.0, 'unserved_weight': -1.0,
                            'loss_weight': -1.0},
                'recruit_min': 20,
            })
            data['stores']['склад Б']['grain'] = supply_tyl
            # Жители тыла требуют выдачу из пустого склада -> хронический дефицит в захватнической ветке.
            data['settlements'] = {'тыл': {
                'store': 'склад Б', 'population': 30, 'people_per_unit': 3,
                'morale': {'initial': 80, 'crisis_at': 40, 'siege_loss': 5, 'isolation_loss': 5,
                           'civilian_shortage_loss': 10, 'garrison_shortage_loss': 5, 'recovery': 10},
            }}
            data['stores']['склад Б']['issue_per_turn'] = 10
            # Устойчивые потери уроженцев тыла в каждом ходу через приказы штурма на открытой дороге.
            data['unit_orders'] = [
                {'turn': t, 'authority': 'west', 'unit': 'u_b', 'action': 'attack',
                 'target': 'переправа', 'opponent': 'east', 'committed': True} for t in range(1, 8)
            ] if label == 'conquest' else []
            sim = Simulation(data)
            sim.run(7)
            support = sim.war_support.value('river', 'west')
            people, reason = sim.mobilization.limit_people('тыл', 'копейщики', 20, 'west')
            results[label] = (support, people, sim, reason)
            self.assertTrue(sim.balance_ok())
            self.assertTrue(sim.mobilization.balanced())
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        self.assertGreater(results['defense'][0], results['conquest'][0])
        self.assertGreater(results['defense'][1], results['conquest'][1])
        self.assertLess(results['conquest'][1], 20)

        # Характер из целей 2.1 без явного поля character: захват чужого узла против обороны своего.
        auto = ws_base(ws={'wars': {'river': {'west': {'initial': 70}, 'east': {'initial': 70}}}})
        auto['wars']['river']['goals'] = {'cap': {'side': 'west', 'node': 'переправа', 'state': 'control', 'hold': 2}}
        asim = Simulation(auto)
        self.assertEqual(asim.war_support.character('river', 'west', asim.contacts.claims), 'conquest')
        self.assertEqual(asim.war_support.character('river', 'east', asim.contacts.claims), 'defense')
        auto['wars']['river']['goals'] = {'hold': {'side': 'west', 'node': 'западный пост', 'state': 'control', 'hold': 2}}
        dsim = Simulation(auto)
        self.assertEqual(dsim.war_support.character('river', 'west', dsim.contacts.claims), 'defense')

    def test_native_disability_from_care_enters_node_support_and_desertion(self):
        data = ws_base(ws={
            'wars': {'river': {'west': {'initial': 80}, 'east': {'initial': 70}}},
            'weights': {'disability_weight': -1.0, 'loss_weight': -0.5},
        })
        data['wounded'] = {
            'percent': 100, 'heal_turns': 1, 'field_heal_turns': 2,
            'hospitals': {'западный пост': 100},
            'outcomes': {'field': {'full': 0.1, 'limited': 0.2, 'disabled': 0.7},
                         'hospital': {'full': 0.6, 'limited': 0.2, 'disabled': 0.2},
                         'captured': {'full': 0.2, 'limited': 0.2, 'disabled': 0.6}},
        }
        data['unit_orders'] = [{'turn': 1, 'authority': 'west', 'unit': 'u_b',
                                'action': 'attack', 'target': 'переправа', 'opponent': 'east', 'committed': True}]
        sim = Simulation(data)
        sim.run(10)
        out = [e for e in jevents(sim, 'care_outcome') if e['disabled_by_node'].get('тыл', 0) > 0]
        self.assertTrue(out)
        ws_events = [e for e in jevents(sim, 'war_support') if e.get('scope') == 'тыл' and e['metrics']['disabled'] > 0]
        self.assertTrue(ws_events)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertTrue(sim.balance_ok())

        # Низкая поддержка региона вызывает дезертирство при полном снабжении.
        low = ws_base(ws={
            'wars': {'river': {'west': {'initial': 10}, 'east': {'initial': 70}}},
            'nodes': {'тыл': {'initial': 5}, 'западный пост': {'initial': 80}},
            'desertion_support': 20, 'desertion_percent': 20, 'desertion_interval': 1,
            'weights': {'peace_recovery': 0},
        })
        lsim = Simulation(low)
        lsim.run(3)
        des = [e for e in jevents(lsim, 'unit_desertion') if e.get('reason') == 'war_support']
        self.assertTrue(des)
        self.assertTrue(all(e['subject'] == 'u_b' for e in des))
        self.assertTrue(lsim.balance_ok())
        self.assertTrue(lsim.mobilization.balanced())

    def test_occupation_support_and_peace_threshold_shift_without_recounting_money(self):
        supports = []
        for initial in (90, 20):
            data = ws_base(ws={
                'wars': {'river': {'west': {'initial': initial}, 'east': {'initial': 70}}},
                'nodes': {'тыл': {'initial': initial}},
                'occupation_weight': 0.5, 'peace_shift_weight': 0.5,
                'weights': {'defense_turn': 0.0, 'loss_weight': 0.0},
            })
            data['occupation_policy'] = {'nodes': {'тыл': {
                'garrison_min': 1, 'support_min': 30, 'initial_support': 50, 'initial_resistance': 20,
                'support_step': 2, 'resistance_step': 2, 'supply_required': False,
            }}}
            data['units']['u_b']['speed'] = 0
            sim = Simulation(data)
            sim.run(4)
            supports.append(sim.occupation_policy.states['тыл']['support'])
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertGreater(supports[0], supports[1])

        # Сдвиг порога мира при просадке поддержки без повторного добавления потерь в цену.
        t_base = ws_base(ws={
            'wars': {'river': {'west': {'initial': 80, 'character': 'conquest'}, 'east': {'initial': 80}}},
            'weights': {'conquest_turn': -10.0, 'defense_turn': 0.0}, 'peace_shift_weight': 1.0,
        })
        t_base['war_cost'] = {'peace_threshold': 50, 'loss_weight': 1.0, 'turn_weight': 0}
        s1 = Simulation(t_base)
        s1.run(2)
        th = s1.war_cost.visible('west')['river']['threshold']
        own_cost = s1.war_cost.visible('west')['river']['own']
        self.assertLess(th, 50)
        self.assertEqual(s1.war_cost.scores('river')['west'], own_cost)
        self.assertLess(s1.war_cost.visible('west')['river']['threshold'],
                        s1.war_cost.visible('east')['river']['threshold'])

    def test_controller_recruitment_offense_peace_and_visibility(self):
        # Выбор узла набора: набор идёт в узел с высокой поддержкой, а низкий игнорируется.
        rec = ws_base(ws={
            'wars': {'river': {'west': {'initial': 90}, 'east': {'initial': 70}}},
            'nodes': {'тыл': {'initial': 90}, 'западный пост': {'initial': 10}},
            'recruit_min': 20, 'offense_min': 95,
        })
        rsim = Simulation(rec)
        rsim.strategy.configure({'west': CampaignAgent()}, 'campaign')
        rsim.run(1)
        props = [r['proposal'] for r in rsim.strategy.records.values() if r.get('proposal') and r['proposal']['steps']]
        reinforce_units = [s['args']['unit'] for p in props for s in p['steps'] if s['op'] == 'reinforce']
        self.assertTrue(reinforce_units, [p['steps'] for p in props])
        self.assertEqual(reinforce_units[0], 'u_b')

        # Продолжение наступления при поддержке ниже offense_min и запрос мира при усталости общества.
        high = ws_base(ws={'wars': {'river': {'west': {'initial': 80}, 'east': {'initial': 70}}},
                           'offense_min': 50, 'peace_support': 15})
        hsim = Simulation(high)
        hsim.strategy.configure({'west': CampaignAgent()}, 'campaign')
        hsim.run(1)
        h_props = [r['proposal'] for r in hsim.strategy.records.values() if r.get('proposal')]
        self.assertTrue(any(any(s['op'] == 'attack' for s in p['steps']) for p in h_props), h_props)

        mid = ws_base(ws={'wars': {'river': {'west': {'initial': 40}, 'east': {'initial': 70}}},
                          'offense_min': 50, 'peace_support': 15})
        msim = Simulation(mid)
        msim.strategy.configure({'west': CampaignAgent()}, 'campaign')
        msim.run(1)
        m_props = [r['proposal'] for r in msim.strategy.records.values() if r.get('proposal')]
        self.assertFalse(any(any(s['op'] == 'attack' for s in p['steps']) for p in m_props))

        tired = ws_base(ws={'wars': {'river': {'west': {'initial': 10}, 'east': {'initial': 70}}},
                            'offense_min': 50, 'peace_support': 15})
        tired['actors']['west']['actions'] = [
            {'id': 'offer_peace', 'kind': 'propose_accord', 'resource': 'peace_terms', 'amount': 1, 'cost': {}}]
        tired['diplomatic_accords'] = {'peace_terms': {
            'proposer': 'west', 'parties': ['west', 'east'], 'purpose': 'Мир', 'duration': 5, 'peace': 'river'}}
        tsim = Simulation(tired)
        tsim.strategy.configure({'west': CampaignAgent()}, 'campaign')
        tsim.run(1)
        t_props = [r['proposal'] for r in tsim.strategy.records.values() if r.get('proposal')]
        self.assertTrue(any(p['steps'] and p['steps'][0]['op'] == 'action'
                            and 'поддержк' in p['reason'] for p in t_props), t_props)

        # Видимость: сторона видит только свои числа поддержки в inspect и в снимке контроллера.
        tsim.run(1)
        vw = tsim.inspect('west', False)
        ve = tsim.inspect('east', False)
        self.assertEqual(set(vw.get('war_support', {})), {'river'})
        ctx_w = tsim.strategy.briefing.context('west', [], None, 'test')
        body = json.loads(ctx_w.json)
        self.assertEqual(set(body['war_support']), {'river'})
        self.assertNotIn('east', json.dumps(body['war_support'], ensure_ascii=False))
        east_val = tsim.war_support.value('river', 'east')
        self.assertNotEqual(body['war_support']['river']['support'], east_val)

    def test_invalid_without_wars_tamper_and_resume(self):
        for mode in ('absent', 'empty'):
            data = ws_base()
            data.pop('war_support')
            ws_cfg = {'wars': {'river': {'west': {'initial': 60}}}}
            if mode == 'absent':
                data.pop('wars')
            else:
                data['wars'] = {}
            data['war_support'] = ws_cfg
            with self.assertRaises(ValueError):
                Simulation(data)

        data = ws_base()
        direct = Simulation(data)
        direct.run(7)
        part = Simulation(data)
        part.run(3)
        mid = part.save()
        resumed = Simulation.restore(mid)
        resumed.run(4)
        self.assertEqual(resumed.save(), direct.save())

        doc = direct.save()
        doc.pop('checksum')
        doc['state']['war_support']['river']['west']['side'] = 99
        doc['journal'][-1]['state']['war_support']['river']['west']['side'] = 99
        with self.assertRaises(ValueError):
            Simulation.restore(checkpoint(doc))


if __name__ == '__main__':
    unittest.main()
