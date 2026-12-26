"""Переговоры, полномочия и непрерывность решений контроллера при смене состояния войны."""

from copy import deepcopy
import json
import unittest

from tests.support import ROOT, scenario, stage
from tests.test_wars import change, events, pair
from turns import Simulation, read_json
from world_simulation.core.persistence import checkpoint
from world_simulation.strategy.plans import MAX_CONTEXT_BYTES, Paused, decision_template
from world_simulation.strategy.providers import HumanAgent, MockAgent
from world_simulation.strategy.replay import ReplayAgent


UPPER = 'верховье'
LOWER = 'низовье'
ACCORD = 'пропуск обоза'


def view(sim, actor):
    return json.loads(sim.strategy.context(actor, sim.strategy.evidence(actor), None, 'проверка').json)


def action(name, kind, resource):
    return dict(id=name, kind=kind, resource=resource, amount=1, cost={})


def choose(name, turn):
    return {'steps': [stage(name, 'action', {'action': name}, turn)]}


def negotiation():
    data = scenario('canal_truce')
    fixtures = read_json(ROOT / 'profiles' / 'canal_truce_mock.json')['mock']
    return data, fixtures


def configure(sim, fixtures, fallback='wait'):
    sim.strategy.configure(dict.fromkeys(fixtures, MockAgent(fixtures)), fallback)


