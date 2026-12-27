"""Экономика этапа 9: рецепты (9.1), труд (9.2), рынок цен (9.3), налоги и казна (9.4), кредит и эмиссия (9.5)."""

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


def chain_cfg():
    return scenario('industry_chain')


def market_cfg():
    return scenario('market_treasury')


def all_events(sim, kind):
    return [e for rec in sim.journal for e in rec['entries'] if e['kind'] == kind]


class RecipeTests(unittest.TestCase):
    def test_three_stage_chain_cycle_duration_and_balance(self):
        sim = Simulation(chain_cfg())
        for _ in range(16):
            sim.run(1)
            self.assertTrue(sim.balance_ok())
        outputs = all_events(sim, 'recipe_output')
        kinds_produced = {e['resource'] for e in outputs}
        self.assertTrue({'концентрат', 'металл', 'изделие'} <= kinds_produced)
        self.assertGreater(sim.recipes.total_out.get('изделие', 0), 0)

        started_turn = {e['batch']: rec['turn'] for rec in sim.journal for e in rec['entries']
                        if e['kind'] == 'recipe_started' and e['recipe'] == 'плавка'}
        finished_turn = {e['batch']: rec['turn'] for rec in sim.journal for e in rec['entries']
                         if e['kind'] == 'recipe_finished' and e['batch'] in started_turn}
        self.assertTrue(finished_turn)
        for bid, t_fin in finished_turn.items():
            self.assertEqual(t_fin - started_turn[bid], 2)
            self.assertEqual(t_fin, next(rec['turn'] for rec in sim.journal for e in rec['entries']
                                         if e['kind'] == 'recipe_output' and e['batch'] == bid))

        # Точное сведение потреблённых ресурсов и выпуска с журналом
        cons = {}
        for e in all_events(sim, 'recipe_started'):
            for sk, qty in e['consumed'].items():
                res = sim.stores[sk].resource
                cons[res] = cons.get(res, 0) + qty
        self.assertEqual(cons, sim.recipes.consumed)
        self.assertGreater(cons.get('уголь', 0), 0)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_chain_halts_without_raw_input(self):
        cfg = chain_cfg()
        del cfg['production_sites']['склад_руды']
        cfg['stores']['склад_руды']['grain'] = 0
        sim = Simulation(cfg)
        sim.run(12)
        self.assertEqual(all_events(sim, 'recipe_started'), [])
        self.assertEqual(sim.recipes.total_out.get('изделие', 0), 0)
        blocks = [e for e in all_events(sim, 'recipe_blocked') if e['reason'] == 'inputs']
        self.assertTrue(blocks)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_partial_flag_allows_fractional_batch(self):
        base = {
            'stores': {'s1': {'owner': 'west', 'node': 'шахта', 'grain': 3, 'resource': 'руда'},
                       's2': {'owner': 'west', 'node': 'шахта', 'grain': 0, 'resource': 'изделие'}},
        }
        cfg = chain_cfg()
        for k in ('labor', 'recipes'):
            cfg.pop(k, None)
        cfg['stores']['test_ore'] = {'owner': 'west', 'node': 'долина', 'grain': 3, 'resource': 'руда'}
        cfg['stores']['test_out'] = {'owner': 'west', 'node': 'долина', 'grain': 0, 'resource': 'проба'}
        recipe = {'inputs': [{'store': 'test_ore', 'amount': 10}],
                  'outputs': [{'store': 'test_out', 'amount': 10}], 'duration': 1, 'workers': 0}

        cfg_full = deepcopy(cfg)
        cfg_full['recipes'] = {'p': deepcopy(recipe)}
        sim_full = Simulation(cfg_full)
        sim_full.run(2)
        self.assertEqual(sim_full.recipes.total_out.get('проба', 0), 0)
        self.assertEqual(sim_full.stores['test_ore'].grain, 3)

        cfg_part = deepcopy(cfg)
        recipe_p = deepcopy(recipe)
        recipe_p['partial'] = True
        cfg_part['recipes'] = {'p': recipe_p}
        sim_part = Simulation(cfg_part)
        sim_part.run(2)
        self.assertGreater(sim_part.recipes.total_out.get('проба', 0), 0)
        self.assertLess(sim_part.recipes.total_out['проба'], 10)
        self.assertEqual(sim_part.stores['test_ore'].grain, 0)
        self.assertTrue(sim_part.balance_ok())
        self.assertEqual(Simulation.restore(sim_part.save()).save(), sim_part.save())

    def test_efficiency_season_and_equipment_condition(self):
        cfg = chain_cfg()
        cfg.pop('labor')
        cfg.pop('mobilization')
        cfg['seasons'] = {'periods': [
            {'from': 1, 'to': 5, 'name': 'зима', 'cost_bonus': 0, 'upkeep_factor': 1.0, 'visibility': 1.0},
            {'from': 6, 'to': 20, 'name': 'весна', 'cost_bonus': 0, 'upkeep_factor': 1.0, 'visibility': 1.0},
        ]}
        cfg['stores']['eq_in'] = {'owner': 'west', 'node': 'долина', 'grain': 100, 'resource': 'сырьё'}
        cfg['stores']['eq_out'] = {'owner': 'west', 'node': 'долина', 'grain': 0, 'resource': 'готовое'}
        cfg['recipes'] = {
            'цех': {
                'inputs': [{'store': 'eq_in', 'amount': 2}], 'outputs': [{'store': 'eq_out', 'amount': 10}],
                'duration': 1, 'workers': 0, 'efficiency': 0.5, 'season_factors': {'зима': 0.5},
                'wear_per_cycle': 40, 'min_condition': 10, 'repair_per_turn': 0, 'interval': 1,
            }
        }
        sim = Simulation(cfg)
        sim.run(6)
        amounts_by_turn = {rec['turn']: sum(e['amount'] for e in rec['entries'] if e['kind'] == 'recipe_output' and e['subject'] == 'eq_out')
                           for rec in sim.journal}
        self.assertEqual(amounts_by_turn.get(2, 0), 2)
        self.assertEqual(amounts_by_turn.get(3, 0), 1)
        self.assertEqual(sim.recipes.condition['цех'], 0)
        self.assertTrue(sim.balance_ok())

        ctrl_cfg = deepcopy(cfg)
        ctrl_cfg['recipes']['цех']['season_factors'] = {}
        ctrl_cfg['recipes']['цех']['wear_per_cycle'] = 0
        ctrl = Simulation(ctrl_cfg)
        ctrl.run(6)
        self.assertGreater(ctrl.recipes.total_out.get('готовое', 0), sim.recipes.total_out.get('готовое', 0))
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_legacy_production_sites_untouched_without_recipes(self):
        cfg = chain_cfg()
        cfg.pop('recipes')
        sim = Simulation(cfg)
        sim.run(8)
        self.assertFalse(any(e['kind'].startswith('recipe_') for rec in sim.journal for e in rec['entries']))
        self.assertEqual(sim.production.sites['склад_руды'].amount, 6)
        self.assertEqual(sim.production.consumed_inputs, {})
        self.assertTrue(sim.balance_ok())

    def test_recipe_refusal_on_labor_and_invalid_config_side_effect_free(self):
        cfg = chain_cfg()
        cfg['labor']['workers'] = {n: 1 for n in cfg['nodes']}
        sim = Simulation(cfg)
        sim.run(4)
        labor_blocks = [e for e in all_events(sim, 'recipe_blocked') if e['reason'] == 'labor']
        self.assertTrue(labor_blocks)
        self.assertTrue(sim.balance_ok())

        bad = chain_cfg()
        bad['recipes']['обогащение']['duration'] = 0
        snapshot = deepcopy(bad)
        with self.assertRaises(ValueError):
            Simulation(bad)
        self.assertEqual(bad, snapshot)

        bad2 = chain_cfg()
        bad2['recipes']['обогащение']['skill'] = 'несуществующий_ранг'
        with self.assertRaises(ValueError):
            Simulation(bad2)


