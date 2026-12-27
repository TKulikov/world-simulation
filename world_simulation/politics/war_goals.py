"""Измеримые цели войны: контроль узла или поселения, открытый маршрут и удержание."""

from dataclasses import asdict, dataclass

from world_simulation.core.model import integer, named_records, require


@dataclass(frozen=True)
class WarGoal:
    side: str
    node: str | None = None
    route: str | None = None
    settlement: str | None = None
    state: str | None = None
    hold: int = 1
    deadline: int | None = None


@dataclass(frozen=True)
class GoalProgress:
    streak: int = 0
    satisfied: bool = False
    achieved: int | None = None


def progress_asdict(progress):
    return {'streak': progress.streak, 'satisfied': progress.satisfied, 'achieved': progress.achieved}


def condition_met(sim, goal):
    units = sim.units
    if goal.route is not None:
        edges = sim.routes[goal.route].edges
        return all(edge not in sim.closed and sim.road_hazard(edge) is None
                   and (units is None or units.sieges.blockade(edge, goal.side, live=True) is None)
                   for edge in edges)
    node = goal.node if goal.node is not None else goal.settlement
    holder = (units.node_holder(node) if units is not None
              else sim.contacts.node_holder(node))
    if goal.state == 'owner':
        owner = (sim.map['places'][node].get('owner') if sim.map is not None
                 else sim.contacts.places.get(node, {}).get('owner'))
        return owner == goal.side
    return holder == goal.side


class WarGoals:
    def __init__(self, sim):
        self.sim = sim
        self.rules = {}
        self.states = {}
        for war_key, war in sorted(sim.wars.rules.items()):
            if not war.goals:
                continue
            parsed = named_records({'goals': war.goals}, 'goals', WarGoal)
            for goal_id, goal in parsed.items():
                target_kind = 'route' if goal.route is not None else (
                    'settlement' if goal.settlement is not None else 'node')
                state = goal.state or ('open' if target_kind == 'route' else 'control')
                node = goal.node if goal.node is not None else goal.settlement
                require(sum(value is not None for value in (goal.node, goal.route, goal.settlement)) == 1
                        and goal.side in war.parties and integer(goal.hold, 1)
                        and (goal.deadline is None or integer(goal.deadline, 1))
                        and isinstance(goal.state, (str, type(None)))
                        and (
                            target_kind == 'route' and state == 'open' and goal.route in sim.routes
                            or target_kind == 'node' and state in ('control', 'owner') and node in sim.nodes
                            or target_kind == 'settlement' and state in ('control', 'owner')
                            and goal.settlement in sim.settlements.sites),
                        f'{war_key}.{goal_id}: некорректная цель войны')
                if state == 'owner' and sim.map is None:
                    raise ValueError(f'{war_key}.{goal_id}: состояние owner требует региональную карту')
                clean = WarGoal(side=goal.side, node=goal.node, route=goal.route,
                                settlement=goal.settlement, state=state,
                                hold=goal.hold, deadline=goal.deadline)
                self.rules[(war_key, goal_id)] = clean
                self.states[(war_key, goal_id)] = GoalProgress()

    def advance(self):
        if not self.rules:
            return
        turn = self.sim.turn
        for key in sorted(self.rules):
            war_key, goal_id = key
            goal = self.rules[key]
            war_status = self.sim.wars.states[war_key].status
            met = condition_met(self.sim, goal)
            old = self.states[key]
            streak, achieved = old.streak, old.achieved
            if war_status == 'war' or goal.state == 'owner':
                streak = old.streak + 1 if met else 0
                if (streak >= goal.hold and achieved is None
                        and (goal.deadline is None or turn <= goal.deadline)):
                    achieved = turn
                    self.sim.note('war_goal_achieved', war_key, 'Цель войны достигнута',
                                  goal=goal_id, side=goal.side, **self.target(goal),
                                  state=goal.state, hold=goal.hold, streak=streak)
            elif war_status == 'peace':
                streak, achieved = 0, None
            progress = GoalProgress(streak, met, achieved)
            self.states[key] = progress
            self.sim.note('war_goal', goal_id, 'Учтён прогресс цели войны', war=war_key,
                          side=goal.side, **self.target(goal), state=goal.state,
                          streak=progress.streak, hold=goal.hold, satisfied=progress.satisfied,
                          achieved=progress.achieved, war_status=war_status)

    @staticmethod
    def target(goal):
        if goal.node is not None:
            return {'node': goal.node}
        if goal.route is not None:
            return {'route': goal.route}
        return {'settlement': goal.settlement}

    def status(self, goal, progress):
        if progress.achieved is not None:
            return 'achieved'
        if goal.deadline is not None and self.sim.turn > goal.deadline:
            return 'expired'
        return 'open'

    def visible_for_war(self, war_key):
        rows = {}
        for key, goal in sorted(self.rules.items()):
            if key[0] != war_key:
                continue
            progress = self.states[key]
            row = {
                **{field: value for field, value in asdict(goal).items() if value is not None},
                **progress_asdict(progress),
                'status': self.status(goal, progress),
            }
            if goal.route is not None:
                nodes = {node for edge_key in self.sim.routes[goal.route].edges
                         for node in self.sim.edges[edge_key].nodes}
                row['nodes'] = sorted(nodes)
            rows[key[1]] = row
        return rows

    def evidence(self, actor):
        for turn in self.sim.journal:
            delivered = turn['turn'] + 1
            if delivered > self.sim.turn:
                continue
            for entry in turn['entries']:
                if entry['kind'] == 'war_goal_achieved' and entry.get('side') == actor:
                    yield {**entry, 'id': f"war_goal/{turn['turn']}/{entry['goal']}",
                           'turn': delivered, 'observed': turn['turn'], 'source': 'итог цели войны'}

    def snapshot(self):
        result = {}
        for war, goal_id in sorted(self.rules):
            result.setdefault(war, {})[goal_id] = progress_asdict(self.states[(war, goal_id)])
        return result

    def restore(self, state, journal):
        expected = {key: GoalProgress() for key in self.rules}
        for record in journal:
            rows = [row for row in record['entries'] if row['kind'] == 'war_goal']
            require(len(rows) == len(self.rules), 'Неполная запись целей войны за ход')
            seen = set()
            for row in rows:
                key = (row.get('war'), row.get('subject'))
                goal = self.rules.get(key)
                war_state = record['state'].get('wars', {}).get(key[0] if key[0] else '', {})
                require(goal is not None and key not in seen and isinstance(row['satisfied'], bool)
                        and row.get('war_status') == war_state.get('status')
                        and row.get('hold') == goal.hold and row.get('side') == goal.side,
                        'Некорректная запись прогресса цели войны в журнале')
                seen.add(key)
                old = expected[key]
                streak, achieved = old.streak, old.achieved
                if row['war_status'] == 'war' or goal.state == 'owner':
                    streak = old.streak + 1 if row['satisfied'] else 0
                    if (streak >= goal.hold and achieved is None
                            and (goal.deadline is None or record['turn'] <= goal.deadline)):
                        achieved = record['turn']
                elif row['war_status'] == 'peace':
                    streak, achieved = 0, None
                require(row.get('streak') == streak and row.get('achieved') == achieved,
                        'Запись прогресса цели войны расходится с правилами удержания')
                expected[key] = GoalProgress(streak, row['satisfied'], achieved)
        expected_map = {}
        for (war, goal_id), row in expected.items():
            expected_map.setdefault(war, {})[goal_id] = progress_asdict(row)
        require(state == expected_map, 'Сохранённый прогресс целей войны расходится с журналом')
        self.states = expected