class WarPlanTest(unittest.TestCase):
    def test_loading_checks_final_signatures_authority_and_pending_peace(self):
        data, fixtures = negotiation()
        sim = Simulation(data)
        configure(sim, fixtures)
        sim.run(2)
        self.assertEqual(sim.wars.states['канал'].status, 'war')
        for mutation in ('signature', 'order', 'authority', 'evidence'):
            with self.subTest(mutation=mutation):
                saved = sim.save()
                saved.pop('checksum')
                row = saved['journal'][-1]
                if mutation == 'signature':
                    for state in (saved['state'], row['state']):
                        del state['allegiances']['accords'][ACCORD]['signatures'][LOWER]
                elif mutation == 'order':
                    row['entries'] = [e for e in row['entries'] if e['kind'] != 'actor_action']
                elif mutation == 'authority':
                    order = next(e for e in row['entries'] if e['kind'] == 'actor_action')
                    order['choice']['action']['id'] = 'отказать'
                else:
                    row['entries'] = [e for e in row['entries'] if e['kind'] != 'diplomatic_accord']
                with self.assertRaisesRegex(ValueError, 'переговоров|войн'):
                    Simulation.restore(checkpoint(saved))

    def test_guarantee_reports_each_target_once_and_restraint_can_be_breached(self):
        for restraint in ([], [['west', 'east']]):
            with self.subTest(restraint=restraint):
                data = scenario('node_battle')
                data['wars'] = pair()
                data['diplomatic_accords'] = {'договор': dict(
                    proposer='observer', parties=list(data['actors']), purpose='Сообщить об инциденте',
                    duration=2, guarantees=[['observer', 'east']], restraint=restraint)}
                fixtures = {}
                for actor, record in data['actors'].items():
                    kind, turn = ('propose_accord', 1) if actor == 'observer' else ('sign_accord', 2)
                    record['actions'] = [action('участие', kind, 'договор')]
                    fixtures[actor] = {str(turn): choose('участие', turn)}
                data['formations']['second'] = deepcopy(data['formations']['west_guard'])
                data['units']['second'] = deepcopy(data['units']['west_guard'])
                data['unit_orders'] = [dict(data['unit_orders'][0], turn=3, unit=key)
                                       for key in ('west_guard', 'second')]
                sim = Simulation(data)
                configure(sim, fixtures)
                sim.run(3)
                self.assertEqual(len(events(sim, 'diplomatic_guarantee')), 1)
                self.assertEqual(sim.allegiances.accords.talks['договор'].outcome,
                                 'breached' if restraint else None)
                resumed = Simulation.restore(sim.save())
                configure(resumed, fixtures)
                resumed.step()
                evidence = resumed.strategy.evidence('observer')
                notice, = [row for row in evidence if row['id'].startswith('diplomatic_guarantee/')]
                self.assertEqual((notice['target'], notice['turn']), ('east', 4))
                self.assertFalse(events(resumed, 'diplomatic_guarantee'))
                sim.step()
                self.assertEqual(resumed.save(), sim.save())

    def test_surrender_requires_a_blockade_that_survived_the_start_of_turn(self):
        for truce in (False, True):
            data, _ = negotiation()
            data['unit_orders'].append(dict(turn=2, authority=LOWER, unit='охрана', action='surrender',
                                            target='шлюз', opponent=UPPER))
            if truce:
                data['war_events'].append(dict(change(2, 'truce', duration=1), war='канал'))
            sim = Simulation(data)
            sim.run(2)
            self.assertEqual(sim.units.node_holder('шлюз'), LOWER if truce else UPPER)
            self.assertEqual(sim.summary()['wars']['канал']['totals']['surrenders'], int(not truce))
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_signed_truce_supply_and_decisions_match_resume_and_replay(self):
        data, fixtures = negotiation()
        sim = Simulation(data)
        configure(sim, fixtures)
        self.assertNotIn('diplomatic_accords', view(sim, LOWER))
        self.assertNotIn('согласиться', view(sim, LOWER)['actions'])
        states = []
        for turn in range(1, 7):
            resumed = Simulation.restore(sim.save())
            configure(resumed, fixtures)
            sim.step()
            resumed.step()
            self.assertEqual(sim.save(), resumed.save())
            self.assertTrue(resumed.balance_ok())
            state = sim.wars.states['канал']
            states.append(state.status)
            if turn == 2:
                self.assertEqual(sim.units.sieges.active['дозор'].prepared_turn, 2)
            if turn == 3:
                self.assertEqual(state.accords, {ACCORD: 4})
                self.assertFalse(sim.units.sieges.active)
                self.assertFalse(view(sim, UPPER)['units']['дозор'].get('siege_orders'))
                for actor in (UPPER, LOWER):
                    plan = sim.strategy.plans[actor]
                    record = sim.strategy.records[plan['record']]
                    info = json.loads(record['context'][3])
                    self.assertEqual(plan['turn'], 3)
                    self.assertEqual(info['wars'], sim.inspect(actor, False)['wars'])
                    self.assertTrue(any(row.get('kind') == 'war_status' for row in info['evidence']))
                    self.assertNotIn('attack', info['operations'])
                    self.assertNotIn('besiege', info['operations'])
            if turn == 5:
                self.assertFalse(sim.units.sieges.active)
                self.assertIn('attack', view(sim, UPPER)['operations'])
        self.assertEqual(states, ['war', 'war', 'truce', 'truce', 'war', 'peace'])
        totals = sim.summary()['wars']['канал']['totals']
        self.assertEqual(totals['turns'], {'war': 3, 'truce': 2, 'peace': 1})
        self.assertEqual(totals['blockades'], 1)
        self.assertNotIn('totals', sim.inspect(UPPER, False)['wars']['канал'])
        self.assertFalse(events(sim, 'unit_order')[0]['applied'])
        self.assertEqual(sim.stores['амбар'].missed, 2)
        self.assertEqual(sim.settlements.states['шлюз'].morale, 76)
        self.assertEqual(sim.caravans['обоз'].cargo, 0)
        self.assertTrue(all(len(row['context'][3].encode()) <= MAX_CONTEXT_BYTES
                            for row in sim.strategy.records.values()))
        replay = Simulation(data)
        agent = ReplayAgent(sim.strategy.records.values())
        replay.strategy.configure(dict.fromkeys(fixtures, agent), 'wait')
        replay.run(6)
        self.assertEqual(replay.save(), sim.save())

        fixtures[LOWER]['2'] = choose('отказать', 2)
        rejected = Simulation(data)
        configure(rejected, fixtures)
        rejected.run(6)
        self.assertEqual(rejected.stores['амбар'].missed, 3)
        self.assertEqual(rejected.settlements.states['шлюз'].morale, 24)
        self.assertEqual(rejected.allegiances.accords.talks[ACCORD].outcome, 'rejected')
        self.assertEqual(len(events(rejected, 'siege_ended')), 1)

    def test_withdrawal_takes_effect_next_turn_and_does_not_cancel_other_truce(self):
        for extra_pause in (False, True):
            with self.subTest(extra=extra_pause):
                data, fixtures = negotiation()
                data['diplomatic_accords'][ACCORD]['duration'] = 8
                data['actors'][LOWER]['actions'].append(action('выйти', 'leave_accord', ACCORD))
                fixtures[LOWER]['3'] = choose('выйти', 3)
                data['war_events'] = ([dict(change(3, 'truce', duration=2), war='канал')] if extra_pause else [])
                data['unit_orders'].append(dict(data['unit_orders'][-1], turn=3))
                sim = Simulation(data)
                configure(sim, fixtures)
                sim.run(3)
                self.assertEqual(sim.allegiances.accords.talks[ACCORD].outcome, 'withdrawn')
                self.assertFalse(events(sim, 'unit_order')[0]['applied'])
                self.assertEqual(sim.wars.states['канал'].status, 'truce')
                resumed = Simulation.restore(sim.save())
                configure(resumed, fixtures)
                resumed.step()
                self.assertEqual(resumed.wars.hostile(LOWER, UPPER), not extra_pause)
                resumed.step()
                self.assertTrue(resumed.wars.hostile(LOWER, UPPER))
                self.assertFalse(resumed.units.sieges.active)
                sim.run(2)
                self.assertEqual(resumed.save(), sim.save())

    def test_signed_peace_ends_war_even_after_agreement_expires(self):
        data, fixtures = negotiation()
        term = data['diplomatic_accords'][ACCORD]
        term['peace'] = term.pop('truce')
        data.pop('war_events')
        data['actors'][UPPER]['actions'].append(action('объявить', 'declare_war', 'канал'))
        sim = Simulation(data)
        configure(sim, fixtures)
        sim.run(3)
        self.assertEqual(sim.wars.states['канал'].status, 'peace')
        self.assertIsNotNone(view(sim, UPPER)['action_limits_now']['объявить'])
        sim = Simulation.restore(sim.save())
        configure(sim, fixtures)
        sim.run(3)
        self.assertEqual(sim.wars.states['канал'].status, 'peace')
        self.assertEqual(sim.wars.states['канал'].since, 3)
        self.assertIsNone(view(sim, UPPER)['action_limits_now']['объявить'])
        self.assertFalse(events(sim, 'battle'))

    def test_counteroffer_waits_for_every_signature_and_peace_survives_expiry(self):
        data, fixtures = negotiation()
        witness = 'посредник'
        data.pop('war_events')
        data['actors'][witness] = dict(provenance='example', resources={}, goals=[], actions=[
            action('подтвердить', 'sign_accord', 'мир')])
        data['diplomatic_accords'][ACCORD]['parties'].append(witness)
        data['diplomatic_accords']['мир'] = dict(
            proposer=LOWER, parties=[LOWER, witness, UPPER], purpose='Совместное обслуживание канала',
            duration=1, peace='канал', counter_to=ACCORD)
        data['actors'][LOWER]['actions'].append(action('ответ', 'propose_accord', 'мир'))
        data['actors'][UPPER]['actions'].append(action('принять', 'sign_accord', 'мир'))
        fixtures[LOWER]['2'] = choose('ответ', 2)
        fixtures[UPPER]['3'] = choose('принять', 3)
        fixtures[witness] = {'4': choose('подтвердить', 4)}
        sim = Simulation(data)
        configure(sim, fixtures)
        sim.run(3)
        self.assertNotIn('wars', sim.inspect(witness, False))
        self.assertEqual(sim.allegiances.accords.talks[ACCORD].outcome, 'countered')
        self.assertEqual(sim.allegiances.accords.talks['мир'].signatures, {LOWER: 2, UPPER: 3})
        resumed = Simulation.restore(sim.save())
        configure(resumed, fixtures)
        resumed.step()
        self.assertTrue(resumed.wars.hostile(LOWER, UPPER))
        self.assertTrue(resumed.units.sieges.active)
        resumed.run(2)
        self.assertEqual(resumed.wars.snapshot()['канал'], {'status': 'peace', 'since': 5})
        self.assertFalse(resumed.units.sieges.active)
        sim.run(3)
        self.assertEqual(sim.save(), resumed.save())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_simultaneous_declarations_are_delivered_once_and_neutral_observer_sees_neither(self):
        data = scenario('node_battle')
        data['wars'] = pair(initial='peace')
        data['unit_orders'].append(dict(data['unit_orders'][0], turn=2))
        fixtures = {}
        for actor in ('west', 'east'):
            data['actors'][actor]['actions'] = [action('declare', 'declare_war', 'river')]
            fixtures[actor] = {'1': choose('declare', 1)}
        sim = Simulation(data)
        configure(sim, fixtures)
        sim.step()
        self.assertFalse(events(sim, 'battle'))
        self.assertEqual(sim.wars.states['river'].declared_by, ['east', 'west'])
        self.assertFalse(sim.wars.hostile('east', 'west'))
        self.assertNotIn('conflict_targets', view(sim, 'west')['units']['west_guard'])
        resumed = Simulation.restore(sim.save())
        configure(resumed, fixtures)
        resumed.step()
        transition, = events(resumed, 'war_status')
        self.assertEqual(transition['declared_by'], ['east', 'west'])
        self.assertTrue(events(resumed, 'battle'))
        self.assertTrue(resumed.wars.hostile('west', 'east'))
        self.assertNotIn('wars', resumed.inspect('observer', False))
        self.assertNotIn('wars', view(resumed, 'observer'))
        self.assertFalse(resumed.strategy.evidence('observer'))
        sim.step()
        self.assertEqual(sim.save(), resumed.save())

    def test_truce_paused_before_planning_remains_in_force_after_manual_input(self):
        data, fixtures = negotiation()
        sim = Simulation(data)
        configure(sim, fixtures, 'pause')
        sim.run(2)
        sim.strategy.configure({UPPER: HumanAgent(), LOWER: MockAgent()}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        self.assertFalse(sim.units.sieges.active)
        restored = Simulation.restore(sim.save())
        self.assertEqual(restored.save(), sim.save())
        actor, turn, digest, body = restored.strategy.waiting
        self.assertEqual((actor, turn), (UPPER, 3))
        self.assertEqual(json.loads(body)['wars']['канал']['status'], 'truce')
        report = restored.summary()['wars']['канал']
        self.assertEqual(report['status'], 'truce')
        self.assertEqual(report['totals']['turns'], {'war': 2, 'truce': 0, 'peace': 0})
        restored.strategy.configure({UPPER: HumanAgent(), LOWER: MockAgent()}, 'pause')
        restored.strategy.submit(decision_template(actor, turn, digest))
        restored.step()
        self.assertEqual(len(events(restored, 'siege_ended')), 1)
        self.assertEqual(len(events(restored, 'war_status')), 1)
        replay = Simulation(data)
        replay.strategy.configure(dict.fromkeys(fixtures, ReplayAgent(restored.strategy.records.values())), 'pause')
        replay.run(3)
        self.assertEqual(restored.save(), replay.save())

    def test_multiturn_assault_can_be_resumed_and_fails_when_truce_starts(self):
        data = scenario('node_battle')
        data['wars'] = pair()
        data['unit_orders'] = []
        data['edges']['западная дорога']['cost'] = 3
        data['war_events'] = [change(2, 'truce', duration=2)]
        fixtures = {'west': {'1': {'steps': [stage(
            'advance', 'attack', dict(unit='west_guard', node='переправа', opponent='east'), 1)]}}}
        sim = Simulation(data)
        configure(sim, fixtures)
        sim.step()
        self.assertEqual(sim.strategy.plans['west']['status']['advance'], 'assaulting')
        saved = sim.save()
        resumed = Simulation.restore(saved)
        configure(resumed, fixtures)
        resumed.step()
        result, = events(resumed, 'actor_stage_result')
        self.assertEqual(result['status'], 'failed')
        self.assertNotIn('attack', view(resumed, 'west')['operations'])
        self.assertFalse(resumed.units.battles.assaults)
        sim.step()
        self.assertEqual(sim.save(), resumed.save())
        for state in (saved['state'], saved['journal'][-1]['state']):
            del state['units']['assaults']
        saved.pop('checksum')
        with self.assertRaisesRegex(ValueError, 'штурма'):
            Simulation.restore(checkpoint(saved))

    def test_raid_is_blocked_at_peace_and_no_resources_are_charged(self):
        for status in ('war', 'peace'):
            data = scenario('node_battle')
            data['wars'] = pair(initial=status)
            data['unit_orders'] = []
            data['formations']['west_guard']['node'] = 'переправа'
            data['actors']['west'].update(resources={'запас': 0, 'время': 1}, actions=[dict(
                id='raid', kind='raid', amount=2, target='east', resource='запас', cost={'время': 1},
                station={'unit': 'west_guard', 'node': 'переправа'}, period=1)])
            data['actors']['east']['resources'] = {'запас': 2}
            sim = Simulation(data)
            sim.step()
            self.assertEqual(bool(events(sim, 'actor_raid')), status == 'war')
            self.assertEqual(sim.summary()['wars']['river']['totals']['raids'], int(status == 'war'))
            self.assertEqual(sim.council.resources['west']['время'], int(status == 'peace'))
            self.assertEqual(sim.council.resources['east']['запас'], 2 if status == 'peace' else 0)
            self.assertTrue(sim.council.balance_ok())

    def test_other_pairs_and_remote_nodes_are_excluded_from_targets(self):
        data = scenario('node_battle')
        data['wars'] = pair()
        data['formations']['east_guard']['node'] = 'восточный лагерь'
        data['edges']['восточная дорога']['nodes'].reverse()
        data['formations']['visitor'] = dict(data['formations']['east_guard'], node='переправа', owner='observer')
        sim = Simulation(data)
        self.assertNotIn('attack', view(sim, 'west')['operations'])
        data['formations']['east_guard']['node'] = 'переправа'
        sim = Simulation(data)
        self.assertEqual(view(sim, 'west')['units']['west_guard']['conflict_targets'], {'переправа': ['east']})

    def test_inconsistent_scenarios_and_missing_authority_are_rejected(self):
        base = scenario('node_battle')
        for wars in (None, [], {'x': {}}, pair('west', 'west'), pair('west', 'unknown'),
                     pair(initial='truce'), {**pair(), 'second': pair('east', 'west')['river']}):
            with self.subTest(wars=wars), self.assertRaises(ValueError):
                Simulation(dict(base, wars=wars))
        for row in (None, {}, change(0, 'war'), change(True, 'peace'), change(2, 'truce'),
                    change(2, 'truce', duration=True), change(2, 'peace', duration=None),
                    change(2, 'war', invalid=True), change(2, 'other'), dict(change(2, 'war'), cause=' '),
                    dict(change(2, 'war'), war='unknown')):
            with self.subTest(row=row), self.assertRaises(ValueError):
                Simulation(dict(base, wars=pair(), war_events=[row]))
        with self.assertRaisesRegex(ValueError, 'war_events'):
            Simulation(dict(base, war_events=[change(1, 'peace')]))
        invalid = deepcopy(base)
        invalid['actors']['observer']['actions'] = [action('start', 'declare_war', 'river')]
        with self.assertRaisesRegex(ValueError, 'сторона'):
            Simulation(dict(invalid, wars=pair()))
        terms = dict(proposer='west', parties=['west', 'east'], duration=2, purpose='Пауза')
        for extra in (dict(truce=None), dict(peace='unknown'), dict(peace='river', truce='river'),
                      dict(truce='river', parties=['west', 'observer'])):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, 'truce'):
                Simulation(dict(base, wars=pair(), diplomatic_accords={'pact': dict(terms, **extra)}))


