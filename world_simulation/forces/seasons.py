"""Сезоны и погода: временная стоимость пути, видимость разведки и расход припасов."""

from world_simulation.core.model import integer, require


class Seasons:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'periods', 'fog_visibility'}
                and isinstance(data.get('periods'), list) and data['periods']
                and sim.units is not None, 'seasons: нужен непустой список periods и раздел units')
        fog = data.get('fog_visibility', 0.5)
        require(type(fog) in (int, float) and 0 <= fog <= 1 and round(fog, 2) == fog,
                'seasons.fog_visibility: число 0..1 с точностью до сотых')
        self.fog_visibility = fog
        self.periods = []
        last_to = 0
        seen_names = set()
        for row in sorted(data['periods'], key=lambda item: item.get('from', 0)):
            require(isinstance(row, dict) and {'from', 'to'} <= row.keys() <= {
                'from', 'to', 'name', 'cost_bonus', 'upkeep_factor', 'visibility', 'edges',
            }, 'seasons.periods: неверные поля периода')
            start, end = row['from'], row['to']
            name = row.get('name', f'{start}-{end}')
            bonus = row.get('cost_bonus', 0)
            upkeep = row.get('upkeep_factor', 1.0)
            visibility = row.get('visibility', 1.0)
            edges = row.get('edges')
            require(integer(start, 1) and integer(end, start) and start > last_to
                    and isinstance(name, str) and name.strip() and name not in seen_names
                    and integer(bonus) and type(upkeep) in (int, float)
                    and 0.1 <= upkeep <= 10 and round(upkeep, 2) == upkeep
                    and type(visibility) in (int, float) and 0 <= visibility <= 1
                    and round(visibility, 2) == visibility
                    and (edges is None or isinstance(edges, list) and edges
                         and all(isinstance(e, str) and e in sim.edges for e in edges)
                         and len(set(edges)) == len(edges)),
                    f'seasons.periods: периоды не должны пересекаться, параметры должны быть корректны ({start})')
            seen_names.add(name)
            last_to = end
            self.periods.append({
                'from': start, 'to': end, 'name': name, 'cost_bonus': bonus,
                'upkeep_factor': upkeep, 'visibility': visibility,
                'edges': sorted(edges) if edges is not None else None,
            })

    def current(self, turn=None):
        turn = self.sim.turn if turn is None else turn
        for row in self.periods:
            if row['from'] <= turn <= row['to']:
                return row
        return None

    def edge_cost(self, edge_key):
        base = self.sim.edges[edge_key].cost
        row = self.current()
        if row is None or row['edges'] is not None and edge_key not in row['edges']:
            return base
        return base + row['cost_bonus']

    def upkeep_points(self, base_upkeep):
        row = self.current()
        if row is None or row['upkeep_factor'] == 1.0:
            return base_upkeep
        milli = int(round(row['upkeep_factor'] * 1000))
        return max(1, (base_upkeep * milli + 999) // 1000)

    def visibility(self):
        row = self.current()
        return 1.0 if row is None else row['visibility']

    def fog_limited(self):
        return self.current() is not None and self.visibility() < self.fog_visibility

    def patrol_reliability(self, base):
        if self.current() is None:
            return base
        return int(base * self.visibility() + 0.5)

    def begin_turn(self, note):
        now = self.current(self.sim.turn)
        before = self.current(self.sim.turn - 1)
        if now != before:
            if now is None:
                note('season_changed', 'seasons', 'Окончание сезонного периода', period=None)
            else:
                note('season_changed', now['name'], 'Начало сезонного периода или погоды',
                     period=now['name'], from_turn=now['from'], to_turn=now['to'],
                     cost_bonus=now['cost_bonus'], upkeep_factor=now['upkeep_factor'],
                     visibility=now['visibility'])
