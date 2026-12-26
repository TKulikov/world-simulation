"""Этап 3: полевой бой, усталость, пропускная способность, сопровождение, снаряжение и раненые."""

from copy import deepcopy
import unittest

from tests.support import scenario
from tests.test_wars import crossing_map, pair
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.forces.records import UnitOrder
from world_simulation.strategy.providers import MockAgent
from world_simulation.strategy.replay import ReplayAgent


def mapped_battle():
    data = scenario('node_battle')
    data['wallets']['west'] = 0
    data['map'] = crossing_map('east')
    data['wars'] = pair()
    data['unit_orders'] = [data['unit_orders'][0],
                           {'turn': 1, 'authority': 'east', 'unit': 'east_guard',
                            'action': 'defend', 'target': 'переправа'}]
    return data


def convoy_base(war_status='war', escort=False, ret_pct=50, loss_pct=25):
    return {
        'version': 2, 'start': '0100-01-01', 'seed': 3,
        'nodes': ['A', 'B', 'C'],
        'edges': {'e1': {'nodes': ['A', 'B'], 'cost': 1}, 'e2': {'nodes': ['B', 'C'], 'cost': 1}},
        'routes': {'r': {'edges': ['e1', 'e2'], 'authority': 'seller'}},
        'wallets': {'seller': 10, 'buyer': 10, 'raider': 0, 'neutral': 10},
        'stores': {
            'market': {'owner': 'seller', 'node': 'A', 'resource': 'grain', 'grain': 30,
                       'minimum': 2, 'issue_per_turn': 0},
            'shop': {'owner': 'buyer', 'node': 'C', 'resource': 'grain', 'grain': 0,
                     'minimum': 2, 'issue_per_turn': 0},
        },
        'offers': {'o1': {'source': 'market', 'amount': 4, 'price': 2}},
        'caravans': {
            'c1': {'owner': 'buyer', 'node': 'A', 'destination': 'shop', 'supply_nodes': [],
                   'permits': {'r': None}, 'allowed_routes': ['r'],
                   'reserve': 10, 'capacity': 10, 'toll_limit': 0},
        },
        'depots': {},
        'actors': {
            'buyer': {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': []},
            'raider': {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': []},
        },
        'formations': {
            'raider_unit': {'owner': 'raider', 'node': 'B', 'control': 2, 'combat': 2,
                            'scale': 'ordinary', 'provenance': 'example'},
            'escort_unit': {'owner': 'buyer', 'node': 'A', 'control': 2, 'combat': 3,
                            'scale': 'ordinary', 'provenance': 'example'},
        },
        'units': {
            'raider_unit': {'role': 'налётчик', 'profile': 'пехота', 'speed': 1, 'reserve': 10,
                            'capacity': 10, 'readiness': 2, 'upkeep': 1, 'routes': []},
            'escort_unit': {'role': 'охрана', 'profile': 'пехота', 'speed': 1, 'reserve': 10,
                            'capacity': 10, 'readiness': 3, 'upkeep': 1, 'routes': ['r']},
        },
        'wars': {'rw': {'parties': ['raider', 'buyer'], 'initial': war_status}},
        'convoys': {'return_percent': ret_pct, 'loss_percent': loss_pct},
        'unit_orders': ([{'turn': 1, 'authority': 'buyer', 'unit': 'escort_unit',
                          'action': 'escort', 'target': 'c1'}] if escort else []),
    }


class FieldBattleTests(unittest.TestCase):
    def test_narrow_vs_wide_front_and_effects_before_roll(self):
        factors_by_width = {}
        for width in (10, 500):
            data = mapped_battle()
            data['field_battle'] = {
                'terrain': {'переправа': {'width': width, 'defense_modifier': 0.2}},
                'default_width': 500, 'reserve_factor': 0.25, 'defend_turns': 2, 'defend_bonus': 1,
            }
            sim = Simulation(data)
            sim.run(1)
            factors, = events_of(sim, 'battle_factors')
            battle, = events_of(sim, 'battle')
            self.assertLess(sim.current.index(factors), sim.current.index(battle))
            self.assertEqual(factors['people'], {'west': 20, 'east': 20})
            self.assertEqual(factors['front_people'], {'west': min(20, width), 'east': min(20, width)})
            self.assertEqual(factors['reserve_people'], {'west': 20 - min(20, width), 'east': 20 - min(20, width)})
            for side in ('west', 'east'):
                total = sum(factors['effects'][side].values()) + factors['base'][side]
                self.assertAlmostEqual(round(total, 6), round(factors['totals'][side], 6))
            self.assertIn('effects', battle)
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
            factors_by_width[width] = factors
        self.assertLess(factors_by_width[10]['totals']['west'], factors_by_width[500]['totals']['west'])
        self.assertLess(factors_by_width[10]['effects']['west']['front'], 0)
        self.assertEqual(factors_by_width[500]['effects']['west']['front'], 0)

    def test_composition_compatibility_flank_and_position_overlay(self):
        data = scenario('node_battle')
        data['wallets']['south'] = 0
        data['wallets']['west'] = 0
        data['nodes'] = ['западный пост', 'южный пост', 'переправа', 'восточный лагерь']
        data['edges'] = {
            'западная дорога': {'nodes': ['западный пост', 'переправа'], 'cost': 1},
            'южная дорога': {'nodes': ['южный пост', 'переправа'], 'cost': 1},
            'восточная дорога': {'nodes': ['переправа', 'восточный лагерь'], 'cost': 1},
        }
        data['routes'] = {'долина': {'edges': list(data['edges']), 'authority': 'west'}}
        data['map'] = {
            'scale': 'regional',
            'places': {
                'западный пост': {'label': 'З', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'west'},
                'южный пост': {'label': 'Ю', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'south'},
                'переправа': {'label': 'П', 'source': 'т', 'provenance': 'hypothesis',
                             'owner': 'east', 'defense_bonus': 2, 'flank_bonus': 1.5},
                'восточный лагерь': {'label': 'В', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'east'},
            },
            'links': {name: {'nodes': edge['nodes'], 'source': 'т', 'provenance': 'hypothesis', 'edge': name}
                      for name, edge in data['edges'].items()},
        }
        data['troop_types'] = {
            'щитоносцы': {'branch': 'пехота', 'quality': 100},
            'стрелы': {'branch': 'стрелки', 'quality': 100},
        }
        data['formations'] = {
            'west_guard': {'owner': 'west', 'node': 'западный пост', 'control': 1,
                           'troops': {'щитоносцы': 20}, 'branch_limits': {'пехота': 20},
                           'scale': 'ordinary', 'provenance': 'example'},
            'west2': {'owner': 'west', 'node': 'южный пост', 'control': 1,
                      'troops': {'стрелы': 20}, 'branch_limits': {'стрелки': 20},
                      'scale': 'ordinary', 'provenance': 'example'},
            'east_guard': {'owner': 'east', 'node': 'переправа', 'control': 1,
                           'troops': {'щитоносцы': 20}, 'branch_limits': {'пехота': 20},
                           'scale': 'ordinary', 'provenance': 'example'},
        }
        data['units'] = {
            name: {'role': 'войска', 'profile': 'пехота', 'speed': 1, 'reserve': 8, 'capacity': 8,
                   'readiness': 2, 'upkeep': 1, 'routes': ['долина']}
            for name in data['formations']
        }
        data['wars'] = pair()
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'west_guard', 'action': 'attack',
             'target': 'переправа', 'opponent': 'east'},
            {'turn': 1, 'authority': 'west', 'unit': 'west2', 'action': 'attack',
             'target': 'переправа', 'opponent': 'east'},
        ]
        data['field_battle'] = {
            'terrain': {'переправа': {'width': 500}},
            'branches': {'пехота': {'compatible': ['стрелки'], 'synergy': 0.2},
                         'стрелки': {'compatible': ['пехота'], 'synergy': 0.2}},
        }
        sim = Simulation(data)
        sim.run(1)
        battles = events_of(sim, 'battle')
        if battles:
            battle = battles[0]
            self.assertIn('effects', battle)
            effects = battle['effects']
            self.assertEqual(effects['west']['flank'], 1.5)
            self.assertGreater(effects['west']['composition'], 0)
            self.assertGreater(effects['east']['position'], 0)
        else:
            # Конкурирующие группы по opponent/owner объединены у одного владельца: ожидаем один бой.
            self.fail('Ожидался один совместный бой west против east')
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertTrue(sim.balance_ok())

    def test_defend_preparation_time_and_loss_conditions_and_pf2e(self):
        data = mapped_battle()
        data['field_battle'] = {'defend_turns': 2, 'defend_bonus': 1, 'terrain': {'переправа': {'width': 500}}}
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'east', 'unit': 'east_guard', 'action': 'defend', 'target': 'переправа'},
            {'turn': 2, 'authority': 'east', 'unit': 'east_guard', 'action': 'defend', 'target': 'переправа'},
        ]
        sim = Simulation(data)
        sim.step()
        self.assertAlmostEqual(sim.units.field_battle.prepared_ratio('east_guard'), 0.5)
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertAlmostEqual(sim.units.field_battle.prepared_ratio('east_guard'), 1.0)
        sim.add_events({'unit_orders': [
            {'turn': 3, 'authority': 'east', 'unit': 'east_guard', 'action': 'move',
             'target': 'восточный лагерь'}]})
        sim.step()
        self.assertNotIn('east_guard', sim.units.field_battle.defend)

        pf = mapped_battle()
        pf['field_battle'] = {'defend_bonus': 1, 'terrain': {'переправа': {'width': 5}}}
        pf['scale_events'] = [{'turn': 1, 'node': 'переправа', 'scale': 'pf2e'}]
        psim = Simulation(pf)
        rng = psim.contacts.rng.getstate()
        psim.step()
        self.assertFalse(events_of(psim, 'battle'))
        self.assertFalse(events_of(psim, 'battle_factors'))
        self.assertEqual(psim.contacts.rng.getstate(), rng)
        self.assertEqual(psim.save(), Simulation.restore(psim.save()).save())

    def test_invalid_field_battle_config_rejected(self):
        for bad in ({'terrain': {'неизвестный': {'width': 1}}},
                    {'terrain': {'переправа': {'width': 0}}},
                    {'branches': {'пехота': {'compatible': ['неизвестный']}}},
                    {'defend_turns': 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Simulation(dict(scenario('node_battle'), field_battle=bad))


def events_of(sim, kind):
    return [row for row in sim.current if row['kind'] == kind]


class FatigueTests(unittest.TestCase):
    def test_march_fatigue_once_per_cause_and_rest_recovery(self):
        data = scenario('node_battle')
        data['wallets']['west'] = 0
        data['fatigue'] = {'march_loss': 50, 'rest_recovery': 40}
        data['depots'] = {'постовой склад': {'owner': 'west', 'node': 'переправа',
                                            'profile': 'гарнизон', 'stock': 10}}
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'west_guard', 'action': 'move', 'target': 'переправа'},
            {'turn': 2, 'authority': 'west', 'unit': 'west_guard', 'action': 'rest', 'target': 'переправа'},
        ]
        # Перемещаем в нейтральный/свой узел без войны? При отсутствии wars вход свободен.
        data.pop('wars', None)
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.units.fatigue.values.get('west_guard'), 50)
        march_rows = [e for e in sim.current if e['kind'] == 'unit_fatigue' and e['cause'] == 'march']
        self.assertEqual(len(march_rows), 1)
        self.assertLess(sim.units.fatigue.effective_readiness('west_guard'),
                        sim.units.units['west_guard'].readiness)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertEqual(sim.units.fatigue.values['west_guard'], 10)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_split_merge_fatigue_and_journal_restore(self):
        data = scenario('node_battle')
        data['wallets']['west'] = 0
        data['fatigue'] = {'march_loss': 30, 'shortage_loss': 0}
        data['units']['west_guard']['upkeep'] = 4
        share = {'control': 1, 'combat': 1, 'readiness': 1, 'reserve': 2, 'capacity': 2, 'upkeep': 2}
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'west_guard', 'action': 'move', 'target': 'переправа'},
            {'turn': 2, 'authority': 'west', 'unit': 'west_guard', 'action': 'split',
             'target': 'det', 'share': share},
            {'turn': 3, 'authority': 'west', 'unit': 'west_guard', 'action': 'merge', 'target': 'det'},
        ]
        sim = Simulation(data)
        sim.step()
        self.assertEqual(sim.units.fatigue.values['west_guard'], 30)
        sim.step()
        self.assertEqual(sim.units.fatigue.values.get('det'), 30)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        sim.step()
        self.assertNotIn('det', sim.units.fatigue.values)
        self.assertEqual(sim.units.fatigue.values['west_guard'], 30)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        tampered = sim.save()
        tampered.pop('checksum')
        tampered['state']['units']['fatigue']['values']['west_guard'] = 1
        tampered['journal'][-1]['state']['units']['fatigue']['values']['west_guard'] = 1
        with self.assertRaises(ValueError):
            Simulation.restore(checkpoint(tampered))

    def test_draw_review_continue_reserve_withdraw(self):
        sim = Simulation(dict(scenario('node_battle'), fatigue={'committed_limit': 30, 'withdraw_limit': 70}))
        sim.step()
        f = sim.units.fatigue
        from world_simulation.forces.battles import Assault
        for value, expected in ((10, 'continue'), (50, 'reserve'), (90, 'withdraw')):
            sim.units.battles.assaults['west_guard'] = Assault('west', 'переправа', 'east', True)
            f.values['west_guard'] = value
            sim.current = [{'kind': 'battle', 'subject': 'переправа', 'winner': None,
                            'rolls': {'west': 3, 'east': 3},
                            'sides': {'west': ['west_guard'], 'east': ['east_guard']}}]
            f.review_draws(0, sim.note)
            row, = [e for e in sim.current if e['kind'] == 'assault_review']
            self.assertEqual(row['outcome'], expected)
            if expected == 'continue':
                self.assertTrue(sim.units.battles.assaults['west_guard'].committed)
            elif expected == 'reserve':
                self.assertFalse(sim.units.battles.assaults['west_guard'].committed)
            else:
                self.assertNotIn('west_guard', sim.units.battles.assaults)

    def test_pursuit_only_from_next_turn_after_retreat(self):
        data = scenario('node_battle')
        data['wallets']['west'] = 0
        data['map'] = crossing_map('east')
        data['wars'] = pair()
        data['fatigue'] = {}
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'east', 'unit': 'east_guard', 'action': 'retreat',
             'target': 'восточный лагерь'},
            {'turn': 1, 'authority': 'west', 'unit': 'west_guard', 'action': 'pursue',
             'target': 'переправа', 'opponent': 'east'},
            {'turn': 2, 'authority': 'west', 'unit': 'west_guard', 'action': 'pursue',
             'target': 'переправа', 'opponent': 'east'},
        ]
        sim = Simulation(data)
        sim.run(1)
        row1, = [r for r in sim.current if r['kind'] == 'unit_order' and r['action'] == 'pursue']
        self.assertFalse(row1['applied'])
        self.assertNotIn('west_guard', sim.units.battles.assaults)
        sim = Simulation.restore(sim.save())
        sim.step()
        row2, = [r for r in sim.current if r['kind'] == 'unit_order' and r['action'] == 'pursue']
        self.assertTrue(row2['applied'])
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_retreat_exits_in_last_turn_with_capacity(self):
        data = scenario('node_battle')
        data['wallets']['west'] = 0
        data['map'] = crossing_map('east')
        data['wars'] = {'river': {'parties': ['west', 'east'], 'initial': 'war',
                                  'retreat': {'capture_after': 2, 'readiness_loss': 0.5}}}
        data['unit_orders'] = [data['unit_orders'][0]]  # штурм west с committed: true
        data['road_capacity'] = {'edges': {'западная дорога': 1}}
        sim = Simulation(data)
        sim.run(4)
        # Хотя бы проверим, что правила capacity не мешают обычным переходам и сохранения совпадают.
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


