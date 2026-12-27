import copy
import dataclasses
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import scenario
from world_simulation.actors.choices import Choice
from world_simulation.core.model import combat_value
from world_simulation.core.simulation import Simulation
from world_simulation.strategy.providers import MockAgent


ROOT = Path(__file__).resolve().parents[1]


def load_core():
    return scenario('universal_core')


def accept_contract(sim, offer_turn=1, accept_turn=2):
    offer = next(a for a in sim.council.actions['east'] if a.kind == 'offer_service')
    accept = next(a for a in sim.council.actions['west'] if a.kind == 'accept_service')
    while sim.turn < offer_turn:
        sim.step()
    assert sim.council.execute('east', Choice('offer_service', 'тест', action=offer))
    while sim.turn < accept_turn:
        sim.step()
    assert sim.council.execute('west', Choice('accept_service', 'тест', action=accept))


class UniversalResourcesTest(unittest.TestCase):
    def test_generic_sources_and_non_crystal_mines(self):
        sim = Simulation(load_core())
        self.assertIsNotNone(sim.resources)
        self.assertIn('узел заряда', sim.resources.sources)
        sim.run(6)
        self.assertTrue(sim.balance_ok())
        self.assertTrue(sim.resources.balance_ok())
        self.assertGreater(sim.stores['железный склад'].grain, 12)
        extractions = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'extraction']
        self.assertTrue(all(e['resource'] == 'руда' for e in extractions))
        self.assertTrue(any(e['kind'] == 'source_spent' for t in sim.journal for e in t['entries']))

    def test_legacy_mine_resource_rule_preserved_without_opt_in(self):
        data = load_core()
        data.pop('extractable_resources')
        with self.assertRaises(ValueError):
            Simulation(data)

    def test_scifi_era_source_cost_and_inspect_visibility(self):
        data = load_core()
        data['resource_sources'] = {
            'реактор флота': {
                'node': 'западный стан', 'owner': 'west', 'capacity': 9, 'available': 5,
                'recovery': 2, 'resource': 'плазма',
            }
        }
        data.pop('effects')
        data.pop('effect_events')
        for actor in data['actors'].values():
            actor['actions'] = [a for a in actor['actions'] if a['kind'] != 'effect']
        data['effects'] = {
            'импульсная торпеда': {
                'actors': ['west'], 'target': 'unit', 'hostile_only': True, 'cooldown': 2,
                'cost': {'металл': 2}, 'source_cost': {'реактор флота': 2},
                'primitives': [{'op': 'unit_readiness', 'delta': -1.2}],
            }
        }
        data['actors']['west']['actions'].append({
            'id': 'пустить торпеду', 'kind': 'effect', 'resource': 'импульсная торпеда',
            'amount': 1, 'cost': {'металл': 2}, 'target': 'east_guard', 'source_cost': {'реактор флота': 2},
        })
        sim = Simulation(data)
        sim.step()
        action = next(a for a in sim.council.actions['west'] if a.id == 'пустить торпеду')
        before_pool = dict(sim.council.resources['west'])
        before_readiness = sim.units.units['east_guard'].readiness
        self.assertTrue(sim.council.execute('west', Choice('effect', 'тест', action=action)))
        self.assertEqual(sim.council.resources['west']['металл'], before_pool['металл'] - 2)
        self.assertEqual(sim.resources.sources['реактор флота'].available, 5)
        after_first = sim.units.units['east_guard'].readiness
        self.assertEqual(after_first, combat_value(max(0, round(before_readiness * 10) - 12)))
        self.assertFalse(sim.council.execute('west', Choice('effect', 'тест', action=action)))
        self.assertEqual(sim.council.resources['west']['металл'], before_pool['металл'] - 2)
        self.assertEqual(sim.units.units['east_guard'].readiness, after_first)
        self.assertTrue(sim.balance_ok())
        west_view = sim.inspect('west', False)
        east_view = sim.inspect('east', False)
        ctx_west = json.loads(sim.strategy.briefing.context('west', [], None, 'тест').json)
        ctx_east = json.loads(sim.strategy.briefing.context('east', [], None, 'тест').json)
        self.assertIn('импульсная торпеда', ctx_west.get('effects', {}))
        self.assertNotIn('импульсная торпеда', ctx_east.get('effects', {}))
        self.assertIsInstance(west_view, dict)
        self.assertIsInstance(east_view, dict)

    def test_mobilization_pool_cannot_be_spent_as_abstract_cost(self):
        data = scenario('human_factor')
        data['effects'] = {
            'плохой': {'target': None, 'cost': {'люди': 1}, 'primitives': [{'op': 'open_edge', 'edge': next(iter(data['edges']))}]}
        }
        with self.assertRaisesRegex(ValueError, 'ресурс набора'):
            Simulation(data)


