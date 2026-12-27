"""Климатические и средовые параметры узлов: плодородие, урожай, риск болезней и несущая способность."""

from world_simulation.core.model import require


class Climate:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'nodes', 'hazards'}
                and isinstance(data.get('nodes', {}), dict) and isinstance(data.get('hazards', []), list),
                'climate: допустимы объекты nodes и массив hazards')
        self.nodes = {}
        for node, row in (data.get('nodes') or {}).items():
            require(node in sim.nodes and isinstance(row, dict)
                    and set(row) <= {'tag', 'fertility', 'carrying_capacity', 'disease_mult', 'season_multipliers'},
                    f'climate.{node}: неизвестные поля климата')
            tag = row.get('tag')
            fertility = row.get('fertility', 1.0)
            cap = row.get('carrying_capacity')
            dmult = row.get('disease_mult', 1.0)
            smults = row.get('season_multipliers', {})
            require((tag is None or isinstance(tag, str) and tag)
                    and type(fertility) in (int, float) and 0 < fertility <= 10
                    and (cap is None or isinstance(cap, int) and cap >= 0)
                    and type(dmult) in (int, float) and dmult >= 0
                    and isinstance(smults, dict) and all(
                        isinstance(k, str) and type(v) in (int, float) and v >= 0 for k, v in smults.items()),
                    f'climate.{node}: неверные параметры плодородия, ёмкости или множителей')
            self.nodes[node] = {
                'tag': tag, 'fertility': round(float(fertility), 4),
                'carrying_capacity': cap, 'disease_mult': round(float(dmult), 4),
                'season_multipliers': {k: round(float(v), 4) for k, v in smults.items()},
            }
        self.hazards = []
        seen = set()
        for row in data.get('hazards', []):
            require(isinstance(row, dict)
                    and set(row) <= {'id', 'node', 'kind', 'from_turn', 'to_turn', 'yield_factor', 'disease_mult'}
                    and {'id', 'node', 'kind', 'from_turn', 'to_turn'} <= row.keys()
                    and isinstance(row['id'], str) and row['id'] and row['id'] not in seen
                    and row['node'] in sim.nodes and isinstance(row['kind'], str) and row['kind']
                    and isinstance(row['from_turn'], int) and row['from_turn'] >= 1
                    and isinstance(row['to_turn'], int) and row['to_turn'] >= row['from_turn'],
                    f'{row.get("id")}: некорректное природное явление climate.hazards')
            yf = row.get('yield_factor', 0.6)
            dm = row.get('disease_mult', 1.0)
            require(type(yf) in (int, float) and 0 <= yf <= 2 and type(dm) in (int, float) and dm >= 0,
                    f'{row["id"]}: yield_factor в 0..2 и disease_mult >= 0')
            seen.add(row['id'])
            self.hazards.append({
                **row, 'yield_factor': round(float(yf), 4), 'disease_mult': round(float(dm), 4),
            })
        self.hazards.sort(key=lambda h: (h['from_turn'], h['id']))
        self.active_ids = set()

    def active_hazards(self, node, turn):
        return [h for h in self.hazards if h['node'] == node and h['from_turn'] <= turn <= h['to_turn']]

    def harvest_factor(self, store_key, turn):
        store = self.sim.stores[store_key]
        node = store.node
        cfg = self.nodes.get(node)
        fertility = cfg['fertility'] if cfg is not None else 1.0
        factor = fertility
        if cfg is not None and cfg['season_multipliers']:
            season = self.sim.seasons.current(turn) if getattr(self.sim, 'seasons', None) is not None else None
            if season is not None:
                factor *= cfg['season_multipliers'].get(season['name'], 1.0)
        for h in self.active_hazards(node, turn):
            factor *= h['yield_factor']
        return max(0.0, round(factor, 4))

    def disease_mult_ppm(self, node):
        cfg = self.nodes.get(node)
        mult = cfg['disease_mult'] if cfg is not None else 1.0
        for h in self.active_hazards(node, self.sim.turn):
            mult *= h['disease_mult']
        return max(0, int(round(mult * 1_000_000)))

    def carrying_capacity(self, node, default=None):
        cfg = self.nodes.get(node)
        if cfg is not None and cfg['carrying_capacity'] is not None:
            return cfg['carrying_capacity']
        return default

    def advance_turn(self, turn, note):
        expected = {h['id'] for h in self.hazards if h['from_turn'] <= turn <= h['to_turn']}
        for hid in sorted(expected - self.active_ids):
            h = next(h for h in self.hazards if h['id'] == hid)
            note('climate_hazard', hid, 'Началось природное явление', hazard=hid, hazard_kind=h['kind'],
                 node=h['node'], status='started', from_turn=h['from_turn'], to_turn=h['to_turn'])
        for hid in sorted(self.active_ids - expected):
            h = next(h for h in self.hazards if h['id'] == hid)
            note('climate_hazard', hid, 'Закончилось природное явление', hazard=hid, hazard_kind=h['kind'],
                 node=h['node'], status='ended', from_turn=h['from_turn'], to_turn=h['to_turn'])
        self.active_ids = expected

    def snapshot(self):
        return {'active': sorted(self.active_ids)}

    def restore(self, state, journal, turn):
        require(isinstance(state, dict) and set(state) == {'active'} and isinstance(state['active'], list),
                'Некорректное состояние climate в снимке')
        active = set()
        seen_events = set()
        for record in journal:
            for entry in record['entries']:
                if entry['kind'] == 'climate_hazard':
                    hid = entry.get('hazard')
                    known = {h['id']: h for h in self.hazards}
                    require(hid in known and (hid, entry['status']) not in seen_events
                            and entry.get('node') == known[hid]['node']
                            and entry['status'] in ('started', 'ended'),
                            'Некорректная запись природного явления в журнале')
                    seen_events.add((hid, entry['status']))
                    if entry['status'] == 'started':
                        active.add(hid)
                    else:
                        active.discard(hid)
        expected = {h['id'] for h in self.hazards if h['from_turn'] <= turn <= h['to_turn']}
        require(set(state['active']) == active and active == expected,
                'Состояние природных явлений расходится с журналом или календарём')
        self.active_ids = active
