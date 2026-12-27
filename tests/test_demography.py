"""Демография, потребительская корзина, миграция, эпидемии и уровни поселений (этап 8)."""

from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from world_simulation.core.simulation import Simulation
from world_simulation.economy.records import Offer
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent
from tests.support import ROOT, scenario

from world_simulation.world.demography import allocate


BASE_NAME = 'demography_valley'


def base_config():
    return scenario(BASE_NAME)


def quiet_config(data):
    data.pop('epidemics', None)
    data.pop('migration', None)
    data['demography'].pop('epidemics', None)
    data['demography'].pop('migration', None)
    return data


class DemographyCohortTests(unittest.TestCase):
    def test_birth_rates_and_same_seed_outcomes(self):
        def run_with_rate(rate):
            cfg = quiet_config(base_config())
            cfg['demography']['defaults'] = {
                'birth_per_mille': rate, 'death_per_mille': 5, 'hungry_death_per_mille': 10,
            }
            sim = Simulation(cfg)
            sim.run(10)
            return sim.demography.base_pop['мост'], sim

        pop_low, sim_low = run_with_rate(4)
        pop_high, sim_high = run_with_rate(30)
        self.assertGreater(pop_high, pop_low)
        self.assertTrue(sim_low.balance_ok() and sim_high.balance_ok())
        for sim in (sim_low, sim_high):
            for node, pop in sim.demography.base_pop.items():
                self.assertEqual(sum(sim.demography.groups[node].values()), pop)
                self.assertGreaterEqual(pop, 0)

    def test_group_sum_and_transitions_move_labor(self):
        cfg = quiet_config(base_config())
        cfg['demography']['defaults'] = {'birth_per_mille': 10, 'death_per_mille': 4}
        cfg['demography']['transitions'] = {'дети': {'трудящие': 200}, 'трудящие': {'пожилые': 50}}
        sim = Simulation(cfg)
        children0 = sim.demography.groups['низ']['дети']
        sim.run(12)
        self.assertGreater(sim.demography.groups['низ']['трудящие'], 0)
        self.assertGreater(sim.demography.working_people('низ'), 0)
        for node in sim.demography.base_pop:
            self.assertEqual(sum(sim.demography.groups[node].values()), sim.demography.base_pop[node])
        self.assertLess(sim.demography.groups['низ']['дети'], children0)

    def test_fractional_rates_accumulate_without_drift(self):
        cfg = quiet_config(base_config())
        cfg['demography']['defaults'] = {'birth_per_mille': 0.5, 'death_per_mille': 0, 'hungry_death_per_mille': 0}
        cfg['demography']['nodes'] = {n: {'capacity': None} for n in cfg['settlements']}
        cfg['demography']['groups'] = {'only': 1.0}
        cfg['demography']['labor_group'] = 'only'
        cfg['demography']['birth_group'] = 'only'
        cfg['demography']['transitions'] = {}
        sim = Simulation(cfg)
        expected_pop = {}
        for node, pop0 in sim.demography.base_pop.items():
            pop, carry = pop0, 0
            for _ in range(20):
                acc = carry + pop * 500
                pop += acc // 1_000_000
                carry = acc % 1_000_000
            expected_pop[node] = pop
        sim.run(20)
        self.assertEqual(sim.demography.base_pop, expected_pop)
        self.assertTrue(any(sim.demography.base_pop[n] != sim.demography.initial_base[n] for n in sim.demography.base_pop))

    def test_capacity_slows_and_stops_births(self):
        cfg = quiet_config(base_config())
        cfg['demography']['defaults'] = {'birth_per_mille': 50, 'death_per_mille': 0, 'hungry_death_per_mille': 0}
        cfg['demography']['nodes'] = {'низ': {'capacity': 205}}
        cfg['settlements']['низ']['population'] = 200
        cfg['stores']['амбар_низ']['grain'] = 5000
        cfg['production_sites']['амбар_низ']['amount'] = 200
        sim = Simulation(cfg)
        sim.run(30)
        self.assertLessEqual(sim.demography.base_pop['низ'], 206)
        slow_pop = sim.demography.base_pop['низ']

        cfg_free = deepcopy(cfg)
        cfg_free['demography']['nodes']['низ']['capacity'] = 100000
        sim_free = Simulation(cfg_free)
        sim_free.run(30)
        self.assertGreater(sim_free.demography.base_pop['низ'], slow_pop + 50)

    def test_mobilization_uses_only_labor_group(self):
        data = scenario('human_factor')
        data['mobilization']['sites']['тыл']['settlement'] = 'тыл'
        data['mobilization']['sites']['тыл']['money_per_person'] = 0
        data['demography'] = {
            'groups': {'able': 0.25, 'other': 0.75},
            'labor_group': 'able',
            'defaults': {'birth_per_mille': 0, 'death_per_mille': 0, 'hungry_death_per_mille': 0},
        }
        sim = Simulation(data)
        labor = sim.demography.working_people('тыл')
        self.assertLess(labor, sim.settlements.population('тыл'))
        owner = sim.mobilization.rules[('тыл', 'копейщики')]['actor']
        limited, _ = sim.mobilization.limit_people('тыл', 'копейщики', 1000, owner)
        self.assertLessEqual(limited, labor)

        data_zero = deepcopy(data)
        data_zero['demography']['groups'] = {'able': 0.0, 'other': 1.0}
        sim_zero = Simulation(data_zero)
        self.assertEqual(sim_zero.demography.working_people('тыл'), 0)
        limit0, reason0 = sim_zero.mobilization.limit_people('тыл', 'копейщики', 1000, owner)
        self.assertEqual((limit0, reason0), (0, 'labor'))
        self.assertTrue(sim_zero.balance_ok())
        self.assertTrue(sim_zero.mobilization.balanced())

    def test_long_decades_run_never_negative_and_resumable(self):
        cfg = base_config()
        cfg['days_per_turn'] = 365
        cfg['demography']['defaults']['hungry_death_per_mille'] = 150
        cfg['demography']['defaults']['death_per_mille'] = 20
        sim = Simulation(cfg)
        sim.run(60)
        mid = sim.save()
        cont = Simulation.restore(mid)
        for i in range(60):
            sim.run(1)
            cont.run(1)
            self.assertGreaterEqual(min(sim.demography.base_pop.values()), 0)
            self.assertGreaterEqual(min(cont.demography.base_pop.values()), 0)
            self.assertTrue(sim.balance_ok())
            for n in sim.demography.base_pop:
                self.assertEqual(sum(sim.demography.groups[n].values()), sim.demography.base_pop[n])
        self.assertEqual(cont.save(), sim.save())