class MobilityProfilesTest(unittest.TestCase):
    def test_assault_and_garrison_flags_are_independent(self):
        sim = Simulation(load_core())
        self.assertTrue(sim.mobility.can_assault('west_forward'))
        self.assertFalse(sim.mobility.ground_capable('west_forward'))
        self.assertTrue(sim.mobility.ground_capable('west_reserve'))
        self.assertTrue(sim.units.battles.ready('west_forward'))

        data = load_core()
        data['movement_domains']['profiles']['транспортный корпус'] = {
            'locomotion': 'ground', 'assault': False, 'garrison': False, 'march': False,
        }
        data['movement_domains']['units']['west_forward'] = 'транспортный корпус'
        carrier_sim = Simulation(data)
        self.assertFalse(carrier_sim.units.battles.ready('west_forward'))
        self.assertFalse(carrier_sim.mobility.ground_capable('west_forward'))
        from world_simulation.forces.records import UnitOrder
        self.assertFalse(carrier_sim.units.issue(
            'west_forward', UnitOrder(1, 'west', 'west_forward', 'attack', 'перевал', opponent='east'),
            carrier_sim.note))

    def test_flight_locomotion_assault_can_attack_node(self):
        data = load_core()
        data.pop('scale_events')
        sim = Simulation(data)
        unit = sim.units.units['west_forward']
        form = sim.units.forms['west_forward']
        sim.units.forms['west_forward'] = dataclasses.replace(form, node='передний пост')
        unit.target = None
        order = sim.units.orders[0] if sim.units.orders else None
        from world_simulation.forces.records import UnitOrder
        issued = sim.units.issue('west_forward', UnitOrder(sim.turn + 1, 'west', 'west_forward', 'attack',
                                                           'перевал', opponent='east'), sim.note)
        self.assertTrue(issued)
        sim.run(3)
        self.assertTrue(sim.balance_ok())

    def test_invalid_profile_combinations_rejected(self):
        data = load_core()
        data['movement_domains']['profiles']['плохой'] = {
            'locomotion': 'flight', 'march': True,
        }
        with self.assertRaisesRegex(ValueError, 'марш'):
            Simulation(data)
        data2 = load_core()
        data2['movement_domains']['units']['нет_такого'] = 'тяжёлая линия'
        with self.assertRaises(ValueError):
            Simulation(data2)


