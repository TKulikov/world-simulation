"""Генерационная смена правителей, должностных лиц, персонажей и кадров по срокам и когортам 8.1."""

from copy import deepcopy
from dataclasses import replace

from world_simulation.core.model import integer, require


GEN_EVENTS = ('generation_ruler', 'generation_organs', 'generation_person',
              'generation_cadre', 'generation_title', 'generation_gap')
GEN_KEYS = {'term_turns', 'every_turns', 'max_age_turns', 'elder_group',
            'pool', 'cadres', 'titles', 'rotate_organs', 'change_rulers'}


class Generations:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= GEN_KEYS,
                'generations: неизвестные поля блока')
        term = data.get('term_turns', 4)
        every = data.get('every_turns', 1)
        max_age = data.get('max_age_turns')
        require(integer(term, 1) and integer(every, 1)
                and (max_age is None or integer(max_age, 1)),
                'generations: term_turns/every_turns/max_age_turns — целые >= 1')
        self.term_turns = term
        self.every_turns = every
        self.max_age_turns = max_age
        self.rotate_organs = data.get('rotate_organs', True)
        self.change_rulers = data.get('change_rulers', True)
        require(type(self.rotate_organs) is bool and type(self.change_rulers) is bool,
                'generations: rotate_organs/change_rulers — булевы')
        pool = data.get('pool', [])
        require(isinstance(pool, list) and all(isinstance(x, str) and x for x in pool)
                and len(set(pool)) == len(pool),
                'generations.pool: неповторяющиеся непустые строки')
        self.pool = list(pool)

        dem = sim.demography
        elder = data.get('elder_group')
        require(elder is None or (dem is not None and elder in dem.group_keys),
                'generations.elder_group: ключ из demography.groups (правила групп 8.1)')
        self.elder_group = elder
        self.labor_group = dem.labor_group if dem is not None else None

        cadres_raw = data.get('cadres', {})
        require(isinstance(cadres_raw, dict) and all(
            isinstance(slot, str) and slot and isinstance(row, dict)
            and set(row) <= {'holder', 'node', 'term_turns'}
            and isinstance(row.get('holder'), str) and row['holder']
            and ('node' not in row or row['node'] in sim.nodes)
            and ('term_turns' not in row or integer(row['term_turns'], 1))
            for slot, row in cadres_raw.items()),
            'generations.cadres: неверная карта слотов кадров')
        require(not cadres_raw or self.pool, 'generations: для cadres нужен непустой pool кандидатов')
        self.cadre_nodes = {slot: row.get('node') for slot, row in cadres_raw.items()}
        self.cadre_terms = {slot: row.get('term_turns') for slot, row in cadres_raw.items()}

        succession = getattr(getattr(sim, 'allegiances', None), 'succession', None)
        titles = data.get('titles', [])
        require(isinstance(titles, list) and all(isinstance(r, str) and r for r in titles)
                and len(set(titles)) == len(titles)
                and all(succession is not None and r in succession.titles for r in titles),
                'generations.titles: регионы из реестра титулов succession')
        self.title_pools = {}
        for region in titles:
            locals_ = sorted(sim.allegiances.regions[region]['locals'])
            require(len(locals_) >= 2, f'generations.titles.{region}: нужно не меньше двух участников региона')
            self.title_pools[region] = locals_

        polities = sorted(sim.institutions.state) if sim.institutions is not None else []
        if (self.change_rulers or self.rotate_organs) and sim.institutions is None:
            require(not data.get('change_rulers', False), 'generations: change_rulers требует institutions')
        self._base_rulers = {a: sim.institutions.state[a]['ruler'] for a in polities} if sim.institutions is not None else {}

        persons = sorted(sim.world.personalities) if sim.world is not None else []
        self._person_nodes = {k: sim.world.personalities[k].node for k in persons} if sim.world is not None else {}

        self.state = {
            'rulers': {a: {'holder': self._base_rulers[a], 'since': 0, 'gen': 0} for a in sorted(self._base_rulers)},
            'organs_since': ({a: {okey: 0 for okey in sim.institutions.state[a]['organs']} for a in sorted(self._base_rulers)}
                             if sim.institutions is not None else {}),
            'persons': {k: {'holder': sim.world.personalities[k].source, 'since': 0, 'born': 0, 'gen': 0}
                        for k in persons},
            'cadres': {slot: {'holder': row['holder'], 'since': 0, 'born': 0, 'gen': 0}
                       for slot, row in sorted(cadres_raw.items())},
            'titles': {r: {'holder': succession.titles[r], 'since': 0, 'born': 0, 'gen': 0} for r in titles},
        }
        self._initial_state = deepcopy(self.state)

    def _cohort_ready(self, node):
        """Правило 8.1: смена кадра возможна только при наличии трудовой возрастной группы на узле."""
        if node is None or self.sim.demography is None or self.labor_group is None:
            return True
        if node not in self.sim.demography.groups:
            return True
        return self.sim.demography.groups[node].get(self.labor_group, 0) > 0

    def _due(self, turn, since, born, term=None):
        term = self.term_turns if term is None else term
        if turn - since >= term:
            return 'term'
        if self.max_age_turns is not None and turn - born >= self.max_age_turns:
            return 'age'
        return None

    def _emit(self, note, kind, subject, text, **fields):
        e = {'kind': kind, 'subject': subject, 'text': text, **fields}
        note(kind, subject, text, **fields)
        self._apply_event(e)

    def _apply_event(self, e):
        kind = e['kind']
        turn = e['turn']
        if kind == 'generation_ruler':
            self.state['rulers'][e['polity']] = {'holder': e['successor'], 'since': turn, 'gen': e['gen']}
        elif kind == 'generation_organs':
            self.state['organs_since'][e['polity']][e['okey']] = turn
        elif kind == 'generation_person':
            prev = self.state['persons'][e['person']]
            born = turn if e.get('reason') == 'age' else prev['born']
            self.state['persons'][e['person']] = {'holder': e['successor'], 'since': turn, 'born': born, 'gen': e['gen']}
        elif kind == 'generation_cadre':
            prev = self.state['cadres'][e['slot']]
            born = turn if e.get('reason') == 'age' else prev['born']
            self.state['cadres'][e['slot']] = {'holder': e['successor'], 'since': turn, 'born': born, 'gen': e['gen']}
        elif kind == 'generation_title':
            prev = self.state['titles'][e['region']]
            born = turn if e.get('reason') == 'age' else prev['born']
            self.state['titles'][e['region']] = {'holder': e['holder_new'], 'since': turn, 'born': born, 'gen': e['gen']}
        self._sync_external()

    def _sync_external(self):
        sim = self.sim
        if sim.world is not None:
            for key, row in self.state['persons'].items():
                person = sim.world.personalities.get(key)
                if person is not None and person.source != row['holder']:
                    sim.world.personalities[key] = replace(person, source=row['holder'])
        succession = getattr(getattr(sim, 'allegiances', None), 'succession', None)
        if succession is not None:
            for region, row in self.state['titles'].items():
                if succession.titles.get(region) != row['holder']:
                    succession.titles[region] = row['holder']
                    succession.claims[region] = {}
                    succession.endorsements[region] = {}

    def _next_pool(self, current, gen):
        for offset in range(1, len(self.pool) + 1):
            cand = self.pool[(gen + offset) % len(self.pool)]
            if cand != current:
                return cand
        return self.pool[gen % len(self.pool)]

    # --- Правители и органы: вызываются из Institutions.advance до снимка institutions_state ---

    def institutions_step(self, turn, note):
        if self.sim.institutions is None or turn <= 1 or turn % self.every_turns != 0:
            return
        pol_cfg = self.sim.institutions.polity_cfg
        inst_state = self.sim.institutions.state
        for polity in sorted(self._base_rulers):
            row = self.state['rulers'][polity]
            reason = self._due(turn, row['since'], 0)
            new_ruler = None
            if self.change_rulers and reason is not None:
                gen = row['gen'] + 1
                new_ruler = f"{self._base_rulers[polity]}#g{gen}"
                self._emit(note, 'generation_ruler', polity, 'Смена правителя по генерационному правилу',
                           polity=polity, previous=row['holder'], successor=new_ruler, gen=gen,
                           turn=turn, reason=reason, ruler_turns=self.term_turns)
                inst_state[polity]['ruler'] = new_ruler
            for okey, org_cfg in sorted(pol_cfg[polity]['organs'].items()):
                o_since = self.state['organs_since'][polity][okey]
                o_reason = self._due(turn, o_since, 0, org_cfg.get('term_turns'))
                if not self.rotate_organs or o_reason is None:
                    continue
                names = sorted(pol_cfg[polity]['factions'])
                if len(names) >= 2:
                    pol = inst_state[polity]
                    seats = pol['organs'][okey]
                    gen_num = row['gen'] if new_ruler is None else self.state['rulers'][polity]['gen']
                    shift = (gen_num % (len(names) - 1)) + 1
                    new_seats = [names[(names.index(h) + shift) % len(names)] if h in names else h for h in seats]
                    old_seats = list(seats)
                    if new_seats != old_seats:
                        pol['organs'][okey] = new_seats
                        note('organ_reformed', okey, 'Орган власти обновлён генерационной сменой',
                             organ=okey, polity=polity, previous=old_seats, holders=list(new_seats),
                             reason='generation_turn', form=pol['active_form'])
                        self._emit(note, 'generation_organs', polity, 'Обновление органов власти по сроку',
                                   polity=polity, okey=okey, holders=list(new_seats), turn=turn, reason=o_reason)

    # --- Персонажи, кадры и титулы: вызываются из begin_turn после Institutions.advance ---

    def advance_personnel(self, turn, note):
        if turn <= 1 or turn % self.every_turns != 0:
            return
        for key in sorted(self.state['persons']):
            row = self.state['persons'][key]
            reason = self._due(turn, row['since'], row['born'])
            if reason is None:
                continue
            node = self._person_nodes.get(key)
            if not self._cohort_ready(node):
                self._emit(note, 'generation_gap', key, 'Нет рабочей возрастной группы для смены персоны',
                           domain='person', person=key, node=node, turn=turn, labor_group=self.labor_group)
                continue
            gen = row['gen'] + 1
            successor = f"{row['holder'].split('~g')[0]}~g{gen}" if not self.pool else self._next_pool(row['holder'], gen)
            self._emit(note, 'generation_person', key, 'Генерационная смена персоны по сроку/возрасту',
                       person=key, previous=row['holder'], successor=successor, gen=gen, turn=turn, reason=reason,
                       **({'elder_share': self._elder_share(node)} if self.elder_group and node is not None else {}))
        for slot in sorted(self.state['cadres']):
            row = self.state['cadres'][slot]
            reason = self._due(turn, row['since'], row['born'], self.cadre_terms.get(slot))
            if reason is None:
                continue
            node = self.cadre_nodes.get(slot)
            if not self._cohort_ready(node):
                self._emit(note, 'generation_gap', slot, 'Нет трудовой когорты для смены кадра',
                           domain='cadre', slot=slot, node=node, turn=turn, labor_group=self.labor_group)
                continue
            gen = row['gen'] + 1
            successor = self._next_pool(row['holder'], gen)
            self._emit(note, 'generation_cadre', slot, 'Смена кадра по сценарному сроку и правилу возраста',
                       slot=slot, previous=row['holder'], successor=successor, gen=gen, turn=turn, reason=reason)
        for region in sorted(self.state['titles']):
            row = self.state['titles'][region]
            reason = self._due(turn, row['since'], row['born'])
            if reason is None:
                continue
            pool = self.title_pools[region]
            cands = [c for c in pool if c != row['holder']]
            successor = cands[row['gen'] % len(cands)]
            gen = row['gen'] + 1
            self._emit(note, 'generation_title', region, 'Передача титула новому поколению держателей',
                       region=region, previous=row['holder'], holder_new=successor, gen=gen, turn=turn, reason=reason)

    def _elder_share(self, node):
        groups = self.sim.demography.groups.get(node, {})
        total = sum(groups.values())
        return round(groups.get(self.elder_group, 0) / total, 4) if total else 0.0

    def _state_dict(self):
        return deepcopy(self.state)

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == set(self._initial_state.keys()),
                'Некорректный состав снимка generations')
        self.state = deepcopy(self._initial_state)
        for batch in [r['entries'] for r in journal] + [planning or ()]:
            for e in batch:
                if e['kind'] in GEN_EVENTS:
                    require(integer(e.get('turn'), 1), 'Некорректное событие generations в журнале')
                    self._apply_event(e)
        self._sync_external()
        require(self._state_dict() == state, 'Снимок generations расходится с реплеем журнала')
        if self.sim.institutions is not None:
            for polity, row in self.state['rulers'].items():
                require(self.sim.institutions.state[polity]['ruler'] == row['holder'],
                        'Правитель institutions расходится с реестром generations')

    def visible(self, actor):
        return {'rulers': {p: r['holder'] for p, r in sorted(self.state['rulers'].items())},
                'cadres': {s: r['holder'] for s, r in sorted(self.state['cadres'].items())},
                'titles': {r: row['holder'] for r, row in sorted(self.state['titles'].items())}}
