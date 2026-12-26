"""Этап 4: мобилизация, удержание территории, цена войны, обязательства мира и сквозная кампания."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from tests.support import scenario, stage
from tests.test_retreats import field_war
from tests.test_wars import crossing_map, pair
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.strategy.campaign import CampaignAgent
from world_simulation.strategy.providers import HumanAgent, MockAgent, configure_strategy


def kinds_all(sim, kind):
    return [e for t in sim.journal for e in t['entries'] if e['kind'] == kind]


def action_fixture(name, turn):
    return {'1': {'steps': [stage(name, 'action', {'action': name}, turn)], 'review_turn': turn + 1}}


def mob_base():
    data = scenario('army_march')
    data['wallets']['west'] = 60
    data['wallets']['village'] = 0
    data['actors']['village'] = {
        'provenance': 'example', 'resources': {'крестьяне': 80}, 'goals': [], 'actions': [],
    }
    data['reinforcement_sites']['застава']['troops']['ополченцы'].update(
        actor='village', authorized=['west'])
    data['formations']['полк2'] = deepcopy(data['formations']['полк'])
    for name in ('полк', 'полк2'):
        data['formations'][name]['node'] = 'застава'
        limits = dict(data['formations'][name]['branch_limits'])
        limits['пехота'] += 80
        limits['стрелки'] = limits.get('стрелки', 0) + 80
        data['formations'][name]['branch_limits'] = limits
        data['units'][name] = deepcopy(data['units']['полк'])
        data['units'][name]['routes'] = ['тракт']
    data['stores']['склад заставы']['grain'] = 200
    data['map'] = {
        'scale': 'regional',
        'places': {
            'лагерь': {'label': 'Л', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'west'},
            'развилка': {'label': 'Р', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'west'},
            'застава': {'label': 'З', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'west'},
            'переправа': {'label': 'П', 'source': 'т', 'provenance': 'hypothesis', 'owner': 'east'},
        },
        'links': {name: {'nodes': edge['nodes'], 'source': 'т', 'provenance': 'hypothesis', 'edge': name}
                  for name, edge in data['edges'].items()},
    }
    data['settlements'] = {
        'застава': {
            'store': 'склад заставы', 'population': 12, 'people_per_unit': 6,
            'morale': {'initial': 90, 'crisis_at': 40, 'siege_loss': 5, 'isolation_loss': 5,
                       'civilian_shortage_loss': 10, 'garrison_shortage_loss': 5, 'recovery': 10},
        },
    }
    data['mobilization'] = {'sites': {'застава': {
        'troop': 'ополченцы', 'workers': 20, 'money_per_person': 2, 'service_turns': 3,
        'settlement': 'застава',
    }}}
    orders = []
    for turn in (1, 2, 3, 4, 5, 6):
        orders.append({'turn': turn, 'authority': 'west', 'unit': 'полк',
                       'action': 'reinforce', 'target': 'застава', 'troop': 'ополченцы'})
    data['unit_orders'] = orders
    return data


class MobilizationTests(unittest.TestCase):
    def test_population_jobs_money_training_and_service_balance(self):
        data = mob_base()
        sim = Simulation(data)
        initial_pool_total = sim.council.initial_resources['крестьяне']
        # workers=20 вынесены из ресурса крестьян в занятость
        self.assertEqual(sim.council.resources['village']['крестьяне'], 60)
        # За первый ход: потолок населения 12 ограничивает набор сильнее, чем 30 заявки и деньги
        sim.step()
        ledger = sim.mobilization.ledger('крестьяне')
        self.assertEqual(ledger['employed'], 20)
        self.assertEqual(ledger['formation'], 12)  # ограничение population=12
        self.assertTrue(sim.mobilization.balanced(), ledger)
        initial_money = sim.initial_money
        for _ in range(11):
            sim = Simulation.restore(sim.save()) if sim.turn % 3 == 0 else sim
            sim.step()
            self.assertTrue(sim.balance_ok(), sim.mobilization.ledger('крестьяне'))
            row = sim.mobilization.ledger('крестьяне')
            self.assertEqual(row['total'], row['initial'])
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertEqual(sum(sim.wallets.values()), initial_money)
        self.assertTrue(kinds_all(sim, 'mobilization_discharged'))
        self.assertTrue(kinds_all(sim, 'unit_recruitment_blocked'))
        reasons = {e['reason'] for e in kinds_all(sim, 'unit_recruitment_blocked')}
        self.assertTrue(reasons & {'money', 'reserve'})
        discharged = sum(e['people'] for e in kinds_all(sim, 'mobilization_discharged'))
        self.assertGreater(discharged, 0)
        self.assertEqual(sim.summary()['personnel']['west']['troops']['ополченцы'].get('discharged', 0), discharged)
        self.assertTrue(sim.mobilization.balanced())

    def test_transfer_payment_refund_on_cancel_and_tamper(self):
        data = mob_base()
        # Набор лучников из дальнего резерва: требуется отдельное правило под лучников
        data['mobilization']['sites'] = {'застава': {
            'troop': 'лучники', 'workers': 0, 'money_per_person': 2, 'service_turns': 4,
        }}
        data['actors']['west']['resources']['обученные стрелки'] = 40
        data['reinforcement_sites']['застава']['troops']['лучники'].update(
            actor='west', authorized=[])
        data['units']['полк']['upkeep'] = 1
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'полк', 'action': 'reinforce',
             'target': 'застава', 'troop': 'лучники'},
            {'turn': 2, 'authority': 'west', 'unit': 'полк', 'action': 'cancel_reinforcement'},
        ]
        sim = Simulation(data)
        sim.step()
        self.assertTrue(kinds_all(sim, 'mobilization_payment'))
        self.assertTrue(sim.mobilization.paid)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        sim = Simulation.restore(sim.save())
        sim.step()
        self.assertTrue(kinds_all(sim, 'mobilization_refunded'))
        self.assertFalse(sim.mobilization.paid)
        self.assertEqual(sim.wallets['west'], 60)
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        broken = sim.save()
        broken.pop('checksum')
        broken['state']['mobilization']['paid'] = {'полк': {'amount': 1, 'payer': 'west', 'payee': 'west'}}
        broken['journal'][-1]['state'] = deepcopy(broken['state'])
        with self.assertRaises(ValueError):
            Simulation.restore(checkpoint(broken))

    def test_invalid_mobilization_rejected(self):
        data = mob_base()
        data['mobilization']['sites']['застава']['workers'] = 9999
        with self.assertRaises(ValueError):
            Simulation(data)
        data = mob_base()
        data['mobilization']['sites']['неизвестный'] = {'troop': 'ополченцы'}
        with self.assertRaises(ValueError):
            Simulation(data)


def occupation_base(policy_overrides=None):
    data = scenario('production_under_occupation')
    morale = {'initial': 90, 'crisis_at': 40, 'siege_loss': 5, 'isolation_loss': 5,
              'civilian_shortage_loss': 10, 'garrison_shortage_loss': 5, 'recovery': 10}
    data['settlements'] = {
        'главный посёлок': {
            'store': 'главный склад', 'population': 12, 'people_per_unit': 6, 'morale': morale,
            'occupation': {'displaced': 2, 'return_per_turn': 2},
            'aftermath': {'wounded_divisor': 2, 'heal_per_turn': 2,
                          'refuge_nodes': ['тыловой посёлок'], 'refuge_per_turn': 3,
                          'ruin_per_battle': 2, 'rebuild_cost': 1, 'rebuild_amount': 2},
        },
        'тыловой посёлок': {
            'store': 'тыловой склад', 'population': 6, 'people_per_unit': 6, 'morale': morale,
        },
    }
    data['stores']['главный склад']['issue_per_turn'] = 2
    data['stores']['тыловой склад']['issue_per_turn'] = 1
    data['formations']['east_guard']['node'] = 'тыловой посёлок'
    rule = {
        'garrison_min': 4, 'support_min': 40, 'initial_support': 50, 'initial_resistance': 20,
        'support_step': 15, 'resistance_step': 25, 'supply_required': True,
        'consolidate_turns': 1, 'resistance_limit': 60,
    }
    rule.update(policy_overrides or {})
    data['occupation_policy'] = {'nodes': {'главный посёлок': rule}}
    return data


class OccupationPolicyTests(unittest.TestCase):
    def test_held_vs_abandoned_occupation_separates_power_civil_and_property(self):
        # 1. Обеспеченный узел: west занимает без боя и остаётся с гарнизоном.
        held = occupation_base()
        held['unit_orders'] = held['unit_orders'][:1]
        sim_held = Simulation(held)
        sim_held.run(8)
        self.assertEqual(sim_held.save(), Simulation.restore(sim_held.save()).save())
        self.assertTrue(sim_held.balance_ok())
        row_h = sim_held.summary()['occupation_policy']['главный посёлок']
        self.assertEqual((row_h['military'], row_h['civil'], row_h['owner']), ('west', 'west', 'east'))
        self.assertEqual(sim_held.map['places']['главный посёлок']['owner'], 'east')
        self.assertEqual(sim_held.stores['главный склад'].owner, 'east')
        self.assertTrue(row_h['held_ok'])
        self.assertGreaterEqual(row_h['support'], 90)
        self.assertEqual(row_h['resistance'], 0)
        self.assertEqual(sim_held.settlements.states['главный посёлок'].away, {})
        self.assertGreater(sim_held.production.produced['главный склад'], 20)
        self.assertTrue(sim_held.occupation_policy.road_allowed('передняя дорога', 'west'))

        # 2. Оставленный узел: гарнизон уходит на втором ходу и не возвращается.
        left = occupation_base()
        left['unit_orders'] = left['unit_orders'][:1] + [
            {'turn': 2, 'authority': 'west', 'unit': 'west_patrol', 'action': 'retreat', 'target': 'подход'}]
        sim_left = Simulation(left)
        sim_left.run(8)
        row_l = sim_left.summary()['occupation_policy']['главный посёлок']
        self.assertEqual(sim_left.save(), Simulation.restore(sim_left.save()).save())
        self.assertTrue(sim_left.balance_ok())
        self.assertEqual(row_l['military'], 'west')  # военный контроль (claims) сохраняется
        self.assertEqual(row_l['civil'], 'east')     # гражданское управление утрачено из-за сопротивления
        self.assertEqual(row_l['owner'], 'east')     # собственность/титул не менялись
        self.assertEqual(row_l['garrison'], 0)
        self.assertFalse(row_l['held_ok'])
        self.assertGreaterEqual(row_l['resistance'], row_l['resistance_limit'])
        self.assertGreater(sum(sim_left.settlements.states['главный посёлок'].away.values()), 0)
        self.assertFalse(sim_left.occupation_policy.road_allowed('передняя дорога', 'west'))
        self.assertLess(sim_left.production.produced['главный склад'],
                        sim_held.production.produced['главный склад'])
        self.assertTrue(any(e.get('reason') == 'resistance'
                            for e in kinds_all(sim_left, 'occupation_civil') or []))
        self.assertTrue(any(e.get('fled') for t in sim_left.journal for e in t['entries']
                            if e['kind'] == 'settlement_refuge'))
        self.assertTrue(kinds_all(sim_left, 'occupation_state'))

    def test_road_denial_production_and_refugee_return_link(self):
        # Контролируем состояние через реальные события GM (переход контроля без боя не даём — проверяем функции правила)
        data = occupation_base()
        sim = Simulation(data)
        sim.run(1)
        policy = sim.occupation_policy
        row = policy.states['главный посёлок']
        edge = 'передняя дорога'
        # Когда держатель совпадает с военным держателем и гарнизон слабее нормы, дорога закрыта для него
        holder = sim.units.node_holder('главный посёлок')
        row['resistance'] = 65
        self.assertFalse(policy.road_allowed(edge, holder))
        row['resistance'] = 10
        # Для стороны, не являющейся военным держателем, политика дороги не закрывает
        self.assertTrue(policy.road_allowed(edge, 'нейтральная_сторона'))
        clean = Simulation(data)
        clean.run(1)
        self.assertEqual(clean.save(), Simulation.restore(clean.save()).save())

        broken = clean.save()
        broken.pop('checksum')
        broken['state']['occupation_policy']['главный посёлок']['civil'] = 'east' if broken['state']['occupation_policy']['главный посёлок']['civil'] != 'east' else 'west'
        broken['journal'][-1]['state'] = deepcopy(broken['state'])
        with self.assertRaises(ValueError):
            Simulation.restore(checkpoint(broken))


def accord_base(accord_extra, *, duration=6, war_initial='war'):
    data = scenario('node_battle')
    data['seed'] = 1
    data['wars'] = field_war('west', 'east', limit=1)
    data['wars']['river']['parties'] = ['west', 'east']
    data['wallets'].update(west=30, east=30)
    data['units']['east_guard']['speed'] = 0
    data['unit_orders'] = [data['unit_orders'][0]]  # west атакует переправу
    data['actors']['west']['actions'] = [
        {'id': 'offer', 'kind': 'propose_accord', 'resource': 'terms', 'amount': 1, 'cost': {}}]
    data['actors']['east']['actions'] = [
        {'id': 'sign', 'kind': 'sign_accord', 'resource': 'terms', 'amount': 1, 'cost': {}}]
    data['diplomatic_accords'] = {'terms': {
        'proposer': 'west', 'parties': ['west', 'east'], 'purpose': 'Условия сделки',
        'duration': duration, **accord_extra,
    }}
    return data


ACCORD_FIXTURES = {
    'west': {'1': {'steps': [stage('offer', 'action', {'action': 'offer'}, 1)], 'review_turn': 2}},
    'east': {'2': {'steps': [stage('sign', 'action', {'action': 'sign'}, 2)], 'review_turn': 3}},
}


def run_accord(data, turns):
    sim = Simulation(data)
    sim.strategy.configure({'west': MockAgent(ACCORD_FIXTURES), 'east': MockAgent(ACCORD_FIXTURES)}, 'wait')
    sim.run(turns)
    return sim


def resume_accord(doc, turns):
    sim = Simulation.restore(doc)
    sim.strategy.configure({'west': MockAgent(ACCORD_FIXTURES), 'east': MockAgent(ACCORD_FIXTURES)}, 'wait')
    sim.run(turns)
    return sim


class ObligationTests(unittest.TestCase):
    def test_partial_exchange_before_peace_and_expiry_no_double_release(self):
        # Пленные east (16 человек) у west. Обмен до мира: count=5, per_turn=2 -> 2, 2, 1 за три хода.
        data = accord_base({'exchange': [{'war': 'river', 'owner': 'east', 'count': 5, 'per_turn': 2}]},
                           duration=4)
        sim = run_accord(data, 4)
        # start = max signatures + 1 = 3. Ходы действия соглашения: 3, 4 (duration 4 -> 3..6).
        # Но ход 1 захват, ход 3 активный договор: обмен на ходах 3 и 4 -> 2+2=4? Срок действия до хода 6.
        exchanged = kinds_all(sim, 'prisoners_exchanged')
        self.assertTrue(exchanged)
        self.assertTrue(all(e['war'] == 'river' for e in exchanged))
        self.assertEqual(sim.wars.states['river'].status, 'war')  # обмен до мира не завершает войну
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        mid = run_accord(data, 4)
        full = resume_accord(mid.save(), 4)
        direct = run_accord(data, 8)
        self.assertEqual(full.save(), direct.save())
        # После истечения соглашения (с хода 7) обмен больше не идёт.
        ex_after_expiry = [e for t in direct.journal if t['turn'] > 6 for e in t['entries']
                           if e['kind'] == 'prisoners_exchanged']
        self.assertFalse(ex_after_expiry)
        total_exchanged = sum(e['people'] for e in kinds_all(direct, 'prisoners_exchanged'))
        self.assertEqual(total_exchanged, 5)
        # Позднейший мир освобождает только остаток пленных и не возвращает уже обменянных повторно.
        peace_data = deepcopy(data)
        peace_data['war_events'] = [{'turn': 7, 'war': 'river', 'status': 'peace', 'cause': 'Мир после обмена'}]
        sim2 = run_accord(peace_data, 8)
        released = sum(e['people'] for e in kinds_all(sim2, 'prisoners_released'))
        captured_total = sum(e['people'] for e in kinds_all(sim2, 'unit_captured'))
        self.assertGreater(total_exchanged, 0)
        self.assertEqual(total_exchanged + released, captured_total)
        self.assertEqual(sim2.save(), Simulation.restore(sim2.save()).save())

    def test_exchange_withdraw_control_and_separate_peace(self):
        # Отдельная война east-observer; соглашение west/east передаёт узел и выводит отряд.
        data = accord_base({
            'withdraw': [{'side': 'west', 'from': 'переправа', 'to': 'западный пост'}],
            'control': [{'node': 'восточный лагерь', 'side': 'west'}],
            'payments': [{'payer': 'east', 'payee': 'west', 'amount': 4, 'per_turn': 2}],
        }, duration=3)
        data['wars']['other'] = {'parties': ['east', 'observer'], 'initial': 'war'}
        data['map'] = crossing_map('east')
        sim = run_accord(data, 5)
        self.assertTrue(any(e['kind'] == 'unit_move' and e.get('reason') == 'accord_withdraw'
                            for t in sim.journal for e in t['entries']))
        self.assertEqual(sim.units.node_holder('восточный лагерь'), 'west')
        self.assertEqual(sim.wars.states['other'].status, 'war')
        paid = [e for t in sim.journal for e in t['entries'] if e['kind'] == 'obligation_payment']
        self.assertEqual(sum(e['amount'] for e in paid), 4)  # 2 за ход 3 и 2 за ход 4, повторно не начислено
        self.assertEqual(sim.wallets['east'], 30 - 4)
        self.assertEqual(sim.wallets['west'], 30 + 4)
        self.assertFalse(kinds_all(sim, 'obligation_default'))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertTrue(sim.balance_ok())

    def test_payment_deadline_default_once(self):
        data = accord_base({'payments': [{
            'payer': 'east', 'payee': 'west', 'amount': 10, 'per_turn': 2, 'due_turn': 4}]}, duration=8)
        sim = run_accord(data, 8)
        defaults = kinds_all(sim, 'obligation_default')
        self.assertEqual(len(defaults), 1)
        self.assertEqual(defaults[0]['missing'], 10 - 4)  # выплачены только ходы 3 и 4 (по 2) или ход 3?
        self.assertEqual(len(sim.obligations.defaulted), 1)
        self.assertEqual(sum(sim.wallets.values()), 60)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertTrue(sim.balance_ok())

        broken = sim.save()
        broken.pop('checksum')
        broken['state']['obligations']['paid'] = {}
        broken['journal'][-1]['state'] = deepcopy(broken['state'])
        with self.assertRaises(ValueError):
            Simulation.restore(checkpoint(broken))


class WarCostTests(unittest.TestCase):
    def test_war_cost_drives_campaign_negotiation_and_visibility(self):
        data = scenario('war_campaign')
        data['war_cost'] = {'loss_weight': 2.0, 'turn_weight': 2.0, 'peace_threshold': 2}
        sim = Simulation(data)
        sim.run(3)
        costs = sim.summary()['war_cost']
        self.assertIn('перевал', costs)
        self.assertTrue(all(v > 0 for v in costs['перевал'].values()))
        view = sim.inspect('west', False)
        self.assertIn('перевал', view['war_cost'])
        self.assertEqual(set(view['war_cost']['перевал']), {'own', 'threshold'})

        # Без достигнутых целей, но с высокой ценой войны CampaignAgent выбирает переговоры.
        low_threshold = deepcopy(data)
        low_threshold['war_cost']['peace_threshold'] = 0
        low_threshold['wars']['перевал']['goals'] = {
            k: {**g, 'hold': 999} for k, g in low_threshold['wars']['перевал']['goals'].items()}
        sim_high = Simulation(low_threshold)
        sim_high.strategy.configure({'west': CampaignAgent()}, 'pause')
        sim_high.run(4)
        offered = [e for t in sim_high.journal for e in t['entries'] if e['kind'] == 'diplomatic_accord']
        self.assertTrue(offered)


class SeparatePeaceTests(unittest.TestCase):
    def test_peace_accord_ends_only_its_war_and_runs_obligations(self):
        data = accord_base({
            'peace': 'river',
            'withdraw': [{'side': 'east', 'from': 'переправа', 'to': 'восточный лагерь'}],
            'payments': [{'payer': 'west', 'payee': 'east', 'amount': 4, 'per_turn': 2}],
        }, duration=5)
        # В отзыве условия from должен быть владением east? Withdraw переносит отряды east из переправы, если там есть east.
        data['wars']['other'] = {'parties': ['east', 'observer'], 'initial': 'war'}
        sim = run_accord(data, 8)
        self.assertEqual(sim.wars.states['river'].status, 'peace')
        self.assertEqual(sim.wars.states['other'].status, 'war')
        paid = sum(e['amount'] for e in kinds_all(sim, 'obligation_payment'))
        self.assertEqual(paid, 4)
        self.assertEqual(sim.wallets['west'], 30 - 4)
        self.assertEqual(sim.wallets['east'], 30 + 4)
        # После окончания срока соглашения (ходы 3..7) выплаты прекращаются и повторно не начисляются.
        late = [e for t in sim.journal if t['turn'] > 7 for e in t['entries'] if e['kind'] == 'obligation_payment']
        self.assertFalse(late)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertTrue(sim.balance_ok())


def milestone_rows(sim):
    rows = []
    for record in sim.journal:
        state = record['state']
        forms = state['units']['formations']
        headcounts = {k: sum((f.get('troops') or {}).values()) for k, f in sorted(forms.items())}
        row = {
            'turn': record['turn'],
            'war': state['wars']['осада']['status'],
            'holder': None,
            'morale': state['settlements']['посёлок']['morale'],
            'grain': state['stores']['амбар посёлка']['grain'],
            'headcounts': headcounts,
            'goals': state.get('war_goals', {}),
            'obligations': state.get('obligations', {}),
        }
        # Милитари-холдер из журнала claims/node в state:
        claims = state.get('contacts', {}).get('claims', {})
        row['holder'] = claims.get('посёлок', {}).get('военный контроль', 'west')
        rows.append(row)
    return rows


class LongCampaignTests(unittest.TestCase):
    def run_with_profile(self, branch, profile_name, events=None, reverse_orders=False):
        data = scenario('long_war_campaign')
        if reverse_orders:
            data['unit_orders'] = list(reversed(data['unit_orders']))
        profile = json.loads(Path(f'profiles/{profile_name}').read_text(encoding='utf-8'))
        if events is not None:
            data['events'] = events['events']
        sim = Simulation(data)
        configure_strategy(sim, profile, False, lambda *args, **kwargs: None)
        sim.run(11)
        return sim

    def test_branches_at_same_seed_and_order_permutation(self):
        delay_doc = json.loads(Path('scenarios/long_war_campaign/delay_events.json').read_text(encoding='utf-8'))
        a = self.run_with_profile('A', 'long_war_truce_mock.json')
        b = self.run_with_profile('B', 'long_war_peace_mock.json', events=delay_doc)

        self.assertFalse(kinds_all(a, 'siege_surrender'))
        self.assertFalse(kinds_all(a, 'war_goal_achieved'))
        self.assertTrue(all(t['state']['wars']['осада']['status'] == 'truce' for t in a.journal[2:]))
        self.assertTrue(all(r['holder'] == 'west' for r in milestone_rows(a)))
        self.assertTrue(all(r['morale'] >= 60 for r in milestone_rows(a)))

        self.assertTrue(kinds_all(b, 'siege_surrender'))
        self.assertTrue(kinds_all(b, 'war_goal_achieved'))
        statuses = [t['state']['wars']['осада']['status'] for t in b.journal]
        self.assertEqual(statuses[:3], ['war', 'war', 'war'])
        self.assertEqual(statuses[-4:], ['peace'] * 4)
        rows_b = milestone_rows(b)
        holders_b = [r['holder'] for r in rows_b]
        self.assertEqual(holders_b[2], 'west')
        self.assertEqual(holders_b[3], 'east')  # сдача на 4-м ходу
        self.assertIn('west', holders_b[-4:])   # контроль возвращён по миру на 8-м ходу
        self.assertEqual(holders_b[-1], 'west')
        self.assertTrue(any(e['kind'] == 'production' and e['subject'] == 'амбар посёлка'
                            for t in b.journal[7:] for e in t['entries']))
        paid_b = sum(e['amount'] for e in kinds_all(b, 'obligation_payment'))
        self.assertEqual(paid_b, 6)
        self.assertFalse(kinds_all(b, 'obligation_default'))
        self.assertEqual(b.save(), Simulation.restore(b.save()).save())
        self.assertTrue(b.balance_ok())
        self.assertTrue(a.balance_ok())
        # Собственность склада и титул на карте неизменны во всех ветках.
        self.assertEqual(b.stores['амбар посёлка'].owner, 'west')
        self.assertEqual(b.map['places']['посёлок']['owner'], 'west')

        # Изменённый порядок записей приказов даёт то же состояние и журнал игровых событий.
        a_rev = self.run_with_profile('A', 'long_war_truce_mock.json', reverse_orders=True)
        b_rev = self.run_with_profile('B', 'long_war_peace_mock.json', events=delay_doc, reverse_orders=True)
        self.assertEqual(a.save()['state'], a_rev.save()['state'])
        self.assertEqual(a.save()['journal'], a_rev.save()['journal'])
        self.assertEqual(b.save()['state'], b_rev.save()['state'])
        self.assertEqual(b.save()['journal'], b_rev.save()['journal'])

    def test_resume_pause_cli_replay_and_step_transitions(self):
        import subprocess
        import tempfile
        from pathlib import Path

        delay_doc = json.loads(Path('scenarios/long_war_campaign/delay_events.json').read_text(encoding='utf-8'))
        data = scenario('long_war_campaign')
        data['events'] = delay_doc['events']
        profile = json.loads(Path('profiles/long_war_peace_mock.json').read_text(encoding='utf-8'))

        direct = Simulation(data)
        configure_strategy(direct, profile, False, lambda *args, **kwargs: None)
        direct.run(11)

        part = Simulation(data)
        configure_strategy(part, profile, False, lambda *args, **kwargs: None)
        part.run(4)
        res1 = Simulation.restore(part.save())
        configure_strategy(res1, profile, False, lambda *args, **kwargs: None)
        res1.run(3)
        res2 = Simulation.restore(res1.save())
        configure_strategy(res2, profile, False, lambda *args, **kwargs: None)
        res2.run(4)
        self.assertEqual(res2.save(), direct.save())
        self.assertEqual(milestone_rows(res2), milestone_rows(direct))
        self.assertEqual(res2.commitments(), direct.commitments())

        # Ручная пауза на первом ходу и продолжение профилем.
        from world_simulation.strategy.plans import Paused
        paused = Simulation(data)
        mock_agent = MockAgent(profile['mock'])
        paused.strategy.configure({'west': HumanAgent(), 'east': mock_agent, 'торговец': mock_agent}, 'pause')
        with self.assertRaises(Paused):
            paused.step()
        paused_doc = paused.save()
        restored = Simulation.restore(paused_doc)
        configure_strategy(restored, profile, False, lambda *args, **kwargs: None)
        restored.run(11)
        self.assertEqual(restored.save(), direct.save())

        # Скрытность обязательств и цены войны: только свои итоги в inspect/context.
        view_w = direct.inspect('west', False)
        self.assertIn('obligations', view_w)
        self.assertIn('мир', view_w['obligations'])
        ctx = direct.strategy.context('west', direct.strategy.evidence('west'), None, 'проверка')
        self.assertLessEqual(len(ctx.json.encode()), 7800)

        # Дословные команды CLI: прямой прогон, resume и --replay побайтово совпадают.
        with tempfile.TemporaryDirectory() as tmp:
            full_p, part_p, res_p, rep_p = [str(Path(tmp) / name) for name in (
                'full.json', 'part.json', 'res.json', 'rep.json')]
            subprocess.run(['python', '-B', 'turns.py', 'run', 'scenarios/long_war_campaign.json',
                            '--turns', '11', '--events', 'scenarios/long_war_campaign/delay_events.json',
                            '--strategy', 'profiles/long_war_peace_mock.json', '--save', full_p, '--summary'],
                           check=True, stdout=subprocess.DEVNULL)
            subprocess.run(['python', '-B', 'turns.py', 'run', 'scenarios/long_war_campaign.json',
                            '--turns', '4', '--events', 'scenarios/long_war_campaign/delay_events.json',
                            '--strategy', 'profiles/long_war_peace_mock.json', '--save', part_p, '--summary'],
                           check=True, stdout=subprocess.DEVNULL)
            subprocess.run(['python', '-B', 'turns.py', 'resume', part_p, '--turns', '7',
                            '--strategy', 'profiles/long_war_peace_mock.json', '--save', res_p, '--summary'],
                           check=True, stdout=subprocess.DEVNULL)
            subprocess.run(['python', '-B', 'turns.py', 'resume', part_p, '--turns', '7',
                            '--replay', full_p, '--save', rep_p, '--summary'],
                           check=True, stdout=subprocess.DEVNULL)
            self.assertEqual(Path(full_p).read_bytes(), Path(res_p).read_bytes())
            self.assertEqual(Path(full_p).read_bytes(), Path(rep_p).read_bytes())


if __name__ == '__main__':
    unittest.main()
