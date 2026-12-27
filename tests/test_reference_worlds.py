"""Этап 19: три эталонных мира (Рим–Хань, фэнтези, sci-fi) на одном универсальном движке."""

import copy
import json
import statistics
import time
import unittest

from world_simulation.core.simulation import Simulation
from world_simulation.strategy.campaign import CampaignAgent
from world_simulation.strategy.plans import Context, Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent, configure_strategy
from world_simulation.strategy.replay import ReplayAgent
from tests.support import ROOT, scenario


CONTEXT_LIMIT = 7800
WORLDS = ('rome_han', 'fantasy_houses', 'scifi_sectors')
BRANCHES = {
    'rome_han': ('trade_peace', 'long_clash', 'border_truce'),
    'fantasy_houses': ('early_coalition', 'mana_war', 'truce_mandate'),
    'scifi_sectors': ('truce_trade', 'long_blockade', 'blockade_capitulation'),
}
LEGACY_38 = (
    'agreement_and_preparation', 'army_march', 'canal_truce', 'closed_road',
    'conditional_flank', 'crossing_reinforcements', 'crystals_and_mana', 'delivery',
    'exchange_and_patrol', 'expedition_supply', 'field_aid', 'field_supply_delivery',
    'field_war', 'formations_at_crossing', 'fort_siege', 'fort_siege_park',
    'fortification_works', 'frontline_reinforcements', 'harbor_settlement', 'human_factor',
    'local_dispute', 'local_march', 'long_war_campaign', 'negotiated_passage',
    'node_battle', 'paid_transport', 'partisans', 'post_rotation',
    'production_under_occupation', 'river_crossing', 'river_pocket', 'river_sea_ops',
    'schism', 'seasons_crossing', 'settlement_aftermath', 'valley_retreat',
    'war_campaign', 'workshop_and_academy',
)


def profile_for(name):
    if name == 'fantasy_houses':
        return {'provider': 'campaign', 'actors': {'avatar_host': 'rule'}, 'fallback': 'campaign'}
    return {'provider': 'campaign', 'fallback': 'campaign'}


def dip_auto(turn, template, parties, params=None, proposer=None):
    return {'turn': turn, 'op': 'propose', 'template': template, 'parties': list(parties),
            'proposer': proposer or parties[0], 'params': dict(params or {}), 'auto_sign': list(parties)}


def uni_cmds(org, proposer, kind, params, ref, turn, members):
    out = [{'turn': turn, 'op': 'propose_res', 'org': org, 'proposer': proposer, 'kind': kind,
            'params': params, 'ref': ref}]
    for member in members:
        out.append({'turn': turn, 'op': 'vote', 'ref': ref, 'member': member, 'choice': 'yes'})
    out.append({'turn': turn + 1, 'op': 'resolve', 'ref': ref})
    return out


def mock_fixtures(data, sabotage=False, horizon=260):
    offers = {}
    accepts = {}
    for key, crow in data.get('allegiance_contracts', {}).items():
        patron, vassal = crow['patron'], crow['vassal']
        offers.setdefault(patron, []).append(next(
            a['id'] for a in data['actors'][patron]['actions']
            if a['kind'] == 'offer_service' and a['resource'] == key))
        accepts.setdefault(vassal, []).append(next(
            a['id'] for a in data['actors'][vassal]['actions']
            if a['kind'] == 'accept_service' and a['resource'] == key))
    fix = {}
    for t in range(1, horizon + 1):
        review = t + 1 if t < 3 else (t + 2 if t == 3 else t + 6)
        for actor in data['actors']:
            if actor == 'avatar_host':
                continue
            steps = []
            if t == 1 and actor in offers:
                steps = [{'id': f's_o{i}', 'op': 'action', 'args': {'action': aid}, 'after': [], 'earliest': 1}
                         for i, aid in enumerate(offers[actor])]
            elif t == 2 and actor in accepts:
                steps = [{'id': f's_a{i}', 'op': 'action', 'args': {'action': aid}, 'after': [], 'earliest': 2}
                         for i, aid in enumerate(accepts[actor])]
            elif t == 3 and (sabotage or data.get('seed') == 31) and actor == 'fed':
                steps = [{'id': 's_sab', 'op': 'action', 'args': {'action': 'act_sabotage_store'},
                          'after': [], 'earliest': 3}]
            fix.setdefault(actor, {})[str(t)] = {'review_turn': review, 'steps': steps}
    return fix


