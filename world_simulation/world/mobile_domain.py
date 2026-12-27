"""Мобильные сущности и области влияния с поведением из параметров сценария."""

from world_simulation.actors.choices import Action
from world_simulation.core.compat import default_domain_kind, domain_profile, site_source_id
from world_simulation.core.graph import distance_graph, shortest_distances
from world_simulation.core.model import integer, require


class MobileDomain:
    def __init__(self, world, key, definition):
        self.world = world
        self.key = key
        self.actor = definition['avatar']
        self.kind = definition.get('kind', default_domain_kind())
        self.p = domain_profile(definition)
        self.primary = self.p['primary']
        self.detailed_journeys = self.p['detailed_journeys']
        self.origin = definition['origin']
        self.sites = definition['sites']
        require(isinstance(self.kind, str) and self.kind, 'Требуется непустой тип мобильной сущности')
        require(self.actor in world.council.resources and self.origin in self.sites,
                'Неизвестный владелец сущности или исходный район')
        for site, record in self.sites.items():
            require(record['witness'] in world.reports and record['node'] in world.nodes
                    and record['loss'] in world.council.resources[record['witness']],
                    'Некорректная область домена')
            source = site_source_id(record)
            require(source is None or world.resources and source in world.resources.sources
                    and world.resources.sources[source].node == record['node'],
                    'Неизвестный источник ресурса района')
            require(record.get('raid') is None or record['raid'] in world.council.resources[record['witness']],
                    'Неизвестный ресурс разорения')
            require(type(record.get('road_blockade', False)) is bool, 'Некорректное перекрытие района')
            require(integer(record.get('strike_damage', 1), 1) and integer(record.get('raid_loss', 1), 1),
                    'Некорректные потери при ударе или разорении')
        self.graph = distance_graph((edge['nodes'], edge['cost']) for edge in world.edges.values())
        derived = {site: {other for other, neighbour in self.sites.items() if other != site
                          and (neighbour['node'] == record['node']
                               or neighbour['node'] in self.graph.get(record['node'], {}))}
                   for site, record in self.sites.items()}
        self.restricted = set()
        for site, record in self.sites.items():
            allowed = record.get('neighbors')
            if allowed is not None:
                require(isinstance(allowed, list) and set(allowed) <= derived[site],
                        f'{site}: ограничение маршрутов вне смежности карты')
                derived[site] &= set(allowed)
                self.restricted.add(site)
        self.adjacency = {site: {target for target in targets if site in derived[target]}
                          for site, targets in derived.items()}
        require(all(self.adjacency.values()), 'Район домена отрезан от карты')
        self.speed = definition.get('speed', 1)
        require(integer(self.speed, 1), 'Некорректная скорость сущности')
        self.flight = definition.get('flight', False)
        require(type(self.flight) is bool, 'Некорректный признак прямого перелёта сущности')
        self.journeys = {}
        for pair, duration in definition.get('journey_turns', {}).items():
            start, end = pair.split(':')
            require(start in self.sites and end in self.adjacency[start] and integer(duration, 1),
                    'Некорректный срок перехода сущности')
            self.journeys[start, end] = self.journeys[end, start] = duration
        for start, targets in self.adjacency.items():
            for end in targets:
                if (start, end) not in self.journeys:
                    self.journeys[start, end] = self.journeys[end, start] = self.travel(
                        self.sites[start]['node'], self.sites[end]['node'])
        self.containment = definition.get('containment_turns', {})
        require(not self.containment or set(self.containment) == {'weaken_containment', 'break_containment'}
                and all(integer(value, 1) for value in self.containment.values()), 'Некорректные сроки разрушения')
        self.weakened = False
        self.pending = None
        self.position = self.origin
        self.released = not self.p['contained_start']
        self.covered = {self.origin} if self.released else set()
        self.struck = set()

    def travel(self, start, end):
        distance = shortest_distances(self.graph, start, end).get(end)
        require(distance is not None, f'Сущность не может достичь узла {end} из {start} по карте')
        return max(1, -(-distance // self.speed))

    def snapshot(self):
        return dict(position=self.position, released=self.released,
                    covered=sorted(self.covered), struck=sorted(self.struck),
                    **({'weakened': self.weakened} if self.containment else {}),
                    **({'pending': dict(self.pending)} if self.pending else {}))

    def restore(self, data):
        self.weakened = data.get('weakened', False)
        self.pending = data.get('pending')
        self.position = data['position']
        self.released = data['released']
        self.covered = set(data['covered'])
        self.struck = set(data['struck'])
        require(type(self.released) is bool and self.position in self.sites
                and self.struck <= self.covered <= self.sites.keys()
                and (self.origin in self.covered and self.position in self.covered if self.released
                     else self.position == self.origin and not self.covered), 'Повреждено состояние домена')

        if self.pending:
            action, target = self.pending['action'], self.pending['target']
            valid = (self.released and action == 'enter_' + target and target in self.destinations()) if target else (
                         not self.released and action in self.containment
                         and (action == 'break_containment') == self.weakened)
            require(valid and integer(self.pending['remaining'], 1), 'Некорректное поручение сущности')

    def destinations(self):
        if self.flight and self.position not in self.restricted:
            return set(self.sites) - {self.position}
        return set(self.adjacency[self.position])

    def journey(self, target):
        pair = (self.position, target)
        if pair in self.journeys:
            return self.journeys[pair]
        return self.travel(self.sites[self.position]['node'], self.sites[target]['node'])

    def actions(self):
        if self.pending or self.world.fronts[self.key].status != 'active':
            return ()
        def command(name, risk=0, target=None):
            return Action(name, 'domain', name, 1, {}, period=1, risk=risk, target=target)
        if not self.released:
            return (command('weaken_containment' if self.containment and not self.weakened else 'break_containment'),)
        options = []
        place = self.sites[self.position]
        local_capacity = self.world.council.resources[place['witness']][place['loss']]
        if self.position not in self.struck or local_capacity > 0:
            options.append(command('strike_living', 2 if self.position in self.struck else 0))
        for site in sorted(self.destinations()):
            options.append(command('enter_' + site, 2 if site in self.covered else 1, site))
        return tuple(options)

    def report(self, site, turn, text, note):
        place = self.sites[site]
        note(self.p['report_kind'], self.key, text, site=site, node=place['node'])
        fixed = self.p['fixed_report_delay']
        delay = fixed if fixed is not None else max(1, self.world.crises[self.key].witnesses.get(place['witness'], 1))
        self.world.messages.put(turn + delay, place['witness'], self.key, 'active', turn, text)

    def execute(self, actor, action):
        if actor != self.actor or action not in self.actions():
            return False
        council = self.world.council
        duration = self.containment.get(action.id) if action.target is None else self.journey(action.target)
        if duration:
            self.pending = dict(action=action.id, target=action.target, remaining=duration)
            texts = self.p['texts']
            text = (texts['move_prefix'] + self.sites[action.target]['label'] + texts['move_suffix'] if action.target
                    else texts['containment_start'])
            self.report(self.position, council.turn, text, council.note)
            return True
        self.complete(action.id, action.target, council.turn, council.note)
        return True

    def advance(self, turn, note):
        if self.pending:
            self.pending['remaining'] -= 1
            if self.pending['remaining'] == 0:
                task, self.pending = self.pending, None
                self.complete(task['action'], task['target'], turn, note)

    def complete(self, action, target, turn, note):
        texts = self.p['texts']
        if action == 'weaken_containment':
            self.weakened = True
            text = texts['weaken']
        elif action == 'break_containment':
            self.released = True
            self.covered.add(self.origin)
            text = texts['release']
        elif action == 'strike_living':
            site = self.sites[self.position]
            self.struck.add(self.position)
            self.world.apply_effects(self.key, {site['witness']: {site['loss']: -site.get('strike_damage', 1)}},
                                     note, self.actor)
            text = texts['strike'] + site['label']
        else:
            self.position = target
            self.covered.add(self.position)
            if self.p['track_location']:
                self.world.fronts[self.key].location = self.sites[self.position]['node']
            text = texts['enter'] + self.sites[self.position]['label']
        self.report(self.position, turn, text, note)

    def affected_sites(self):
        if self.p['affected_mode'] == 'position':
            return () if self.pending else (self.position,)
        return sorted(self.covered)

    def spread(self, turn, note):
        if not self.released:
            return
        adjacent = ({n for site in self.covered for n in self.adjacency[site]} - self.covered
                    if self.p['spread'] else ())
        for site in sorted(adjacent):
            record = self.sites[site]
            source = site_source_id(record)
            available = source and self.world.resources.sources[source].available
            if any(record.get(flag) for flag in self.p['spread_flags']) or available:
                self.covered.add(site)
                self.world.apply_effects(self.key, {record['witness']: {record['loss']: -1}}, note, 'simulation')
                self.report(site, turn, self.p['texts']['spread'] + record['label'], note)
        for site in self.affected_sites():
            record = self.sites[site]
            raid = record.get('raid')
            if raid and self.world.council.resources[record['witness']][raid] > 0:
                self.world.apply_effects(self.key, {record['witness']: {raid: -record.get('raid_loss', 1)}},
                                         note, 'simulation')
                self.report(site, turn, self.p['texts']['raid'] + record['label'], note)
            source = site_source_id(record)
            if self.p['drain_sources'] and source and self.world.resources.spend_source(source, 1):
                note(self.p['texts']['drain_kind'], self.key, self.p['texts']['drain_text'], source=source, amount=1)