class DemographyBasketTests(unittest.TestCase):
    def test_allocate_largest_remainder_exact_sum(self):
        parts = allocate(101, {'a': 0.3, 'b': 0.3, 'c': 0.4})
        self.assertEqual(sum(parts.values()), 101)
        self.assertTrue(all(type(v) is int for v in parts.values()))
        self.assertEqual(allocate(0, {'a': 1}), {'a': 0})

    def test_surplus_grain_deficit_salt_and_substitutes(self):
        without_sub = base_config()
        item = without_sub['demography']['baskets']['низ']['items'][1]
        item['substitutes'] = []

        full_sub = base_config()
        full_sub['stores']['дичь_низ']['grain'] = 1000

        sim_base = Simulation(base_config())
        sim_nosub = Simulation(without_sub)
        sim_full = Simulation(full_sub)
        for sim in (sim_base, sim_nosub, sim_full):
            sim.run(2)
            self.assertTrue(sim.balance_ok())

        def first_basket(sim):
            rows = [e for rec in sim.journal for e in rec['entries'] if e['kind'] == 'demography_basket']
            return rows[0]

        b_base = first_basket(sim_base)
        b_nosub = first_basket(sim_nosub)
        b_full = first_basket(sim_full)
        self.assertEqual(b_full['basket_unserved'], 0)
        self.assertEqual(b_full['draws'][1]['drawn'], 0)
        self.assertGreater(b_nosub['basket_unserved'], b_base['basket_unserved'])
        self.assertEqual(b_base['after_upt'] - b_base['pre_upt'], b_base['basket_unserved'])
        self.assertEqual(sim_base.settlements.states['низ'].unserved,
                         [e for e in sim_base.journal[-1]['entries'] if e['kind'] == 'demography_basket'][0]['basket_unserved'])

        sub_drawn = sum(b['draws'][1]['subs'].get('дичь_низ', 0)
                        for rec in sim_base.journal for b in rec['entries'] if b['kind'] == 'demography_basket')
        self.assertEqual(sub_drawn, 12)
        store = sim_base.stores['дичь_низ']
        initial_grain = base_config()['stores']['дичь_низ']['grain']
        self.assertEqual(store.grain, initial_grain - sub_drawn)
        self.assertEqual(sim_base.stores['соль_низ'].grain, 0)

    def test_legacy_single_store_unchanged_without_baskets(self):
        legacy_cfg = base_config()
        legacy_cfg.pop('demography')
        sim_legacy = Simulation(legacy_cfg)
        sim_legacy.run(6)

        zero_vitals_cfg = quiet_config(base_config())
        zero_vitals_cfg['demography']['baskets'] = {}
        zero_vitals_cfg['demography']['defaults'] = {
            'birth_per_mille': 0, 'death_per_mille': 0, 'hungry_death_per_mille': 0,
        }
        zero_vitals_cfg['demography']['transitions'] = {}
        sim_zero = Simulation(zero_vitals_cfg)
        sim_zero.run(6)
        self.assertEqual(sim_zero.settlements.snapshot(), sim_legacy.settlements.snapshot())
        rows = [e for rec in sim_zero.journal for e in rec['entries'] if e['kind'] == 'demography_basket']
        self.assertEqual(rows, [])
        self.assertEqual(Simulation.restore(sim_zero.save()).save(), sim_zero.save())

    def test_basket_shortage_reduces_morale_and_increases_hunger_deaths(self):
        no_sub = base_config()
        no_sub['demography']['baskets']['низ']['items'][1]['substitutes'] = []
        no_sub['demography']['baskets']['низ']['items'][1]['weight'] = 20
        no_sub['demography']['baskets']['низ']['items'][0]['weight'] = 1
        no_sub['demography']['defaults']['hungry_death_per_mille'] = 80

        good = deepcopy(no_sub)
        good['stores']['соль_низ']['grain'] = 500
        good['production_sites']['соль_низ'] = {'amount': 30, 'starts': 1}

        sim_bad = Simulation(no_sub)
        sim_good = Simulation(good)
        sim_bad.run(8)
        sim_good.run(8)
        self.assertGreater(sim_bad.settlements.states['низ'].unserved_person_turns,
                           sim_good.settlements.states['низ'].unserved_person_turns)
        self.assertLess(sim_bad.settlements.states['низ'].morale, sim_good.settlements.states['низ'].morale)
        d_bad = sum(e['hunger_deaths'] for rec in sim_bad.journal for e in rec['entries'] if e['kind'] == 'demography_vitals' and e['node'] == 'низ')
        d_good = sum(e['hunger_deaths'] for rec in sim_good.journal for e in rec['entries'] if e['kind'] == 'demography_vitals' and e['node'] == 'низ')
        self.assertGreater(d_bad, d_good)
        self.assertTrue(sim_bad.balance_ok() and sim_good.balance_ok())