def setup_strategy(sim, name, mode, data=None):
    data = data if data is not None else load(name)
    if mode == 'campaign':
        configure_strategy(sim, profile_for(name), False, lambda row: None)
    elif mode == 'mock':
        fix = mock_fixtures(data)
        sim.strategy.configure(
            {a: MockAgent(fix) for a in data['actors'] if a != 'avatar_host'}, 'rule')
    else:
        raise ValueError(mode)


def load(name):
    return scenario(name)


def branch_scenario(name, branch, base=None):
    d = copy.deepcopy(base if base is not None else load(name))
    if name == 'rome_han':
        if branch == 'trade_peace':
            members = d['unions']['organizations']['silk_forum']['members']
            d['unions']['commands'] = uni_cmds('silk_forum', 'steppe', 'mediation', {
                'template': 'мир_условный', 'proposer': 'steppe', 'parties': ['alpha', 'beta'],
                'params': {'term_kind': 'white_peace', 'payment_amount': 5},
                'consenting': ['alpha', 'beta'],
            }, 'med_rh', 3, members)
            d['diplomacy']['commands'] = [dip_auto(6, 'торговый_пакт', ['alpha', 'beta'], proposer='alpha')]
        elif branch == 'long_clash':
            for uk in ('a_leg02', 'a_leg03'):
                d['units'][uk]['readiness'] = 8.8
                d['formations'][uk]['troops'] = {'легионеры': 80}
                d['formations'][uk]['branch_limits'] = {'пехота': 80}
            d['formations']['a_leg03']['node'] = 'p10'
            d['unit_orders'] = [
                {'turn': 2, 'authority': 'alpha', 'unit': 'a_leg02', 'action': 'attack',
                 'target': 'p11', 'opponent': 'beta'},
                {'turn': 2, 'authority': 'alpha', 'unit': 'a_leg03', 'action': 'attack',
                 'target': 'p11', 'opponent': 'beta'},
            ]
        elif branch == 'border_truce':
            d['diplomacy']['commands'] = [
                dip_auto(4, 'перемирие_срок', ['alpha', 'beta'], {'duration': 20})]
            d['war_events'] = [
                {'turn': 28, 'war': 'w_rome_han', 'status': 'war', 'cause': 'обострение после перемирия'}]
    elif name == 'fantasy_houses':
        members = ['house_a', 'house_b', 'vassal']
        if branch == 'early_coalition':
            cmds = uni_cmds('pact', 'vassal', 'mediation', {
                'template': 'мир_условный', 'proposer': 'vassal', 'parties': ['house_a', 'house_b'],
                'params': {'term_kind': 'white_peace', 'payment_amount': 3},
                'consenting': ['house_a', 'house_b'],
            }, 'med_f', 3, members)
            cmds += uni_cmds('pact', 'house_a', 'guarantee', {'protected': 'house_a'}, 'gar_a', 8, members)
            cmds += uni_cmds('pact', 'house_b', 'guarantee', {'protected': 'house_b'}, 'gar_b', 10, members)
            d['unions']['commands'] = cmds
        elif branch == 'mana_war':
            events = []
            for t in range(2, 42):
                events.append({'turn': t, 'effect': 'испить_магическое_поле', 'actor': 'house_a'})
                events.append({'turn': t, 'effect': 'испить_магическое_поле', 'actor': 'house_b'})
            for t in (3, 7, 11, 15):
                events.append({'turn': t, 'effect': 'пламя_небес', 'actor': 'house_a', 'target': 'hb_u00'})
                events.append({'turn': t, 'effect': 'пламя_небес', 'actor': 'house_b', 'target': 'ha_u00'})
            d['effect_events'] = events
        elif branch == 'truce_mandate':
            d['unions']['commands'] = uni_cmds('pact', 'house_a', 'peacekeeping', {
                'war': 'w_houses', 'duration': 60, 'strength': 2}, 'pk_f', 4, members)
    elif name == 'scifi_sectors':
        if branch == 'truce_trade':
            d['diplomacy']['commands'] = [
                dip_auto(5, 'перемирие_срок', ['fed', 'corp'], {'duration': 60}),
                dip_auto(8, 'торговый_пакт', ['fed', 'corp']),
            ]
        elif branch == 'long_blockade':
            d['unit_orders'] = [
                {'turn': 1, 'authority': 'fed', 'unit': 'fed_u00', 'action': 'defend', 'target': 's01'}]
        elif branch == 'blockade_capitulation':
            d['diplomacy']['commands'] = [
                dip_auto(22, 'мир_капитуляция', ['fed', 'corp'], {
                    'owner_nodes': [n for n, pl in d['map']['places'].items() if pl.get('owner') == 'corp'][:3],
                    'owner_to': 'fed', 'capitulation_by': 'corp',
                    'term_kind': 'full_capitulation', 'payment_amount': 50}, proposer='fed'),
            ]
    return d


