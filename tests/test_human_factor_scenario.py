"""Сквозная проверка раздела 5 на сценарии human_factor.json."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.support import ROOT, scenario
from turns import Simulation
from world_simulation.core.persistence import checkpoint
from world_simulation.strategy.campaign import CampaignAgent
from world_simulation.strategy.plans import Paused
from world_simulation.strategy.providers import HumanAgent, MockAgent


def load_example():
    return scenario('human_factor')


def truce_doc():
    import json as _json
    return _json.loads((ROOT / 'scenarios/human_factor/truce_events.json').read_text(encoding='utf-8'))


def all_entries(sim, kind=None):
    entries = [e for row in sim.journal for e in row['entries']]
    return entries if kind is None else [e for e in entries if e['kind'] == kind]


class HumanFactorScenarioTests(unittest.TestCase):
    def test_two_branches_same_seed_and_reversed_order_records(self):
        peace = Simulation(load_example())
        peace.add_events(truce_doc())
        war = Simulation(load_example())
        for t in range(12):
            peace.step()
            war.step()
            self.assertTrue(peace.balance_ok())
            self.assertTrue(war.balance_ok())
            self.assertTrue(peace.mobilization.balanced())
            self.assertTrue(war.mobilization.balanced())
        self.assertEqual(war.wars.states['река'].status, 'war')
        self.assertEqual(peace.wars.states['река'].status, 'peace')
        self.assertLess(len(all_entries(peace, 'battle')), len(all_entries(war, 'battle')))
        morale_desert = [e for e in all_entries(war, 'unit_desertion') if e.get('reason') == 'morale']
        self.assertTrue(morale_desert)
        self.assertFalse([e for e in all_entries(peace, 'unit_desertion') if e.get('reason') == 'morale'])
        self.assertGreater(peace.war_support.value('река', 'west'), 60)
        self.assertLess(war.war_support.value('река', 'west'), 30)
        self.assertTrue(all_entries(peace, 'care_outcome'))
        self.assertTrue(all_entries(war, 'service_demobilized'))
        self.assertTrue(all_entries(war, 'service_cadre'))
        self.assertTrue(all_entries(war, 'disabled_labor'))
        self.assertEqual(war.save(), Simulation.restore(war.save()).save())
        self.assertEqual(peace.save(), Simulation.restore(peace.save()).save())

        # Перестановка записей unit_orders даёт то же состояние и игровые события журнала.
        rev_data = load_example()
        rev_data['unit_orders'] = list(reversed(rev_data['unit_orders']))
        rev = Simulation(rev_data)
        rev.run(12)
        base_doc = war.save()
        rev_doc = rev.save()
        self.assertEqual(base_doc['state'], rev_doc['state'])
        for r1, r2 in zip(base_doc['journal'], rev_doc['journal']):
            key = lambda e: json.dumps(e, ensure_ascii=False, sort_keys=True)
            self.assertEqual(sorted(r1['entries'], key=key), sorted(r2['entries'], key=key))

    def test_cli_resume_replay_and_budget_and_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            prof = str(ROOT / 'profiles/human_factor_campaign.json')
            scen = str(ROOT / 'scenarios/human_factor.json')

            def cli(*args):
                res = subprocess.run([sys.executable, '-B', str(ROOT / 'turns.py'), *map(str, args)],
                                     cwd=ROOT, capture_output=True, text=True, check=True)
                return res.stdout

            full = tmp / 'full.json'
            part = tmp / 'part.json'
            res = tmp / 'res.json'
            rep = tmp / 'rep.json'
            cli('run', scen, '--turns', '10', '--strategy', prof, '--save', full, '--summary')
            cli('run', scen, '--turns', '3', '--strategy', prof, '--save', part)
            cli('resume', part, '--turns', '7', '--strategy', prof, '--save', res, '--summary')
            self.assertEqual(full.read_bytes(), res.read_bytes())
            cli('resume', part, '--turns', '7', '--replay', full, '--save', rep, '--summary')
            self.assertEqual(full.read_bytes(), rep.read_bytes())

            # CLI inspect --actor показывает только свои внутренние показатели.
            out = cli('inspect', full, '--actor', 'east')
            view = json.loads(out)
            self.assertEqual(set(view['war_support']), {'река'})
            self.assertTrue(all(u['node'] != 'лагерь' or u.get('owner') in (None, 'east')
                                for u in view['formations'].values()))

        data = load_example()
        sim = Simulation(data)
        sim.strategy.configure({'west': CampaignAgent(), 'east': CampaignAgent()}, 'campaign')
        for _ in range(12):
            sim.step()
            for actor in ('west', 'east'):
                ctx = sim.strategy.briefing.context(actor, sim.strategy.evidence(actor), None, 'x')
                self.assertLessEqual(len(ctx.json.encode('utf-8')), 7800)

        # Ручная пауза, сохранение в ожидании, восстановление и ручная подача плана.
        pdata = load_example()
        ps = Simulation(pdata)
        ps.strategy.configure({'west': HumanAgent(), 'east': CampaignAgent()}, 'pause')
        with self.assertRaises(Paused):
            ps.run(2)
        self.assertTrue(ps.strategy.paused)
        saved = ps.save()
        ps2 = Simulation.restore(saved)
        self.assertEqual(ps2.save(), saved)
        _, turn, digest, body = ps2.strategy.waiting
        body_view = json.loads(body)
        unit_key = next(iter(body_view['units']))
        proposal = {
            'schema': 1, 'actor': 'west', 'snapshot': digest,
            'reason': 'отдых при ручной паузе', 'objective': 'восстановить силы', 'evidence': [],
            'hypotheses': [], 'review_turn': turn + 1, 'steps': [
                {'id': 'w1', 'op': 'wait', 'args': {}, 'after': [], 'earliest': turn}],
            'watch': [], 'forecast': None, 'intent': None,
        }
        ps2.strategy.submit(proposal)
        ps2.run(1)
        self.assertFalse(ps2.strategy.paused)
        self.assertTrue(ps2.balance_ok())
        self.assertEqual(ps2.save(), Simulation.restore(ps2.save()).save())

    def test_without_wars_empty_wars_and_pf2e(self):
        for mode in ('absent', 'empty'):
            data = load_example()
            for field in ('war_cost', 'war_support', 'wars', 'war_events'):
                data.pop(field, None)
            if mode == 'empty':
                data['wars'] = {}
            sim = Simulation(data)
            for _ in range(8):
                sim.step()
                self.assertTrue(sim.balance_ok())
                self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        pf = load_example()
        pf['scale_events'] = [{'turn': 4, 'node': 'брод', 'scale': 'pf2e'}]
        s = Simulation(pf)
        s.run(8)
        self.assertTrue(s.balance_ok())
        self.assertEqual(s.save(), Simulation.restore(s.save()).save())

    def test_visibility_and_tamper_morale_and_care(self):
        data = load_example()
        sim = Simulation(data)
        sim.run(6)
        east_view = sim.inspect('east', False)
        self.assertNotIn('щит', east_view.get('formations', {}))
        west_view = sim.inspect('west', False)
        self.assertIn('morale', west_view['formations']['щит'])
        self.assertIn('experience', west_view['formations']['щит'])
        gm_view = sim.inspect(None, False)
        self.assertIn('morale', gm_view['state'])

        for mut in (
            lambda st: st['morale']['values'].__setitem__('щит', 99),
            lambda st: st['care'].__setitem__('limited_pool', {'копейщики': 5}),
            lambda st: st['service']['exp'].__setitem__('щит', 100_000),
            lambda st: st['disease']['streak'].__setitem__('щит', 9),
        ):
            doc = sim.save()
            doc.pop('checksum')
            mut(doc['state'])
            doc['journal'][-1]['state'] = deepcopy(doc['state'])
            with self.assertRaises(ValueError):
                Simulation.restore(checkpoint(doc))


if __name__ == '__main__':
    unittest.main()