class WarRulesPlanTest(unittest.TestCase):
    def test_controller_raid_and_halt_decisions_obey_truce_and_keep_visibility(self):
        from tests.test_wars import raiding_crossing
        data = raiding_crossing()
        data['war_events'] = [dict(turn=3, war='river', status='truce', duration=1, cause='Пауза')]
        data['wars']['river']['surrender'] = {'garrison': 'exit', 'supplies': 'transfer'}
        data['actors']['west']['actions'].append(dict(
            id='halt', kind='halt_devastation', amount=1, target='east', resource='west_guard',
            cost={}, duration=1, deliveries=1, period=0))
        fixtures = {
            'west': {
                '1': {'steps': [stage('raid', 'action', {'action': 'raid'}, 1)], 'review_turn': 2},
                '2': {'steps': [stage('halt', 'action', {'action': 'halt'}, 2)], 'review_turn': 3},
                '3': {'steps': [stage('raid', 'action', {'action': 'raid'}, 3)], 'review_turn': 4},
                '4': {'steps': [stage('raid', 'action', {'action': 'raid'}, 4)], 'review_turn': 5},
            },
        }
        sim = Simulation(data)
        configure(sim, fixtures)
        sim.step()
        self.assertEqual(sim.council.resources['east']['запас'], 8)
        self.assertEqual(view(sim, 'west')['wars']['river']['surrender']['garrison'], 'exit')
        sim.step()
        self.assertEqual(sim.allegiances.devastation.active, {})
        self.assertEqual(sim.council.resources['east']['запас'], 8)
        sim.step()
        self.assertFalse(events(sim, 'actor_raid'))
        self.assertEqual(sim.council.resources['east']['запас'], 8)
        sim = Simulation.restore(sim.save())
        configure(sim, fixtures)
        sim.step()
        self.assertTrue(events(sim, 'actor_raid'))
        self.assertEqual(sim.council.resources['east']['запас'], 6)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        self.assertIn('surrender', sim.inspect('west', False)['wars']['river'])
        self.assertNotIn('river', sim.inspect('observer', False).get('wars', {}))

        truce_data = raiding_crossing()
        truce_data['war_events'] = [dict(turn=2, war='river', status='truce', duration=2, cause='Пауза')]
        truce_fixtures = {'west': {
            '1': {'steps': [stage('raid', 'action', {'action': 'raid'}, 1)], 'review_turn': 2},
            '2': {'steps': [stage('raid', 'action', {'action': 'raid'}, 2)], 'review_turn': 3},
        }}
        tsim = Simulation(truce_data)
        configure(tsim, truce_fixtures)
        tsim.run(2)
        raids_turn_two = [e for e in tsim.current if e['kind'] == 'actor_raid']
        self.assertEqual(raids_turn_two, [])
        self.assertEqual(tsim.council.resources['east']['запас'], 8)
        rejected = [e for e in tsim.current if e['kind'] == 'actor_strategy']
        self.assertTrue(rejected)
        self.assertFalse(rejected[0]['accepted'])
        self.assertEqual(tsim.save(), Simulation.restore(tsim.save()).save())

    def test_controller_gets_meeting_report_and_surrender_terms_visible(self):
        data = scenario('node_battle')
        from tests.test_wars import crossing_map
        data['map'] = crossing_map(None)
        data['wars'] = {'river': {'parties': ['west', 'east'], 'initial': 'war',
                                  'surrender': {'garrison': 'capture', 'supplies': 'shared'}}}
        data['formations']['east_guard']['node'] = 'восточный лагерь'
        data['unit_orders'] = [
            dict(turn=1, authority='west', unit='west_guard', action='move', target='переправа'),
            dict(turn=1, authority='east', unit='east_guard', action='move', target='переправа'),
        ]
        sim = Simulation(data)
        configure(sim, {})
        sim.run(2)
        evidence = sim.strategy.evidence('west')
        self.assertTrue(any(row.get('objective') == 'встреча' and 'headcount' in row
                            for row in evidence))
        for entry in evidence:
            self.assertNotIn('enemy_troops', entry)
        self.assertEqual(view(sim, 'east')['wars']['river']['surrender'],
                         dict(garrison='capture', supplies='shared', fallback='capture'))
        self.assertEqual(sim.inspect('east', False)['wars']['river']['surrender']['supplies'], 'shared')
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

    def test_controller_sees_only_own_assault_disputed_flag(self):
        from tests.test_wars import DisputedRulesTest
        data = DisputedRulesTest().disputed_setup()
        sim = Simulation(data)
        configure(sim, {'west': {}, 'observer': {}})
        sim.run(2)
        west_view = view(sim, 'west')
        self.assertTrue(west_view['units']['west_guard']['assault']['disputed'])
        self.assertNotIn('sides', west_view['units']['west_guard']['assault'])
        sim.add_events({'scene_resolutions': [
            {'turn': 3, 'node': 'переправа', 'objective': 'спор штурма', 'winner': None}]})
        sim.step()
        self.assertEqual(sim.units.battles.disputes, {})
        self.assertFalse(any('disputed' in row.get('assault', {})
                             for row in view(sim, 'west')['units'].values()))
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())


if __name__ == '__main__':
    unittest.main()