def run_checked(test, sim, turns, blockade_tracker=None, war_for_blockade=None):
    max_ctx = 0
    times = []
    sizes_by_turn = {}
    for t in range(1, turns + 1):
        t0 = time.monotonic()
        sim.step()
        times.append(time.monotonic() - t0)
        test.assertTrue(sim.balance_ok(), f'баланс мира нарушен на ходу {sim.turn}')
        test.assertTrue(sim.council.balance_ok(), f'баланс пулов нарушен на ходу {sim.turn}')
        for rec in sim.strategy.records.values():
            if rec.get('proposal'):
                sz = len(rec['context'][-1].encode('utf-8'))
                sizes_by_turn.setdefault(sim.turn, []).append(sz)
                max_ctx = max(max_ctx, sz)
        if (blockade_tracker is not None and sim.warfare is not None
                and (war_for_blockade is None or sim.wars.states[war_for_blockade].status == 'war')):
            blockade_tracker.append(max(
                (len(sim.warfare.blockade_edges_against(n, 'corp')) for n in sim.nodes), default=0))
    test.assertLessEqual(max_ctx, CONTEXT_LIMIT)
    test.assertFalse([r for r in sim.strategy.records.values() if r.get('invalid')])
    test.assertFalse([r for r in sim.strategy.records.values() if r.get('error')])
    return {'max_ctx': max_ctx, 'times': times, 'sizes_by_turn': sizes_by_turn}


def kinds_count(sim):
    counts = {}
    for row in sim.journal:
        for event in row.get('entries', ()):
            counts[event['kind']] = counts.get(event['kind'], 0) + 1
    return counts


def events_of(sim, kind):
    return [e for row in sim.journal for e in row.get('entries', ()) if e['kind'] == kind]


def status_history(sim, war_key):
    return [e.get('status') for row in sim.journal for e in row.get('entries', ())
            if e['kind'] == 'war_status' and e.get('subject') == war_key]


def context_for(sim, actor):
    ctx = sim.strategy.context(actor, sim.strategy.evidence(actor), None, 'test-inspect')
    return ctx, json.loads(ctx.json)