class DemographyMigrationEpidemicTests(unittest.TestCase):
    def test_three_node_chain_takes_time_and_conserves_people(self):
        cfg = base_config()
        cfg['demography'].pop('epidemics')
        mig = cfg['demography']['migration']
        mig.update({'per_turn': 6, 'rate': 0.1, 'transit_turns': 1, 'min_push': 0.05, 'food_per_person': 0})
        mig['allow'] = {'хутор': ['низ'], 'мост': [], 'низ': [], 'пристань': []}
        sim = Simulation(cfg)
        sim.run(10)
        self.assertTrue(sim.balance_ok())
        journeys = [e for rec in sim.journal for e in rec['entries'] if e['kind'] == 'demography_departed' and e['origin'] == 'хутор']
        self.assertTrue(journeys)
        first_id = journeys[0]['journey_id']
        events = [(rec['turn'], e['kind'], e) for rec in sim.journal for e in rec['entries'] if e.get('journey_id') == first_id]
        kinds_turns = [(t, k) for t, k, _ in events]
        self.assertEqual(kinds_turns[0][1], 'demography_departed')
        depart_turn = kinds_turns[0][0]
        arrive_turns = [t for t, k in kinds_turns if k == 'demography_arrived']
        self.assertTrue(arrive_turns and arrive_turns[0] > depart_turn)
        step_nodes = [e['node'] for t, k, e in events if k == 'demography_step']
        self.assertEqual(step_nodes[0], 'мост')
        arrived_events = [e for rec in sim.journal for e in rec['entries'] if e['kind'] == 'demography_arrived' and e['journey_id'] == first_id]
        self.assertEqual(arrived_events[0]['destination'], 'низ')
        for rec in sim.journal:
            for e in rec['entries']:
                if e['kind'] == 'demography_state':
                    s = e['snapshot']
                    self.assertEqual(sum(s['base_pop'].values()) + sum(j['count'] for j in s['in_transit']),
                                     sim.demography.initial_total + s['births'] - s['deaths'])
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_migration_supply_cost_paid_from_origin_store(self):
        cfg = base_config()
        cfg['demography'].pop('epidemics')
        cfg['stores']['дичь_низ']['grain'] = 1000
        cfg['stores']['амбар_хутор']['grain'] = 600
        cfg['demography']['baskets']['хутор'] = {'items': [
            {'store': 'амбар_хутор', 'people_per_unit': 2, 'weight': 3.0},
            {'store': 'соль_низ', 'people_per_unit': 2, 'weight': 5.0, 'substitutes': []},
        ]}
        mig = cfg['demography']['migration']
        mig.update({'food_per_person': 2, 'min_push': 0.05,
                    'allow': {'хутор': ['низ'], 'мост': [], 'низ': [], 'пристань': []}})
        sim = Simulation(cfg)
        sim.run(5)
        dep = [e for rec in sim.journal for e in rec['entries'] if e['kind'] == 'demography_departed' and e['origin'] == 'хутор']
        self.assertTrue(dep)
        supplies = sum(e['supplies'] for e in dep)
        self.assertGreater(supplies, 0)
        self.assertEqual(sum(e['migrants'] for e in dep) * 2, supplies)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_closed_edge_halts_migrants_without_loss_and_resume(self):
        cfg = base_config()
        cfg['demography']['epidemics']['quarantine_migration'] = False
        cfg['demography']['migration']['min_push'] = 0.05
        sim = Simulation(cfg)
        sim.run(1)
        edge_key = next(k for k, e in sim.edges.items() if set(e.nodes) == {'мост', 'низ'})
        for _ in range(8):
            sim.closed.add(edge_key)
            sim.run(1)
        waits = [e for rec in sim.journal for e in rec['entries'] if e['kind'] == 'demography_wait' and e['reason'] == 'closed']
        self.assertTrue(waits)
        self.assertTrue(sim.balance_ok())
        doc = sim.save()
        r = Simulation.restore(doc)
        self.assertEqual(r.save(), doc)
        r.run(3)
        self.assertTrue(r.balance_ok())

    def test_quarantine_stops_migration_and_allow_changes_destination_on_same_seed(self):
        sim_q = Simulation(base_config())
        sim_q.run(10)
        q_waits = [e for rec in sim_q.journal for e in rec['entries'] if e['kind'] == 'demography_wait' and e['reason'] == 'quarantine']
        self.assertTrue(q_waits)

        cfg = base_config()
        cfg['demography'].pop('epidemics')
        cfg['demography']['migration']['min_push'] = 0.05
        c1 = deepcopy(cfg)
        c1['demography']['migration']['allow'] = {'хутор': ['мост'], 'мост': [], 'низ': [], 'пристань': []}
        c2 = deepcopy(cfg)
        c2['demography']['migration']['allow'] = {'хутор': ['низ'], 'мост': [], 'низ': [], 'пристань': []}
        s1, s2 = Simulation(c1), Simulation(c2)
        s1.run(8)
        s2.run(8)
        d1 = {e['destination'] for rec in s1.journal for e in rec['entries'] if e['kind'] == 'demography_arrived' and e['origin'] == 'хутор'}
        d2 = {e['destination'] for rec in s2.journal for e in rec['entries'] if e['kind'] == 'demography_arrived' and e['origin'] == 'хутор'}
        self.assertTrue(d1 and d1 == {'мост'})
        self.assertTrue(d2 and d2 == {'низ'})

    def test_epidemic_spreads_with_delay_and_affects_mortality_labor_trade(self):
        cfg = base_config()
        cfg['demography']['epidemics']['infection_per_mille'] = 120
        cfg['demography']['epidemics']['mortality_per_mille'] = 80
        cfg['demography']['epidemics']['spread_chance'] = 1.0
        sim = Simulation(cfg)
        initial_labor_port = sim.demography.working_people('пристань')

        exposed_seen = {}
        epidemic_by_end_turn = {}
        for _ in range(12):
            sim.run(1)
            for e in sim.journal[-1]['entries']:
                if e['kind'] == 'demography_exposed':
                    exposed_seen.setdefault(e['node'], e['due'])
            epidemic_by_end_turn[sim.turn] = set(sim.demography.epidemics)
        self.assertIn('низ', exposed_seen)
        due_niz = exposed_seen['низ']
        self.assertLess(1, due_niz - 1)
        for turn, active in epidemic_by_end_turn.items():
            self.assertEqual('низ' in active, turn >= due_niz,
                             f'узел низ эпидемия не в срок due={due_niz} на ходу {turn}')
        for node, due in exposed_seen.items():
            self.assertGreaterEqual(due, 1)
        epi_d = sum(e['epidemic_deaths'] for rec in sim.journal for e in rec['entries'] if e['kind'] == 'demography_vitals')
        self.assertGreater(epi_d, 0)
        self.assertLess(sim.demography.working_people('пристань'), initial_labor_port)
        self.assertTrue(sim.demography.trade_blocked('амбар_пристань'))

        # Эпидемия влияет на рождаемость/население по сравнению с миром без эпидемий на одном seed
        clean = deepcopy(cfg)
        clean['demography'].pop('epidemics')
        sim_clean = Simulation(clean)
        sim_clean.run(12)
        self.assertLess(sim.demography.base_pop['пристань'], sim_clean.demography.base_pop['пристань'])
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_trade_block_purchase_refusal_has_no_side_effects(self):
        sim = Simulation(base_config())
        caravan = sim.caravans['обоз_запад']
        g0 = sim.stores['амбар_пристань'].grain
        w0 = sim.wallets['запад']
        ok = sim.trade.purchase('обоз_запад', caravan, 'предложение_порт')
        self.assertFalse(ok)
        self.assertEqual(sim.stores['амбар_пристань'].grain, g0)
        self.assertEqual(sim.wallets['запад'], w0)
        self.assertEqual(caravan.cargo, 0)
        self.assertFalse(sim.trade.can_buy('запад', Offer(source='амбар_пристань', amount=4, price=2)))
        self.assertTrue(sim.trade.can_buy('запад', Offer(source='амбар_низ', amount=4, price=2)))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        unblocked = base_config()
        unblocked['demography']['epidemics']['trade_block'] = False
        sim2 = Simulation(unblocked)
        self.assertTrue(sim2.trade.purchase('обоз_запад', sim2.caravans['обоз_запад'], 'предложение_порт'))
        self.assertEqual(sim2.caravans['обоз_запад'].cargo, 4)
        self.assertTrue(sim2.balance_ok())