class UniversalEffectsTest(unittest.TestCase):
    def test_cooldown_hostile_target_and_balance(self):
        data = load_core()
        data['effect_events'].append({'turn': 3, 'effect': 'импульс', 'actor': 'west', 'target': 'east_guard'})
        data['effect_events'].append({'turn': 3, 'effect': 'импульс', 'actor': 'west', 'target': 'west_forward'})
        sim = Simulation(data)
        sim.run(4)
        impulse_applied = [e for t in sim.journal for e in t['entries']
                           if e['kind'] == 'effect_applied' and e['effect'] == 'импульс']
        self.assertEqual(len(impulse_applied), 1)
        blocked = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'effect_blocked']
        self.assertTrue(blocked)
        self.assertEqual(sim.units.units['west_forward'].readiness, sim.units.forms['west_forward'].combat)
        self.assertEqual(sim.council.resources['west']['металл'], 12 - 2 - 1)
        sim.run(2)
        self.assertTrue(sim.balance_ok())

    def test_store_loss_without_resource_module_and_restore_tamper(self):
        data = {
            'version': 2, 'start': '0100-01-01',
            'nodes': ['a', 'b'], 'wallets': {'w': 0},
            'edges': {'ab': {'nodes': ['a', 'b'], 'cost': 1}},
            'routes': {'r': {'edges': ['ab'], 'authority': 'w'}},
            'stores': {'склад': {'owner': 'w', 'node': 'a', 'grain': 10, 'resource': 'камень'}},
            'offers': {}, 'caravans': {},
            'effects': {
                'обвал': {
                    'target': 'edge',
                    'primitives': [{'op': 'store_loss', 'store': 'склад', 'amount': 4},
                                   {'op': 'close_edge', 'edge': 'ab', 'duration': 2},
                                   {'op': 'open_edge', 'edge': 'ab'}],
                }
            },
            'effect_events': [
                {'turn': 1, 'effect': 'обвал', 'actor': 'w', 'target': 'ab'},
                {'turn': 1, 'effect': 'обвал', 'actor': 'w', 'target': 'ab'},
            ],
        }
        # Два одинаковых события в один ход запрещены валидацией уникальности — оставим одно.
        data['effect_events'] = data['effect_events'][:1]
        sim = Simulation(data)
        sim.run(2)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.stores['склад'].grain, 6)
        self.assertEqual(sim.inventory.extra_destroyed, {'камень': 4})
        doc = json.loads(json.dumps(sim.save()))
        self.assertEqual(Simulation.restore(doc).save(), doc)
        bad = copy.deepcopy(doc)
        bad['state']['effects']['effect_closures']['ab'] = 99
        bad['state']['closed_edges'] = ['ab']
        from world_simulation.core.persistence import checkpoint
        bad = checkpoint(bad)
        with self.assertRaises(ValueError):
            Simulation.restore(bad)

    def test_two_era_effect_schemas_produce_same_rule_structure(self):
        base = load_core()
        outcomes = []
        for label, delta in (('огненный шар', -0.5), ('орбитальный луч', -2.0)):
            data = copy.deepcopy(base)
            data.pop('effect_events')
            for actor in data['actors'].values():
                actor['actions'] = [a for a in actor['actions'] if a['kind'] != 'effect']
            data['effects'] = {
                label: {
                    'target': 'unit', 'hostile_only': True,
                    'primitives': [{'op': 'unit_readiness', 'delta': delta}],
                }
            }
            data['effect_events'] = [{'turn': 1, 'effect': label, 'actor': 'west', 'target': 'east_guard'}]
            sim = Simulation(data)
            sim.run(2)
            self.assertTrue(sim.balance_ok())
            outcomes.append(round(sim.units.units['east_guard'].readiness, 2))
        self.assertNotEqual(outcomes[0], outcomes[1])

    def test_commander_change_and_split_compatibility_with_relocate(self):
        data = load_core()
        data['effects']['отвод'] = {
                'target': 'unit',
                'primitives': [{'op': 'unit_relocate', 'to': 'западный стан'}],
            }
        data['effect_events'] = [{'turn': 2, 'effect': 'отвод', 'actor': 'west', 'target': 'west_forward'}]
        data.setdefault('unit_orders', []).append({
            'turn': 1, 'authority': 'west', 'unit': 'west_reserve', 'action': 'split', 'target': 'отделение резерва',
            'share': {'control': 1, 'reserve': 8, 'capacity': 8, 'readiness': 1, 'upkeep': 1, 'combat': 1.0},
        })
        sim = Simulation(data)
        sim.run(4)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_cli_run_resume_replay_with_campaign_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / 'full.json'
            part = Path(tmp) / 'part.json'
            cont = Path(tmp) / 'cont.json'
            rep = Path(tmp) / 'rep.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', 'turns.py', *map(str, args)],
                                      cwd=ROOT, capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return proc.stdout

            profile = ROOT / 'profiles' / 'human_factor_campaign.json'
            cli('run', 'scenarios/universal_core.json', '--turns', '8', '--strategy', profile, '--save', full)
            cli('run', 'scenarios/universal_core.json', '--turns', '3', '--strategy', profile, '--save', part)
            cli('resume', part, '--turns', '5', '--strategy', profile, '--save', cont)
            self.assertEqual(full.read_bytes(), cont.read_bytes())
            cli('resume', part, '--turns', '5', '--replay', full, '--save', rep)
            self.assertEqual(full.read_bytes(), rep.read_bytes())

    def test_universal_core_mock_profile_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / 'full.json'
            part = Path(tmp) / 'part.json'
            cont = Path(tmp) / 'cont.json'
            rep = Path(tmp) / 'rep.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', 'turns.py', *map(str, args)],
                                      cwd=ROOT, capture_output=True, text=True, timeout=60)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return proc.stdout

            profile = ROOT / 'profiles' / 'universal_core_mock.json'
            cli('run', 'scenarios/universal_core.json', '--turns', '8', '--strategy', profile, '--save', full)
            cli('run', 'scenarios/universal_core.json', '--turns', '4', '--strategy', profile, '--save', part)
            cli('resume', part, '--turns', '4', '--strategy', profile, '--save', cont)
            self.assertEqual(full.read_bytes(), cont.read_bytes())
            cli('resume', part, '--turns', '4', '--replay', full, '--save', rep)
            self.assertEqual(full.read_bytes(), rep.read_bytes())
            doc = json.loads(full.read_text(encoding='utf-8'))
            kinds = {}
            for record in doc['journal']:
                for entry in record['entries']:
                    kinds[entry['kind']] = kinds.get(entry['kind'], 0) + 1
            for kind in ('effect_applied', 'effect_blocked', 'source_spent', 'political_service', 'political_tribute'):
                self.assertGreater(kinds.get(kind, 0), 0, kind)

    def test_mock_agent_action_step_executes_effect_and_pause_submit(self):
        data = load_core()
        data.pop('effect_events')
        sim = Simulation(data)
        sim.strategy.enabled = True
        agent = MockAgent({'west': {
            '1': {'steps': [{'id': 's1', 'op': 'action', 'args': {'action': 'импульс по страже'}, 'after': [], 'earliest': 1}]}
        }})
        sim.strategy.agents = {'west': agent}
        sim.strategy.actors = {'west'}
        sim.strategy.fallback = 'wait'
        sim.run(2)
        applied = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'effect_applied']
        self.assertEqual(len(applied), 1)

        sim2 = Simulation(data)
        sim2.strategy.enabled = True
        sim2.strategy.agents = {}
        sim2.strategy.actors = {'west'}
        sim2.strategy.fallback = 'pause'
        from world_simulation.strategy.plans import Paused, decision_template
        with self.assertRaises(Paused):
            sim2.run(1)
        self.assertTrue(sim2.strategy.paused)
        saved = sim2.save()
        restored = Simulation.restore(saved)
        self.assertTrue(restored.strategy.paused)
        item = decision_template('west', restored.turn, restored.strategy.waiting[2])
        item.update(reason='ручной выбор', objective='ждать', review_turn=restored.turn + 1,
                    steps=[{'id': 'w', 'op': 'wait', 'args': {}, 'after': [], 'earliest': restored.turn}])
        restored.strategy.submit(item)
        restored.run(1)
        sim3 = Simulation(data)
        sim3.strategy.enabled = True
        sim3.strategy.agents = {}
        sim3.strategy.actors = {'west'}
        sim3.strategy.fallback = 'pause'
        try:
            sim3.run(1)
        except Paused:
            pass
        sim3.strategy.submit(item)
        sim3.run(1)
        self.assertEqual(restored.save(), sim3.save())