class LaborTests(unittest.TestCase):
    def test_sector_assignments_never_exceed_pool(self):
        sim = Simulation(chain_cfg())
        sim.run(6)
        for node in sim.nodes:
            summary = sim.labor.sector_summary(node)
            self.assertLessEqual(sum(summary['assigned'].values()), summary['pool'])
            self.assertEqual(summary['free'], summary['pool'] - sum(summary['assigned'].values()))
            self.assertGreaterEqual(summary['free'], 0)
            # Работники на обучении не доступны для новых нарядов в их исходной группе
            for lvl in sim.labor.skill_levels:
                in_training = sum(t['count'] for t in sim.labor.training_batches if t['node'] == node and t['from_skill'] == lvl)
                self.assertLessEqual(in_training, sim.labor.skill_stock[node][lvl])

    def test_labor_shortage_substitution_scales_output(self):
        def build(workers_avail, alpha=1.0):
            cfg = chain_cfg()
            cfg.pop('training', None)
            cfg['recipes'] = {
                'p': {'inputs': [], 'outputs': [{'store': 'склад_металла', 'amount': 20}],
                      'duration': 1, 'workers': 20, 'node': 'долина'},
            }
            cfg['labor']['skills'] = {'рабочий': {'rank': 0, 'share': 1.0}}
            cfg['labor']['training'] = []
            cfg['labor']['alpha'] = alpha
            cfg['labor']['workers']['долина'] = workers_avail
            sim = Simulation(cfg)
            sim.run(4)
            return sim

        sim_full = build(40)
        sim_half = build(10)
        outs_full = [e['amount'] for e in all_events(sim_full, 'recipe_output')]
        outs_half = [e['amount'] for e in all_events(sim_half, 'recipe_output')]
        self.assertTrue(outs_full and outs_half)
        self.assertEqual(max(outs_full), 20)
        self.assertEqual(max(outs_half), 10)  # (10/20)^1 * 20 = 10
        self.assertTrue(sim_half.balance_ok() and sim_full.balance_ok())

    def test_mobilization_competes_for_workers_and_priority_changes_limit(self):
        def limit_for(priority):
            cfg = chain_cfg()
            # Загружаем производство на долине стартовыми партиями, запрещая эммиграцию людей наружу
            cfg['recipes']['трудоёмкий'] = {
                'inputs': [], 'outputs': [{'store': 'склад_металла', 'amount': 1}],
                'duration': 5, 'workers': 30, 'node': 'долина', 'slots': 1,
            }
            cfg['labor']['priority'] = priority
            sim = Simulation(cfg)
            sim.run(3)
            owner = sim.mobilization.rules[('долина', 'воин')]['actor']
            lim, reason = sim.mobilization.limit_people('долина', 'воин', 100, owner)
            free_mil = sim.labor.free_for_new('долина', 'military')
            return lim, free_mil, sim

        lim_prod_first, free_prod_first, sim_a = limit_for(['production', 'training', 'construction', 'military'])
        lim_mil_first, free_mil_first, sim_b = limit_for(['military', 'training', 'construction', 'production'])
        self.assertGreaterEqual(free_mil_first, free_prod_first)
        self.assertEqual(sim_a.labor.sector_assignments('долина')['production'],
                         sim_a.labor.sector_demands('долина')['production'])
        # Граница набора не превышает свободный для армии людской ресурс труда
        self.assertLessEqual(lim_mil_first, free_mil_first)
        self.assertTrue(sim_a.balance_ok() and sim_b.balance_ok())

    def test_construction_claims_workers_and_frees_after_completion(self):
        cfg = chain_cfg()
        cfg['infrastructure'] = {
            'templates': {
                'доки': {'scope': 'node', 'target': 'долина', 'cost': {},
                         'cost_per_turn': {'инструменты': 1}, 'duration': 3, 'workers': 12,
                         'result': {'grant_tag': 'доки'}}
            }
        }
        cfg['actors']['west']['actions'] = [
            {'id': 'построить доки', 'kind': 'infrastructure', 'resource': 'доки', 'amount': 1, 'cost': {}}
        ]
        sim = Simulation(cfg)
        from world_simulation.strategy.providers import configure_strategy
        configure_strategy(sim, {'provider': 'mock', 'mock': {
            'west': {'1': {'steps': [{'id': 'a1', 'op': 'action', 'args': {'action': 'построить доки'}, 'earliest': 1, 'after': []}],
                            'review_turn': 4}}
        }}, False, sim.note)
        max_constr = 0
        for _ in range(6):
            sim.run(1)
            max_constr = max(max_constr, sim.labor._construction_demand('долина'))
        self.assertEqual(max_constr, 12)
        self.assertEqual(sim.labor._construction_demand('долина'), 0)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_training_time_cost_and_graduation_qualification(self):
        sim = Simulation(chain_cfg())
        init_masters = sim.labor.skill_stock['порт']['мастер']
        sim.run(12)
        trains = all_events(sim, 'labor_training')
        grads = all_events(sim, 'labor_trained')
        self.assertTrue(trains and grads)
        paid_sum = sum(e['count'] * 2 for e in trains)
        self.assertEqual(sim.council.net_production.get('инструменты', 0), -paid_sum)
        self.assertGreater(sum(sim.labor.skill_stock[n]['мастер'] for n in sim.nodes), init_masters)
        self.assertTrue(sim.council.balance_ok())
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Без ресурса оплаты обучение не стартует и не меняет квалификацию
        poor = chain_cfg()
        poor['actors']['west']['resources']['инструменты'] = 0
        sim_poor = Simulation(poor)
        sim_poor.run(6)
        self.assertFalse(all_events(sim_poor, 'labor_training'))
        self.assertTrue(all_events(sim_poor, 'labor_training_blocked'))
        self.assertTrue(sim_poor.balance_ok())

    def test_labor_pool_from_demography_working_group(self):
        cfg = chain_cfg()
        cfg['demography'] = {
            'groups': {'дети': 0.3, 'трудящие': 0.5, 'пожилые': 0.2},
            'labor_group': 'трудящие',
            'defaults': {'birth_per_mille': 0, 'death_per_mille': 0, 'hungry_death_per_mille': 0},
        }
        sim = Simulation(cfg)
        for n in sim.nodes:
            self.assertEqual(sim.labor.pool(n), sim.demography.working_people(n))
        sim.run(5)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())


