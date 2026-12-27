"""Удержание территории: гарнизон, поддержка, снабжение, гражданское управление и дороги."""

from world_simulation.core.model import integer, require
from world_simulation.forces.battles import OCCUPATION


class OccupationPolicy:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) == {'nodes'}
                and isinstance(data['nodes'], dict) and data['nodes']
                and sim.units is not None and sim.map is not None,
                'occupation_policy: нужен непустой nodes и региональная карта с формированиями')
        self.rules = {}
        for node, row in sorted(data['nodes'].items()):
            require(node in sim.nodes and node in sim.map['places'] and isinstance(row, dict)
                    and set(row) <= {
                        'garrison_min', 'support_min', 'initial_support', 'initial_resistance',
                        'support_step', 'resistance_step', 'supply_required',
                        'consolidate_turns', 'resistance_limit',
                    },
                    f'occupation_policy.{node}: неизвестные поля или узел вне карты')
            garrison_min = row.get('garrison_min', 1)
            support_min = row.get('support_min', 50)
            support = row.get('initial_support', 50)
            resistance = row.get('initial_resistance', 20)
            support_step = row.get('support_step', 10)
            resistance_step = row.get('resistance_step', 10)
            consolidate = row.get('consolidate_turns', 1)
            limit = row.get('resistance_limit', 70)
            supply_req = row.get('supply_required', True)
            require(integer(garrison_min) and all(integer(v) and v <= 100 for v in (
                support_min, support, resistance, support_step, resistance_step))
                and integer(consolidate, 1) and integer(limit, 1) and limit <= 100
                and type(supply_req) is bool,
                f'occupation_policy.{node}: некорректные пороги или коэффициенты')
            self.rules[node] = {
                'garrison_min': garrison_min, 'support_min': support_min,
                'support_step': support_step, 'resistance_step': resistance_step,
                'supply_required': supply_req, 'consolidate_turns': consolidate,
                'resistance_limit': limit,
            }
        self.states = {node: {
            'support': data['nodes'][node].get('initial_support', 50),
            'resistance': data['nodes'][node].get('initial_resistance', 20),
            'civil': sim.map['places'][node].get('owner'),
            'stable': 0,
        } for node in self.rules}

    def garrison_count(self, node, holder):
        if holder is None:
            return 0
        units = self.sim.units
        total = 0
        for key, unit in units.units.items():
            form = units.forms.get(key)
            if (form is not None and form.owner == holder and form.troops
                    and self.sim.mobility.ground_capable(key) and key not in units.retreats.active
                    and units.contacts.present(key, node)):
                total += sum(form.troops.values())
        return total

    def conditions(self, node):
        sim = self.sim
        rule = self.rules[node]
        holder = sim.units.node_holder(node)
        owner = sim.map['places'][node].get('owner')
        garrison = self.garrison_count(node, holder)
        state = sim.settlements.states.get(node) if sim.settlements is not None else None
        unserved = state.unserved if state is not None else 0
        shortages = sum(1 for key, unit in sim.units.units.items()
                        if unit.missed_streak and sim.units.forms[key].owner == holder
                        and sim.units.forms[key].node == node)
        supplied = (unserved == 0 and shortages == 0) if rule['supply_required'] else True
        garrison_ok = garrison >= rule['garrison_min']
        held_ok = holder is not None and garrison_ok and supplied
        return {
            'military': holder, 'owner': owner, 'garrison': garrison, 'garrison_ok': garrison_ok,
            'supplied': supplied, 'unserved': unserved, 'held_ok': held_ok,
        }

    def advance(self, note):
        for node, rule in sorted(self.rules.items()):
            if self.sim.scales.is_tactical(node):
                continue
            row = self.states[node]
            info = self.conditions(node)
            holder = info['military']
            if info['held_ok']:
                row['support'] = min(100, row['support'] + rule['support_step'])
                row['resistance'] = max(0, row['resistance'] - rule['resistance_step'])
                row['stable'] += 1
            else:
                row['support'] = max(0, row['support'] - rule['support_step'])
                row['resistance'] = min(100, row['resistance'] + rule['resistance_step'])
                row['stable'] = 0
            war_support = getattr(self.sim, 'war_support', None)
            if war_support is not None and holder is not None:
                shift = war_support.occupation_delta(holder, node)
                if shift:
                    row['support'] = max(0, min(100, row['support'] + shift))
            society = getattr(self.sim, 'society', None)
            if society is not None and holder is not None:
                ds, dr = society.occupation_shift(node, holder)
                if ds:
                    row['support'] = max(0, min(100, int(round(row['support'] + ds))))
                if dr:
                    row['resistance'] = max(0, min(100, int(round(row['resistance'] + dr))))
            if (info['held_ok'] and row['stable'] >= rule['consolidate_turns']
                    and row['civil'] != holder and holder is not None):
                previous = row['civil']
                row['civil'] = holder
                note('occupation_civil', node, 'Оккупант установил местное гражданское управление',
                     previous=previous, civil=holder, owner=info['owner'], reason='established')
            elif (row['resistance'] >= rule['resistance_limit']
                    and row['civil'] == holder and holder != info['owner']):
                previous = row['civil']
                row['civil'] = info['owner']
                note('occupation_civil', node, 'Сопротивление жителей свергло управление оккупанта',
                     previous=previous, civil=info['owner'], owner=info['owner'], reason='resistance')
            if (row['resistance'] >= rule['resistance_limit'] and holder != info['owner']):
                note('occupation_resistance', node, 'Сопротивление жителей мешает удержанию территории',
                     holder=holder, owner=info['owner'], resistance=row['resistance'],
                     limit=rule['resistance_limit'])
        note('occupation_state', 'occupation_policy', 'Состояние удержания территории за ход',
             states={node: dict(row) for node, row in sorted(self.states.items())})

    def road_allowed(self, edge, side):
        for node in self.sim.edges[edge].nodes:
            if node not in self.rules:
                continue
            holder = self.sim.units.node_holder(node)
            if side == holder and side is not None:
                row = self.states[node]
                if row['resistance'] >= self.rules[node]['resistance_limit']:
                    return False
        return True

    def production_allowed(self, key):
        store = self.sim.stores[key]
        node = store.node
        if node not in self.rules:
            return None
        holder = self.sim.units.node_holder(node)
        row = self.states[node]
        info = self.conditions(node)
        if holder == store.owner:
            return row['resistance'] < self.rules[node]['resistance_limit']
        return (info['held_ok'] and row['civil'] == holder
                and row['resistance'] < self.rules[node]['resistance_limit'])

    def refugee_pressure(self, node):
        if node not in self.rules:
            return False
        holder = self.sim.units.node_holder(node)
        owner = self.sim.map['places'][node].get('owner')
        return (holder != owner and not self.conditions(node)['held_ok']) or (
            self.states[node]['resistance'] >= self.rules[node]['resistance_limit'])

    def refugees_can_return(self, node):
        if node not in self.rules:
            return True
        rule = self.rules[node]
        row = self.states[node]
        return (self.conditions(node)['held_ok'] and row['resistance'] < rule['resistance_limit']
                and row['support'] >= rule['support_min'])

    def snapshot(self):
        return {node: dict(row) for node, row in sorted(self.states.items())}

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == set(self.rules),
                'Некорректный реестр удержания территории в сохранении')
        initial = {node: dict(row) for node, row in self.states.items()}
        last_states = None
        for record in journal:
            rows = [e for e in record['entries'] if e['kind'] == 'occupation_state']
            require(len(rows) == 1 and rows[0].get('states') is not None,
                    'За каждый завершённый ход должна быть одна запись удержания территории')
            candidate = rows[0]['states']
            require(isinstance(candidate, dict) and set(candidate) == set(self.rules),
                    'Некорректный список узлов в записи удержания территории')
            civil_events = [e for e in record['entries'] if e['kind'] == 'occupation_civil']
            if last_states is not None:
                for node in self.rules:
                    changed = candidate[node]['civil'] != last_states[node]['civil']
                    events_here = [e for e in civil_events if e['subject'] == node]
                    require(changed == (len(events_here) == 1)
                            and (not changed or events_here[0].get('civil') == candidate[node]['civil']),
                            'Смена гражданского управления расходится с событием в журнале')
            last_states = candidate
        expected = last_states if last_states is not None else initial
        for node, row in expected.items():
            require(isinstance(row, dict) and set(row) == {'support', 'resistance', 'civil', 'stable'}
                    and all(integer(row[k]) and row[k] <= 100 for k in ('support', 'resistance'))
                    and integer(row['stable']) and isinstance(row['civil'], str),
                    f'{node}: некорректная запись удержания территории')
        require(state == expected, 'Сохранённое удержание территории расходится с журналом')
        self.states = {node: dict(row) for node, row in expected.items()}

    def summary(self, actor=None):
        result = {}
        for node, row in sorted(self.states.items()):
            info = self.conditions(node)
            if actor is not None and actor not in (info['military'], info['owner'], row['civil']):
                continue
            result[node] = {**info, 'civil': row['civil'], 'support': row['support'],
                            'resistance': row['resistance'], 'stable': row['stable'],
                            **self.rules[node]}
        return result

    def context_rows(self, actor):
        return {node: {'military': row['military'], 'civil': row['civil'],
                       'support': row['support'], 'resistance': row['resistance']}
                for node, row in self.summary(actor).items()}