class DemographyTierTests(unittest.TestCase):
    def grow_config(self):
        cfg = base_config()
        cfg['demography'].pop('epidemics')
        cfg['demography'].pop('migration')
        cfg['demography'].pop('baskets')
        cfg['demography']['defaults'] = {'birth_per_mille': 30, 'death_per_mille': 5, 'hungry_death_per_mille': 10}
        cfg['demography']['nodes']['низ']['capacity'] = 500
        cfg['stores']['амбар_низ']['grain'] = 2000
        cfg['production_sites']['амбар_низ']['amount'] = 60
        cfg['settlements']['низ']['population'] = 210
        return cfg

    def test_prosperity_growth_changes_production_hospital_admin_goals(self):
        cfg = self.grow_config()
        sim = Simulation(cfg)
        base_amount = sim.production.sites['амбар_низ'].amount
        base_hospital = sim.care.hospitals['низ']
        goal0 = sim.council.goals['запад'][0].minimum
        seen = {sim.demography.tiers_state['низ']}
        for _ in range(20):
            sim.run(1)
            seen.add(sim.demography.tiers_state['низ'])
            self.assertTrue(sim.balance_ok())
        self.assertIn('metropolis', seen)
        self.assertEqual(sim.demography.tiers_state['низ'], 'metropolis')
        self.assertGreater(sim.production.sites['амбар_низ'].amount, base_amount)
        self.assertGreater(sim.care.hospitals['низ'], base_hospital)
        self.assertGreater(sim.council.goals['запад'][0].minimum, goal0)
        goal_after = sim.council.goals['запад'][0].minimum
        admin_spent = sim.council.net_production.get('admin_points', 0)
        self.assertLess(admin_spent, 0)

        r = Simulation.restore(sim.save())
        self.assertEqual(r.save(), sim.save())
        self.assertEqual(r.production.sites['амбар_низ'].amount, sim.production.sites['амбар_низ'].amount)
        self.assertEqual(r.care.hospitals['низ'], sim.care.hospitals['низ'])
        self.assertEqual(r.council.goals['запад'][0].minimum, goal_after)

    def blockade_config(self):
        cfg = base_config()
        cfg['demography'].pop('epidemics')
        cfg['demography']['baskets'] = {}
        cfg['demography']['defaults'] = {'birth_per_mille': 2, 'death_per_mille': 6, 'hungry_death_per_mille': 90}
        cfg['demography']['nodes']['низ'] = {'capacity': 240}
        cfg['settlements']['низ']['population'] = 228
        cfg['stores']['амбар_низ']['grain'] = 40
        cfg['production_sites']['амбар_низ']['amount'] = 3
        cfg['demography']['migration'] = {
            'per_turn': 4, 'rate': 0.02, 'min_pop': 30, 'transit_turns': 1,
            'max_hops': 2, 'min_push': 0.3, 'allow': {'низ': ['мост']},
        }
        cfg['demography']['tiers']['levels']['metropolis']['min_population'] = 195
        cfg['demography']['tiers']['levels']['metropolis']['min_output'] = 0
        cfg['demography']['tiers']['levels']['town']['min_population'] = 40
        cfg['demography']['tiers']['levels']['hamlet']['min_population'] = 0
        cfg['formations']['осадная_дружина'] = {
            'owner': 'восток', 'node': 'мост', 'control': 1, 'troops': {'ополченцы': 30},
            'scale': 'ordinary', 'provenance': 'example',
        }
        cfg['units']['осадная_дружина'] = {
            'role': 'стража', 'profile': 'обычный', 'speed': 1, 'reserve': 20, 'capacity': 30, 'routes': ['тракт'],
        }
        cfg['unit_orders'] = [
            {'turn': 1, 'authority': 'восток', 'unit': 'осадная_дружина', 'action': 'besiege',
             'target': 'низ', 'opponent': 'запад'},
        ]
        return cfg

    def test_blockade_decline_and_demotion_with_resume(self):
        sim = Simulation(self.blockade_config())
        self.assertEqual(sim.demography.tiers_state['низ'], 'metropolis')
        seq = ['metropolis']
        mid_doc = None
        siege_seen = 0
        horizon = 35
        for _ in range(horizon):
            sim.run(1)
            tier = sim.demography.tiers_state['низ']
            if tier != seq[-1]:
                seq.append(tier)
            siege_seen = max(siege_seen, sim.settlements.states['низ'].siege_turns)
            if mid_doc is None and tier == 'town':
                mid_doc = sim.save()
            self.assertTrue(sim.balance_ok())
        self.assertEqual(seq, ['metropolis', 'town', 'hamlet'])
        self.assertGreater(siege_seen, 5)
        self.assertEqual(sim.care.hospitals['низ'], 10)
        self.assertEqual(sim.council.goals['запад'][0].minimum, 20)
        self.assertEqual(sim.production.sites['амбар_низ'].amount, max(1, round(3 * 0.5)))
        self.assertIsNotNone(mid_doc)

        mid_turn = mid_doc['turn']
        resumed = Simulation.restore(mid_doc)
        ref = Simulation(self.blockade_config())
        ref.run(horizon)
        resumed.run(horizon - mid_turn)
        self.assertEqual(resumed.save(), ref.save())

    def test_store_cap_overflow_keeps_inventory_balance(self):
        cfg = quiet_config(base_config())
        cfg['stores']['амбар_мост']['grain'] = 500
        cfg['demography']['tiers']['initial'] = 'hamlet'
        cfg['demography']['tiers']['levels']['hamlet']['min_population'] = 0
        cfg['demography']['tiers']['levels']['hamlet']['min_output'] = 0
        cfg['demography']['tiers']['levels']['town']['min_population'] = 10000
        sim = Simulation(cfg)
        sim.run(2)
        caps = [e for rec in sim.journal for e in rec['entries'] if e['kind'] == 'demography_store_cap']
        self.assertTrue(caps)
        self.assertLessEqual(sim.stores['амбар_мост'].grain, 35)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_hamlet_demotion_reduces_production_mult(self):
        sim = Simulation(base_config())
        self.assertEqual(sim.demography.tiers_state['хутор'], 'town')
        self.assertEqual(sim.production.sites['амбар_хутор'].amount, 4)
        for _ in range(30):
            sim.run(1)
            if sim.demography.tiers_state['хутор'] == 'hamlet':
                break
        self.assertEqual(sim.demography.tiers_state['хутор'], 'hamlet')
        self.assertEqual(sim.production.sites['амбар_хутор'].amount, 2)
        self.assertEqual(Simulation.restore(sim.save()).production.sites['амбар_хутор'].amount, 2)