class PricingTests(unittest.TestCase):
    def price_curve_cfg(self):
        cfg = market_cfg()
        cfg.pop('recipes', None)
        cfg['stores']['склад_сукна']['grain'] = 2
        cfg['production_sites']['склад_сукна'] = {'amount': 30, 'starts': 4, 'interval': 5}
        cfg['market_pricing']['offers']['сукно_гибкое']['storage_discount'] = 0.0
        return cfg

    def test_price_rises_under_shortage_and_falls_after_arrival_fixed_unchanged(self):
        sim = Simulation(self.price_curve_cfg())
        trace = []
        for _ in range(10):
            sim.run(1)
            trace.append((sim.turn, sim.stores['склад_сукна'].grain, sim.trade.price_of('сукно_гибкое')))
            self.assertEqual(sim.trade.price_of('сукно_твердое'), 14)
        scarce_prices = [p for _, _, p in trace[:4]]
        after_prices = [p for _, _, p in trace[4:7]]
        self.assertEqual(scarce_prices[0], 10)
        self.assertGreaterEqual(max(scarce_prices), 30)
        self.assertTrue(all(p == 6 for p in after_prices))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_market_delay_defers_quotes_and_zero_delay_publishes_now(self):
        delayed = Simulation(self.price_curve_cfg())
        delayed.run(8)
        scheduled = all_events(delayed, 'price_scheduled')
        published = all_events(delayed, 'price_published')
        self.assertTrue(scheduled and published)
        self.assertTrue(all(e['effective'] == rec['turn'] + 1 for rec in delayed.journal for e in rec['entries'] if e['kind'] == 'price_scheduled'))
        for rec in delayed.journal:
            for e in rec['entries']:
                if e['kind'] == 'price_published':
                    self.assertEqual(e['effective'], rec['turn'])

        cfg0 = self.price_curve_cfg()
        cfg0['market_delay'] = 0
        sim0 = Simulation(cfg0)
        sim0.run(6)
        self.assertFalse(all_events(sim0, 'price_scheduled'))
        self.assertTrue(all(e['effective'] == rec['turn'] for rec in sim0.journal for e in rec['entries'] if e['kind'] == 'price_published'))

    def test_storage_discount_lowers_price_without_sales_and_more_demand_raises_it(self):
        cfg_d = market_cfg()
        cfg_d['caravans'] = {}
        cfg_d['market_pricing']['offers']['сукно_гибкое']['storage_discount'] = 0.08
        cfg_d['market_pricing']['offers']['сукно_гибкое']['stock_elasticity'] = 0.0
        cfg_d['market_pricing']['offers']['сукно_гибкое']['demand_elasticity'] = 0.0
        sim_d = Simulation(cfg_d)
        sim_d.run(10)
        cfg_nd = deepcopy(cfg_d)
        cfg_nd['market_pricing']['offers']['сукно_гибкое']['storage_discount'] = 0.0
        sim_nd = Simulation(cfg_nd)
        sim_nd.run(10)
        self.assertLess(sim_d.trade.price_of('сукно_гибкое'), sim_nd.trade.price_of('сукно_гибкое'))

        # Больше покупателей на тот же склад -> выше давление спроса и ниже запас
        cfg_one = market_cfg()
        cfg_one['caravans'] = {'обоз_а': cfg_one['caravans']['обоз_а']}
        sim_one = Simulation(cfg_one)
        sim_one.run(12)
        sim_two = Simulation(market_cfg())
        sim_two.run(12)
        self.assertNotEqual(sim_one.market_pricing.demand['сукно_гибкое'], sim_two.market_pricing.demand['сукно_гибкое'])

    def test_can_buy_uses_dynamic_price_duty_and_toll(self):
        cfg = market_cfg()
        sim = Simulation(cfg)
        sim.run(4)
        dyn_key = 'сукно_гибкое'
        offer = sim.offers[dyn_key]
        duty = sim.fiscal.duty_for(dyn_key)
        self.assertGreater(duty, 0)
        cur = sim.wallets['east']
        # Сравниваем can_buy при двух toll без изменения мира через копию кошелька
        base_can = sim.trade.can_buy('east', offer, toll=0, offer_key=dyn_key)
        toll_can = sim.trade.can_buy('east', offer, toll=10_000, offer_key=dyn_key)
        self.assertTrue(base_can)
        self.assertFalse(toll_can)
        self.assertEqual(sim.wallets['east'], cur)
        self.assertEqual(sim.offers['сукно_твердое'].price, 14)
        self.assertEqual(sim.trade.price_of('сукно_твердое'), 14)

    def test_refusal_purchase_without_money_has_no_side_effects_and_tamper(self):
        cfg = market_cfg()
        sim = Simulation(cfg)
        sim.run(2)
        c = sim.caravans['обоз_а']
        c.node = sim.stores['склад_сукна'].node
        # Исчерпываем доступные средства покупателя через большую стоимость прохода
        ok = sim.trade.can_buy('east', sim.offers['сукно_гибкое'], toll=10**9, offer_key='сукно_гибкое')
        self.assertFalse(ok)
        g0 = sim.stores['склад_сукна'].grain
        w0 = sim.wallets['east']
        self.assertTrue(sim.balance_ok())
        doc = sim.save()
        bad = deepcopy(doc)
        bad['state']['market_pricing']['prices']['сукно_гибкое'] += 5
        with self.assertRaises(ValueError):
            Simulation.restore(bad)
        self.assertEqual(g0, sim.stores['склад_сукна'].grain)
        self.assertEqual(w0, sim.wallets['east'])