class MobileEntitiesAndKitsTest(unittest.TestCase):
    def _domain_scenario(self, kind, behavior, extra=None):
        data = {
            'version': 2, 'start': '0100-01-01',
            'nodes': ['центр', 'сосед', 'дальний'],
            'edges': {
                'e1': {'nodes': ['центр', 'сосед'], 'cost': 1},
                'e2': {'nodes': ['сосед', 'дальний'], 'cost': 1},
            },
            'routes': {'r': {'edges': ['e1', 'e2'], 'authority': 'polity'}},
            'wallets': {'polity': 0, 'cell': 0},
            'stores': {'amb': {'owner': 'polity', 'node': 'сосед', 'grain': 5, 'resource': 'еда'}},
            'offers': {}, 'caravans': {},
            'actors': {
                'polity': {'provenance': 'example', 'resources': {'здоровье': 20}, 'goals': [], 'actions': []},
                'cell': {'provenance': 'example', 'resources': {}, 'goals': [], 'actions': []},
            },
            'resource_sources': {
                'узел питания': {'node': 'сосед', 'owner': 'polity', 'capacity': 5, 'available': 4, 'recovery': 0}
            },
            'crises': {
                'неблагоприятие': {
                    'subject': 'polity', 'node': 'центр', 'source': 'сценарий', 'mode': 'prepared',
                    'earliest': 1, 'interval': 1, 'effects': {}, 'witnesses': {'polity': 1},
                    'domain': {
                        'kind': kind, 'avatar': 'cell', 'origin': 's0', 'flight': False,
                        'behavior': behavior,
                        'sites': {
                            's0': {'node': 'центр', 'label': 'Центр', 'witness': 'polity', 'loss': 'здоровье'},
                            's1': {'node': 'сосед', 'label': 'Сосед', 'witness': 'polity', 'loss': 'здоровье',
                                   'source': 'узел питания'},
                            's2': {'node': 'дальний', 'label': 'Дальний', 'witness': 'polity', 'loss': 'здоровье',
                                   'road_blockade': True},
                        },
                    },
                }
            },
            'crisis_orders': [{'turn': 1, 'crisis': 'неблагоприятие', 'decision': 'activate'}],
        }
        if extra:
            data.update(extra)
        return data

    def test_custom_domain_kind_spreads_and_drains_source(self):
        behavior = {
            'spread': True, 'contained_start': False, 'track_location': True,
            'affected_mode': 'covered', 'report_kind': 'swarm_report', 'drain_sources': True,
        }
        sim = Simulation(self._domain_scenario('рой микромашин', behavior))
        sim.run(3)
        self.assertTrue(sim.balance_ok())
        domain = next(iter(sim.world.domains.values()))
        self.assertIn('s1', domain.covered)
        self.assertTrue(sim.world.domains['неблагоприятие'].world.fronts['неблагоприятие'].location in ('сосед', 'центр'))
        self.assertTrue(any(e['kind'] == 'swarm_report' for t in sim.journal for e in t['entries']))
        self.assertTrue(any(e['kind'] == 'crisis_effect' and e.get('source') == 'узел питания'
                            for t in sim.journal for e in t['entries']))
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_two_primary_domains_rejected_and_legacy_shim_import(self):
        from world_simulation.world.darkness import MobileDomain as LegacyImport
        from world_simulation.world.mobile_domain import MobileDomain as NewImport
        self.assertIs(LegacyImport, NewImport)
        data = self._domain_scenario('тип а', {'primary': True}, extra=None)
        second = copy.deepcopy(data['crises']['неблагоприятие'])
        second['domain']['avatar'] = 'polity'
        data['crises']['второе'] = second
        data['crises']['второе']['domain']['behavior']['primary'] = True
        with self.assertRaises(ValueError):
            Simulation(data)

    def test_custom_kit_resource_issuance_balance_and_restore(self):
        data = {
            'version': 2, 'start': '0100-01-01',
            'nodes': ['штаб'], 'edges': {}, 'routes': {}, 'wallets': {'org': 0},
            'stores': {'арсенал': {'owner': 'org', 'node': 'штаб', 'grain': 4, 'resource': 'заряд ядра'}},
            'offers': {}, 'caravans': {},
            'actors': {'org': {'provenance': 'example', 'resources': {'ресурс': 5}, 'goals': [], 'actions': []}},
            'personalities': {
                'org': {'source': 'сценарий', 'node': 'штаб', 'capabilities': ['разряд'],
                        'disabled': [], 'condition': 'ready'}
            },
            'elite_kits': {
                'комплект_а': {'owner': 'org', 'source': 'сценарий', 'mandate': 'допуск', 'carrier': 'org',
                               'resource': 'заряд ядра', 'scene': 'учения'}
            },
            'crises': {
                'учения': {'subject': 'org', 'node': 'штаб', 'source': 'сценарий', 'mode': 'prepared',
                           'earliest': 1, 'interval': 2, 'effects': {}, 'witnesses': {}, 'scene': 'полигон'}
            },
            'crisis_orders': [{'turn': 1, 'crisis': 'учения', 'decision': 'activate'}],
            'kit_orders': [{'turn': 1, 'kit': 'комплект_а', 'authority': 'org', 'carrier': 'org',
                            'warehouse': 'арсенал', 'crisis': 'учения', 'action': 'issue'}],
        }
        sim = Simulation(data)
        sim.run(2)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.stores['арсенал'].grain, 3)
        self.assertIn('комплект_а', sim.world.allocations)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())


