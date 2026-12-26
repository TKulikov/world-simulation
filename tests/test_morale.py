"""Этап 5.1: полевой боевой дух отряда."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from tests.support import scenario
from tests.test_wars import crossing_map, pair
from turns import Simulation
from world_simulation.strategy.campaign import CampaignAgent


def morale_base(morale=None):
    data = scenario('node_battle')
    data['wallets']['west'] = 20
    data['map'] = crossing_map('east')
    data['wars'] = pair()
    data['troop_types'] = {'пехота': {'branch': 'пехота', 'quality': 100, 'speed': 1, 'recruit_from': 'резерв'}}
    for key, form in data['formations'].items():
        form['troops'] = {'пехота': 20}
        form['branch_limits'] = {'пехота': 80}
    for actor in ('west', 'east'):
        data['actors'][actor]['resources'] = {'резерв': 100}
    data['actors']['west']['actions'] = []
    data['actors']['east']['actions'] = []
    data['depots'] = {
        'west_depot': {'owner': 'west', 'node': 'западный пост', 'profile': 'гарнизон', 'stock': 50,
                       'field_issue_per_turn': 10},
        'camp_depot': {'owner': 'east', 'node': 'переправа', 'profile': 'гарнизон', 'stock': 50,
                       'field_issue_per_turn': 10},
    }
    data['units']['west_guard']['upkeep'] = 1
    data['units']['east_guard']['upkeep'] = 1
    data['unit_orders'] = []
    data['morale'] = {'initial': 80, **(morale or {})}
    return data


def events(sim, kind):
    entries = [e for row in sim.journal for e in row['entries']]
    if not sim.journal or sim.journal[-1]['entries'] is not sim.current:
        entries += sim.current
    return [e for e in entries if e['kind'] == kind]


def lose_with_event(sim, key, count, winner='east'):
    form = sim.units.forms[key]
    troops, _ = sim.units.contacts.lose_people(key, count)
    event = {'kind': 'battle', 'subject': form.node, 'winner': winner,
             'sides': {form.owner: [key]}, 'troop_losses': {key: troops}, 'rolls': {'x': 1}}
    sim.current.append(event)
    return event


class MoraleTests(unittest.TestCase):
    def test_loss_share_5_vs_50_and_cause_once_per_turn(self):
        fresh = Simulation(morale_base({'loss_weight': 1.0, 'calm_recovery': 0}))
        fresh.begin_turn()
        lose_with_event(fresh, 'west_guard', 1, winner='west')
        fresh.morale.advance(fresh.note)
        half = Simulation(morale_base({'loss_weight': 1.0, 'calm_recovery': 0}))
        half.begin_turn()
        lose_with_event(half, 'west_guard', 10, winner='east')
        half.morale.advance(half.note)
        self.assertEqual(fresh.morale.value('west_guard'), 85)
        self.assertEqual(half.morale.value('west_guard'), 10)
        self.assertTrue(fresh.morale.can_assault('west_guard'))
        self.assertFalse(half.morale.can_assault('west_guard'))
        self.assertFalse(half.morale.can_stand('west_guard'))

        sim = Simulation(morale_base({'loss_weight': 1.0, 'calm_recovery': 0}))
        sim.begin_turn()
        lose_with_event(sim, 'west_guard', 2)
        sim.morale.advance(sim.note)
        first = sim.morale.value('west_guard')
        sim.current.append({'kind': 'battle', 'subject': 'переправа', 'winner': 'east',
                            'sides': {'west': ['west_guard']},
                            'troop_losses': {'west_guard': {'пехота': 2}}, 'rolls': {'west': 1}})
        sim.morale.advance(sim.note)
        self.assertEqual(sim.morale.value('west_guard'), first)

    def test_dedup_in_completed_turn_and_full_ration_desertion(self):
        data = morale_base({'initial': 10, 'calm_recovery': 0, 'deployment': 0,
                            'desertion_after': 2, 'desertion_percent': 25})
        # Полный склад рядом: снабжение без дефицита.
        sim = Simulation(data)
        sim.run(4)
        desertions = [(row['turn'], e) for row in sim.journal for e in row['entries']
                      if e['kind'] == 'unit_desertion' and e.get('reason') == 'morale'
                      and e['subject'] == 'west_guard']
        self.assertEqual([turn for turn, _ in desertions], [2, 3, 4])
        self.assertTrue(all(e['headcount'] > 0 for _, e in desertions))
        self.assertTrue(sim.balance_ok())
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())
        # Причины losses в журнале не дублируются за ход.
        for row in sim.journal:
            seen = set()
            for e in row['entries']:
                if e['kind'] == 'unit_morale':
                    self.assertNotIn((e['subject'], e['cause']), seen)
                    seen.add((e['subject'], e['cause']))

    def test_broken_refuses_assault_and_controller_rests_instead(self):
        data = morale_base({'initial_values': {'west_guard': 10}, 'initial': 70})
        data['unit_orders'] = [{'turn': 1, 'authority': 'west', 'unit': 'west_guard',
                                'action': 'attack', 'target': 'переправа', 'opponent': 'east'}]
        sim = Simulation(data)
        sim.step()
        blocked = [e for e in events(sim, 'unit_blocked') if e.get('reason') == 'morale']
        self.assertEqual(len(blocked), 1)
        self.assertFalse(sim.units.battles.assaults)

        ctrl_data = morale_base({'initial_values': {'west_guard': 10}})
        ctrl_data['map'] = crossing_map('west')
        # Даём реальную видимую цель через разведку не нужно: проверяем план CampaignAgent.
        sim2 = Simulation(ctrl_data)
        sim2.strategy.configure({'west': CampaignAgent()}, 'campaign')
        sim2.run(1)
        records = [r for r in sim2.strategy.records.values() if r.get('actor') == 'west' and r.get('proposal')]
        self.assertTrue(records)
        steps = records[-1]['proposal']['steps']
        self.assertTrue(steps and steps[0]['op'] == 'rest', steps)

    def test_split_merge_and_commander_change_restore(self):
        data = morale_base({'initial': 60, 'commander_change': -12, 'commander_loss': -25})
        share = {'control': 1, 'combat': 1, 'readiness': 1, 'reserve': 5, 'capacity': 10,
                 'upkeep': 1, 'troops': {'пехота': 10}}
        data['unit_orders'] = [
            {'turn': 1, 'authority': 'west', 'unit': 'west_guard', 'action': 'split',
             'target': 'det', 'share': share},
        ]
        data['unit_orders'].append({'turn': 2, 'authority': 'west', 'unit': 'det',
                                    'action': 'merge', 'target': 'west_guard'})
        sim = Simulation(data)
        sim.run(1)
        self.assertEqual(sim.morale.value('det'), sim.morale.value('west_guard'))
        saved1 = sim.save()
        self.assertEqual(Simulation.restore(saved1).save(), saved1)
        sim.run(1)
        self.assertNotIn('det', sim.morale.values)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        # Смена и возврат назначенного командира в реальном ходу.
        data2 = morale_base()
        sim2 = Simulation(data2)
        real_commander = sim2.allegiances.commander

        def helper_on_second(key, owner):
            if key == 'west_guard' and sim2.turn == 2:
                return 'helper'
            return real_commander(key, owner)

        with patch.object(sim2.allegiances, 'commander', side_effect=helper_on_second):
            sim2.run(3)
        causes = [(e['cause'], e.get('commander')) for e in events(sim2, 'unit_morale')
                  if e['subject'] == 'west_guard' and e['cause'].startswith('commander')]
        self.assertIn(('commander_change', 'helper'), causes)
        self.assertIn(('commander_loss', 'west'), causes)
        self.assertEqual(sim2.save(), Simulation.restore(sim2.save()).save())

    def test_visibility_and_resume_with_campaign(self):
        data = morale_base({'initial_values': {'west_guard': 10}})
        data['map'] = crossing_map('east')
        sim = Simulation(data)
        sim.strategy.configure({'west': CampaignAgent(), 'east': CampaignAgent()}, 'campaign')
        sim.run(4)
        view_west = sim.inspect('west', False)
        self.assertIn('morale', view_west['formations']['west_guard'])
        view_east = sim.inspect('east', False)
        self.assertNotIn('west_guard', view_east['formations'])
        blob = json.dumps(view_east, ensure_ascii=False)
        self.assertNotIn('"morale": 10', blob)
        self.assertEqual(sim.save(), Simulation.restore(sim.save()).save())

        direct = Simulation(data)
        direct.strategy.configure({'west': CampaignAgent(), 'east': CampaignAgent()}, 'campaign')
        direct.run(4)
        part = Simulation(data)
        part.strategy.configure({'west': CampaignAgent(), 'east': CampaignAgent()}, 'campaign')
        part.run(2)
        resumed = Simulation.restore(part.save())
        resumed.strategy.configure({'west': CampaignAgent(), 'east': CampaignAgent()}, 'campaign')
        resumed.run(2)
        self.assertEqual(resumed.save(), direct.save())


if __name__ == '__main__':
    unittest.main()