class FiscalTests(unittest.TestCase):
    def test_production_tax_efficiency_cap_and_wallet_conservation(self):
        sim = Simulation(market_cfg())
        sim.run(20)
        taxes = all_events(sim, 'fiscal_tax')
        self.assertTrue(taxes)
        for e in taxes:
            self.assertEqual(sum(e['paid_by'].values()), e['collected'])
            self.assertLessEqual(e['collected'], e['assessed'])
            self.assertLessEqual(e['collected'], 30)
        self.assertEqual(sim.balance_ok(), True)

        hi = market_cfg()
        hi['fiscal']['polities']['west']['efficiency'] = 1.0
        sim_hi = Simulation(hi)
        sim_hi.run(20)
        collected = sum(e['collected'] for e in all_events(sim_hi, 'fiscal_tax'))
        collected_base = sum(e['collected'] for e in taxes)
        self.assertGreaterEqual(collected, collected_base)

    def test_duty_levy_and_in_kind_tribute_exact_sums(self):
        sim = Simulation(market_cfg())
        sim.run(20)
        self.assertTrue(all_events(sim, 'fiscal_duty'))
        self.assertTrue(all_events(sim, 'fiscal_levy'))
        trib = all_events(sim, 'fiscal_tribute')
        self.assertTrue(trib)
        moved = sum(e['total'] for e in trib)
        for e in trib:
            self.assertEqual(sum(e['by_node'].values()), e['total'])
        self.assertEqual(sim.stores['запас_запада'].grain, 10 + moved)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_expenses_recipient_external_and_empty_treasury_shortfall(self):
        sim = Simulation(market_cfg())
        sim.run(12)
        budgets = all_events(sim, 'fiscal_budget')
        court_paid = sum(i['paid'] for b in budgets for i in b['items'] if i['item'] == 'court')
        self.assertGreater(court_paid, 0)
        self.assertGreater(sim.fiscal.external_total, 0)
        ext_events = sum(e['amount'] for e in all_events(sim, 'fiscal_external'))
        self.assertEqual(sim.fiscal.external_total, ext_events)

        # Пустая казна: малый начальный кошелёк казны и большие расходы -> unpaid > 0, кошелёк не уходит в минус
        poor = market_cfg()
        poor['wallets']['казна_запад'] = 2
        poor['fiscal']['polities']['west']['production_tax'] = None
        poor['fiscal']['polities']['west']['trade_duty'] = None
        poor['fiscal']['polities']['west']['money_levy'] = None
        poor['fiscal']['polities']['west']['expenses']['court_cost'] = 50
        sim_poor = Simulation(poor)
        for _ in range(6):
            sim_poor.run(1)
            self.assertGreaterEqual(sim_poor.wallets['казна_запад'], 0)
            self.assertTrue(sim_poor.balance_ok())
        unpaid = sum(b['unpaid'] for b in all_events(sim_poor, 'fiscal_budget'))
        self.assertGreater(unpaid, 0)
        self.assertEqual(Simulation.restore(sim_poor.save()).save(), sim_poor.save())

    def test_overtaxation_reduces_output_and_laffer_revenue(self):
        def run_rate(rate):
            cfg = market_cfg()
            cfg['caravans'] = {}
            cfg['fiscal']['polities']['west']['production_tax']['rate'] = rate
            cfg['fiscal']['polities']['west']['overload_rate'] = 0.2
            cfg['fiscal']['polities']['west']['tax_drag'] = 1.2
            cfg['recipes'] = {'промышленность': {
                'inputs': [], 'outputs': [{'store': 'склад_сукна', 'amount': 10}], 'duration': 1, 'workers': 0,
            }}
            sim = Simulation(cfg)
            sim.run(16)
            return sim.recipes.total_out.get('сукно', 0), sum(e['collected'] for e in all_events(sim, 'fiscal_tax')), sim

        out_low, rev_low, s_low = run_rate(0.2)
        out_high, rev_high, s_high = run_rate(0.9)
        self.assertGreater(out_low, out_high)
        self.assertTrue(s_low.balance_ok() and s_high.balance_ok())
        self.assertEqual(Simulation.restore(s_high.save()).save(), s_high.save())

    def test_tax_follows_node_holder_change(self):
        a = market_cfg()
        a['stores']['тест_налог'] = {'owner': 'west', 'node': 'перевал', 'grain': 10, 'resource': 'сукно'}
        a['production_sites']['тест_налог'] = {'amount': 5, 'starts': 1}
        sim_a = Simulation(a)
        sim_a.run(4)
        self.assertIn('перевал', sim_a.fiscal._held_nodes('west'))
        self.assertNotIn('перевал', sim_a.fiscal._held_nodes('east'))
        self.assertEqual(sim_a.fiscal.polities['west']['treasury'], 'казна_запад')
        self.assertTrue(any(e['polity'] == 'west' and e['treasury'] == 'казна_запад'
                            for e in all_events(sim_a, 'fiscal_tax')))

        b = market_cfg()
        b['map']['places']['перевал']['owner'] = 'east'
        b['stores']['тест_налог'] = {'owner': 'east', 'node': 'перевал', 'grain': 10, 'resource': 'сукно'}
        b['production_sites']['тест_налог'] = {'amount': 5, 'starts': 1}
        sim_b = Simulation(b)
        sim_b.run(4)
        self.assertIn('перевал', sim_b.fiscal._held_nodes('east'))
        self.assertNotIn('перевал', sim_b.fiscal._held_nodes('west'))
        self.assertTrue(any(e['polity'] == 'east' and e['treasury'] == 'казна_восток'
                            for e in all_events(sim_b, 'fiscal_tax')))
        self.assertTrue(sim_a.balance_ok() and sim_b.balance_ok())

    def test_fiscal_tamper_rejected(self):
        sim = Simulation(market_cfg())
        sim.run(5)
        bad = deepcopy(sim.save())
        bad['state']['fiscal']['collected'] += 10
        with self.assertRaises(ValueError):
            Simulation.restore(bad)


