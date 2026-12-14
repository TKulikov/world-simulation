"""Приёмка LocalAgent через OpenAI-совместимый HTTP-имитатор на loopback."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
from time import sleep
import unittest
from unittest.mock import Mock, patch

from tests.support import ROOT, scenario, stage, wire_mock
from turns import Simulation
from world_simulation.cli.diagnostics import strategy_report
from world_simulation.core.persistence import read_json, save_json
from world_simulation.strategy.local import LocalAgent, LocalLimits
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.protocol import SYSTEM, prompt_for
from world_simulation.strategy.providers import configure_strategy
from world_simulation.strategy.settings import _model_setting


@contextmanager
def simulator(reply):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['content-length'])))
            calls.append((self.path, self.headers.get('Authorization'), payload))
            status, body, headers = reply(payload, len(calls))
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02})
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/v1', calls
        finally:
            server.shutdown()
            thread.join()


def configure(sim, address, **settings):
    profile = {'provider': 'local', 'local': {'base_url': address, 'model': 'test-model', **settings}}
    configure_strategy(sim, profile, False, lambda row: None)


class LocalTest(unittest.TestCase):
    def test_model_settings_from_dotenv(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {}, clear=True):
            path = Path(directory) / '.env'
            with patch('world_simulation.strategy.settings._ENV_FILE', path):
                self.assertIsNone(_model_setting('DEEPSEEK_API_KEY'))
                path.write_text('DEEPSEEK_API_KEY=fixture\nWORLD_SIMULATION_LOCAL_API_KEY=\n'
                                'CUSTOM_KEY="a=b"\n', encoding='utf-8')
                self.assertEqual(_model_setting('DEEPSEEK_API_KEY'), 'fixture')
                self.assertIsNone(_model_setting('WORLD_SIMULATION_LOCAL_API_KEY'))
                agent = LocalAgent({'model': 'x', 'api_key_env': 'CUSTOM_KEY'}, LocalLimits())
                self.assertEqual(agent.api_key, 'a=b')
                with patch.dict('os.environ', {'CUSTOM_KEY': 'override', 'DEEPSEEK_API_KEY': ''}):
                    self.assertEqual(_model_setting('CUSTOM_KEY'), 'override')
                    self.assertEqual(_model_setting('DEEPSEEK_API_KEY'), '')

    def test_request_mixed_profiles_reasoning_and_retry(self):
        def reply(payload, number):
            if number == 1:
                return 200, b'{broken', {}
            packet = wire_mock(payload)
            content = packet['choices'][0]['message']['content']
            proposal = json.loads(content)
            if proposal['actor'] == 'guild':
                del packet['usage']
            return 200, packet, {}

        with simulator(reply) as (address, calls), patch.dict(
                'os.environ', {'HTTP_PROXY': 'http://127.0.0.1:1', 'http_proxy': 'http://127.0.0.1:1', 'NO_PROXY': '',
                               'DEEPSEEK_API_KEY': 'never-forward-this', 'WORLD_SIMULATION_LOCAL_API_KEY': ''}):
            sim = Simulation(scenario('exchange_and_patrol'))
            configure_strategy(sim, {
                'provider': 'local', 'local': {'base_url': address, 'model': 'first', 'retries': 1},
                'actors': {'guard': {'model': 'guard model', 'temperature': 0.2},
                           'guild': {'response_format': 'json'}},
            }, False, self.fail_if_paid)
            sim.step()
        self.assertEqual(len(calls), 3)
        for path, key, payload in calls:
            self.assertEqual(path, '/v1/chat/completions')
            self.assertIsNone(key)
            self.assertFalse({'thinking', 'reasoning_effort', 'tools'} & payload.keys())
            self.assertFalse(payload['stream'])
        self.assertEqual(calls[0][2]['model'], 'guard model')
        self.assertEqual(calls[0][2]['temperature'], 0.2)
        self.assertEqual(calls[0][2]['response_format'], {'type': 'json_object'})
        self.assertEqual(calls[1][2]['messages'][1], calls[0][2]['messages'][1])
        self.assertIn('отклонена', calls[1][2]['messages'][0]['content'])
        self.assertNotIn('response_format', calls[2][2])
        self.assertNotIn('Текст вне журнала', str(sim.save()))
        report = strategy_report(sim, {})
        self.assertEqual(report['request_outcomes'], {'format': 1, 'accepted': 2})
        self.assertEqual(report['usage']['requests_without_usage'], 2)
        self.assertEqual(report['usage']['completion_tokens'], 25)
        self.assertEqual(report['usage']['reasoning_tokens'], 12)

    def fail_if_paid(self, attempt):
        self.assertNotIn('upper_usd', attempt)

    def test_opencode_profile(self):
        config = read_json(ROOT / 'profiles/opencode.json')['local']
        with patch.dict('os.environ', {'OPENCODE_BASE_URL': 'https://example.test/api/v1/',
                                       'OPENCODE_API_KEY': 'fixture'}):
            agent = LocalAgent(config, LocalLimits())
            self.assertEqual(agent.endpoint, 'https://example.test/api/v1/chat/completions')
            self.assertEqual(agent.api_key, 'fixture')
            self.assertEqual(agent.max_tokens, 32768)
            self.assertEqual(agent.timeout, 600)
            with self.assertRaisesRegex(ValueError, 'base_url_env'):
                LocalAgent(dict(config, base_url='https://example.test'), LocalLimits())
            for address in ('', 'http://example.test/v1', 'https://example.test/v1/chat/completions'):
                with patch.dict('os.environ', {'OPENCODE_BASE_URL': address}), self.assertRaises(ValueError):
                    LocalAgent(config, LocalLimits())

    def test_custom_api_keys_and_external_base_urls(self):
        with simulator(lambda payload, _: (200, wire_mock(payload), {})) as (address, calls), patch.dict(
                'os.environ', {'WORLD_SIMULATION_LOCAL_API_KEY': 'legacy-key',
                               'TEST_GUARD_KEY': 'guard-secret', 'TEST_GUILD_KEY': 'guild-secret',
                               'TEST_MISSING_KEY': ''}):
            sim = Simulation(scenario('exchange_and_patrol'))
            configure_strategy(sim, {
                'provider': 'local',
                'local': {'base_url': address, 'model': 'generic-model', 'api_key_env': 'TEST_GUARD_KEY'},
                'actors': {'guild': {'api_key_env': 'TEST_GUILD_KEY'}},
            }, False, self.fail_if_paid)
            sim.step()
            self.assertEqual([call[1] for call in calls], ['Bearer guard-secret', 'Bearer guild-secret'])
            saved = str(sim.save())
            for key in ('guard-secret', 'guild-secret', 'legacy-key'):
                self.assertNotIn(key, saved)
            with self.assertRaises(ValueError):
                LocalAgent({'model': 'x', 'api_key_env': 'TEST_MISSING_KEY'}, LocalLimits(), 'legacy-key')
            for base in ('https://example.test', 'https://example.test/api/v2',
                         'https://example.test/compatible-mode/v1'):
                agent = LocalAgent({'model': 'x', 'base_url': base, 'allow_remote': True,
                                    'api_key_env': 'TEST_GUARD_KEY'}, LocalLimits())
                self.assertEqual(agent.endpoint, base + '/chat/completions')
            for base in ('http://example.test/v1', 'https://example.test/v1/v1',
                         'https://example.test/v1/chat/completions'):
                with self.subTest(base=base), self.assertRaises(ValueError):
                    LocalAgent({'model': 'x', 'base_url': base, 'allow_remote': True,
                                'api_key_env': 'TEST_GUARD_KEY'}, LocalLimits())

    def test_transport_refuses_redirect_and_no_cloud_on_down_server(self):
        with simulator(lambda *_: (200, {}, {})) as (sink, forwarded):
            with simulator(lambda *_: (307, b'', {'Location': sink + '/chat/completions'})) as (source, calls):
                sim = Simulation(scenario('exchange_and_patrol'))
                with patch.dict('os.environ', {'WORLD_SIMULATION_LOCAL_API_KEY': 'private-test-key'}):
                    configure(sim, source, retries=2)
                with self.assertRaises(Paused):
                    sim.step()
                self.assertEqual(calls[0][1], 'Bearer private-test-key')
                self.assertEqual(len(calls), 1)
                self.assertEqual(forwarded, [])
                self.assertNotIn('private-test-key', str(sim.save()))
                self.assertEqual(next(iter(sim.strategy.records.values()))['metadata']['attempts'][0]['status'], 307)
            sim = Simulation(scenario('exchange_and_patrol'))
            configure(sim, source, retries=1)
            with self.assertRaises(Paused):
                sim.step()
            outcomes = strategy_report(sim, {})['request_outcomes']
            self.assertEqual(outcomes, {'transport': 2})
            self.assertFalse(forwarded)

    def test_url_limits_and_context_budget(self):
        for base_url in ('https://example.test/v1', 'http://127.0.0.1/v1/v1',
                         'http://localhost/v1/chat/completions', 'http://localhost/v1?key=x',
                         'http://me:password@localhost/v1'):
            with self.subTest(base_url=base_url), self.assertRaises(ValueError):
                LocalAgent({'model': 'x', 'base_url': base_url}, LocalLimits())
        self.assertEqual(LocalAgent({'model': 'x', 'base_url': 'https://example.test/api/v1',
                                     'allow_remote': True, 'context_tokens': 131072},
                                    LocalLimits()).context_tokens, 131072)
        sim = Simulation(scenario('exchange_and_patrol'))
        send = Mock(side_effect=AssertionError('transport must not run'))
        agent = LocalAgent({'model': 'small', 'context_tokens': 2048, 'max_tokens': 1024}, LocalLimits(), send=send)
        sim.strategy.configure({'guard': agent}, 'pause')
        with self.assertRaises(Paused):
            sim.step()
        self.assertFalse(send.called)
        self.assertEqual(next(iter(sim.strategy.records.values()))['metadata']['outcome'], 'context_limit')

    def test_hostile_or_truncated_response_cannot_partially_issue_orders(self):
        def reply(payload, number):
            packet = wire_mock(payload)
            choice = packet['choices'][0]
            if number == 1:
                choice['finish_reason'] = 'length'
            elif number == 2:
                choice['message']['content'] = '  '
            elif number == 3:
                choice['message']['content'] = '{"schema":1,"schema":1}'
            else:
                def modify(proposal):
                    proposal['steps'] = [stage('valid', 'offer', {'action': 'ask_guild', 'amount': 1}, 1),
                                         stage('invalid', 'action', {'action': 'invent_supply'}, 2)]
                packet = wire_mock(payload, modify)
            return 200, packet, {}

        sim = Simulation(scenario('exchange_and_patrol'))
        with simulator(reply) as (address, _):
            configure_strategy(sim, {'actors': {'guard': 'local'},
                                     'local': {'base_url': address, 'model': 'x', 'retries': 3}},
                               False, self.fail_if_paid)
            with self.assertRaises(Paused):
                sim.step()
        self.assertEqual(sim.council.queue, [])
        self.assertEqual(len(sim.journal), 0)
        record = next(iter(sim.strategy.records.values()))
        self.assertIn('invalid', record)
        self.assertNotIn('proposal', record)
        self.assertEqual(strategy_report(sim, {})['request_outcomes'], {'format': 3, 'invalid': 1})

    def test_permanent_http_errors_do_not_retry(self):
        for status in (400, 401, 403, 422):
            with self.subTest(status=status), simulator(lambda *_: (status, b'auth response', {})) as (address, calls):
                sim = Simulation(scenario('exchange_and_patrol'))
                configure(sim, address, retries=2)
                with self.assertRaises(Paused):
                    sim.step()
                self.assertEqual(len(calls), 1)
                attempt, = strategy_report(sim, {})['attempts']
                self.assertEqual(attempt['status'], status)
                self.assertNotIn('auth response', str(sim.save()))

    def test_retry_respects_enlarged_input_budget(self):
        sim = Simulation(scenario('exchange_and_patrol'))
        reference = Simulation(scenario('exchange_and_patrol'))
        reference.begin_turn()
        evidence = reference.strategy.evidence('guard')
        context = reference.strategy.context('guard', evidence, None, 'инициализация')
        first_input = len(SYSTEM.encode()) + len(prompt_for(context).encode())

        def reply(payload, _):
            return 200, wire_mock(payload, lambda plan: plan.update(forecast={'resource': 'bogus'})), {}

        with simulator(reply) as (address, calls):
            configure(sim, address, retries=2, max_tokens=1024, template_tokens=512,
                      context_tokens=first_input + 1024 + 512)
            with self.assertRaises(Paused):
                sim.step()
            self.assertEqual(len(calls), 1)
            row, = sim.strategy.records.values()
            self.assertEqual(row['metadata']['outcome'], 'context_limit')
            attempt, = row['metadata']['attempts']
            self.assertEqual(attempt['input_bytes'], first_input)
            self.assertEqual(attempt['diagnostic']['path'], 'forecast.at_least')

    def test_checkpoint_limit_resume_and_byte_replay(self):
        def reply(payload, number):
            view = json.loads(payload['messages'][1]['content'])['view']

            def modify(proposal):
                if view['actor'] == 'guard' and view['turn'] == 1:
                    proposal['steps'] = [stage('supply', 'offer', {'action': 'ask_guild', 'amount': 1}, 1)]
                if view['actor'] == 'guild' and view['turn'] == 1:
                    proposal['steps'] = [stage('mill', 'action', {'action': 'mill'}, 1)]
                if view['actor'] == 'guild' and view['turn'] == 2:
                    request = next(iter(view['requests']))
                    proposal['steps'] = [
                        stage('more', 'action', {'action': 'mill'}, 2),
                        stage('grant', 'grant', {'request': request}, 3, ('more',)),
                    ]
            if number == 2:
                return 503, b'not logged', {}
            return 200, wire_mock(payload, modify), {}

        with tempfile.TemporaryDirectory() as temporary, simulator(reply) as (address, calls):
            root = Path(temporary)
            profile, saved, replay = (root / name for name in ('profile.json', 'save.json', 'replay.json'))
            config = {'provider': 'local', 'local': {'base_url': address, 'model': 'x', 'retries': 1},
                      'local_limits': {'requests': 2, 'per_turn': 2}}
            save_json(profile, config)
            case = 'scenarios/exchange_and_patrol.json'
            common = ['--strategy', str(profile), '--save', str(saved), '--summary']
            self.cli(['run', case, '--turns', '5', *common], 3)
            paused = Simulation.restore(read_json(saved))
            self.assertEqual(paused.strategy.waiting[0], 'guild')
            self.assertEqual(paused.strategy.pause_reason['category'], 'session_limit')
            self.assertEqual(paused.council.queue, [])
            self.cli(['resume', str(saved), '--turns', '5', '--retry-local', *common], 3)
            self.assertEqual(len(calls), 2)
            config['local_limits'] = {'requests': 20, 'per_turn': 6}
            save_json(profile, config)
            self.cli(['resume', str(saved), '--turns', '5', '--retry-local', *common])
            final = Simulation.restore(read_json(saved))
            self.assertTrue(final.council.balance_ok())
            self.assertEqual(sum(event['kind'] == 'actor_stage' and event['operation'] == 'offer'
                                 for row in final.journal for event in row['entries']), 1)
            deliveries = [row for row in final.council.reports['guard'] if row['kind'] == 'grant']
            self.assertEqual([row['request']['amount'] for row in deliveries], [1])
            self.assertEqual(final.council.resources['guild'], {'grain': 1, 'labor': 1})
            self.assertEqual(final.council.resources['guard']['grain'], 1)
            before = len(calls)
            self.cli(['run', case, '--turns', '5', '--replay', str(saved), '--save', str(replay), '--summary'])
            self.assertEqual(saved.read_bytes(), replay.read_bytes())
            self.assertEqual(len(calls), before)

    def test_socket_timeout_and_manually_annotated_report(self):
        def delayed_status(payload, number):
            sleep(1.05)
            return 204, b'', {}

        sim = Simulation(scenario('exchange_and_patrol'))
        with simulator(delayed_status) as (address, _):
            configure(sim, address, timeout=1)
            with self.assertRaises(Paused):
                sim.step()
        self.assertEqual(strategy_report(sim, {})['request_outcomes'], {'transport': 1})

        sim = Simulation(scenario('exchange_and_patrol'))
        with simulator(lambda p, n: (200, wire_mock(p), {})) as (address, _):
            configure(sim, address)
            sim.step()
        identifier = next(iter(sim.strategy.records))
        report = strategy_report(sim, {identifier: {'category': 'A', 'reason': 'Сомнительный приоритет'}})
        self.assertEqual(report['categories']['A'][0]['id'], identifier)
        self.assertNotIn(identifier, report['eligible_for_review'])

    def test_legacy_context_version_and_replay(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / 'legacy.json'
            case = root / 'scenario.json'
            data = scenario('exchange_and_patrol')
            for actor in data['actors'].values():
                actor.pop('dossier', None)
            save_json(case, data)
            sim = Simulation(data)
            configure_strategy(sim, {'provider': 'mock'}, False, self.fail_if_paid)
            sim.strategy.context_version = 1
            sim.run(4)
            save_json(path, sim.save())
            self.assertNotIn('context_version', sim.save()['strategy'])
            self.assertEqual(Simulation.restore(read_json(path)).save(), sim.save())
            replay = root / 'replay.json'
            self.cli(['run', str(case), '--turns', '4', '--replay', str(path), '--save', str(replay)])
            self.assertEqual(path.read_bytes(), replay.read_bytes())

    def test_replay_preserves_fallback_history_and_late_strategy_start(self):
        with tempfile.TemporaryDirectory() as temporary, simulator(lambda p, n: (503, b'', {})) as (
                address, calls):
            root = Path(temporary)
            profile, saved, replay = (root / name for name in ('profile.json', 'save.json', 'replay.json'))
            save_json(profile, {'actors': {'guard': 'local'}, 'fallback': 'wait',
                                'local': {'base_url': address, 'model': 'x'}})
            case = 'scenarios/exchange_and_patrol.json'
            self.cli(['run', case, '--turns', '1', '--save', str(saved)])
            self.cli(['resume', str(saved), '--turns', '1', '--strategy', str(profile), '--save', str(saved)])
            self.cli(['resume', str(saved), '--turns', '2', '--fallback', 'rule', '--save', str(saved)])
            self.assertEqual(len(calls), 1)
            self.cli(['run', case, '--turns', '4', '--replay', str(saved), '--save', str(replay)])
            self.assertEqual(len(calls), 1)
            self.assertEqual(saved.read_bytes(), replay.read_bytes())

    def cli(self, arguments, status=0):
        result = subprocess.run([sys.executable, '-B', 'turns.py', *arguments],
                                cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout[-3000:])
        return result


if __name__ == '__main__':
    unittest.main()