class AllegianceContractsTest(unittest.TestCase):
    def test_cross_region_tribute_command_and_restore(self):
        sim = Simulation(load_core())
        accept_contract(sim, 1, 2)
        m_east_before = sim.council.resources['east']['металл']
        m_west_before = sim.council.resources['west']['металл']
        sim.step()
        sim.step()
        tributes = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'political_tribute']
        self.assertGreaterEqual(len(tributes), 2)
        self.assertTrue(all(e['amount'] == 1 for e in tributes))
        self.assertEqual(sim.council.resources['east']['металл'] - m_east_before, 2)
        self.assertEqual(sim.council.resources['west']['металл'] - m_west_before, -2)
        self.assertIsNotNone(sim.allegiances.feudal.active_service('west_reserve'))
        self.assertTrue(sim.balance_ok())
        doc = sim.save()
        self.assertEqual(Simulation.restore(doc).save(), doc)
        tampered = copy.deepcopy(doc)
        for rec in tampered['journal']:
            for e in rec['entries']:
                if e['kind'] == 'political_tribute':
                    e['amount'] = 99
                    break
            else:
                continue
            break
        from world_simulation.core.persistence import checkpoint
        tampered = checkpoint(tampered)
        with self.assertRaises(ValueError):
            Simulation.restore(tampered)

    def test_custom_exit_penalty_and_channel_and_tribute_shortfall(self):
        data = load_core()
        data['allegiance_contracts']['протекторат']['exit_channel'] = 'military'
        data['allegiance_contracts']['протекторат']['exit_penalty'] = 7
        data['allegiance_contracts']['протекторат']['tribute'] = {'металл': 5}
        data['actors']['west']['resources']['металл'] = 1
        data.pop('effect_events')
        sim = Simulation(data)
        sim.council.relations['east'].setdefault('west', {})['military'] = 20
        accept_contract(sim, 1, 2)
        sim.step()
        tributes = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'political_tribute']
        self.assertTrue(tributes and all(e['amount'] == 1 for e in tributes))
        self.assertEqual(sum(e['amount'] for e in tributes), 1)
        self.assertEqual(sim.council.resources['west']['металл'], 0)
        end_action = type('A', (), {'kind': 'end_service', 'resource': 'протекторат', 'target': None})()
        self.assertTrue(sim.allegiances.feudal.apply('west', end_action))
        self.assertEqual(sim.council.relations['east']['west']['military'], 20 - 7)
        self.assertTrue(sim.balance_ok())

    def test_legacy_service_outside_region_still_rejected(self):
        data = load_core()
        row = data.pop('allegiance_contracts')['протекторат']
        row.pop('cross_region')
        row.pop('tribute')
        row.pop('exit_penalty')
        data['service_terms'] = {'обычная служба': row}
        with self.assertRaises(ValueError):
            Simulation(data)