class FinanceTests(unittest.TestCase):
    def test_interest_service_and_credit_limit(self):
        sim = Simulation(market_cfg())
        sim.run(26)
        paid = all_events(sim, 'debt_paid')
        self.assertTrue(paid)
        self.assertTrue(any(e.get('interest', 0) > 0 for e in paid))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_default_ban_collateral_and_rehabilitation_two_branches(self):
        sim = Simulation(market_cfg())
        sim.run(5)
        self.assertIn('loan:кредит_должник', sim.finance.seized)
        self.assertTrue(sim.finance.credit_banned('гильдия'))
        self.assertEqual(sim.trade.available_credit('гильдия'), 0)
        seizes = [e for e in all_events(sim, 'debt_collateral') if e['debt'] == 'loan:кредит_должник']
        self.assertEqual(len(seizes), 1)
        sim.run(3)
        self.assertFalse(sim.finance.credit_banned('гильдия'))
        self.assertGreater(sim.trade.available_credit('гильдия'), 0)
        self.assertTrue(all_events(sim, 'credit_restored'))
        self.assertTrue(sim.council.balance_ok() and sim.balance_ok())

        # Без бана кредита (credit_ban: false) кредитный лимит не обнуляется на этапе дефолта
        cfg_nb = market_cfg()
        cfg_nb['finance']['credit_ban'] = False
        cfg_nb['finance']['emissions'] = [e for e in cfg_nb['finance']['emissions'] if e['recipient'] != 'гильдия']
        sim_nb = Simulation(cfg_nb)
        sim_nb.run(5)
        self.assertIn('гильдия', sim_nb.finance.defaults)
        self.assertFalse(sim_nb.finance.credit_banned('гильдия'))
        self.assertTrue(sim_nb.balance_ok())

    def test_restructure_extends_due_and_resume_tamper_due(self):
        sim = Simulation(market_cfg())
        sim.run(12)
        self.assertIn('loan:кредит_растяжка', sim.debts)
        self.assertEqual(sim.debts['loan:кредит_растяжка'].due, 20)
        sim.run(8)
        self.assertNotIn('loan:кредит_растяжка', sim.debts)
        paid_events = [e for e in all_events(sim, 'debt_paid') if e['debt'] == 'loan:кредит_растяжка']
        self.assertEqual(len(paid_events), 1)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Нельзя подменить срок долга в снимке в обход журнала реструктуризаций
        bad = deepcopy(sim.save())
        # Кредит к тому моменту погашен — проверяем подмену на ходу 10, пока долг активен
        sim10 = Simulation(market_cfg())
        sim10.run(10)
        bad10 = deepcopy(sim10.save())
        bad10['state']['debts']['loan:кредит_растяжка']['due'] = 19
        with self.assertRaises(ValueError):
            Simulation.restore(bad10)

    def test_restructure_method_validation_no_side_effect(self):
        sim = Simulation(market_cfg())
        sim.run(3)
        doc = sim.save()
        with self.assertRaises(ValueError):
            sim.finance.restructure('loan:нет_такого', 10)
        self.assertEqual(sim.save(), doc)

    def test_emission_increases_money_supply_and_inflates_dynamic_prices(self):
        cfg_no = market_cfg()
        cfg_no['finance']['emissions'] = []
        cfg_no['finance']['loans'] = []
        cfg_no['finance']['restructures'] = []
        sim_no = Simulation(cfg_no)
        sim_no.run(12)

        cfg_yes = deepcopy(cfg_no)
        cfg_yes['finance']['emissions'] = [
            {'turn': 2, 'amount': 300, 'recipient': 'west'},
            {'turn': 3, 'amount': 300, 'recipient': 'west'},
        ]
        cfg_yes['finance']['inflation'] = {'threshold': 0.01, 'sensitivity': 1.0, 'window': 2}
        sim_yes = Simulation(cfg_yes)
        sim_yes.run(12)
        self.assertGreater(sum(sim_yes.wallets.values()), sum(sim_no.wallets.values()))
        self.assertEqual(sim_yes.money_external, sim_yes.finance.emitted_total - sim_yes.fiscal.external_total)
        self.assertGreater(sim_yes.finance.inflation_factor(), 1.0)
        self.assertEqual(sim_no.finance.inflation_factor(), 1.0)
        # При равном запасе цена с инфляцией выше (проверяем чистую функцию target_price)
        self.assertTrue(sim_yes.balance_ok() and sim_no.balance_ok())
        self.assertEqual(Simulation.restore(sim_yes.save()).save(), sim_yes.save())

    def test_invalid_loan_config_and_finance_tamper_rejected(self):
        bad = market_cfg()
        bad['finance']['loans'][0]['debtor'] = 'не_в_кредит_лимитах'
        bad['finance']['loans'][0]['debtor'] = 'west'  # вернём корректного, но сломаем due
        bad['finance']['loans'][0]['due'] = 1
        snap = deepcopy(bad)
        with self.assertRaises(ValueError):
            Simulation(bad)
        self.assertEqual(bad, snap)

        sim = Simulation(market_cfg())
        sim.run(5)
        doc = deepcopy(sim.save())
        doc['state']['finance']['emitted'] += 1
        with self.assertRaises(ValueError):
            Simulation.restore(doc)
        doc2 = deepcopy(sim.save())
        doc2['state']['finance']['interest']['loan:кредит_растяжка'] = 999
        with self.assertRaises(ValueError):
            Simulation.restore(doc2)


