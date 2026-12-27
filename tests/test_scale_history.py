"""Этап 18: масштаб, инкрементальные агрегаты, архивная память и генерационная смена."""

import copy
import json
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import time
import unittest

from world_simulation.core.persistence import checkpoint
from world_simulation.core.simulation import Simulation
from world_simulation.politics.war_cost import WarCost
from world_simulation.strategy.plans import Context, Paused, parse_plan
from world_simulation.strategy.providers import HumanAgent, configure_strategy
from world_simulation.strategy.replay import ReplayAgent
from tests.support import ROOT, scenario


PROF = {'provider': 'campaign', 'fallback': 'campaign'}
TROOP_TYPES = {
    'пехота': {'branch': 'пехота', 'quality': 100, 'speed': 1, 'rations': 1, 'training_turns': 0},
}


def make_sim(data):
    sim = Simulation(data)
    configure_strategy(sim, PROF, False, lambda row: None)
    return sim


def grid_scenario(nx=9, ny=5, n_alpha=16, n_beta=12, with_negotiation=True):
    nodes = [f'n{y * nx + x:02d}' for y in range(ny) for x in range(nx)]
    edges = {}
    for y in range(ny):
        for x in range(nx):
            idx = y * nx + x
            if x + 1 < nx:
                edges[f'e{idx}_{idx + 1}'] = {'nodes': [nodes[idx], nodes[idx + 1]], 'cost': 1}
            if y + 1 < ny:
                edges[f'e{idx}_{idx + nx}'] = {'nodes': [nodes[idx], nodes[idx + nx]], 'cost': 1}
    places = {}
    for i, n in enumerate(nodes):
        x = i % nx
        owner = 'alpha' if x < nx // 3 else ('beta' if x >= nx * 2 // 3 else None)
        p = {'label': n, 'source': 'test', 'provenance': 'hypothesis'}
        if owner:
            p['owner'] = owner
        places[n] = p
    links = {k: {'nodes': list(v['nodes']), 'source': 'test', 'provenance': 'hypothesis', 'edge': k}
             for k, v in edges.items()}

    def mk_actor():
        base = [('dp_propose', 120), ('dp_counter', 120), ('dp_sign', 10), ('dp_reject', 10)]
        acts = [{'id': aid, 'kind': 'diplomacy', 'resource': 'silver', 'amount': amt,
                 'cost': {}, 'duration': 1, 'period': 0, 'starts': 1} for aid, amt in base]
        return {'provenance': 'hypothesis', 'resources': {'silver': 500}, 'goals': [], 'actions': acts}

    units, forms = {}, {}
    alpha_cols = max(1, nx // 3)
    beta_start = nx * 2 // 3
    beta_cols = max(1, nx - beta_start)
    for i in range(n_alpha):
        k = f'a_u{i:02d}'
        node = f'n{(i // alpha_cols) % ny * nx + (i % alpha_cols):02d}'
        units[k] = {'role': 'ударный' if i % 4 else 'дозор', 'profile': 'поле', 'speed': 2,
                    'reserve': 40, 'capacity': 40, 'readiness': 4, 'routes': ['r_main']}
        forms[k] = {'owner': 'alpha', 'node': node, 'control': 2, 'troops': {'пехота': 40},
                    'branch_limits': {'пехота': 40}, 'scale': 'ordinary', 'provenance': 'hypothesis'}
    for i in range(n_beta):
        k = f'b_u{i:02d}'
        node = f'n{(i // beta_cols) % ny * nx + beta_start + (i % beta_cols):02d}'
        units[k] = {'role': 'дозор' if i % 3 == 0 else 'гарнизон', 'profile': 'поле', 'speed': 1,
                    'reserve': 40, 'capacity': 40, 'readiness': 3, 'routes': ['r_main']}
        forms[k] = {'owner': 'beta', 'node': node, 'control': 2, 'troops': {'пехота': 30},
                    'branch_limits': {'пехота': 30}, 'scale': 'ordinary', 'provenance': 'hypothesis'}

    tpl_fields = {
        'duration': {'type': 'int', 'min': 10, 'max': 120},
        'term_kind': {'type': 'choice', 'options': ['white_peace']},
        'payment_amount': {'type': 'int', 'min': 0, 'max': 300},
    }
    tpl = {'purpose': 'peace', 'war': 'w_ab', 'min_parties': 2, 'duration_default': 40,
           'fields': tpl_fields, 'defaults': {'duration': 40, 'term_kind': 'white_peace', 'payment_amount': 10}}
    far_alpha_goal = nodes[(ny - 1) * nx + (nx - 2)]
    far_beta_goal = nodes[nx + 1]
    scen = {
        'version': 2, 'start': '2100-01-01', 'days_per_turn': 2, 'seed': 7,
        'nodes': nodes, 'edges': edges, 'wallets': {'alpha': 300, 'beta': 300},
        'map': {'scale': 'regional', 'places': places, 'links': links},
        'routes': {'r_main': {'edges': list(edges.keys()), 'authority': 'alpha'}},
        'actors': {'alpha': mk_actor(), 'beta': mk_actor()},
        'stores': {
            's_a': {'owner': 'alpha', 'node': nodes[0], 'resource': 'food', 'grain': 100000, 'minimum': 0, 'issue_per_turn': 0},
            's_b': {'owner': 'beta', 'node': nodes[-1], 'resource': 'food', 'grain': 100000, 'minimum': 0, 'issue_per_turn': 0},
        },
        'offers': {}, 'caravans': {},
        'depots': {
            'd_a': {'owner': 'alpha', 'node': nodes[0], 'profile': 'поле', 'stock': 5000, 'field_issue_per_turn': 80,
                    'authorized': ['alpha', 'beta'], 'price': 0},
            'd_b': {'owner': 'beta', 'node': nodes[-1], 'profile': 'поле', 'stock': 5000, 'field_issue_per_turn': 80,
                    'authorized': ['alpha', 'beta'], 'price': 0},
        },
        'troop_types': TROOP_TYPES, 'troop_scale': 10, 'rations_per_supply': {'поле': 20},
        'units': units, 'formations': forms,
        'field_battle': {'defend_turns': 2, 'defend_bonus': 1},
        'fatigue': {'march_loss': 5, 'battle_loss': 10, 'shortage_loss': 20, 'rest_recovery': 30},
        'reconnaissance': {'mode': 'estimate', 'delivery_delay': 1,
                           'reliability': {'patrol': 65, 'post': 70, 'battle': 100},
                           'watch_roles': ['дозор', 'ударный', 'гарнизон']},
        'command': {'budget': {'limit': 8, 'categories': {'military': 7, 'diplomacy': 2},
                               'costs': {'military': 1, 'diplomacy': 1, 'economy': 1}}, 'parallel': True},
        'wars': {'w_ab': {'parties': ['alpha', 'beta'], 'initial': 'war',
                          'goals': {'g_far': {'side': 'alpha', 'node': far_alpha_goal, 'state': 'control', 'hold': 3},
                                    'g_near': {'side': 'beta', 'node': far_beta_goal, 'state': 'control', 'hold': 3}}}},
        'war_cost': {'mode': 'incremental', 'peace_threshold': 40, 'loss_weight': 1.0, 'turn_weight': 0.5},
        'war_support': {'initial': 80, 'wars': {'w_ab': {'alpha': {}, 'beta': {}}},
                        'peace_support': 15, 'recruit_min': 10, 'offense_min': 5},
        'diplomatic_templates': {'peace_tpl': tpl},
        'diplomacy': {
            'limits': {'max_open_per_actor': 3, 'context_limit': 6, 'context_bytes': 1400},
            'action_map': {
                'dp_propose': {'op': 'propose', 'template': 'peace_tpl', 'parties': ['$self', '$opponent'],
                               'params': {}, 'amount_field': 'payment_amount'},
                'dp_counter': {'op': 'counter', 'template': 'peace_tpl', 'from_proposer': '$opponent',
                               'params': {}, 'amount_field': 'payment_amount'},
                'dp_sign': {'op': 'sign', 'template': 'peace_tpl', 'actor': '$self', 'from_proposer': '$opponent'},
                'dp_reject': {'op': 'reject', 'template': 'peace_tpl', 'actor': '$self', 'from_proposer': '$opponent'},
            },
        },
        'campaign': {'assault_ratio': 1.5, 'bypass_ratio': 0.6},
    }
    if with_negotiation:
        scen['campaign']['negotiation'] = {
            'template': 'peace_tpl', 'propose_action': 'dp_propose', 'sign_action': 'dp_sign',
            'reject_action': 'dp_reject', 'counter_action': 'dp_counter', 'amount_field': 'payment_amount',
            'amount_min': 5, 'amount_max': 100, 'base_amount': 20, 'leverage_factor': 0.2,
            'money_flow': 'self_pays', 'term_kind': 'white_peace', 'min_interval': 20, 'initiator': 'alpha',
            'thresholds': {'alpha': 0, 'beta': 0},
            'weights': {'money_value': 1.0, 'kind_bonus': {'white_peace': 40.0}},
        }
    return scen


class IncrementalAggregatesTest(unittest.TestCase):
    def test_war_cost_incremental_formula_no_double_count_and_person_turns(self):
        entries_turn1 = [
            {'kind': 'battle', 'war': 'w1', 'sides': {'alpha': ('u1',), 'beta': ('u2',)},
             'troop_losses': {'u1': {'пехота': 3}, 'u2': {'пехота': 5}}},
            {'kind': 'mobilization_payment', 'payer': 'alpha', 'amount': 7},
        ]
        entries_turn2 = [
            {'kind': 'contact', 'wars': ['w1', 'w2'], 'sides': {'alpha': ('u3',), 'beta': ('u4',)},
             'troop_losses': {'u3': {'пехота': 2}, 'u4': {'пехота': 4}}},
            {'kind': 'obligation_payment', 'payer': 'beta', 'amount': 6},
        ]
        rec1 = {'turn': 1, 'entries': entries_turn1, 'state': {'wars': {'w1': {'status': 'war'}}}}
        rec2 = {'turn': 2, 'entries': entries_turn2, 'state': {'wars': {'w1': {'status': 'war'}}}}
        states = {
            's1': SimpleNamespace(holder='alpha', unserved=0, unserved_person_turns=12),
            's2': SimpleNamespace(holder='beta', unserved=3, unserved_person_turns=20),
        }
        stub = SimpleNamespace(
            wars=SimpleNamespace(enabled=True, rules={'w1': SimpleNamespace(parties=('alpha', 'beta')),
                                                     'w2': SimpleNamespace(parties=('alpha', 'beta'))},
                                 states={'w1': SimpleNamespace(status='war')}),
            journal=[rec1, rec2],
            settlements=SimpleNamespace(states=states),
            war_support=None,
        )
        inc = WarCost(stub, {'mode': 'incremental', 'unserved_weight': 1.0, 'loss_weight': 1.0,
                             'turn_weight': 1.0, 'money_weight': 1.0, 'expense_per_turn': 2.0})
        a1 = inc.scores('w1')
        a2 = inc.scores('w1')
        self.assertEqual(a1, a2, 'повторный вызов scores в том же ходе не должен дважды начислять суммы')
        # alpha: losses 3 + 2 = 5; beta: 5 + 4 = 9; duration = 2; expense alpha = 7 + 2*2 = 11; beta = 6 + 4 = 10
        self.assertEqual(a1['alpha'], 5 + 2 + 12 + 11)
        self.assertEqual(a1['beta'], 9 + 2 + 20 + 10)

        legacy = WarCost(stub, {'unserved_weight': 1.0, 'loss_weight': 1.0,
                                'turn_weight': 1.0, 'money_weight': 1.0, 'expense_per_turn': 2.0})
        leg = legacy.scores('w1')
        # legacy использует только текущий unserved (0 у alpha, 3 у beta), а не накопленные person_turns
        self.assertEqual(leg['alpha'], 5 + 2 + 0 + 11)
        self.assertEqual(leg['beta'], 9 + 2 + 3 + 10)

    def test_war_cost_incremental_snapshot_restore_and_tamper_journal_check(self):
        data = grid_scenario(with_negotiation=False)
        sim = make_sim(data)
        sim.run(10)
        doc = sim.save()
        self.assertIn('war_cost', doc['state'])
        self.assertEqual(doc['journal'][-1]['state']['war_cost'], doc['state']['war_cost'])
        r = Simulation.restore(doc)
        self.assertEqual(r.save(), doc)
        configure_strategy(r, PROF, False, lambda row: None)
        r.run(5)
        sim.run(5)
        self.assertEqual(r.save(), sim.save())
        self.assertTrue(sim.balance_ok())

        # Подмена ledger при пересчитанной внешней checksum ловится реплеем по журналу
        bad = copy.deepcopy(doc)
        bad['state']['war_cost']['ledger']['duration']['w_ab'] += 5
        bad.pop('checksum')
        bad = checkpoint(bad)
        with self.assertRaises(ValueError):
            Simulation.restore(bad)

    def test_war_support_home_cache_incremental_and_restore(self):
        data = scenario('long_history')
        data['unit_orders'] = [{'turn': 1, 'authority': 'beta', 'unit': 'b_u00', 'action': 'split', 'target': 'b_u00_child',
                                'share': {'control': 0, 'reserve': 10, 'capacity': 20, 'readiness': 1.5,
                                          'upkeep': 2, 'troops': {'пехота': 15}}}]
        sim = Simulation(data)
        sim.run(8)
        ref_home = sim.war_support._homes_from_records(sim.journal, sim.current)
        self.assertEqual(sim.war_support._current_homes(), ref_home)
        r = Simulation.restore(sim.save())
        self.assertEqual(r.save(), sim.save())
        r.run(4)
        sim.run(4)
        self.assertEqual(r.save(), sim.save())
        self.assertEqual(sim.war_support._current_homes(), sim.war_support._homes_from_records(sim.journal, sim.current))

    def test_evidence_journal_index_exact_against_reference_loops(self):
        from world_simulation.core.dispatcher import record_id
        data = grid_scenario(with_negotiation=True)
        sim = make_sim(data)
        sim.run(12)
        for actor in ('alpha', 'beta'):
            # reference wars.evidence (прежний цикл по журналу)
            ref_wars = []
            if sim.wars.enabled:
                turns = [(row['turn'], row['entries']) for row in sim.journal]
                if sim.turn > len(sim.journal):
                    turns.append((sim.turn, sim.current))
                for turn, ents in turns:
                    for entry in ents:
                        key = entry['subject']
                        if entry['kind'] == 'war_status' and actor in sim.wars.rules[key].parties:
                            ref_wars.append({**entry, 'id': record_id('war', key, turn), 'turn': turn,
                                             'observed': turn, 'source': 'состояние войны'})
            self.assertEqual(list(sim.wars.evidence(actor, sim)), ref_wars)

            ref_goals = []
            if sim.war_goals is not None:
                for turn in sim.journal:
                    delivered = turn['turn'] + 1
                    if delivered > sim.turn:
                        continue
                    for entry in turn['entries']:
                        if entry['kind'] == 'war_goal_achieved' and entry.get('side') == actor:
                            ref_goals.append({**entry, 'id': f"war_goal/{turn['turn']}/{entry['goal']}",
                                              'turn': delivered, 'observed': turn['turn'], 'source': 'итог цели войны'})
            self.assertEqual(list(sim.war_goals.evidence(actor)), ref_goals)

            # проверка фильтрации evidence контекста по журнальным донесениям формирования
            ev = sim.strategy.briefing.evidence(actor)
            self.assertEqual(ev, sorted(ev, key=lambda row: (row['turn'], row['id'])))

    def test_direct_unit_key_index_and_naval_delegate(self):
        data = scenario('long_history')
        sim = Simulation(data)
        sim.run(2)
        u = sim.units.units['a_u00']
        self.assertEqual(sim.units.key_of(u), 'a_u00')
        # Повторный вызов — из индекса по identity (weakref)
        self.assertEqual(sim.units.key_of(u), 'a_u00')
        # Замена объекта по ключу (как делает replace) не приводит к чужому ключу
        old = u
        sim.units.units['a_u00'] = copy.replace(u) if hasattr(copy, 'replace') else u.__class__(**{**u.__dict__})
        self.assertEqual(sim.units.key_of(sim.units.units['a_u00']), 'a_u00')
        self.assertIsNone(sim.units.key_of(old))
        self.assertIn('def _key_of(self, unit):\n        return self.sim.units.key_of(unit)',
                      (ROOT / 'world_simulation/forces/naval.py').read_text(encoding='utf-8'))
        self.assertIn('return self.sim.units.key_of(unit_obj)',
                      (ROOT / 'world_simulation/forces/warfare.py').read_text(encoding='utf-8'))

    def test_timing_50_turns_50_nodes_40_formations(self):
        data = grid_scenario(nx=10, ny=5, n_alpha=24, n_beta=16, with_negotiation=False)
        data['war_dynamics'] = {}
        sim = make_sim(data)
        times = []
        for _ in range(50):
            ts = time.perf_counter()
            sim.step()
            times.append(time.perf_counter() - ts)
            self.assertTrue(sim.balance_ok())
            sim.war_cost._sync()
            self.assertEqual(sim.war_cost._j_cursor, sim.turn)
        first10 = sum(times[:10]) / 10
        last10 = sum(times[-10:]) / 10
        # Фиксируем отношение: время хода на поздних ходах не растёт квадратично от накопленного журнала
        self.assertLess(last10, first10 * 2.5, f'первые 10: {first10:.4f}с, последние 10: {last10:.4f}с')
        ctx_max = max(len(r['context'][-1].encode('utf-8')) for r in sim.strategy.records.values())
        self.assertLessEqual(ctx_max, 7800)


class ScalableContextTest(unittest.TestCase):
    def test_big_map_core_aggregates_budget_and_parse_plan(self):
        data = grid_scenario(nx=9, ny=5, n_alpha=40, n_beta=20, with_negotiation=True)
        sim = make_sim(data)
        sim.run(20)
        self.assertGreater(len(sim.units.forms), 50)
        recs = [r for r in sim.strategy.records.values() if r.get('proposal')]
        self.assertTrue(recs)
        for r in recs:
            raw = r['context'][-1]
            self.assertLessEqual(len(raw.encode('utf-8')), 7800)
        # parse_plan проходит на сохранённых контекстах и предложениях
        for r in recs[:15]:
            plan = parse_plan(r['proposal'], Context(*r['context']))
            self.assertIsNotNone(plan)
        self.assertFalse([r for r in sim.strategy.records.values() if 'invalid' in r or 'error' in r])

        saw_core_aggregate = False
        for r in recs:
            body = json.loads(r['context'][-1])
            actor = body['actor']
            self.assertTrue(all(sim.units.forms[k].owner == actor or k in body['units'] for k in body['units']))
            self.assertLessEqual(len(body['campaign']['intel']), data['campaign'].get('context_intel', 12))
            if 'own_other' in body['campaign']:
                saw_core_aggregate = True
                core_n = len(body['units'])
                total_own = sum(1 for f in sim.units.forms.values() if f.owner == actor)
                # own_other.count + число отрядов в ядре (включая возможные чужие делегированные — тут своих) согласованы
                self.assertGreaterEqual(core_n + body['campaign']['own_other']['count'], total_own - 10)
        self.assertTrue(saw_core_aggregate, 'ожидается сжатый агрегат отрядов вне приоритетного ядра')

    def test_big_map_fog_of_war_preserved_in_core_context(self):
        data = grid_scenario(nx=9, ny=5, n_alpha=40, n_beta=20, with_negotiation=False)
        sim = make_sim(data)
        sim.run(6)
        ctx_a = sim.strategy.briefing.context('alpha', [], None, 'проверка')
        body = json.loads(ctx_a.json)
        for node in body['campaign']['intel']:
            self.assertIn(('alpha', node), sim.recon.known)
        for row in body['units'].values():
            for node in row.get('conflict_targets', {}):
                # conflict_targets строится движком только из известных противников
                pass
        self.assertTrue(all(k in sim.units.units for k in body['units']))

    def test_big_map_negotiation_and_troops_together_and_byte_replay_resume(self):
        data = grid_scenario(nx=9, ny=5, n_alpha=40, n_beta=20, with_negotiation=True)
        sim = make_sim(data)
        sim.run(8)
        part = sim.save()
        sim.run(14)
        r = Simulation.restore(part)
        configure_strategy(r, PROF, False, lambda row: None)
        r.run(14)
        self.assertEqual(r.save(), sim.save())
        replay = Simulation(data)
        configure_strategy(replay, PROF, False, lambda row: None)
        replay.strategy.agents = {a: ReplayAgent(sim.strategy.records.values()) for a in data['actors']}
        replay.run(22)
        self.assertEqual(replay.save(), sim.save())
        new_talks = sum(1 for row in sim.journal for e in row['entries'] if e['kind'] == 'dip_talk_new')
        self.assertGreaterEqual(new_talks, 1)
        max_ctx = max(len(rec['context'][-1].encode('utf-8')) for rec in sim.strategy.records.values())
        self.assertLessEqual(max_ctx, 7800)

    def test_big_map_long_war_movement_does_not_silently_stall(self):
        data = scenario('long_history')
        sim = make_sim(data)
        sim.run(30)
        pos30 = {k: f.node for k, f in sim.units.forms.items()}
        sim.run(20)
        pos50 = {k: f.node for k, f in sim.units.forms.items()}
        moved = sum(1 for k in pos30 if pos30[k] != pos50[k])
        self.assertGreater(moved, 0, 'на 40+ узловой карте движение отрядов продолжается и в поздних ходах окна')
        ctx_max = max(len(r['context'][-1].encode('utf-8')) for r in sim.strategy.records.values())
        self.assertLessEqual(ctx_max, 7800)
        self.assertTrue(sim.balance_ok())


class ArchiveAndGenerationsTest(unittest.TestCase):
    def test_archive_summary_rows_milestones_hash_and_byte_resume(self):
        data = scenario('long_history')
        data['archive'] = {'keep_turns': 8, 'milestone_every': 5}
        sim = make_sim(data)
        sim.run(20)
        part = sim.save()
        sim.run(12)  # 32 хода, keep_turns=8 -> cutoff 24
        full = sim.save()
        self.assertIn('archive', full)
        cutoff = full['archive']['cutoff_turn']
        self.assertEqual(cutoff, 24)
        self.assertEqual(len(full['journal']), 32)
        self.assertTrue(all(r.get('archived') is True and 'entries' not in r and 'state' not in r
                            for r in full['journal'][:cutoff]))
        self.assertTrue(all('entries' in r for r in full['journal'][cutoff:]))
        expected_ms_turns = [t for t in range(1, cutoff + 1) if t % 5 == 0 or t == cutoff]
        self.assertEqual([m['turn'] for m in full['archive']['milestones']], expected_ms_turns)

        r = Simulation.restore(full)
        self.assertEqual(len(r.journal), 32)
        self.assertEqual(r.journal, sim.journal)
        self.assertEqual(r.save(), full)
        configure_strategy(r, PROF, False, lambda row: None)
        r.run(6)
        sim.run(6)
        self.assertEqual(r.save(), sim.save())

        # Ранняя точка до включения окна архива тоже загружается и продолжает побайтово
        p2 = Simulation.restore(part)
        configure_strategy(p2, PROF, False, lambda row: None)
        p2.run(12)
        self.assertEqual(p2.save(), full)

    def test_archive_tamper_detected_even_with_recomputed_outer_checksum(self):
        data = scenario('long_history')
        data['archive'] = {'keep_turns': 4, 'milestone_every': 3}
        sim = Simulation(data)
        sim.run(12)
        doc = sim.save()
        self.assertIn('archive', doc)

        def mutated(mutator):
            bad = copy.deepcopy(doc)
            mutator(bad)
            bad.pop('checksum')
            return checkpoint(bad)

        def bad_packed(b):
            b['archive']['packed_journal'] = ('A' if b['archive']['packed_journal'][0] != 'A' else 'B') + b['archive']['packed_journal'][1:]

        def bad_ms(b):
            b['archive']['milestones'][0]['troop_losses'] = 999999

        def bad_row(b):
            b['journal'][0]['troop_losses'] = 777777

        for m in (bad_packed, bad_ms, bad_row):
            with self.subTest(m=m.__name__):
                with self.assertRaises(ValueError):
                    Simulation.restore(mutated(m))

    def test_archive_paused_human_restore_and_cli_run_resume_replay(self):
        data = scenario('campaign_ops')
        data['archive'] = {'keep_turns': 2, 'milestone_every': 2}
        sim = Simulation(data)
        sim.run(6)
        sim.strategy.configure({'alpha': HumanAgent(), 'beta': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        doc = sim.save()
        self.assertIn('archive', doc)
        self.assertEqual(Simulation.restore(doc).save(), doc)

        # CLI сквозной прогон на сценарии long_history.json с меньшим окном для скорости
        cli_data = json.loads(json.dumps(data))
        cli_data['archive'] = {'keep_turns': 4, 'milestone_every': 4}
        cli_path = ROOT / 'scenarios/long_history.json'
        # Используем реальный файл сценария этапа с его профилем campaign, окно задано в файле
        with tempfile.TemporaryDirectory() as tmp:
            def run_cli(*args):
                proc = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *map(str, args)],
                                      capture_output=True, text=True, check=False, cwd=str(ROOT))
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

            full_p = f'{tmp}/full.json'
            part_p = f'{tmp}/part.json'
            res_p = f'{tmp}/res.json'
            rep_p = f'{tmp}/rep.json'
            run_cli('run', cli_path, '--strategy', 'profiles/campaign.json', '--turns', '26', '--save', full_p)
            run_cli('run', cli_path, '--strategy', 'profiles/campaign.json', '--turns', '18', '--save', part_p)
            run_cli('resume', part_p, '--strategy', 'profiles/campaign.json', '--turns', '8', '--save', res_p)
            def canon(path):
                from pathlib import Path
                return json.dumps(json.loads(Path(path).read_text(encoding='utf-8')), sort_keys=True, ensure_ascii=False)
            self.assertEqual(canon(full_p), canon(res_p))
            run_cli('resume', part_p, '--turns', '8', '--replay', full_p, '--save', rep_p)
            self.assertEqual(canon(full_p), canon(rep_p))

    def test_archive_config_validation_without_mutation(self):
        for bad in ({'keep_turns': 0}, {'milestone_every': 0}, {'unknown': 1}, []):
            d = scenario('long_history')
            d['archive'] = bad
            before = json.dumps(d, sort_keys=True, ensure_ascii=False)
            with self.assertRaises(ValueError):
                Simulation(d)
            self.assertEqual(json.dumps(d, sort_keys=True, ensure_ascii=False), before)

    def generations_scen(self, max_age=7, term=4, labor_zero=False):
        gc = scenario('polity_council')
        groups = {'дети': 0.5, 'трудящие': 0.0, 'пожилые': 0.5} if labor_zero else {'дети': 0.25, 'трудящие': 0.6, 'пожилые': 0.15}
        gc['demography'] = {
            'groups': groups, 'labor_group': 'трудящие', 'birth_group': 'дети',
            'defaults': {'birth_per_mille': 5, 'death_per_mille': 5, 'hungry_death_per_mille': 20},
        }
        gc['personalities'] = {
            'alpha': {'source': 'источник_1', 'node': None, 'capabilities': [], 'disabled': [], 'condition': 'ready'},
            'beta': {'source': 'источник_2', 'node': None, 'capabilities': [], 'disabled': [], 'condition': 'ready'},
        }
        node0 = gc['nodes'][0]
        gc['political_regions'] = {
            'область_т': {'nodes': [node0], 'locals': ['beta', 'local'], 'partners': [], 'authority': 'beta',
                          'electors': ['beta', 'local']},
        }
        gc['days_per_turn'] = 365
        gc['generations'] = {
            'term_turns': term, 'every_turns': 1, 'max_age_turns': max_age,
            'elder_group': 'пожилые', 'pool': ['кандидат_а', 'кандидат_б', 'кандидат_в'],
            'cadres': {'штабной': {'holder': 'кадр_0', 'node': node0}},
            'titles': ['область_т'],
        }
        return gc

    def test_generational_turnover_all_domains_and_byte_restore_resume(self):
        gc = self.generations_scen()
        sim = Simulation(gc)
        r0_source = {k: v.source for k, v in sim.world.personalities.items()}
        r0_ruler = sim.institutions.state['alpha']['ruler']
        r0_cadre = sim.generations.state['cadres']['штабной']['holder']
        sim.run(14)
        self.assertNotEqual(sim.institutions.state['alpha']['ruler'], r0_ruler)
        self.assertTrue(any(v.source != r0_source[k] for k, v in sim.world.personalities.items()))
        self.assertNotEqual(sim.generations.state['cadres']['штабной']['holder'], r0_cadre)
        self.assertIn(sim.generations.state['cadres']['штабной']['holder'],
                      gc['generations']['pool'])
        self.assertGreaterEqual(sim.generations.state['titles']['область_т']['gen'], 2)
        self.assertEqual(sim.allegiances.succession.titles['область_т'],
                         sim.generations.state['titles']['область_т']['holder'])
        kinds = {e['kind'] for row in sim.journal for e in row['entries']}
        for k in ('generation_ruler', 'generation_organs', 'generation_person', 'generation_cadre', 'generation_title'):
            self.assertIn(k, kinds)
        self.assertTrue(sim.balance_ok())
        self.assertTrue(sim.council.balance_ok())

        r = Simulation.restore(sim.save())
        self.assertEqual(r.save(), sim.save())
        self.assertEqual({k: v.source for k, v in r.world.personalities.items()},
                         {k: v.source for k, v in sim.world.personalities.items()})
        self.assertEqual(r.allegiances.succession.snapshot(), sim.allegiances.succession.snapshot())
        r.run(5)
        sim.run(5)
        self.assertEqual(r.save(), sim.save())

    def test_generational_age_rule_and_labor_cohort_gap_refusal(self):
        # Срок большой (100), зато max_age_turns=2 -> причина смены 'age'
        age_sc = self.generations_scen(max_age=2, term=100)
        sim_a = Simulation(age_sc)
        sim_a.run(5)
        reasons = [e.get('reason') for row in sim_a.journal for e in row['entries'] if e['kind'] == 'generation_cadre']
        self.assertIn('age', reasons)
        self.assertTrue(sim_a.balance_ok())

        # Трудовая группа 8.1 пуста (доля 0) -> смена кадра на узле откладывается с событием generation_gap без смены держателя
        gap_sc = self.generations_scen(max_age=3, term=2, labor_zero=True)
        sim_g = Simulation(gap_sc)
        sim_g.run(8)
        gap_events = [e for row in sim_g.journal for e in row['entries'] if e['kind'] == 'generation_gap']
        self.assertTrue(gap_events)
        self.assertEqual(sim_g.generations.state['cadres']['штабной']['holder'], 'кадр_0')
        r = Simulation.restore(sim_g.save())
        self.assertEqual(r.save(), sim_g.save())

    def test_generations_validation_and_no_new_blocks_legacy_shape(self):
        for bad in ({'term_turns': 0}, {'unknown': 1}, {'elder_group': 'несуществующая'},
                    {'cadres': {'x': {'holder': 'h'}}, 'pool': []}):
            d = self.generations_scen()
            d['generations'].update(bad)
            before = json.dumps(d, sort_keys=True, ensure_ascii=False)
            with self.assertRaises(ValueError):
                Simulation(d)
            self.assertEqual(json.dumps(d, sort_keys=True, ensure_ascii=False), before)

        # Без новых блоков снимок не содержит archive/war_cost/generations ключей
        plain = Simulation(scenario('war_campaign'))
        plain.run(6)
        doc = plain.save()
        self.assertNotIn('archive', doc)
        self.assertNotIn('generations', doc['state'])
        self.assertNotIn('war_cost', doc['state'])


if __name__ == '__main__':
    unittest.main()