class ReferenceWorldDataTest(unittest.TestCase):
    def test_shape_scale_and_balance_on_load(self):
        for name in WORLDS:
            with self.subTest(world=name):
                data = load(name)
                self.assertEqual(data['version'], 2)
                self.assertEqual(len(data['nodes']), 40)
                self.assertEqual(len(data['formations']), 34)
                self.assertGreaterEqual(len(data['troop_types']), 5)
                self.assertNotIn(name, LEGACY_38)
                self.assertEqual(data['reconnaissance']['mode'], 'estimate')
                self.assertTrue(data['reconnaissance']['fog_roads'])
                self.assertEqual(data['war_cost']['mode'], 'incremental')
                self.assertIn('archive', data)
                sim = Simulation(data)
                setup_strategy(sim, name, 'campaign', data)
                run_checked(self, sim, 3)
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_rome_han_blocks_fog_tribute_and_far_road_closure(self):
        d = load('rome_han')
        sim = Simulation(d)
        setup_strategy(sim, 'rome_han', 'campaign', d)
        sim.step()
        rv_turn1 = sim.recon.visible('alpha')
        far_china = {f'p{i}' for i in range(19, 29)}
        self.assertFalse(far_china & set(rv_turn1), 'на первом ходу китайские узлы за пустыней ещё не разведаны')
        for _ in range(13):
            sim.step()
            self.assertTrue(sim.balance_ok() and sim.council.balance_ok())

        self.assertEqual(sim.space.levels, ['экспансия_слой', 'провинция_слой'])
        for region in ('Средиземноморье', 'Балканы и Левант', 'Месопотамия', 'Иранское нагорье',
                       'Центральная Азия', 'Китай', 'Степь'):
            self.assertIn(region, sim.space.children)
        store_resources = {s.resource for s in sim.stores.values()}
        self.assertTrue({'зерно', 'железо', 'соль', 'шёлк', 'лошади'} <= store_resources)
        self.assertTrue(all(s.grain >= 0 for s in sim.stores.values()))

        terms = sim.inspect('alpha', False)['service_terms']
        self.assertEqual(terms['клиентский_договор']['answer'], 'accepted')
        self.assertEqual(terms['степная_дань_договор']['answer'], 'accepted')
        self.assertEqual(set(terms['клиентский_договор']['tribute']), {'серебро'})
        self.assertEqual(set(terms['степная_дань_договор']['tribute']), {'шёлк', 'серебро'})
        tribute_events = events_of(sim, 'political_tribute')
        self.assertGreater(len(tribute_events), 0)

        self.assertEqual(d['institutions']['polities']['alpha']['ruler'], 'Ферзь_западной_империи')
        self.assertIn('сенат', sim.institutions.polity_cfg['alpha']['organs'])
        self.assertIn('верхний_двор', sim.institutions.polity_cfg['beta']['organs'])
        self.assertNotEqual(sim.institutions.polity_cfg['alpha']['form'],
                           sim.institutions.polity_cfg['beta']['form'])
        self.assertTrue(any(u.owner == 'steppe' for u in sim.units.forms.values()))
        self.assertEqual(sim.inspect('steppe', False)['war_support'], {})
        self.assertEqual(sim.diplomacy.sanctions['silk_road_tariff']['status'], 'active')
        self.assertTrue(sim.demography.epidemics or sum(sim.demography.sick.values()) > 0)
        self.assertIn('p10', d['fortifications'])

        uinfos = [u for row in sim.recon.known.values() for u in row.get('units', {}).values()]
        self.assertTrue(uinfos)
        self.assertTrue(all(u.get('low', 0) <= u.get('high', 0) for u in uinfos))
        self.assertTrue(any(u['low'] < u['high'] for u in uinfos), 'разведоценки являются интервалами')

        # Скрытый нерегулярный отряд и поддержка войн других акторов не видны врагу.
        self.assertFalse(sim.irregular.visible_to('s_horse04', 'alpha'))
        insp_a = sim.inspect('alpha', False)
        ctx_a, body_a = context_for(sim, 'alpha')
        self.assertNotIn('s_horse04', json.dumps(insp_a, ensure_ascii=False))
        self.assertNotIn('s_horse04', ctx_a.json)
        self.assertNotIn('s_horse04', json.dumps(sim.strategy.actor_summary('alpha'), ensure_ascii=False))
        self.assertEqual(insp_a['war_support'], sim.war_support.visible('alpha'))

        # Дальнее закрытие дороги в Китае существует в мире, но скрыто туманом от alpha.
        d2 = load('rome_han')
        far_edge = next(k for k, e in d2['edges'].items() if set(e['nodes']) == {'p26', 'p27'})
        d2.setdefault('effects', {})['далёкое_перекрытие_пути'] = {
            'target': None, 'cooldown': 0, 'cost': {},
            'primitives': [{'op': 'close_edge', 'edge': far_edge, 'duration': 80}],
        }
        d2['effect_events'] = [{'turn': 2, 'effect': 'далёкое_перекрытие_пути', 'actor': 'alpha'}]
        sim2 = Simulation(d2)
        setup_strategy(sim2, 'rome_han', 'campaign', d2)
        sim2.run(8)
        self.assertIn(far_edge, sim2.closed)
        self.assertNotIn(far_edge, sim2.recon.known_closed_edges('alpha'))
        ctx2 = sim2.strategy.context('alpha', sim2.strategy.evidence('alpha'), None, 'test-road')
        self.assertNotIn(far_edge, ctx2.json)
        self.assertNotIn(far_edge, json.dumps(sim2.inspect('alpha', False), ensure_ascii=False))

    def test_fantasy_blocks_traits_avatar_society_and_hidden_forces(self):
        d = branch_scenario('fantasy_houses', 'early_coalition')
        sim = Simulation(d)
        setup_strategy(sim, 'fantasy_houses', 'campaign', d)
        sim.run(20)
        self.assertTrue(sim.balance_ok() and sim.council.balance_ok())
        ks = kinds_count(sim)
        for uk in ('dragon_beast', 'house_golem'):
            for flag in ('food', 'disease', 'morale', 'desertion'):
                self.assertFalse(sim.warfare.unit_trait(uk, flag))
            self.assertFalse(any(e.get('unit') == uk or e.get('subject') == uk
                                 for e in events_of(sim, 'unit_shortage')))
        self.assertGreater(ks.get('avatar_domain_report', 0), 0)
        self.assertGreater(ks.get('crisis_effect', 0), 0)
        self.assertGreater(ks.get('society_channel', 0), 0)
        self.assertIn('мана', sim.inspect('house_a', False)['resources'])
        terms = sim.inspect('house_a', False)['service_terms']['храмовая_присяга']
        self.assertEqual(terms['answer'], 'accepted')
        self.assertEqual(set(terms['tribute']), {'серебро', 'мана'})

        self.assertIn('hb_u10', sim.irregular.rules)
        self.assertFalse(sim.irregular.visible_to('hb_u10', 'house_a'))
        insp_a = sim.inspect('house_a', False)
        ctx_a, _ = context_for(sim, 'house_a')
        self.assertNotIn('hb_u10', json.dumps(insp_a, ensure_ascii=False))
        self.assertNotIn('hb_u10', ctx_a.json)
        self.assertNotIn('w_threat_b', insp_a['war_support'])
        self.assertEqual(insp_a['war_support'], sim.war_support.visible('house_a'))
        # Мана — обычный ресурс пула, а заклинания объявлены только в JSON сценария.
        self.assertIn('пламя_небес', sim.effects.defs)
        self.assertIn('испить_магическое_поле', sim.effects.defs)

    def test_scifi_blocks_sensors_drones_covert_and_base_capture(self):
        d = branch_scenario('scifi_sectors', 'long_blockade')
        sim = Simulation(d)
        setup_strategy(sim, 'scifi_sectors', 'campaign', d)
        sim.run(28)
        ks = kinds_count(sim)
        self.assertEqual(sim.space.levels, ['сектор', 'система'])
        self.assertEqual(len(sim.space.children), 5)
        self.assertIn('десант_модуль', json.dumps(d['movement_domains'], ensure_ascii=False))
        self.assertTrue(d['warfare']['domains']['гиперканал']['intercept'])
        self.assertTrue(d['warfare']['domains']['гиперканал']['blockade'])
        forms = {sim.institutions.polity_cfg[a]['form'] for a in ('fed', 'corp', 'auton')}
        self.assertEqual(forms, {'федерация', 'корпорация', 'автономная_система'})
        self.assertIn('сенат_федерации', sim.institutions.polity_cfg['fed']['organs'])
        self.assertIn('совет_директоров', sim.institutions.polity_cfg['corp']['organs'])
        self.assertIn('консорциум_контуров', sim.institutions.polity_cfg['auton']['organs'])

        drones = [k for k, u in sim.units.units.items() if u.profile == 'проф_дрон']
        self.assertGreaterEqual(len(drones), 8)
        for dk in drones:
            self.assertFalse(sim.warfare.unit_trait(dk, 'food'))
            self.assertFalse(sim.warfare.unit_trait(dk, 'disease'))
            self.assertTrue(sim.warfare.unit_trait(dk, 'repair'))
        self.assertFalse(any(e.get('unit') in drones or e.get('subject') in drones
                             for e in events_of(sim, 'unit_shortage')))
        self.assertGreater(ks.get('bf_repair', 0), 0)
        self.assertGreater(ks.get('unit_produced', 0), 0)
        self.assertGreaterEqual(ks.get('effect_applied', 0), 4)
        known_kinds = {row.get('kind') for row in sim.recon.known.values()}
        self.assertIn('сенсорная_сеть_буев', known_kinds)

        self.assertGreater(ks.get('covert_applied', 0), 0)
        insp_corp = sim.inspect('corp', False)
        ctx_corp = sim.strategy.context('corp', sim.strategy.evidence('corp'), None, 'test-cov').json
        self.assertNotIn('агент_тень', json.dumps(insp_corp, ensure_ascii=False))
        self.assertNotIn('агент_тень', ctx_corp)
        self.assertIn('агент_тень', json.dumps(sim.inspect('fed', False), ensure_ascii=False))

        # Военный захват базы домена на узле s06 отрядами fed без закрывающей блокады домена.
        for mode in ('campaign', 'mock'):
            with self.subTest(base_capture=mode):
                db = branch_scenario('scifi_sectors', 'long_blockade')
                db['warfare']['domains']['гиперканал']['blockade'] = False
                db['diplomacy']['commands'] = []
                for uk in ('fed_u03', 'fed_u04', 'fed_u05'):
                    db['units'][uk]['readiness'] = 6.3
                    db['formations'][uk]['troops'] = {'десантники': 60}
                    db['formations'][uk]['branch_limits'] = {'десант': 60}
                    db['formations'][uk]['node'] = 's05'
                db['unit_orders'] = [
                    {'turn': 2, 'authority': 'fed', 'unit': uk, 'action': 'attack',
                     'target': 's06', 'opponent': 'corp'}
                    for uk in ('fed_u03', 'fed_u04', 'fed_u05')
                ]
                bsim = Simulation(db)
                setup_strategy(bsim, 'scifi_sectors', mode, db)
                run_checked(self, bsim, 8)
                self.assertEqual(bsim.warfare.base_ctrl['s06']['controller'], 'fed')
                self.assertEqual(bsim.units.node_holder('s06'), 'fed')
                self.assertGreater(kinds_count(bsim).get('bf_bases', 0), 0)
                self.assertEqual(bsim.save(), Simulation.restore(bsim.save()).save())