class DemographyValidationVisibilityTests(unittest.TestCase):
    def test_invalid_configs_rejected_without_side_effects(self):
        base = base_config()
        mutations = [
            lambda d: d['demography'].__setitem__('unknown_key', 1),
            lambda d: d['demography']['defaults'].__setitem__('birth_per_mille', -1),
            lambda d: d['demography'].__setitem__('labor_group', 'нет_группы'),
            lambda d: d['demography']['baskets']['низ']['items'][0].__setitem__('store', 'нет_склада'),
            lambda d: d['demography']['tiers'].__setitem__('order', ['hamlet', 'hamlet']),
        ]
        for mutate in mutations:
            bad = deepcopy(base)
            mutate(bad)
            snapshot = deepcopy(bad)
            with self.assertRaises(ValueError):
                Simulation(bad)
            self.assertEqual(bad, snapshot)

    def test_visibility_in_inspect_and_context_hides_foreign_nodes(self):
        sim = Simulation(base_config())
        sim.run(3)
        west_dem = sim.inspect('запад', False)['demography']
        east_dem = sim.inspect('восток', False)['demography']
        self.assertIn('низ', west_dem)
        self.assertIn('хутор', west_dem)
        self.assertNotIn('пристань', west_dem)
        self.assertIn('пристань', east_dem)
        self.assertNotIn('хутор', east_dem)
        self.assertIn('tier', west_dem['низ'])

        sim.strategy.configure({'запад': MockAgent(), 'восток': MockAgent()}, 'wait')
        sim.run(1)
        # Контекст MockAgent построен без ошибки и рестор продолжает побайтово
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_snapshot_and_journal_tampering_rejected(self):
        sim = Simulation(base_config())
        sim.run(6)
        doc = sim.save()

        bad1 = deepcopy(doc)
        bad1['state']['demography']['base_pop']['низ'] += 5
        with self.assertRaises(ValueError):
            Simulation.restore(bad1)

        bad2 = deepcopy(doc)
        for rec in bad2['journal'][2]['entries']:
            if rec['kind'] == 'demography_state':
                rec['snapshot']['births'] += 1
                break
        with self.assertRaises(ValueError):
            Simulation.restore(bad2)

        bad3 = deepcopy(doc)
        bad3['journal'][1]['state']['demography']['base_pop']['низ'] += 3
        with self.assertRaises(ValueError):
            Simulation.restore(bad3)

        bad4 = deepcopy(doc)
        for rec in bad4['journal'][0]['entries']:
            if rec['kind'] == 'demography_basket':
                rec['basket_unserved'] = max(0, rec['basket_unserved'] - 1)
                break
        with self.assertRaises(ValueError):
            Simulation.restore(bad4)

    def test_manual_pause_resume_and_partial_days_resume(self):
        cfg = base_config()
        sim = Simulation(cfg)
        sim.strategy.configure({'запад': HumanAgent(), 'восток': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        doc = sim.save()
        self.assertIn('planning', doc)
        self.assertTrue(any(e['kind'] == 'demography_state' for e in doc['planning']))
        r = Simulation.restore(doc)
        self.assertEqual(r.save(), doc)

        cont = Simulation(cfg)
        cont.run(6)
        api_sim = Simulation(cfg)
        api_sim.run(2)
        part = api_sim.save()
        resumed = Simulation.restore(part)
        resumed.run(4)
        self.assertEqual(resumed.save(), cont.save())

    def test_cli_run_resume_replay_and_partial_days(self):
        profile = ROOT / 'profiles/demography_valley_mock.json'
        scen = ROOT / 'scenarios/demography_valley.json'
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            full, part, res, rep = tmp / 'f.json', tmp / 'p.json', tmp / 'r.json', tmp / 'rep.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *map(str, args)],
                                      capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                return proc

            cli('run', scen, '--turns', '10', '--strategy', profile, '--save', full)
            cli('run', scen, '--turns', '4', '--strategy', profile, '--save', part)
            cli('resume', part, '--turns', '6', '--strategy', profile, '--save', res)
            cli('resume', part, '--turns', '6', '--replay', full, '--save', rep)
            self.assertEqual(json.loads(res.read_text(encoding='utf-8')),
                             json.loads(full.read_text(encoding='utf-8')))
            self.assertEqual(full.read_bytes(), rep.read_bytes())

            p_full, p_part, p_res = tmp / 'pf.json', tmp / 'pp.json', tmp / 'pr.json'
            cli('run', scen, '--turns', '10', '--save', p_full)
            cli('run', scen, '--days', '77', '--save', p_part)
            doc_part = json.loads(p_part.read_text(encoding='utf-8'))
            self.assertGreater(doc_part.get('pending_days', 0), 0)
            sim_tmp = Simulation(json.loads(json.dumps(base_config())))
            until_date = (sim_tmp.start + timedelta(days=10 * sim_tmp.days_per_turn - 1)).isoformat()
            cli('resume', p_part, '--until', until_date, '--save', p_res)
            self.assertEqual(p_res.read_bytes(), p_full.read_bytes())


if __name__ == '__main__':
    unittest.main()
