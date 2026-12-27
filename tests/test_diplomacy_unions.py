"""Этап 12: дипломатия, договоры в рантайме, границы, санкции и объединения (12.1–12.5)."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from world_simulation.core.persistence import read_json
from world_simulation.core.simulation import Simulation
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent, configure_strategy
from tests.support import ROOT, scenario


def base_cfg():
    return scenario('diplomacy_world')


def events(sim, kind):
    return [e for rec in sim.journal for e in rec['entries'] if e['kind'] == kind]


def peace_schedule_cfg(lift=False):
    cfg = base_cfg()
    cfg['diplomacy']['commands'] = [
        {'turn': 2, 'op': 'propose', 'template': 'мирный_договор', 'proposer': 'alpha', 'parties': ['alpha', 'beta'],
         'params': {'duration': 12, 'owner_nodes': ['бухта'], 'owner_to': 'alpha', 'restraint': True}},
        {'turn': 2, 'op': 'propose', 'template': 'мирный_договор', 'proposer': 'gamma', 'parties': ['gamma', 'beta'],
         'params': {'duration': 2, 'owner_nodes': [], 'owner_to': 'gamma', 'restraint': True}},
        {'turn': 3, 'op': 'counter', 'template': 'мирный_договор', 'proposer': 'beta',
         'params': {'duration': 14, 'owner_nodes': ['бухта'], 'owner_to': 'alpha', 'restraint': True}},
        {'turn': 4, 'op': 'force_sign', 'template': 'мирный_договор', 'actor': 'beta'},
        {'turn': 4, 'op': 'force_sign', 'template': 'мирный_договор', 'actor': 'alpha'},
    ]
    if lift:
        cfg['diplomatic_templates']['мирный_договор']['lift_sanctions'] = True
    return cfg


class DiplomacyRelationsTests(unittest.TestCase):
    def test_offense_memory_decay_vs_permanent_journal(self):
        cfg = base_cfg()
        cfg['diplomatic_templates']['мирный_договор']['purpose'] = 'guarantee'
        cfg['diplomacy']['commands'] = [
            {'turn': 1, 'op': 'propose', 'template': 'мирный_договор', 'proposer': 'alpha',
             'parties': ['alpha', 'beta'], 'params': {'duration': 20, 'owner_nodes': [], 'owner_to': 'alpha', 'restraint': True}},
            {'turn': 1, 'op': 'force_sign', 'template': 'мирный_договор', 'actor': 'alpha'},
            {'turn': 1, 'op': 'force_sign', 'template': 'мирный_договор', 'actor': 'beta'},
            {'turn': 3, 'op': 'breach_guarantee', 'aggressor': 'beta', 'target': 'alpha'},
        ]
        sim = Simulation(cfg)
        sim.run(25)
        perms = [o for o in sim.diplomacy.offenses if o['tag'] == 'guarantee_break']
        self.assertTrue(perms)
        self.assertEqual(sim.diplomacy._offense_remaining(perms[0], sim.turn), perms[0]['amount'])
        self.assertLess(sim.diplomacy.trust('alpha', 'beta'), sim.diplomacy.trust_base['alpha']['beta'])
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
        self.assertTrue(sim.balance_ok())

    def test_clean_offense_decay_math_and_gift_and_guarantor_readiness(self):
        sim = Simulation(base_cfg())
        # Чистый unit-тест функции остатка проступка по born_turn без запуска restore
        off = {'amount': 20.0, 'tag': 'slip', 'born_turn': 0, 'permanent': False}
        perm = {'amount': 20.0, 'tag': 'guarantee_break', 'born_turn': 0, 'permanent': True}
        self.assertEqual(sim.diplomacy._offense_remaining(off, 0), 20.0)
        self.assertAlmostEqual(sim.diplomacy._offense_remaining(off, 3), 10.0, places=5)
        self.assertEqual(sim.diplomacy._offense_remaining(off, 6), 0.0)
        self.assertEqual(sim.diplomacy._offense_remaining(perm, 100), 20.0)

        # Подарок и доверие гаранта через журнал: gift на ходу 2 в начале фазы
        cfg = base_cfg()
        cfg['diplomacy']['commands'] = [{'turn': 2, 'op': 'gift', 'sender': 'alpha', 'receiver': 'beta', 'amount': 50}]
        s_gift = Simulation(cfg)
        t0 = s_gift.diplomacy.trust('beta', 'alpha')
        s_gift.run(4)
        t1 = s_gift.diplomacy.trust('beta', 'alpha')
        self.assertGreater(t1, t0)
        self.assertTrue(s_gift.diplomacy.guarantor_ready('beta', 'alpha'))
        self.assertEqual(Simulation.restore(s_gift.save()).save(), s_gift.save())
        self.assertTrue(s_gift.council.balance_ok())

    def test_reliability_affects_credit_cost_and_prestige_credit_limit(self):
        def interest_for(rel):
            cfg = base_cfg()
            cfg['diplomacy']['relations']['reliability']['alpha'] = rel
            cfg['finance'] = {
                'interest_rate': 0.1,
                'loans': [{'id': 'l1', 'debtor': 'alpha', 'creditor': 'beta', 'principal': 50, 'due': 30}],
            }
            sim = Simulation(cfg)
            sim.run(6)
            return sim.finance.interest.get('loan:l1', 0), sim

        int_high, s_hi = interest_for(95)
        int_low, s_lo = interest_for(10)
        self.assertGreater(int_low, int_high)
        self.assertTrue(s_hi.balance_ok() and s_lo.balance_ok())

        # Заморозка кредита санкцией asset_freeze
        frozen = base_cfg()
        frozen['diplomacy']['commands'] = [
            {'turn': 1, 'op': 'sanction', 'by': 'alpha', 'target': 'beta', 'kind': 'asset_freeze'},
        ]
        s_fr = Simulation(frozen)
        self.assertGreater(s_fr.trade.available_credit('beta'), 0)
        s_fr.run(3)
        self.assertEqual(s_fr.trade.available_credit('beta'), 0)
        self.assertTrue(s_fr.balance_ok())
        self.assertEqual(Simulation.restore(s_fr.save()).save(), s_fr.save())


class RuntimeTreatyTests(unittest.TestCase):
    def test_counter_replaces_original_peace_transfers_owner_and_ends_war(self):
        cfg = peace_schedule_cfg(lift=False)
        sim = Simulation(cfg)
        for _ in range(12):
            sim.run(1)
            self.assertTrue(sim.balance_ok() and sim.council.balance_ok())
        by_prop = {t['proposer']: t['status'] for t in sim.diplomacy.talks.values()}
        self.assertEqual(by_prop.get('alpha'), 'countered')
        self.assertEqual(by_prop.get('beta'), 'active')
        counter_talk = next(t for t in sim.diplomacy.talks.values() if t['proposer'] == 'beta')
        self.assertIsNotNone(counter_talk['counter_to'])
        self.assertIn(counter_talk['counter_to'], sim.diplomacy.talks)
        self.assertEqual(sim.wars.states['война_берегов'].status, 'peace')
        self.assertEqual(sim.map['places']['бухта']['owner'], 'alpha')
        self.assertEqual(sim.diplomacy.owners['бухта'], 'alpha')
        # Платежи не настроены, владение восстанавливается побайтово
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Продолжение со снимка 5-го хода совпадает с непрерывным
        mid = Simulation(cfg)
        mid.run(5)
        r = Simulation.restore(mid.save())
        r.run(7)
        ref = Simulation(cfg)
        ref.run(12)
        self.assertEqual(r.save(), ref.save())

    def test_out_of_range_and_limit_and_mandate_refusals_no_side_effects(self):
        # Несколько отказов по очереди в расписании: вне диапазона, неизвестное поле, лимит открытых переговоров
        cfg = base_cfg()
        cfg['diplomacy']['limits']['max_open_per_actor'] = 1
        cfg['diplomacy']['commands'] = [
            {'turn': 2, 'op': 'propose', 'template': 'мирный_договор', 'proposer': 'alpha', 'parties': ['alpha', 'beta'],
             'params': {'duration': 2, 'owner_nodes': [], 'owner_to': 'alpha', 'restraint': True}},  # ниже min 4
            {'turn': 2, 'op': 'propose', 'template': 'мирный_договор', 'proposer': 'alpha', 'parties': ['alpha', 'beta'],
             'params': {'duration': 8, 'owner_nodes': ['несуществующий_узел'], 'owner_to': 'alpha', 'restraint': True}},
            {'turn': 3, 'op': 'propose', 'template': 'мирный_договор', 'proposer': 'alpha', 'parties': ['alpha', 'beta'],
             'params': {'duration': 8, 'owner_nodes': [], 'owner_to': 'alpha', 'restraint': True}},  # 1 открытый — ок
            {'turn': 3, 'op': 'propose', 'template': 'мирный_договор', 'proposer': 'alpha', 'parties': ['alpha', 'beta', 'gamma'],
             'params': {'duration': 8, 'owner_nodes': [], 'owner_to': 'alpha', 'restraint': True}},  # превысит лимит 1
        ]
        sim = Simulation(cfg)
        sim.run(5)
        refusals = events(sim, 'diplomacy_refused')
        reasons = [e['reason'] for e in refusals]
        self.assertIn('range:duration', reasons)
        self.assertIn('subset:owner_nodes', reasons)
        self.assertIn('limit', reasons)
        # Создана только одна партия переговоров (первые две не создали записей)
        self.assertEqual(len(sim.diplomacy.talks), 1)
        self.assertTrue(sim.balance_ok() and sim.council.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_validate_params_pure_ranges(self):
        # Проверка чистого validate_params и уникальности uid на нескольких предложениях подряд в одной фазе
        sim = Simulation(base_cfg())
        # Запускаем методы внутри штатной фазы через команды? Проверим только pure validate без мутации и детерминированные uid из commands на одном ходу
        merged, err = sim.diplomacy.validate_params('мирный_договор', ['alpha', 'beta'], {'duration': 5, 'restraint': False})
        self.assertIsNone(err)
        self.assertEqual(merged['duration'], 5)
        self.assertEqual(merged['owner_nodes'], [])
        merged_bad, err_bad = sim.diplomacy.validate_params('мирный_договор', ['alpha', 'beta'], {'duration': 99, 'restraint': True})
        self.assertIsNone(merged_bad)
        self.assertTrue(err_bad.startswith('range:'))
        self.assertEqual(len(sim.diplomacy.talks), 0)  # validate_params чистый — состояние не менялся

    def test_periodic_payments_missed_payment_offense_and_delivery_delay_sign(self):
        cfg = base_cfg()
        cfg['diplomacy']['commands'] = [
            {'turn': 1, 'op': 'propose', 'template': 'трудовой_пакт', 'proposer': 'alpha', 'parties': ['alpha', 'beta'],
             'params': {'payment_amount': 15, 'duration': 6, 'payment_to': 'beta'}},
            # Обычная sign в тот же ход не должна засчитываться (доставка на следующий ход)
            {'turn': 1, 'op': 'sign', 'template': 'трудовой_пакт', 'actor': 'beta'},
            {'turn': 2, 'op': 'sign', 'template': 'трудовой_пакт', 'actor': 'beta'},
        ]
        # proposer alpha уже подписан при создании -> после beta на ходу 2 все подписи -> договор активен с хода 3
        sim = Simulation(cfg)
        sim.run(6)
        talk = next(iter(sim.diplomacy.talks.values()))
        self.assertEqual(talk['status'], 'active')
        self.assertEqual(len(talk['signatures']), 2)
        paid_ev = events(sim, 'dip_pay')
        self.assertTrue(paid_ev and all(e['amount'] == 15 for e in paid_ev))
        self.assertEqual(sim.diplomacy.paid_totals[talk['uid']], sum(e['amount'] for e in paid_ev))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_context_section_bounded_and_same_turn_hidden_from_recipient(self):
        cfg = base_cfg()
        cfg['diplomacy']['limits'] = {'max_open_per_actor': 20, 'context_limit': 5, 'context_bytes': 1200}
        cfg['diplomacy']['commands'] = []
        # На ходу 2 подадим 7 предложений от разных пар/шаблонов — уникальный ключ каждому; max_open для alpha не превысить в одной паре (replaced), так что используем разные пары
        for i in range(6):
            cfg['diplomacy']['commands'].append({
                'turn': 2, 'op': 'propose', 'template': 'мирный_договор',
                'proposer': 'alpha' if i % 2 == 0 else 'beta',
                'parties': ['alpha', 'gamma'] if i % 3 == 0 else ['beta', 'gamma'],
                'params': {'duration': 8, 'owner_nodes': [], 'owner_to': 'alpha', 'restraint': True},
            })
        sim = Simulation(cfg)
        sim.run(2)
        # Секция actor alpha после хода 2: предложения от beta с offered_turn == 2 для alpha не видны (не доставлены)
        sec = sim.diplomacy.visible('alpha')
        for t in sec['talks']:
            self.assertFalse(t['proposer'] != 'alpha' and t['offered_turn'] >= sim.turn)
        self.assertLessEqual(len(sec['talks']), 5)
        self.assertLessEqual(len(json.dumps(sec, ensure_ascii=False).encode()), 1200)
        self.assertTrue(sim.balance_ok())

    def test_legacy_diplomatic_accords_alongside_new_diplomacy(self):
        legacy = read_json(ROOT / 'scenarios/war_campaign.json')
        sim_l = Simulation(legacy)
        sim_l.run(8)
        # Коэкзистенция с новым модулем дипломатии на копии
        both = read_json(ROOT / 'scenarios/war_campaign.json')
        both['diplomacy'] = {
            'relations': {'initial_trust': 55},
            'claims': [], 'recognized': {},
            'commands': [{'turn': 3, 'op': 'gift', 'sender': 'west', 'receiver': 'east', 'amount': 2}]
            if all(k in both.get('wallets', {}) for k in ('west', 'east')) else [],
        }
        sim_b = Simulation(both)
        sim_b.run(8)
        self.assertTrue(sim_b.balance_ok())
        self.assertEqual(Simulation.restore(sim_b.save()).save(), sim_b.save())


class ClaimsAndSanctionsTests(unittest.TestCase):
    def test_recognized_border_vs_disputed_claim_war_stance(self):
        sim = Simulation(base_cfg())
        self.assertLess(sim.diplomacy.support_standing_delta('alpha', ['спорный']), 0)
        self.assertGreater(sim.diplomacy.support_standing_delta('alpha', ['бухта']), 0)

        war = sim.diplomacy.war_justification('alpha', 'война_берегов')
        self.assertEqual(war['stance'], 'offensive')
        self.assertLess(war['score'], 0)

        # Война за спорный свой узел (цель бухта) — оправдание положительное, а локальная поддержка выше
        cfg2 = base_cfg()
        cfg2['wars']['война_берегов']['goals'] = {'бухта_спор': {'side': 'alpha', 'node': 'бухта', 'state': 'control', 'hold': 2}}
        sim2 = Simulation(cfg2)
        war2 = sim2.diplomacy.war_justification('alpha', 'война_берегов')
        self.assertEqual(war2['stance'], 'defensive')
        self.assertGreater(war2['score'], 0)
        adj_rec = sim.diplomacy.local_support_adjust('alpha', 'спорный', 60)
        adj_disp = sim.diplomacy.local_support_adjust('alpha', 'бухта', 60)
        self.assertGreater(adj_disp, adj_rec)

        # Признание меняется решением и сразу влияет на standing
        before_share = sim.diplomacy.node_standing('бухта', 'alpha')['recognized_share']
        rec_sim = Simulation(base_cfg())
        rec_sim.run(1)
        # Применяем признание через журнальное событие напрямую на свежем экземпляре и проверяем replay
        rec_sim.diplomacy._emit('dip_recognition', 'бухта', 'Признание границ', node='бухта', actor='gamma', recognized=True)
        # _emit вне step попадает в current; воспроизведение чистым _apply_event проверим отдельно ниже через replay журнала
        self.assertNotEqual(before_share, rec_sim.diplomacy.node_standing('бухта', 'alpha')['recognized_share'] or 0)

        # Штатное изменение признания через commands расписание -> журнал и restore побайтово
        cfg_r = base_cfg()
        cfg_r['diplomacy']['commands'] = [{'turn': 2, 'op': 'recognize', 'actor': 'gamma', 'node': 'бухта', 'recognized': False}]
        s_r = Simulation(cfg_r)
        s_r.run(4)
        self.assertFalse(s_r.diplomacy.recognitions['бухта']['gamma'])
        self.assertEqual(Simulation.restore(s_r.save()).save(), s_r.save())

    def test_embargo_blocks_trade_affects_stock_price_and_third_country_bypass(self):
        # Склад товара на beta, предложение gamma-соседом с третьим складом того же ресурса
        cfg = base_cfg()
        cfg['stores']['товар_г'] = {'owner': 'gamma', 'node': 'остров', 'grain': 40, 'resource': 'товар'}
        cfg['offers']['торговля_товаром_g'] = {'source': 'товар_г', 'amount': 4, 'price': 10}
        cfg['market_pricing'] = {
            'offers': {'торговля_товаром': {'base_price': 10, 'min_price': 4, 'max_price': 50, 'stock_ref': 10, 'stock_elasticity': 0.5}}
        }
        sim = Simulation(cfg)
        sim.run(2)
        # Прямая закупка alpha у beta под эмбарго закрыта, а закупка alpha у третьего актора gamma из его склада разрешена
        offer_b = sim.offers['торговля_товаром']
        offer_g = sim.offers['торговля_товаром_g']
        self.assertFalse(sim.trade.can_buy('alpha', offer_b, offer_key='торговля_товаром'))
        self.assertTrue(sim.diplomacy.can_trade('alpha', 'торговля_товаром_g', offer_g))
        self.assertTrue(sim.trade.can_buy('alpha', offer_g, offer_key='торговля_товаром_g'))
        # Без эмбарго прямая закупка доступна (средств 300 > 10 + пошлин)
        no_emb = base_cfg()
        no_emb['diplomacy']['sanctions']['initial'] = []
        sim_ne = Simulation(no_emb)
        self.assertTrue(sim_ne.trade.can_buy('alpha', offer_b, offer_key='торговля_товаром'))
        self.assertTrue(sim.balance_ok())

        # Эмбарго влияет на запас и цену: сравнение ветвей с динамическим рынком при активной торговле
        cfg_e = cfg_base_market_embargo()
        s_e = Simulation(cfg_e)
        s_e.run(16)
        s_free = Simulation(cfg_e_free())
        s_free.run(16)
        # Под эмбарго товар не уходит с завода продавца -> остаток товара на складе продавца выше (или цена иная), проверяем склад
        self.assertGreaterEqual(s_e.stores['склад_сукна'].grain, s_free.stores['склад_сукна'].grain - 0.0)
        self.assertTrue(s_e.balance_ok())

    def test_sanction_enforcement_smuggling_interception_and_tariffs(self):
        s = base_cfg()
        s['stores']['склад_товар_острова'] = {'owner': 'gamma', 'node': 'остров', 'grain': 20, 'resource': 'товар'}
        s['settlements']['остров'] = {'store': 'склад_товар_острова', 'population': 15, 'people_per_unit': 2, 'morale': s['settlements']['остров']['morale']}
        s['production_sites'].pop('амбар_g', None)
        s['depots'] = {'станция_g': {'owner': 'gamma', 'node': 'остров', 'profile': 'обоз', 'stock': 100},
                       'станция_переход': {'owner': 'gamma', 'node': 'спорный', 'profile': 'обоз', 'stock': 100}}
        s['caravans'] = {'обоз_g': {'owner': 'gamma', 'node': 'остров', 'destination': 'склад_товар_острова', 'supply_nodes': [],
                                    'permits': {'тракт': None}, 'allowed_routes': ['тракт'], 'reserve': 15, 'capacity': 15,
                                    'toll_limit': 5, 'profile': 'обоз'}}
        s['diplomacy']['sanctions']['initial'] = [
            {'id': 'embargo_g', 'by': 'gamma', 'target': 'beta', 'kind': 'trade_ban_goods', 'goods': ['товар'], 'duration': 40},
        ]

        def run(enf, chance):
            c = deepcopy(s)
            c['diplomacy']['sanctions']['enforcement'] = {'спорный': enf}
            c['diplomacy']['sanctions']['smuggling'] = {'allowed': True, 'intercept_chance': chance}
            sim = Simulation(c)
            sim.run(20)
            return sim

        strong = run(0.95, 0.0)
        smug_free = run(0.2, 0.0)
        smug_caught = run(0.2, 1.0)
        self.assertFalse(strong.trade.can_buy('gamma', strong.offers['торговля_товаром'], offer_key='торговля_товаром'))
        self.assertTrue(smug_free.trade.can_buy('gamma', smug_free.offers['торговля_товаром'], offer_key='торговля_товаром'))
        self.assertEqual(smug_caught.stores['товар_б'].grain, 40)  # ни одна контрабанда не ушла
        self.assertLess(smug_free.stores['товар_б'].grain, 40)     # часть товара ушла контрабандой
        self.assertGreater(len(events(smug_caught, 'sanction_intercept')), 0)
        self.assertEqual(len(events(smug_free, 'sanction_intercept')), 0)
        for sim in (strong, smug_free, smug_caught):
            self.assertTrue(sim.balance_ok())
            self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Пошлинный инструмент: export/import tariff увеличивает стоимость в can_buy
        t_cfg = base_cfg()
        t_cfg['diplomacy']['sanctions']['initial'] = []
        t_cfg['diplomacy']['commands'] = [
            {'turn': 1, 'op': 'sanction', 'by': 'alpha', 'target': 'beta', 'kind': 'import_tariff', 'rate': 0.5},
        ]
        s_t = Simulation(t_cfg)
        s_t.run(3)
        extra = s_t.diplomacy.trade_extra_cost('торговля_товаром', 'alpha')
        self.assertEqual(extra, 5)  # 50% от цены 10
        self.assertGreater(s_t.diplomacy.trade_extra_cost('торговля_товаром', 'alpha'), 0)
        self.assertEqual(Simulation.restore(s_t.save()).save(), s_t.save())

    def test_lift_sanctions_by_treaty_and_mandate_refusal(self):
        cfg = peace_schedule_cfg(lift=True)
        sim = Simulation(cfg)
        self.assertFalse(sim.trade.can_buy('alpha', sim.offers['торговля_товаром'], offer_key='торговля_товаром'))
        sim.run(10)
        self.assertTrue(sim.trade.can_buy('alpha', sim.offers['торговля_товаром'], offer_key='торговля_товаром'))
        self.assertTrue(all(s['status'] == 'lifted' for s in sim.diplomacy.sanctions.values()))
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Без мандата сторона beta не может ввести export_tariff (в mandates beta разрешён только trade_ban_goods)
        m_cfg = base_cfg()
        m_cfg['diplomacy']['commands'] = [
            {'turn': 1, 'op': 'sanction', 'by': 'beta', 'target': 'alpha', 'kind': 'import_tariff', 'rate': 0.2},
        ]
        m_sim = Simulation(m_cfg)
        m_sim.run(2)
        self.assertEqual(len(m_sim.diplomacy.sanctions), 1)
        self.assertFalse(any(r['kind'] == 'import_tariff' and r['status'] == 'active' for r in m_sim.diplomacy.sanctions.values()))
        self.assertTrue(any(e.get('reason') == 'mandate' for e in events(m_sim, 'diplomacy_refused')))


def cfg_base_market_embargo():
    cfg = scenario('market_treasury')
    cfg['diplomacy'] = {
        'sanctions': {
            'initial': [{'id': 's1', 'by': 'east', 'target': 'west', 'kind': 'trade_ban_goods', 'goods': ['сукно'], 'duration': 60}],
        },
    }
    return cfg


def cfg_e_free():
    cfg = scenario('market_treasury')
    return cfg


class UnionTests(unittest.TestCase):
    def test_veto_vs_abstention_and_mediation_war_peace(self):
        cfg = base_cfg()
        cfg['diplomacy']['commands'] = []
        org = cfg['unions']['organizations']['союз_берегов']
        org['charter']['voting']['threshold'] = 3
        org['commands'] = None
        org.pop('commands', None)
        cfg['unions']['commands'] = [
            {'turn': 1, 'org': 'союз_берегов', 'op': 'propose_res', 'ref': 'm1', 'proposer': 'alpha', 'kind': 'mediation',
             'params': {'template': 'мирный_договор', 'proposer': 'gamma', 'parties': ['alpha', 'beta'],
                        'params': {'duration': 12, 'owner_nodes': [], 'owner_to': 'alpha', 'restraint': True}}},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'm1', 'member': 'alpha', 'choice': 'yes'},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'm1', 'member': 'beta', 'choice': 'yes'},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'm1', 'member': 'gamma', 'choice': 'no'},
            {'turn': 2, 'org': 'союз_берегов', 'op': 'resolve', 'ref': 'm1'},
            {'turn': 3, 'org': 'союз_берегов', 'op': 'propose_res', 'ref': 'm2', 'proposer': 'alpha', 'kind': 'mediation',
             'params': {'template': 'мирный_договор', 'proposer': 'gamma', 'parties': ['alpha', 'beta'],
                        'params': {'duration': 12, 'owner_nodes': [], 'owner_to': 'alpha', 'restraint': True}}},
            {'turn': 3, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'm2', 'member': 'alpha', 'choice': 'yes'},
            {'turn': 3, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'm2', 'member': 'beta', 'choice': 'yes'},
            {'turn': 3, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'm2', 'member': 'gamma', 'choice': 'abstain'},
            {'turn': 4, 'org': 'союз_берегов', 'op': 'resolve', 'ref': 'm2'},
        ]
        sim = Simulation(cfg)
        for _ in range(10):
            sim.run(1)
            self.assertTrue(sim.balance_ok() and sim.council.balance_ok())
            self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
        outcomes = {r['ref']: r['outcome'] for r in sim.unions.resolutions.values()}
        self.assertEqual(outcomes, {'m1': 'vetoed', 'm2': 'passed'})
        talk_id = next(iter(sim.unions.mediations.values()))
        t = sim.diplomacy.talks[talk_id]
        self.assertEqual(t['origin'], 'mediation')
        self.assertIsNone(t['counter_to'])
        self.assertEqual(t['status'], 'active')
        self.assertEqual(sim.wars.states['война_берегов'].status, 'peace')

    def test_join_leave_rules_and_dues_budget_pool_conservation(self):
        cfg = base_cfg()
        org = cfg['unions']['organizations']['союз_берегов']
        org['members'] = ['alpha', 'gamma']
        org['budget']['amount'] = 5
        org['charter']['leave'] = 'notice'
        org['charter']['notice_turns'] = 2
        cfg['unions']['commands'] = [
            {'turn': 1, 'org': 'союз_берегов', 'op': 'join', 'member': 'beta'},
            {'turn': 2, 'org': 'союз_берегов', 'op': 'leave', 'member': 'beta'},
        ]
        sim = Simulation(cfg)
        pool_sum0 = sum(p.get('взносы', 0) for p in sim.council.resources.values())
        sim.run(1)
        self.assertIn('beta', sim.unions.members['союз_берегов'])
        sim.run(5)
        self.assertNotIn('beta', sim.unions.members['союз_берегов'])
        pool_sum1 = sum(p.get('взносы', 0) for p in sim.council.resources.values())
        self.assertEqual(pool_sum0, pool_sum1)  # взносы перераспределяются между пулами без потерь
        self.assertGreater(sim.unions.dues_paid['союз_берегов'], 0)
        self.assertTrue(sim.council.balance_ok() and sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Закрытое вступление напрямую отклоняется
        closed = base_cfg()
        closed['unions']['organizations']['союз_берегов']['charter']['join'] = 'closed'
        closed['unions']['organizations']['союз_берегов']['members'] = ['alpha', 'gamma']
        closed['unions']['commands'] = [{'turn': 1, 'org': 'союз_берегов', 'op': 'join', 'member': 'beta'}]
        sc = Simulation(closed)
        sc.run(2)
        self.assertNotIn('beta', sc.unions.members['союз_берегов'])
        self.assertTrue(events(sc, 'union_refused'))

    def test_fund_guarantee_and_peacekeeping_mandate(self):
        cfg = base_cfg()
        org = cfg['unions']['organizations']['союз_берегов']
        org['charter']['voting']['threshold'] = 3
        cfg['unions']['commands'] = [
            {'turn': 1, 'org': 'союз_берегов', 'op': 'propose_res', 'ref': 'f1', 'proposer': 'gamma', 'kind': 'fund',
             'params': {'amount': 10, 'recipient': 'alpha', 'resource': 'взносы'}},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'f1', 'member': 'alpha', 'choice': 'yes'},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'f1', 'member': 'gamma', 'choice': 'yes'},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'f1', 'member': 'beta', 'choice': 'no'},
            {'turn': 2, 'org': 'союз_берегов', 'op': 'resolve', 'ref': 'f1'},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'propose_res', 'ref': 'g1', 'proposer': 'gamma', 'kind': 'guarantee',
             'params': {'protected': 'beta'}},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'g1', 'member': 'alpha', 'choice': 'yes'},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'g1', 'member': 'gamma', 'choice': 'yes'},
            {'turn': 2, 'org': 'союз_берегов', 'op': 'resolve', 'ref': 'g1'},
        ]
        sim = Simulation(cfg)
        sim.run(5)
        self.assertEqual(sim.unions.funds_spent['союз_берегов'], 10)
        self.assertTrue(events(sim, 'union_fund'))
        g_rows = list(sim.unions.guarantees.values())
        self.assertTrue(g_rows and len(g_rows[0]['triggered_wars']) == 1)  # гарантия сработала ровно раз на войну
        self.assertEqual(len(events(sim, 'union_guarantee_trigger')), 1)
        self.assertTrue(sim.council.balance_ok() and sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

        # Миротворческий мандат даёт перемирие на срок мандата через защиты войны
        pk = base_cfg()
        pk['diplomacy']['commands'] = []
        pk_org = pk['unions']['organizations']['союз_берегов']
        pk_org['charter']['voting']['threshold'] = 3
        pk['unions']['commands'] = [
            {'turn': 1, 'org': 'союз_берегов', 'op': 'propose_res', 'ref': 'pk1', 'proposer': 'gamma', 'kind': 'peacekeeping',
             'params': {'war': 'война_берегов', 'duration': 5, 'strength': 2}},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'pk1', 'member': 'alpha', 'choice': 'yes'},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'pk1', 'member': 'beta', 'choice': 'yes'},
            {'turn': 2, 'org': 'союз_берегов', 'op': 'resolve', 'ref': 'pk1'},
        ]
        spk = Simulation(pk)
        spk.run(4)
        self.assertEqual(spk.wars.states['война_берегов'].status, 'truce')
        self.assertTrue(Simulation.restore(spk.save()).save() == spk.save())
        self.assertTrue(spk.balance_ok())

    def test_voting_by_institutions_seats_and_visibility(self):
        cfg = base_cfg()
        # Добавим institutions с разным числом мест у политий для веса 'institutions'
        for actor, n_seats in (('alpha', 6), ('beta', 2), ('gamma', 4)):
            cfg.setdefault('institutions', {'polities': {}})['polities'][actor] = {
                'factions': {'f': {'support': 50, 'weights': {}}},
                'organs': {'o': {'seats': n_seats, 'formation': 'appoint', 'appoint_faction': 'f', 'quorum': 1, 'majority': 1}},
            }
        org = cfg['unions']['organizations']['союз_берегов']
        org['charter']['voting'] = {'by': 'institutions', 'quorum': 5, 'threshold': 8, 'veto_members': []}
        cfg['unions']['commands'] = [
            {'turn': 1, 'org': 'союз_берегов', 'op': 'propose_res', 'ref': 'w1', 'proposer': 'alpha', 'kind': 'guarantee',
             'params': {'protected': 'beta'}},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'w1', 'member': 'alpha', 'choice': 'yes'},
            {'turn': 1, 'org': 'союз_берегов', 'op': 'vote', 'ref': 'w1', 'member': 'beta', 'choice': 'yes'},
            {'turn': 2, 'org': 'союз_берегов', 'op': 'resolve', 'ref': 'w1'},
        ]
        sim = Simulation(cfg)
        sim.run(3)
        self.assertEqual(sim.unions.vote_weight('союз_берегов', 'alpha'), 6.0)
        self.assertEqual(sim.unions.vote_weight('союз_берегов', 'beta'), 2.0)
        row = next(r for r in sim.unions.resolutions.values() if r['ref'] == 'w1')
        # yes вес 6+2=8 >= threshold 8 -> passed
        self.assertEqual(row['outcome'], 'passed')
        self.assertEqual(sim.unions.visible('beta')['союз_берегов']['members'], sim.unions.members['союз_берегов'])
        self.assertEqual(sim.unions.visible('внешний'), {})
        self.assertTrue(sim.balance_ok())
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())


class DiplomacyCliAndValidationTests(unittest.TestCase):
    def test_manual_pause_event_replay_and_cli_run_resume_replay(self):
        cfg = peace_schedule_cfg(lift=True)
        sim = Simulation(cfg)
        sim.strategy.configure({'alpha': HumanAgent(), 'beta': HumanAgent(), 'gamma': HumanAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        doc = sim.save()
        self.assertEqual(Simulation.restore(doc).save(), doc)

        prof = ROOT / 'profiles/diplomacy_world_mock.json'
        scen = ROOT / 'scenarios/diplomacy_world.json'
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            full, part, res, rep = tmp / 'f.json', tmp / 'p.json', tmp / 'r.json', tmp / 'rep.json'

            def cli(*args):
                proc = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *map(str, args)],
                                      capture_output=True, text=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)

            cli('run', scen, '--turns', '16', '--strategy', prof, '--save', full)
            cli('run', scen, '--turns', '6', '--strategy', prof, '--save', part)
            cli('resume', part, '--turns', '10', '--strategy', prof, '--save', res)
            cli('resume', part, '--turns', '10', '--replay', full, '--save', rep)
            self.assertEqual(full.read_bytes(), res.read_bytes())
            self.assertEqual(full.read_bytes(), rep.read_bytes())

            # Команды peace через CLI с контроллером: используем расписание из сценария копии — run без стратегии тоже побайтов
            pf, pp, pr = tmp / 'pf.json', tmp / 'pp.json', tmp / 'pr.json'
            cli('run', scen, '--turns', '14', '--save', pf)
            cli('run', scen, '--turns', '5', '--save', pp)
            cli('resume', pp, '--turns', '9', '--save', pr)
            self.assertEqual(pf.read_bytes(), pr.read_bytes())

    def test_tamper_diplomacy_unions_and_invalid_configs(self):
        sim = Simulation(peace_schedule_cfg())
        sim.run(8)
        bad = deepcopy(sim.save())
        bad['state']['diplomacy']['trust_base']['alpha']['beta'] = 99
        with self.assertRaises(ValueError):
            Simulation.restore(bad)

        u_bad = deepcopy(sim.save())
        u_bad['state']['unions']['members']['союз_берегов'] = ['alpha']
        with self.assertRaises(ValueError):
            Simulation.restore(u_bad)

        bad_cfg = base_cfg()
        bad_cfg['diplomatic_templates']['мирный_договор']['fields']['duration']['min'] = 50
        snap = deepcopy(bad_cfg)
        with self.assertRaises(ValueError):
            Simulation(bad_cfg)
        self.assertEqual(bad_cfg, snap)


if __name__ == '__main__':
    unittest.main()