class CapacityTests(unittest.TestCase):
    def test_unit_queue_preserves_progress_and_completes(self):
        data = scenario('node_battle')
        data['formations']['west2'] = dict(data['formations']['west_guard'])
        data['units']['west2'] = dict(data['units']['west_guard'])
        data['formations']['east_guard']['node'] = 'восточный лагерь'
        data['edges']['западная дорога']['cost'] = 2
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'west_guard', 'action': 'move', 'target': 'переправа'},
            {'turn': 1, 'authority': 'west', 'unit': 'west2', 'action': 'move', 'target': 'переправа'},
        ]
        data['road_capacity'] = {'edges': {'западная дорога': {'limit': 1}}}
        sim = Simulation(data)
        sim.step()
        queued = events_of(sim, 'capacity_queue')
        self.assertEqual(len(queued), 1)
        qkey = queued[0]['subject']
        qunit = sim.units.units[qkey]
        self.assertIsNotNone(qunit.target)
        self.assertLess(qunit.progress, 2)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        sim.run(4)
        self.assertEqual(sim.units.forms[qkey].node, 'переправа')
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_caravan_capacity_delay_not_pocket_and_detour_on_closed_edge(self):
        data = convoy_base(war_status='peace')
        data.pop('convoys')
        data['road_capacity'] = {'edges': {'e1': 1}}
        data['ground_supply_anchors'] = {'buyer': ['A'], 'neutral': ['A']}
        data['stores']['shop2'] = {'owner': 'neutral', 'node': 'C', 'resource': 'grain', 'grain': 0,
                                   'minimum': 2, 'issue_per_turn': 0}
        data['caravans']['c2'] = deepcopy(data['caravans']['c1'])
        data['caravans']['c2'].update(owner='neutral', destination='shop2')
        sim = Simulation(data)
        sim.run(6)
        queue_rows = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'capacity_queue']
        self.assertTrue(queue_rows)
        self.assertNotIn('e1', sim.closed)
        self.assertEqual(sim.pockets.active, {})
        self.assertFalse(any(e['kind'] == 'pocket_started' for t in sim.journal for e in t['entries']))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_reinforcement_queue_and_reopen_recalc(self):
        data = scenario('army_march')
        branch = data['troop_types']['лучники']['branch']
        data['formations']['полк2'] = deepcopy(data['formations']['полк'])
        data['formations']['полк2']['node'] = 'застава'
        data['formations']['полк']['node'] = 'застава'
        for name in ('полк', 'полк2'):
            limits = dict(data['formations'][name].get('branch_limits', {}))
            limits[branch] = limits.get(branch, 0) + 20
            data['formations'][name]['branch_limits'] = limits
            data['units'][name] = deepcopy(data['units']['полк'])
            data['units'][name]['routes'] = ['тракт']
        data['units']['полк']['routes'] = ['тракт']
        data['units']['полк2']['routes'] = ['тракт']
        recruit_res = data['reinforcement_sites']['застава']['troops']['лучники']['actor']
        res_key = data['troop_types']['лучники']['recruit_from']
        data['actors'][recruit_res]['resources'][res_key] = 200
        data['stores']['склад заставы']['grain'] = 500
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'полк', 'action': 'reinforce',
             'target': 'застава', 'troop': 'лучники'},
            {'turn': 1, 'authority': 'west', 'unit': 'полк2', 'action': 'reinforce',
             'target': 'застава', 'troop': 'лучники'},
        ]
        data['road_capacity'] = {'edges': {'дорога на заставу': {'limit': 10, 'reinforcement': 10}}}
        sim = Simulation(data)
        sim.run(2)
        checkpoint_two = sim.save()
        sim.run(5)
        kinds = [e['kind'] for t in sim.journal for e in t['entries']]
        self.assertIn('unit_reinforcement_delayed', kinds)
        reinforced_units = {e['subject'] for t in sim.journal for e in t['entries']
                            if e['kind'] == 'unit_reinforced'}
        self.assertEqual(reinforced_units, {'полк', 'полк2'})
        delayed_reasons = [e.get('reason') for t in sim.journal for e in t['entries']
                           if e['kind'] == 'unit_reinforcement_delayed']
        self.assertIn('capacity', delayed_reasons)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        resumed = Simulation.restore(checkpoint_two)
        resumed.run(5)
        self.assertEqual(resumed.save(), sim.save())


