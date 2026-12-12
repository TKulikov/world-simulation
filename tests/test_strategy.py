"""Приёмка стратегического цикла без внешних запросов."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from world_simulation.strategy.deepseek import DeepSeekAgent, SessionBudget
from world_simulation.strategy.providers import MockAgent, configure_strategy
from world_simulation.core.persistence import read_json
from world_simulation.strategy.plans import Paused, decision_template
from world_simulation.strategy.replay import ReplayAgent, ReplayMismatch
from turns import Simulation


ROOT = Path(__file__).resolve().parents[1]
TARIFF = {'date': '2026-12-01', 'cache_hit': '0.006', 'cache_miss': '0.30', 'output': '1.20'}


def scenario(name):
    return read_json(ROOT / 'scenarios' / (name + '.json'))


def stage(key, op, args, turn, after=()):
    return {'id': key, 'op': op, 'args': args, 'earliest': turn, 'after': list(after)}


def wire_mock(payload, modify=lambda answer: None):
    context = json.loads(payload['messages'][1]['content'])
    view = context['view']
    proposal = {
        'schema': 1, 'actor': view['actor'], 'snapshot': context['snapshot'],
        'reason': 'Имитатор API', 'objective': 'Удержать позицию', 'evidence': [],
        'hypotheses': [], 'review_turn': view['turn'] + 6, 'steps': [], 'watch': [],
        'forecast': None, 'intent': None,
    }
    modify(proposal)
    return {
        'id': f'fixture-{view["actor"]}-{view["turn"]}',
        'choices': [{'finish_reason': 'stop', 'message': {
            'content': json.dumps(proposal), 'reasoning_content': 'Текст вне журнала'}}],
        'usage': {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 10, 'prompt_cache_miss_tokens': 90,
                  'completion_tokens': 25, 'completion_tokens_details': {'reasoning_tokens': 12}},
    }


class StrategicTest(unittest.TestCase):
    def test_successors_inherit_controller_and_replan_independently(self):
        data = scenario('schism')
        data['splits'][0]['successors'][0]['resources'] = {'grain': 0, 'work': 0}
        fixtures = {
            'oaths': {'1': {'steps': [stage('hold', 'wait', {}, 1)], 'review_turn': 8}},
            'oaths_light': {'6': {'steps': [stage('train', 'action', {'action': 'train_recruits'}, 6)]}},
            'oaths_watch': {'6': {'steps': [stage('muster', 'action', {'action': 'muster_guard'}, 6)]}},
        }
        sim = Simulation(data)
        sim.strategy.configure({'oaths': MockAgent(fixtures)})
        sim.run(6)
        self.assertNotIn('oaths', sim.strategy.actors)
        self.assertNotIn('oaths', sim.strategy.plans)
        self.assertEqual(sim.strategy.actors, {'oaths_light', 'oaths_watch'})
        self.assertIs(sim.strategy.agents['oaths_light'], sim.strategy.agents['oaths_watch'])
        light, watch = sim.strategy.plans['oaths_light'], sim.strategy.plans['oaths_watch']
        self.assertNotEqual(light['record'], watch['record'])
        self.assertEqual(light['status'], {'train': 'done'})
        self.assertEqual(watch['status'], {'muster': 'done'})
        self.assertEqual(sim.council.resources['oaths_light']['work'], 1)
        self.assertEqual(sim.council.resources['oaths_watch']['work'], 1)
        sim.run(2)
        self.assertTrue(sim.balance_ok())
        final = sim.save()
        recorded = Simulation.restore(json.loads(json.dumps(final)))
        replay = Simulation(recorded.scenario)
        agent = ReplayAgent(recorded.strategy.records.values())
        replay.strategy.configure(
            dict.fromkeys(recorded.strategy.actors & replay.council.resources.keys(), agent),
            recorded.strategy.fallback)
        if recorded.strategy.controls:
            replay.strategy.replay_controls = (recorded.strategy.controls, agent, None)
        replay.run(8)
        self.assertEqual(replay.save(), final)

    def test_replay_preserves_archived_validation_message(self):
        data = scenario('exchange_and_patrol')
        source = Simulation(data)
        source.strategy.configure({'guard': MockAgent({'guard': {'1': {'forecast': 0}}})}, 'wait')
        source.step()
        archived = next(iter(source.strategy.records.values()))
        actor, turn, digest, _ = archived['context']
        archived['metadata'].pop('diagnostic')
        archived['proposal'] = {**decision_template(actor, turn, digest), 'forecast': 0}
        archived['invalid'] = 'Неверные поля решения'
        entry = next(row for row in source.journal[0]['entries'] if row['kind'] == 'actor_strategy')
        entry['error'] = archived['invalid']
        replay = Simulation(data)
        replay.strategy.configure({'guard': ReplayAgent(source.strategy.records.values())}, 'wait')
        replay.step()
        self.assertEqual(replay.save(), source.save())

    def test_negotiation_and_intent_use_regular_queue_and_accounting(self):
        data = scenario('exchange_and_patrol')
        actor = 'guard'
        intention = {'effect': 'Открытый рынок', 'participants': 'Гильдия и дозор',
                     'means': 'Ярмарка', 'constraints': 'Согласие распорядителя'}
        fixtures = {actor: {'1': {
            'steps': [stage('offer', 'offer', {'action': 'ask_guild', 'amount': 1}, 1)],
            'intent': intention,
        }}}
        sim = Simulation(data)
        sim.strategy.configure({actor: MockAgent(fixtures)}, 'wait')
        sim.step()
        self.assertEqual(sim.council.queue[0][3].amount, 1)
        self.assertEqual(sim.strategy.summary()['gm_intents'][0]['intent'], intention)
        sim.run(4)
        self.assertTrue(any(row['kind'] == 'grant' for row in sim.council.reports[actor]))
        self.assertTrue(sim.council.balance_ok())

    def test_budget_pause_saves_phase_and_reuses_completed_request(self):
        calls = []

        def send(endpoint, key, payload, timeout):
            self.assertEqual(endpoint, 'https://api.deepseek.com/chat/completions')
            self.assertEqual(key, 'fixture-secret')
            self.assertEqual(payload['model'], 'deepseek-flash')
            self.assertEqual(payload['response_format'], {'type': 'json_object'})
            self.assertEqual(payload['thinking'], {'type': 'enabled'})
            body = json.loads(payload['messages'][1]['content'])
            calls.append(body['view']['actor'])
            return json.dumps(wire_mock(payload)).encode()

        config = {'tariff': TARIFF, 'max_tokens': 4096}
        sim = Simulation(scenario('exchange_and_patrol'))
        budget = SessionBudget('1.0', 1, 2, 60, session='fixture')
        agent = DeepSeekAgent(config, budget, 'fixture-secret', send)
        sim.strategy.configure({'guard': agent, 'guild': agent}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        self.assertEqual(len(sim.journal), 0)
        encoded = json.dumps(sim.save())
        self.assertNotIn('fixture-secret', encoded)
        self.assertNotIn('Текст вне журнала', sim.save()['strategy'].__repr__())
        sim = Simulation.restore(json.loads(encoded))
        budget = SessionBudget('1.0', 2, 2, 60, session='fixture')
        budget.restore_usage(sim.strategy.records.values())
        self.assertEqual(budget.attempts, 1)
        agent = DeepSeekAgent(config, budget, 'fixture-secret', send)
        sim.strategy.configure({'guard': agent, 'guild': agent}, 'pause')
        sim.step()
        self.assertEqual(calls, ['guard', 'guild'])
        self.assertEqual(len(sim.journal), 1)
        self.assertEqual(sim.strategy.summary()['requests'], 2)
        self.assertEqual(sim.strategy.summary()['usd_estimated_or_reserved'], 0.00011412)
        self.assertEqual(Simulation.restore(sim.save()).save(), sim.save())

    def test_empty_provider_reply_and_missing_paid_authorization(self):
        sim = Simulation(scenario('exchange_and_patrol'))
        with patch.dict('os.environ', {'DEEPSEEK_API_KEY': 'fixture-secret'}):
            with self.assertRaisesRegex(ValueError, 'allow-paid'):
                configure_strategy(sim, {'provider': 'deepseek'}, False, self.fail)
        errors = []

        def blank(endpoint, key, payload, timeout):
            return json.dumps({'choices': [{'finish_reason': 'stop', 'message': {'content': '  '}}]}).encode()

        agent = DeepSeekAgent({'tariff': TARIFF}, SessionBudget(1, 2, 2, 60), 'fixture', blank, errors.append)
        sim.strategy.configure({'guard': agent}, 'rule')
        sim.step()
        summary = sim.strategy.summary()
        self.assertEqual(summary['requests'], 1)
        self.assertEqual(summary['unknown_usage'], 1)
        self.assertEqual(len(errors), 1)
        self.assertTrue(any(row['kind'] == 'actor_action' and row['subject'] == 'guard'
                            for row in sim.journal[0]['entries']))

    def test_forecast_wakes_only_the_affected_actor(self):
        sim = Simulation(scenario('exchange_and_patrol'))
        fixtures = {'guard': {'1': {'forecast': {'resource': 'grain', 'at_least': 1, 'by_turn': 2}}}}
        sim.strategy.configure(dict.fromkeys(sim.council.resources, MockAgent(fixtures)))
        sim.run(2)
        decisions = [row for row in sim.strategy.records.values() if row['turn'] == 2]
        self.assertEqual([(row['actor'], row['cause']) for row in decisions],
                         [('guard', 'запас не достиг прогноза')])
        self.assertEqual(sim.council.resources['guard']['grain'], 0)

    def test_budget_can_stop_before_transport_and_resume_after_a_completed_turn(self):
        data = scenario('exchange_and_patrol')
        sim = Simulation(data)
        sim.step()
        send = Mock(side_effect=AssertionError('transport must not run'))
        config = {'tariff': TARIFF}
        budget = SessionBudget('0.01', 2, 2, 60)
        sim.strategy.configure({'guard': DeepSeekAgent(config, budget, 'fixture', send)}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        self.assertEqual(len(sim.journal), 1)
        self.assertFalse(send.called)
        self.assertEqual(budget.attempts, 0)
        sim = Simulation.restore(json.loads(json.dumps(sim.save())))
        self.assertEqual(sim.strategy.waiting[0], 'guard')
        sim.strategy.fallback = 'rule'
        sim.step()
        offline = Simulation(data)
        offline.run(2)
        self.assertEqual(sim.snapshot(), offline.snapshot())

    def test_cli_exports_and_applies_human_answer_for_pending_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            saved, profile, answer = [Path(directory) / name for name in ('save.json', 'profile.json', 'answer.json')]
            profile.write_text('{"actors":{"guard":"human"}}')
            prefix = [sys.executable, '-B', str(ROOT / 'turns.py')]
            result = subprocess.run(prefix + ['run', str(ROOT / 'scenarios/exchange_and_patrol.json'),
                                              '--turns', '1', '--strategy', str(profile), '--save', str(saved)],
                                    capture_output=True)
            self.assertEqual(result.returncode, 3, result.stderr)
            waiting = json.loads(subprocess.check_output(prefix + ['context', str(saved)]))
            proposal = waiting['template']
            proposal['steps'] = [stage('offer', 'offer', {'action': 'ask_guild', 'amount': 1}, 1)]
            answer.write_text(json.dumps(proposal))
            subprocess.run(prefix + ['resume', str(saved), '--turns', '1', '--answer', str(answer),
                                     '--save', str(saved)], check=True, capture_output=True)
            sim = Simulation.restore(read_json(saved))
            self.assertEqual(sim.council.queue[0][3].amount, 1)
            self.assertEqual(next(iter(sim.strategy.records.values()))['metadata']['provider'], 'human')

    def test_replay_missing_snapshot_does_not_invent_new_decision(self):
        sim = Simulation(scenario('exchange_and_patrol'))
        sim.strategy.configure({'guard': ReplayAgent([])})
        with self.assertRaises(ReplayMismatch):
            sim.step()
        self.assertEqual(sim.council.queue, [])
        self.assertEqual(sim.journal, [])

    def test_cli_days_remainder_summary_and_until(self):
        with tempfile.TemporaryDirectory() as directory:
            saved = Path(directory) / 'save.json'
            profile = Path(directory) / 'profile.json'
            profile.write_text('{"provider":"mock"}')
            prefix = [sys.executable, '-B', str(ROOT / 'turns.py')]
            subprocess.run(prefix + ['run', str(ROOT / 'scenarios/exchange_and_patrol.json'),
                                     '--days', '2', '--strategy', str(profile), '--save', str(saved),
                                     '--summary'], check=True, capture_output=True)
            self.assertEqual(read_json(saved)['pending_days'], 2)
            result = subprocess.run(prefix + ['resume', str(saved), '--until', '0021-09-03',
                                              '--strategy', str(profile), '--save', str(saved), '--summary'],
                                    check=True, capture_output=True)
            self.assertEqual(json.loads(result.stdout)['turn'], 1)
            self.assertNotIn('pending_days', read_json(saved))

    def test_cli_configurable_calendar_resume_and_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'scenario.json'
            saved = Path(directory) / 'save.json'
            replayed = Path(directory) / 'replay.json'
            profile = Path(directory) / 'profile.json'
            source.write_text(json.dumps({**scenario('exchange_and_patrol'), 'days_per_turn': 5}))
            profile.write_text('{"provider":"mock"}')
            prefix = [sys.executable, '-B', str(ROOT / 'turns.py')]
            subprocess.run(prefix + ['run', str(source), '--days', '9', '--strategy', str(profile),
                                     '--save', str(saved)], check=True, capture_output=True)
            checkpoint = read_json(saved)
            self.assertEqual(checkpoint['turn'], 1)
            self.assertEqual(checkpoint['pending_days'], 4)
            subprocess.run(prefix + ['resume', str(saved), '--until', '0021-09-10',
                                     '--strategy', str(profile), '--save', str(saved)],
                           check=True, capture_output=True)
            data = read_json(saved)
            self.assertNotIn('pending_days', data)
            self.assertEqual([(row['start'], row['end']) for row in data['journal']],
                             [('0021-09-01', '0021-09-05'), ('0021-09-06', '0021-09-10')])
            subprocess.run(prefix + ['run', str(source), '--turns', '2', '--replay', str(saved),
                                     '--save', str(replayed)], check=True, capture_output=True)
            self.assertEqual(read_json(replayed), data)


if __name__ == '__main__':
    unittest.main()