class ReferenceWorldBranchesTest(unittest.TestCase):
    def _check_world_branches(self, name):
        outcomes = {}
        for branch in BRANCHES[name]:
            for mode in ('campaign', 'mock'):
                with self.subTest(world=name, branch=branch, mode=mode):
                    data = branch_scenario(name, branch)
                    seed = data['seed']
                    self.assertEqual(seed, load(name)['seed'])
                    full = Simulation(data)
                    setup_strategy(full, name, mode, data)
                    blockade_max = [] if name == 'scifi_sectors' else None
                    bw = 'w_main' if name == 'scifi_sectors' else None
                    run_checked(self, full, 22, blockade_max, bw)
                    part = full.save()
                    run_checked(self, full, 22, blockade_max, bw)
                    full_doc = full.save()

                    resumed = Simulation.restore(part)
                    setup_strategy(resumed, name, mode, data)
                    run_checked(self, resumed, 22, None, 'w_main')
                    self.assertEqual(resumed.save(), full_doc, 'resume после 22 ходов разошёлся с run')

                    replay = Simulation(data)
                    setup_strategy(replay, name, mode, data)
                    replay.strategy.agents = {
                        a: ReplayAgent(full.strategy.records.values()) for a in replay.strategy.actors}
                    run_checked(self, replay, 44)
                    self.assertEqual(replay.save(), full_doc, 'ReplayAgent разошёлся с run')

                    ks = kinds_count(full)
                    if name == 'rome_han':
                        st = full.wars.states['w_rome_han'].status
                        hist = status_history(full, 'w_rome_han')
                        outcomes.setdefault(mode, []).append((st, tuple(hist), full.units.node_holder('p11')))
                        self.assertGreater(ks.get('political_tribute', 0), 0)
                        self.assertTrue(full.balance_ok() and full.council.balance_ok())
                        self.assertTrue(all(v >= 0 for v in full.council.resources['alpha'].values()))
                        self.assertTrue(all(s.grain >= 0 for s in full.stores.values()))
                        if branch == 'trade_peace':
                            self.assertEqual(st, 'peace')
                            self.assertIn('peace', hist)
                            self.assertEqual(len(full.diplomacy.active_talks('trade')), 1)
                            self.assertEqual(full.diplomacy.sanctions['silk_road_tariff']['status'], 'lifted')
                            self.assertGreater(ks.get('union_mediation', 0), 0)
                            init_owners = {n: data['map']['places'][n].get('owner') for n in data['nodes']}
                            changed = [n for n in init_owners
                                       if full.map['places'][n].get('owner') != init_owners[n]]
                            self.assertEqual(changed, [], 'мирная ветвь завершилась без перекроя суверенитета')
                        elif branch == 'long_clash':
                            self.assertEqual(st, 'war')
                            self.assertEqual(hist, [])
                            self.assertEqual(full.units.node_holder('p11'), 'alpha')
                            self.assertEqual(full.diplomacy.sanctions['silk_road_tariff']['status'], 'active')
                            self.assertEqual(len(full.diplomacy.active_talks('trade')), 0)
                        elif branch == 'border_truce':
                            self.assertEqual(st, 'war')
                            self.assertIn('truce', hist)
                            self.assertGreater(len(hist), 1)
                            self.assertIn('war', hist[hist.index('truce') + 1:])
                    elif name == 'fantasy_houses':
                        st = {wk: s.status for wk, s in full.wars.states.items()}
                        outcomes.setdefault(mode, []).append(
                            (st['w_houses'], st['w_threat_a'], st['w_threat_b'],
                             full.council.resources['house_a']['мана'] < 10))
                        self.assertEqual(st['w_threat_a'], 'war')
                        self.assertEqual(st['w_threat_b'], 'war')
                        mana_a = full.council.resources['house_a']['мана']
                        mana_b = full.council.resources['house_b']['мана']
                        self.assertGreaterEqual(mana_a, 0)
                        self.assertGreaterEqual(mana_b, 0)
                        if branch == 'early_coalition':
                            self.assertEqual(st['w_houses'], 'peace')
                            self.assertEqual(ks.get('union_mediation', 0), 1)
                            self.assertEqual(ks.get('union_guarantee', 0), 2)
                            self.assertEqual(len(full.unions.guarantees), 2)
                            self.assertGreater(mana_a, 50)
                        elif branch == 'mana_war':
                            self.assertEqual(st['w_houses'], 'war')
                            self.assertLessEqual(mana_a, 5)
                            self.assertLessEqual(mana_b, 5)
                            self.assertGreater(ks.get('effect_applied', 0), 20)
                            self.assertGreater(ks.get('effect_blocked', 0), 0)
                        elif branch == 'truce_mandate':
                            self.assertEqual(st['w_houses'], 'truce')
                            self.assertEqual(ks.get('union_mandate', 0), 1)
                            self.assertEqual(len(full.unions.mandates), 1)
                    elif name == 'scifi_sectors':
                        st = full.wars.states['w_main'].status
                        hist = status_history(full, 'w_main')
                        outcomes.setdefault(mode, []).append((st, tuple(hist)))
                        drones_now = {k for k, u in full.units.units.items() if u.profile == 'проф_дрон'}
                        self.assertFalse(any(e.get('unit') in drones_now or e.get('subject') in drones_now
                                             for e in events_of(full, 'unit_shortage')))
                        self.assertGreater(ks.get('unit_produced', 0), 0)
                        self.assertGreaterEqual(ks.get('effect_applied', 0), 4)
                        self.assertGreaterEqual(ks.get('covert_applied', 0), 1)
                        self.assertIn('сенсорная_сеть_буев',
                                      {r.get('kind') for r in full.recon.known.values()})
                        if mode == 'campaign':
                            self.assertGreater(ks.get('bf_intercept', 0), 0)
                        if branch == 'truce_trade':
                            self.assertEqual(st, 'truce')
                            self.assertIn('truce', hist)
                            self.assertEqual(len(full.diplomacy.active_talks('trade')), 1)
                            self.assertEqual(full.diplomacy.sanctions['silk_alloy_tariff']['status'], 'lifted')
                        elif branch == 'long_blockade':
                            self.assertEqual(st, 'war')
                            self.assertEqual(hist, [])
                            self.assertGreater(max(blockade_max), 0)
                            self.assertEqual(full.diplomacy.sanctions['silk_alloy_tariff']['status'], 'active')
                        elif branch == 'blockade_capitulation':
                            self.assertEqual(st, 'peace')
                            self.assertIn('peace', hist)
                            peace_events = [row['turn'] for row in full.journal for e in row.get('entries', ())
                                            if e['kind'] == 'war_status' and e.get('status') == 'peace']
                            self.assertTrue(peace_events and min(peace_events) >= 22,
                                            'мир наступил только после периода войны и блокады')
                            self.assertTrue(max(blockade_max[:21]) > 0, 'до капитуляции шла блокада')
                            target_nodes = [n for n, pl in data['map']['places'].items()
                                            if pl.get('owner') == 'corp'][:3]
                            for node in target_nodes:
                                self.assertEqual(full.map['places'][node].get('owner'), 'fed')
                            self.assertEqual(full.diplomacy.sanctions['silk_alloy_tariff']['status'], 'lifted')
        for mode in ('campaign', 'mock'):
            self.assertEqual(len(set(outcomes[mode])), 3,
                             f'три ветви {name} при одном seed должны давать три разных исхода ({mode})')

    def test_rome_three_branches_both_controllers_replay_resume(self):
        self._check_world_branches('rome_han')

    def test_fantasy_three_branches_both_controllers_replay_resume(self):
        self._check_world_branches('fantasy_houses')

    def test_scifi_three_branches_both_controllers_replay_resume(self):
        self._check_world_branches('scifi_sectors')

    def test_manual_pause_submit_reproducible_and_restorable(self):
        def drive(s, target_turn):
            guard = 0
            while s.turn < target_turn:
                guard += 1
                self.assertLess(guard, 500, 'цикл ручной паузы не сходится')
                if s.strategy.paused and s.strategy.waiting is not None:
                    actor, turn, digest, body = s.strategy.waiting
                    reply = CampaignAgent().decide(Context(actor, turn, digest, body))
                    proposal = reply.proposal if hasattr(reply, 'proposal') else reply
                    s.strategy.submit(json.loads(json.dumps(proposal)))
                try:
                    s.step()
                except Paused:
                    pass

        for name in WORLDS:
            with self.subTest(world=name):
                data = branch_scenario(name, BRANCHES[name][1])
                main = [a for a in data['actors'] if a != 'avatar_host']
                sim = Simulation(data)
                setup_strategy(sim, name, 'campaign', data)
                sim.run(5)
                sim.strategy.configure({a: HumanAgent() for a in main}, 'pause')
                with self.assertRaises(Paused):
                    sim.step()
                paused_doc = sim.save()
                self.assertEqual(Simulation.restore(paused_doc).save(), paused_doc)

                other = Simulation.restore(paused_doc)
                setup_strategy(other, name, 'campaign', data)
                other.strategy.configure({a: HumanAgent() for a in main}, 'pause')
                drive(sim, 18)
                drive(other, 18)
                self.assertEqual(sim.save(), other.save())

                part = sim.save()
                setup_strategy(sim, name, 'campaign', data)
                sim.run(4)
                restored = Simulation.restore(part)
                setup_strategy(restored, name, 'campaign', data)
                restored.run(4)
                self.assertEqual(restored.save(), sim.save())

    def test_long_205_turn_archive_context_and_step_cost(self):
        for name in WORLDS:
            with self.subTest(world=name):
                data = branch_scenario(name, BRANCHES[name][0])
                sim = Simulation(data)
                setup_strategy(sim, name, 'campaign', data)
                stats = run_checked(self, sim, 205)
                early_sizes = [s for t, sizes in stats['sizes_by_turn'].items()
                               if 15 <= t <= 35 for s in sizes]
                late_sizes = [s for t, sizes in stats['sizes_by_turn'].items()
                              if 180 <= t <= 205 for s in sizes]
                early_ctx = statistics.mean(early_sizes)
                late_ctx = statistics.mean(late_sizes)
                self.assertLess(late_ctx, early_ctx * 1.1, 'контекст не растёт линейно к ходу 205')
                early_t = statistics.mean(stats['times'][10:35])
                late_t = statistics.mean(stats['times'][170:205])
                self.assertLess(late_t, max(early_t * 4, early_t + 0.05), 'стоимость хода не растёт квадратично')

                doc = sim.save()
                self.assertIn('archive', doc)
                self.assertEqual(doc['archive']['cutoff_turn'], 189)
                self.assertTrue(doc['archive']['milestones'])
                self.assertTrue(all(r.get('archived') is True for r in doc['journal'][:189]))
                self.assertTrue(all('entries' in r for r in doc['journal'][189:]))
                restored = Simulation.restore(doc)
                self.assertEqual(restored.save(), doc, 'архивный снимок восстанавливается побайтово')

                setup_strategy(restored, name, 'campaign', data)
                restored.run(6)
                sim.run(6)
                self.assertEqual(restored.save(), sim.save(), 'resume с архивной точки совпадает побайтово')
                self.assertTrue(sim.balance_ok() and sim.council.balance_ok())

    def test_legacy_38_scenarios_and_nested_event_packages(self):
        root = ROOT / 'scenarios'
        root_jsons = sorted(p.stem for p in root.glob('*.json'))
        self.assertTrue(set(LEGACY_38) <= set(root_jsons))
        self.assertTrue({'campaign_ops', 'long_history', 'fog_front', 'warfare_world'} <= set(root_jsons))
        for name in root_jsons:
            with self.subTest(root_scenario=name):
                sim = Simulation(scenario(name))
                sim.run(3)
                self.assertTrue(sim.balance_ok())
                self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())
        for sub in sorted(p for p in root.iterdir() if p.is_dir()):
            for path in sorted(sub.glob('*.json')):
                with self.subTest(package=str(path.relative_to(root))):
                    sim = Simulation(scenario(sub.name))
                    sim.add_events(json.loads(path.read_text(encoding='utf-8')))
                    sim.run(2)
                    self.assertTrue(sim.balance_ok())


if __name__ == '__main__':
    unittest.main()