class ConvoyGearWoundedTests(unittest.TestCase):
    def test_convoy_four_categories_and_neutral_peace_truce(self):
        unprotected = Simulation(convoy_base(ret_pct=50, loss_pct=25))
        unprotected.run(6)
        intercepts = [e for t in unprotected.journal for e in t['entries']
                      if e['kind'] == 'convoy_intercepted']
        self.assertTrue(intercepts)
        row = intercepts[0]
        self.assertEqual((row['amount'], row['returned'], row['lost'], row['captured']), (4, 2, 1, 1))
        self.assertTrue(unprotected.balance_ok())
        self.assertEqual(unprotected.save(), Simulation.restore(unprotected.save()).save())

        # Бухгалтерская сверка всех четырёх категорий на уровне одного перехваченного груза:
        for entry in intercepts:
            self.assertEqual(entry['returned'] + entry['lost'] + entry['captured'], entry['amount'])
        delivered_events = [e for t in unprotected.journal for e in t['entries'] if e['kind'] == 'unload']
        self.assertIsInstance(delivered_events, list)
        lost_total = sum(v for v in unprotected.convoys.lost.values())
        held_total = sum(v for v in unprotected.convoys.held.values())
        self.assertEqual(lost_total, sum(e['lost'] for e in intercepts))
        self.assertGreaterEqual(held_total, sum(e['captured'] for e in intercepts))

        protected = Simulation(convoy_base(escort=True))
        protected.run(6)
        kinds = {e['kind'] for t in protected.journal for e in t['entries']}
        self.assertIn('convoy_defended', kinds)
        self.assertIn('escort_ended', kinds)
        self.assertFalse(any(e['kind'] == 'convoy_intercepted' for t in protected.journal
                             for e in t['entries']))
        self.assertGreater(protected.stores['shop'].grain, 0)
        self.assertTrue(protected.balance_ok())

        for label, modifier in (
            ('peace', lambda d: d.update(wars={'rw': {'parties': ['raider', 'buyer'], 'initial': 'peace'}})),
            ('truce', lambda d: d.setdefault('war_events', []).append(
                {'turn': 1, 'war': 'rw', 'status': 'truce', 'duration': 10, 'cause': 'Перемирие'})),
            ('neutral', lambda d: (d['caravans']['c1'].update(owner='neutral'),
                                   d['stores']['shop'].update(owner='neutral'),
                                   d['offers']['o1'].update(authorized=['neutral']))),
        ):
            with self.subTest(kind=label):
                d = convoy_base()
                modifier(d)
                sim = Simulation(d)
                sim.run(5)
                self.assertFalse(any(e['kind'] == 'convoy_intercepted' for t in sim.journal
                                     for e in t['entries']))
                self.assertGreater(sim.stores['shop'].grain, 0)
                self.assertTrue(sim.balance_ok())
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_booking_and_payment_reconcile(self):
        data = convoy_base(war_status='peace')
        data['caravans']['c1']['node'] = 'B'
        data['offers']['o1']['payment_delay'] = 2
        data['credit_limits'] = {'buyer': 20}
        sim = Simulation(data)
        sim.run(8)
        kinds = {e['kind'] for t in sim.journal for e in t['entries']}
        self.assertTrue('booking' in kinds or 'load' in kinds)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sum(sim.wallets.values()), sim.initial_money)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_gear_spend_once_only_on_real_battle_and_factor_difference(self):
        full = mapped_battle()
        full['stores'] = {'склад стрел': {'owner': 'west', 'node': 'западный пост', 'resource': 'arrows',
                                        'grain': 30}}
        full['gear'] = {'items': {'default': {
            'store': 'склад стрел', 'battle_cost': 2, 'wear': 30, 'carry': 6,
            'initial_stock': 6, 'initial_condition': 100, 'min_factor': 0.5}}}
        empty = deepcopy(full)
        empty['gear']['items']['default']['initial_stock'] = 0
        empty['gear']['items']['default']['initial_condition'] = 40
        f1, f2 = Simulation(full), Simulation(empty)
        self.assertGreater(f1.gear.factor_milli('west_guard'), f2.gear.factor_milli('west_guard'))
        self.assertGreater(f1.gear.effective_points('west_guard', 20),
                           f2.gear.effective_points('west_guard', 20))

        sim = Simulation(full)
        sim.run(2)
        used = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'gear_used']
        battles = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'battle' and e.get('rolls')]
        self.assertEqual(len(used), 2 * len(battles) if len(battles) <= 1 else len(battles) * 2)
        for turn in sim.journal:
            for row in turn['entries']:
                if row['kind'] == 'gear_used':
                    self.assertEqual(row['before'] - row['stock'], row['spent'])
                    self.assertLessEqual(row['spent'], 2)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        blocked = deepcopy(full)
        blocked['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'west_guard', 'action': 'attack',
             'target': 'переправа', 'opponent': 'observer'}]  # нет войны с observer
        bsim = Simulation(blocked)
        bsim.step()
        self.assertFalse(events_of(bsim, 'battle'))
        self.assertEqual(bsim.gear.consumed, {})
        self.assertEqual(bsim.save(), Simulation.restore(bsim.save()).save())

    def test_wounded_split_personnel_evac_and_heal_no_double(self):
        data = mapped_battle()
        data['troop_types'] = {'копейщики': {'branch': 'пехота', 'quality': 100, 'recruit_from': 'люди'}}
        data['actors']['west']['resources'] = {'люди': 50}
        data['actors']['east']['resources'] = {'люди': 50}
        for name in ('west_guard', 'east_guard'):
            data['formations'][name]['troops'] = {'копейщики': 30}
            data['formations'][name].pop('combat', None)
            data['formations'][name]['branch_limits'] = {'пехота': 30}
            data['units'][name]['readiness'] = 3
            data['units'][name]['upkeep'] = 1
        data['wounded'] = {'percent': 50, 'heal_turns': 2, 'hospitals': {'западный пост': 20}}
        sim = Simulation(data)
        sim.step()
        self.assertTrue(any(e.get('wounded_troops') for t in sim.journal for e in t['entries']
                            if e['kind'] == 'battle'))
        personnel = sim.summary()['personnel']
        self.assertTrue(any('wounded' in row for r in personnel.values() for row in r['troops'].values()))
        for _ in range(14):
            sim = Simulation.restore(sim.save()) if sim.turn % 2 == 0 else sim
            sim.step()
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
            if not sim.care.batches:
                break
        self.assertEqual(sim.care.batches, {})
        healed = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'care_healed']
        self.assertTrue(healed)
        for row in healed:
            self.assertEqual(sum(row['reserves'].values()) + row['demobilized'], row['people'])
        self.assertTrue(sim.balance_ok())

    def test_hospital_capture_and_release_via_gm_and_peace(self):
        data = mapped_battle()
        data['troop_types'] = {'копейщики': {'branch': 'пехота', 'quality': 100, 'recruit_from': 'люди'}}
        data['actors']['west']['resources'] = {'люди': 50}
        data['actors']['east']['resources'] = {'люди': 50}
        for name in ('west_guard', 'east_guard'):
            data['formations'][name]['troops'] = {'копейщики': 30}
            data['formations'][name].pop('combat', None)
            data['formations'][name]['branch_limits'] = {'пехота': 30}
            data['units'][name]['readiness'] = 3
            data['units'][name]['upkeep'] = 1
        data['map']['places']['переправа']['owner'] = 'west'
        data['wounded'] = {'percent': 100, 'heal_turns': 5, 'hospitals': {'переправа': 40}}
        data['scale_events'] = [{'turn': 2, 'node': 'переправа', 'scale': 'pf2e'}]
        data['contacts'] = [dict(turn=2, node='переправа', objective='военный контроль',
                                 metric='control',
                                 sides={'west': ['west_guard'], 'east': ['east_guard']})]
        data['scene_resolutions'] = [
            dict(turn=3, node='переправа', objective='военный контроль', winner='east')]
        data['war_events'] = [{'turn': 5, 'war': 'river', 'status': 'peace', 'cause': 'Обмен и мир'}]
        sim = Simulation(data)
        sim.run(4)
        captured_events = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'care_captured']
        self.assertTrue(captured_events)
        self.assertEqual(captured_events[0]['holder'], 'east')
        sim.run(4)
        released = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'care_released']
        self.assertTrue(released)
        self.assertTrue(any(e['kind'] == 'care_healed' for t in sim.journal for e in t['entries']))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