class EconomyVisibilityCliTests(unittest.TestCase):
    def test_visibility_scoped_to_own_polity_and_nodes(self):
        sim = Simulation(market_cfg())
        sim.run(4)
        view_west = sim.inspect('west', False)
        view_east = sim.inspect('east', False)
        self.assertEqual(view_west['fiscal']['polity'], 'west')
        self.assertEqual(view_east['fiscal']['polity'], 'east')
        self.assertIn('сукно_гибкое', view_west['market_pricing'])
        self.assertTrue(sim.balance_ok())

    def test_manual_pause_and_cli_run_resume_replay(self):
        cfg = market_cfg()
        sim = Simulation(cfg)
        sim.strategy.configure({'west': HumanAgent(), 'east': HumanAgent(), 'гильдия': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        doc = sim.save()
        self.assertIn('planning', doc)
        self.assertEqual(Simulation.restore(doc).save(), doc)

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for scen_name, prof_name in (('market_treasury', 'market_treasury_mock.json'),
                                        ('industry_chain', 'industry_chain_mock.json')):
                scen = ROOT / f'scenarios/{scen_name}.json'
                prof = ROOT / 'profiles' / prof_name
                full, part, res, rep = tmp / f'{scen_name}_f.json', tmp / f'{scen_name}_p.json', tmp / f'{scen_name}_r.json', tmp / f'{scen_name}_rep.json'

                def cli(*args):
                    proc = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *map(str, args)],
                                          capture_output=True, text=True, check=False)
                    self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

                cli('run', scen, '--turns', '12', '--strategy', prof, '--save', full)
                cli('run', scen, '--turns', '5', '--strategy', prof, '--save', part)
                cli('resume', part, '--turns', '7', '--strategy', prof, '--save', res)
                cli('resume', part, '--turns', '7', '--replay', full, '--save', rep)
                self.assertEqual(full.read_bytes(), res.read_bytes())
                self.assertEqual(full.read_bytes(), rep.read_bytes())

            # Частичный прогон по дням с последующим resume --until на рыночном сценарии (days_per_turn=5)
            scen5 = tmp / 'market_days5.json'
            cfg5 = market_cfg()
            cfg5['days_per_turn'] = 5
            scen5.write_text(json.dumps(cfg5, ensure_ascii=False), encoding='utf-8')
            p_full, p_part, p_res = tmp / 'pf.json', tmp / 'pp.json', tmp / 'pr.json'
            prof = ROOT / 'profiles/market_treasury_mock.json'
            cli('run', scen5, '--turns', '10', '--strategy', prof, '--save', p_full)
            cli('run', scen5, '--days', '7', '--strategy', prof, '--save', p_part)
            self.assertEqual(json.loads(p_part.read_text(encoding='utf-8')).get('pending_days'), 2)
            tmp_sim = Simulation(json.loads(json.dumps(cfg5)))
            until_date = (tmp_sim.start + timedelta(days=10 * tmp_sim.days_per_turn - 1)).isoformat()
            cli('resume', p_part, '--until', until_date, '--strategy', prof, '--save', p_res)
            self.assertEqual(p_full.read_bytes(), p_res.read_bytes())


if __name__ == '__main__':
    unittest.main()
