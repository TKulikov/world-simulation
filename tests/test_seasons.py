"""Расширение: сезоны и погода — стоимость пути, видимость разведки, расход припасов и блокада."""

from copy import deepcopy
import unittest

from tests.support import scenario
from turns import Simulation


def events_of(sim, kind):
    return [e for t in sim.journal for e in t['entries'] if e['kind'] == kind]


class SeasonsTests(unittest.TestCase):
    def test_mid_crossing_cost_change_fog_upkeep_and_blockade(self):
        import json
        sim = Simulation(scenario('seasons_crossing'))
        dry_data = scenario('seasons_crossing')
        dry_data.pop('seasons')
        dry = Simulation(dry_data)

        reserves = {0: sim.units.units['колонна'].reserve}
        weather_seen = False
        for turn in range(1, 9):
            sim.step()
            reserves[turn] = sim.units.units['колонна'].reserve
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
            self.assertTrue(sim.balance_ok())
            if turn == 4:
                ctx = sim.strategy.context('west', sim.strategy.evidence('west'), None, 'проверка')
                body = json.loads(ctx.json)
                self.assertIn('weather', body)
                self.assertEqual(body['weather']['cost_bonus'], 2)
                self.assertLessEqual(len(ctx.json.encode()), 7800)
                weather_seen = True
        self.assertTrue(weather_seen)
        dry.run(8)

        # До начала распутицы (ходы 1–2) цена ребра 4, на 3-м ходу посреди перехода стала 6 и пересчитан остаток.
        by_turn = {t['turn']: [e for e in t['entries'] if e['kind'] == 'unit_progress' and e['subject'] == 'колонна']
                   for t in sim.journal}
        self.assertEqual(by_turn[1][0]['cost'], 4)
        self.assertEqual(by_turn[3][0]['cost'], 6)
        self.assertEqual(by_turn[3][0]['progress'], 3)
        self.assertEqual(by_turn[3][0]['remaining_turns'], 3)

        # Без нового блока сезонов тот же маршрут имел прежнюю цену 4 на 3-м ходу.
        prog_dry = [e for e in events_of(dry, 'unit_progress') if e['subject'] == 'колонна']
        self.assertTrue(all(e['cost'] == 4 for e in prog_dry))

        # Расход припасов: 2 вне периода и 4 в периоде распутицы (upkeep_factor 2.0).
        self.assertEqual(reserves[1] - reserves[2], 2)
        self.assertEqual(reserves[2] - reserves[3], 4)
        self.assertEqual(reserves[3] - reserves[4], 4)
        self.assertGreater(reserves[0] - reserves[6], dry.units.units['колонна'].reserve * 0 + 20 - dry.units.units['колонна'].reserve)
        self.assertTrue(sim.balance_ok())

        # Одновременная блокада на 4-м ходу останавливает переход внутри периода распутицы.
        blocked = [e for e in events_of(sim, 'unit_blocked')
                   if e['subject'] == 'колонна' and e.get('siege') == 'осадный']
        self.assertTrue(blocked)
        self.assertTrue(any(t['turn'] in (4, 5) for t in sim.journal
                            if any(b in t['entries'] for b in blocked)))
        changed = events_of(sim, 'season_changed')
        self.assertEqual([r['turn'] for r in sim.journal if any(e['kind'] == 'season_changed' for e in r['entries'])],
                         [1, 3, 6])
        self.assertEqual(len(changed), 3)

        # Туман снижает радиус дозора до своего узла и достоверность патрульных донесений.
        patrol_reports = [e['report'] for e in events_of(sim, 'recon_observed')
                          if 'unit:дозор' in e['report']['sources']]
        clear_nodes = {r['node'] for r in patrol_reports if r['observed'] in (1, 2)}
        fog_reports = [r for r in patrol_reports if r['observed'] in (3, 4, 5)]
        self.assertIn('переправа', clear_nodes)
        self.assertTrue(fog_reports)
        self.assertTrue(all(r['node'] == 'перекрёсток' for r in fog_reports))
        self.assertTrue(all(r['reliability'] < 70 for r in fog_reports))
        self.assertEqual(changed[1]['cost_bonus'], 2)
        self.assertEqual(changed[1]['upkeep_factor'], 2.0)

    def test_seasons_without_wars_and_empty_wars(self):
        for mode in ('absent', 'empty'):
            data = scenario('seasons_crossing')
            if mode == 'absent':
                data.pop('wars')
            else:
                data['wars'] = {}
            data['unit_orders'] = [data['unit_orders'][0]]
            sim = Simulation(data)
            sim.run(5)
            self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
            self.assertTrue(sim.balance_ok())

    def test_invalid_season_configs_rejected(self):
        base = scenario('seasons_crossing')
        variants = []
        bad1 = deepcopy(base)
        bad1['seasons']['periods'].append({'from': 5, 'to': 8})
        variants.append(bad1)
        bad2 = deepcopy(base)
        bad2['seasons']['periods'][1]['edges'] = ['нет такого ребра']
        variants.append(bad2)
        bad3 = deepcopy(base)
        bad3['seasons']['periods'][1]['upkeep_factor'] = 0.01
        variants.append(bad3)
        bad4 = deepcopy(base)
        bad4['seasons']['periods'][1]['visibility'] = 1.2
        variants.append(bad4)
        for bad in variants:
            with self.assertRaises(ValueError):
                Simulation(bad)


if __name__ == '__main__':
    unittest.main()