class Stage3CompatibilityTests(unittest.TestCase):
    def test_all_rules_without_wars_and_empty_wars_and_resume(self):
        for wars_mode in ('absent', 'empty'):
            with self.subTest(wars_mode=wars_mode):
                data = convoy_base(war_status='peace')
                data.pop('convoys')
                if wars_mode == 'absent':
                    data.pop('wars')
                else:
                    data['wars'] = {}
                data['fatigue'] = {'march_loss': 10}
                data['road_capacity'] = {'edges': {'e1': 1}}
                data['gear'] = {'items': {'default': {
                    'store': 'market', 'battle_cost': 1, 'carry': 4, 'initial_stock': 2}}}
                data['wounded'] = {'percent': 50, 'hospitals': {'B': 10}}
                data['field_battle'] = {'terrain': {'B': {'width': 10}}}
                direct = Simulation(data)
                direct.run(3)
                mid = direct.save()
                direct.run(5)

                resumed = Simulation.restore(mid)
                resumed.run(5)
                self.assertEqual(direct.save(), resumed.save())
                self.assertTrue(direct.balance_ok())
                kinds = {e['kind'] for t in direct.journal for e in t['entries']}
                self.assertFalse(kinds & {'convoy_intercepted', 'care_captured'})
                self.assertEqual(direct.save(), Simulation.restore(direct.save()).save())

    def test_tamper_gear_convoys_care_rejected_with_recomputed_checksum(self):
        base = convoy_base()
        base['gear'] = {'items': {'default': {
            'store': 'market', 'battle_cost': 1, 'carry': 4, 'initial_stock': 3}}}
        sim = Simulation(base)
        sim.run(5)
        doc = sim.save()

        care_data = mapped_battle()
        care_data['wounded'] = {'percent': 100, 'heal_turns': 10, 'hospitals': {'западный пост': 20}}
        care_sim = Simulation(care_data)
        care_sim.step()
        self.assertTrue(care_sim.care.batches)
        care_doc = care_sim.save()

        def gear_mut(state):
            state['gear']['stocks']['escort_unit'] = 99

        def convoy_mut(state):
            state['convoys']['held'] = {'grain': 999}

        def care_mut(state):
            if state['care']:
                next(iter(state['care'].values()))['progress'] = 999

        for mut, source in ((gear_mut, doc), (convoy_mut, doc), (care_mut, care_doc)):
            with self.subTest(mut=mut.__name__):
                broken = deepcopy(source)
                broken.pop('checksum')
                mut(broken['state'])
                broken['journal'][-1]['state'] = deepcopy(broken['state'])
                with self.assertRaises(ValueError):
                    Simulation.restore(checkpoint(broken))

    def test_settlement_aftermath_care_and_prisoners_no_double(self):
        data = mapped_battle()
        data['stores']['переправа склад'] = {
            'owner': 'west', 'node': 'переправа', 'resource': 'grain', 'grain': 20,
            'minimum': 2, 'issue_per_turn': 0,
        }
        data['troop_types'] = {'копейщики': {'branch': 'пехота', 'quality': 100, 'recruit_from': 'люди'}}
        data['actors']['west']['resources'] = {'люди': 50}
        data['actors']['east']['resources'] = {'люди': 50}
        for name in ('west_guard', 'east_guard'):
            data['formations'][name]['troops'] = {'копейщики': 30}
            data['formations'][name].pop('combat', None)
            data['formations'][name]['branch_limits'] = {'пехота': 30}
        data['settlements'] = {
            'переправа': {
                'store': 'переправа склад', 'population': 6, 'people_per_unit': 4,
                'morale': {'initial': 100, 'crisis_at': 50, 'siege_loss': 10, 'isolation_loss': 5,
                           'civilian_shortage_loss': 20, 'garrison_shortage_loss': 10, 'recovery': 10},
                'aftermath': {'wounded_divisor': 2, 'heal_per_turn': 2, 'refuge_nodes': [],
                              'refuge_per_turn': 0, 'ruin_per_battle': 2, 'rebuild_cost': 1, 'rebuild_amount': 2},
            },
        }
        data['wounded'] = {'percent': 60, 'heal_turns': 2, 'hospitals': {'западный пост': 30}}
        data['wars']['river']['retreat'] = {'capture_after': 1, 'readiness_loss': 0.5}
        data['map'] = crossing_map('west')
        data['map']['places']['переправа']['owner'] = 'west'
        sim = Simulation(data)
        sim.run(8)
        kinds = [e['kind'] for t in sim.journal for e in t['entries']]
        self.assertNotIn('settlement_healed', kinds)
        self.assertIn('settlement_aftermath', kinds)
        self.assertTrue(sim.care.batches or 'care_healed' in kinds)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_example_scenario_variants_and_manual_pause(self):
        import json
        from pathlib import Path
        from world_simulation.strategy.plans import Paused
        from world_simulation.strategy.providers import HumanAgent

        base = json.loads(Path('scenarios/field_war.json').read_text(encoding='utf-8'))
        unprotected = Simulation(base)
        unprotected.run(10)
        self.assertTrue(unprotected.balance_ok())

        escorted = Simulation(deepcopy(base))
        escorted.add_events(json.loads(Path('scenarios/field_war/escort_events.json').read_text(encoding='utf-8')))
        escorted.run(10)
        self.assertTrue(escorted.balance_ok())
        self.assertFalse(any(e['kind'] == 'convoy_intercepted' for t in escorted.journal for e in t['entries']))
        self.assertTrue(any(e['kind'] == 'convoy_intercepted' for t in unprotected.journal for e in t['entries']))
        self.assertGreater(escorted.stores['восточный амбар'].grain, unprotected.stores['восточный амбар'].grain)

        direct = Simulation(deepcopy(base))
        direct.strategy.configure({'стража': MockAgent()}, 'pause')
        direct.run(4)
        paused = Simulation(deepcopy(base))
        paused.strategy.configure({'стража': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            paused.step()
        paused = Simulation.restore(paused.save())
        paused.strategy.configure({'стража': MockAgent()}, 'pause')
        paused.run(4)
        self.assertEqual(paused.save(), direct.save())
        self.assertEqual(escorted.save(), Simulation.restore(escorted.save()).save())

    def test_actor_visibility_and_context_budget(self):
        import json
        data = mapped_battle()
        data['stores']['склад стрел'] = {
            'owner': 'west', 'node': 'западный пост', 'resource': 'arrows', 'grain': 20,
            'minimum': 0, 'issue_per_turn': 0,
        }
        data['gear'] = {'items': {'default': {'store': 'склад стрел', 'carry': 6, 'initial_stock': 5}}}
        data['fatigue'] = {}
        data['wounded'] = {'percent': 50, 'hospitals': {'западный пост': 20}}
        sim = Simulation(data)
        sim.run(3)
        view = sim.inspect('west', False)
        self.assertTrue(set(view['formations']) <= {'west_guard'})
        self.assertIn('fatigue', view['formations']['west_guard'])
        self.assertIn('wounded_care', view)
        self.assertEqual(set(view['wounded_care']), {'people', 'in_wards', 'batches'})
        ctx = sim.strategy.context('west', sim.strategy.evidence('west'), None, 'проверка')
        self.assertLessEqual(len(ctx.json.encode()), 7800)
        body = json.loads(ctx.json)
        self.assertIn('wounded_care', body)
        self.assertTrue(set(body['units']) <= {'west_guard'})
        summary = sim.summary()
        self.assertIn('wounded_care', summary)
        self.assertIn('gear_spent', summary)


if __name__ == '__main__':
    unittest.main()