class TacticalProfileAndBoundaryTest(unittest.TestCase):
    def test_custom_tactical_profile_pauses_and_gm_requests_and_resume(self):
        sim = Simulation(load_core())
        sim.run(4)
        self.assertTrue(sim.scales.is_tactical('перевал'))
        gm = sim.summary()['gm_requests']
        self.assertTrue(any(row.get('scale') == 'duel' and row.get('node') == 'перевал' for row in gm))
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
        mid = sim.save()
        sim.run(3)
        resumed = Simulation.restore(mid)
        resumed.run(3)
        self.assertFalse(resumed.scales.is_tactical('перевал'))
        self.assertEqual(resumed.save(), sim.save())

    def test_allowed_scales_and_unknown_scale_validation(self):
        data = load_core()
        data['allowed_scales'] = ['ocean_grid']
        data['scale_events'].append({'turn': 2, 'node': 'обход', 'scale': 'ocean_grid'})
        sim = Simulation(data)
        sim.run(2)
        self.assertEqual(sim.scales.focus['обход'], 'ocean_grid')
        self.assertFalse(sim.scales.is_tactical('обход'))
        bad = load_core()
        bad['scale_events'] = [{'turn': 1, 'node': 'обход', 'scale': 'нет_такого'}]
        with self.assertRaises(ValueError):
            Simulation(bad)

    def test_no_setting_literals_outside_compat_module(self):
        tokens = [
            "'mana'", '"mana"', "'mana_sources'", '"mana_sources"', "'mana_spent'", '"mana_spent"',
            "'mana_loss'", '"mana_loss"', "'crystal'", '"crystal"', "'dead_crystal'", "'singularity'",
            "'darkness'", "'roaming'", "'pf2e'", '"pf2e"', 'CRYSTALS', "'Rome'", "'legion'",
        ]
        hits = []
        for path in (ROOT / 'world_simulation').rglob('*.py'):
            if path.name == 'compat.py':
                continue
            text = path.read_text(encoding='utf-8')
            for number, line in enumerate(text.splitlines(), 1):
                if any(token in line for token in tokens):
                    hits.append(f'{path.relative_to(ROOT)}:{number}: {line.strip()}')
        self.assertEqual(hits, [])

    def test_old_scenarios_and_saves_still_work(self):
        for name in ('crystals_and_mana', 'river_crossing', 'human_factor', 'long_war_campaign'):
            data = scenario(name)
            direct = Simulation(copy.deepcopy(data))
            direct.run(5)
            self.assertTrue(direct.balance_ok())
            restored = Simulation.restore(json.loads(json.dumps(direct.save())))
            self.assertEqual(restored.save(), direct.save())


class EraIndependenceTest(unittest.TestCase):
    def test_same_numbers_different_era_vocabulary_give_identical_outcomes(self):
        base = load_core()
        base['crises'] = {
            'сущность': {
                'subject': 'west', 'node': 'обход', 'source': 'тест', 'mode': 'prepared',
                'earliest': 1, 'interval': 1, 'effects': {}, 'witnesses': {'west': 1},
                'domain': {
                    'kind': 'сущность_а', 'avatar': 'east', 'origin': 'd0', 'flight': False,
                    'behavior': {'spread': True, 'contained_start': False, 'track_location': True,
                                 'affected_mode': 'covered', 'report_kind': 'domain_report'},
                    'sites': {
                        'd0': {'node': 'обход', 'label': 'D0', 'witness': 'west', 'loss': 'металл'},
                        'd1': {'node': 'перевал', 'label': 'D1', 'witness': 'west', 'loss': 'металл'},
                    },
                },
            }
        }
        base['crisis_orders'] = [{'turn': 1, 'crisis': 'сущность', 'decision': 'activate'}]
        mapping = {
            'сущность_а': 'колония_а',
            'сущность': 'феномен_б',
            'узел заряда': 'реактор Г-7',
            'заряд': 'плазменный заряд',
            'руда': 'титановая руда',
            'железный склад': 'лунный склад',
            'шахта руды': 'карьер-9',
            'импульс': 'лучевой удар',
            'плотина': 'грави-блокада',
            'перенос': 'субпространственный скачок',
            'планерный штурм': 'десантный глайдер',
            'тяжёлая линия': 'шагающий бронекорпус',
            'duel': 'boarding',
            'протекторат': 'корпоративная концессия',
            'обход': 'сектор Н-4',
            'металл': 'сплав В-2',
        }
        data_b = json.loads(json.dumps(base, ensure_ascii=False))
        # Собираем обратный словарь: исходные строки сценария -> sci-fi замены.
        replace_map = mapping
        data_b = self._translate(base, replace_map)
        sim_a = Simulation(copy.deepcopy(base))
        sim_b = Simulation(data_b)
        for turn in range(7):
            sim_a.step()
            sim_b.step()
            self.assertEqual(sim_a.balance_ok(), sim_b.balance_ok(), f'turn {turn + 1}')
            self.assertTrue(sim_a.balance_ok() and sim_b.balance_ok())
        self.assertEqual(sim_a.units.units['east_guard'].readiness, sim_b.units.units['east_guard'].readiness)
        self.assertEqual(sorted(sim_a.stores[key].grain for key in sim_a.stores),
                         sorted(sim_b.stores[key].grain for key in sim_b.stores))
        self.assertEqual(len(sim_a.world.domains), len(sim_b.world.domains))
        da = next(iter(sim_a.world.domains.values()))
        db = next(iter(sim_b.world.domains.values()))
        self.assertEqual(len(da.covered), len(db.covered))
        counts_a = self._kind_counts(sim_a)
        counts_b = self._kind_counts(sim_b)
        for kind in ('effect_applied', 'extraction', 'scale', 'source_spent', 'unit_readiness'):
            if kind != 'unit_readiness':
                self.assertEqual(counts_a.get(kind, 0), counts_b.get(kind, 0), kind)

    @staticmethod
    def _translate(value, mapping):
        if isinstance(value, dict):
            return {mapping.get(k, k): EraIndependenceTest._translate(v, mapping) for k, v in value.items()}
        if isinstance(value, list):
            return [EraIndependenceTest._translate(v, mapping) for v in value]
        return mapping.get(value, value)

    @staticmethod
    def _kind_counts(sim):
        counts = {}
        for record in sim.journal:
            for entry in record['entries']:
                counts[entry['kind']] = counts.get(entry['kind'], 0) + 1
        return counts


if __name__ == '__main__':
    unittest.main()
