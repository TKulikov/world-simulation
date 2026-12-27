"""Разведданные о войсках и путях: каналы наблюдения, задержка доставки, достоверность и ошибки оценки."""

import random

from world_simulation.core.model import integer, require


class Recon:
    def __init__(self, sim, data):
        self.sim = sim
        require(sim.units is not None and sim.map is not None,
                'reconnaissance требует региональную карту map и units')
        raw = data if isinstance(data, dict) else {}
        require(isinstance(raw, dict)
                and set(raw) <= {'delivery_delay', 'delays', 'watch_roles', 'watch_units', 'reliability',
                                 'mode', 'fog_roads', 'channels', 'caravan_report_delay'},
                'reconnaissance: неизвестные поля')
        delay = raw.get('delivery_delay', 1)
        delays = {'patrol': delay, 'post': delay, 'battle': delay, **raw.get('delays', {})}
        roles = raw.get('watch_roles', ['дозор'])
        watch_units = raw.get('watch_units', [])
        reliability = {'patrol': 70, 'post': 85, 'battle': 100, **raw.get('reliability', {})}
        require(integer(delay) and isinstance(raw.get('delays', {}), dict)
                and set(delays) == {'patrol', 'post', 'battle'}
                and all(integer(value) for value in delays.values())
                and isinstance(roles, list) and roles
                and all(isinstance(role, str) and role for role in roles)
                and isinstance(watch_units, list)
                and all(isinstance(key, str) and key in sim.units.forms for key in watch_units)
                and isinstance(raw.get('reliability', {}), dict)
                and set(reliability) == {'patrol', 'post', 'battle'}
                and all(integer(value) and value <= 100 for value in reliability.values()),
                'reconnaissance: некорректные срок доставки, роли дозоров или достоверность')
        self.mode = raw.get('mode', 'exact')
        self.fog_roads = raw.get('fog_roads', False)
        self.caravan_report_delay = raw.get('caravan_report_delay', 1)
        require(self.mode in ('exact', 'estimate') and type(self.fog_roads) is bool
                and integer(self.caravan_report_delay), 'reconnaissance: неверные mode или fog_roads')
        self.watch_roles = tuple(sorted(set(roles)))
        self.watch_units = tuple(sorted(set(watch_units)))
        self.delays = dict(delays)
        self.reliability = dict(reliability)
        self.channels = {}
        self.weather_channels = set()
        self._load_channels(raw.get('channels', {}))
        self.neighbors = {}
        for link in sim.map['links'].values():
            left, right = link['nodes']
            self.neighbors.setdefault(left, set()).add(right)
            self.neighbors.setdefault(right, set()).add(left)
        self.pending = []
        self.known = {}
        self.roads_pending = []
        self.roads_known = {}

    def register_kind(self, kind, delay, reliability):
        require(isinstance(kind, str) and kind and kind not in self.delays
                and integer(delay) and integer(reliability) and reliability <= 100,
                'reconnaissance: некорректный дополнительный вид сведений')
        self.delays[kind] = delay
        self.reliability[kind] = reliability

    def _load_channels(self, channels):
        require(isinstance(channels, dict), 'reconnaissance.channels: ожидается объект')
        sim = self.sim
        for cid, row in channels.items():
            require(isinstance(cid, str) and cid and cid not in self.delays and isinstance(row, dict)
                    and set(row) <= {'roles', 'units', 'nodes', 'radius', 'delay', 'reliability',
                                     'cost', 'source_cost', 'weatherproof'},
                    f'{cid}: некорректный канал разведки')
            has_nodes = 'nodes' in row
            has_units = 'roles' in row or 'units' in row
            require(has_nodes != has_units, f'{cid}: канал задаётся либо nodes, либо roles/units')
            nodes = row.get('nodes', [])
            roles = row.get('roles', [])
            units = row.get('units', [])
            require(isinstance(nodes, list) and all(isinstance(n, str) and n in sim.nodes for n in nodes)
                    and (nodes or not has_nodes)
                    and isinstance(roles, list) and all(isinstance(r, str) and r for r in roles)
                    and isinstance(units, list) and all(isinstance(u, str) and u in sim.units.forms for u in units),
                    f'{cid}: неизвестные узлы, роли или отряды канала')
            radius = row.get('radius', 1)
            delay = row.get('delay', self.delays['patrol'])
            rel = row.get('reliability', self.reliability['patrol'])
            cost = row.get('cost', {})
            source_cost = row.get('source_cost', {})
            weatherproof = row.get('weatherproof', False)
            require(integer(radius) and integer(delay) and integer(rel) and rel <= 100
                    and type(weatherproof) is bool
                    and isinstance(cost, dict) and all(isinstance(r, str) and r and integer(v, 1)
                                                      for r, v in cost.items())
                    and isinstance(source_cost, dict) and all(isinstance(s, str) and s and integer(v, 1)
                                                             for s, v in source_cost.items())
                    and (not source_cost or getattr(sim, 'resources', None) is None
                         or set(source_cost) <= set(sim.resources.sources)),
                    f'{cid}: неверные параметры канала')
            if cost or source_cost:
                require(sim.council is not None, f'{cid}: платный канал требует акторов council')
            self.delays[cid] = delay
            self.reliability[cid] = rel
            self.channels[cid] = {
                'id': cid,
                'nodes': sorted(nodes), 'roles': sorted(roles), 'units': sorted(units),
                'radius': radius, 'cost': dict(cost), 'source_cost': dict(source_cost),
                'weatherproof': weatherproof,
            }
            if not has_nodes and not weatherproof:
                self.weather_channels.add(cid)

    def _units_at(self, node, exclude_owner):
        units = self.sim.units
        irregular = getattr(self.sim, 'irregular', None)
        found = {}
        for key, form in units.forms.items():
            if (key not in units.units or form.owner == exclude_owner or form.scale != 'ordinary'
                    or not units.contacts.present(key, node)
                    or (irregular is not None and not irregular.visible_to(key, exclude_owner))):
                continue
            found[key] = {'owner': form.owner, 'headcount': sum(form.troops.values())}
        return found

    def add(self, gathered, actor, node, source, kind, exclude_owner):
        if self.sim.scales.is_tactical(node):
            return
        key = (actor, node)
        slot = gathered.setdefault(key, {'sources': set(), 'reliability': 0, 'units': {}, 'kinds': set()})
        slot['kinds'].add(kind)
        slot['sources'].add(source)
        base_reliability = self.reliability[kind]
        seasons = getattr(self.sim, 'seasons', None)
        if seasons is not None and (kind in ('patrol', 'post') or kind in self.weather_channels):
            base_reliability = seasons.patrol_reliability(base_reliability)
        slot['reliability'] = max(slot['reliability'], base_reliability)
        slot['units'].update(self._units_at(node, exclude_owner))

    def _estimate_units(self, factual, actor, node, observed, kind, reliability):
        rng = random.Random(f'{self.sim.scenario.get("seed", 0)}|{actor}|{node}|{observed}|{kind}')
        if reliability >= 100:
            return {key: dict(info) for key, info in sorted(factual.items())}
        max_err = (100 - reliability) / 100 * 0.5
        estimated = {}
        for key, info in sorted(factual.items()):
            headcount = info['headcount']
            drop_p = max(0.0, (70 - reliability) / 200)
            if headcount < 15:
                drop_p *= 1.5
            if rng.random() < drop_p:
                continue
            factor = 1.0 + (rng.random() * 2 - 1.0) * max_err
            est = max(1, int(round(headcount * factor)))
            margin = max(1, int(round(est * max_err)))
            estimated[key] = {
                'owner': info['owner'], 'headcount': est,
                'low': max(1, est - margin), 'high': est + margin,
            }
        if reliability < 55 and rng.random() < (55 - reliability) / 250:
            pool = sorted(set(self.sim.wallets) | (set(self.sim.council.resources)
                         if self.sim.council is not None else set()))
            wars = self.sim.wars
            if wars.enabled:
                hostile_pool = [s for s in pool if wars.between(s, actor) is not None
                                and wars.hostile(s, actor)] or [
                    s for s in pool if any(wars.hostile(s, o) for o in pool if o != s)
                ]
            else:
                hostile_pool = [s for s in pool if s != actor and s != self.known.get((actor, node), {}).get('holder')]
            if hostile_pool:
                fake_owner = hostile_pool[int(rng.random() * len(hostile_pool))]
                ph = max(1, int(round(10 + 30 * rng.random())))
                estimated[f'est-{node}-{int(rng.random() * 100000)}'] = {
                    'owner': fake_owner, 'headcount': ph,
                    'low': max(1, ph - max(1, ph // 4)), 'high': ph + max(1, ph // 4),
                }
        return estimated

    def _carriers_in_radius(self, node, radius):
        found = {node}
        frontier = {node}
        for _ in range(radius):
            nxt = {nb for item in frontier for nb in self.neighbors.get(item, ())} - found
            found.update(nxt)
            frontier = nxt
            if not frontier:
                break
        return sorted(found)

    def observe_channels(self, gathered):
        sim = self.sim
        units = sim.units
        council = sim.council
        for cid in sorted(self.channels):
            cfg = self.channels[cid]
            if cfg['nodes']:
                # Стационарные каналы: по одному контуру на владеющую сторону за узел-станцию.
                for station in cfg['nodes']:
                    holder = units.node_holder(station)
                    if holder is None and sim.map is not None:
                        holder = sim.map['places'][station].get('owner')
                    if holder is None or holder not in (council.resources if council else sim.wallets):
                        continue
                    nodes = self._carriers_in_radius(station, cfg['radius'])
                    nodes = [n for n in nodes if not sim.scales.is_tactical(n)]
                    if not nodes or not self._pay_channel(holder, cfg):
                        continue
                    for node in nodes:
                        self.add(gathered, holder, node, f'channel:{cid}@{station}', cid, holder)
            else:
                seen_carrier_nodes = {}
                for key, unit in sorted(units.units.items()):
                    form = units.forms[key]
                    if unit.role not in cfg['roles'] and key not in cfg['units']:
                        continue
                    if (not form.troops or key in units.retreats.active
                            or not units.contacts.present(key, form.node)):
                        continue
                    actor = sim.allegiances.commander(key, form.owner)
                    nodes = self._carriers_in_radius(form.node, cfg['radius'])
                    nodes = [n for n in nodes if not sim.scales.is_tactical(n)]
                    if not nodes or not self._pay_channel(actor, cfg):
                        continue
                    for node in nodes:
                        self.add(gathered, actor, node, f'channel:{cid}:{key}', cid, form.owner)

    def _pay_channel(self, actor, cfg):
        cost, source_cost = cfg['cost'], cfg['source_cost']
        if not cost and not source_cost:
            return True
        council = self.sim.council
        pool = council.resources[actor]
        for resource, amount in cost.items():
            if pool.get(resource, 0) - council.retained.get(actor, {}).get(resource, 0) < amount:
                self.sim.note('recon_channel_skipped', actor, 'Канал наблюдения простаивает без ресурса',
                              channel=cfg['id'], reason='cost', resource=resource)
                return False
        resources = getattr(self.sim, 'resources', None)
        available = resources.accessible_sources(actor) if source_cost and resources is not None else {}
        for source, amount in source_cost.items():
            if available.get(source, 0) < amount:
                self.sim.note('recon_channel_skipped', actor, 'Канал наблюдения простаивает без ресурса источника',
                              channel=cfg['id'], reason='source_cost', source=source)
                return False
        for resource, amount in cost.items():
            pool[resource] -= amount
            council.net_production[resource] = council.net_production.get(resource, 0) - amount
        for source, amount in source_cost.items():
            resources.spend_source(source, amount)
        self.sim.note('recon_channel_cost', actor, 'Оплачена работа канала наблюдения',
                      channel=cfg['id'], cost=cost, source_cost=source_cost)
        return True

    def observe(self):
        sim = self.sim
        units = sim.units
        turn = sim.turn
        gathered = {}
        for key, unit in sorted(units.units.items()):
            form = units.forms[key]
            if (unit.role not in self.watch_roles and key not in self.watch_units
                    or not form.troops or key in units.retreats.active
                    or not units.contacts.present(key, form.node)):
                continue
            actor = sim.allegiances.commander(key, form.owner)
            seasons = getattr(sim, 'seasons', None)
            nodes = ({form.node} if seasons is not None and seasons.fog_limited()
                     else {form.node, *self.neighbors.get(form.node, ())})
            for node in sorted(nodes):
                self.add(gathered, actor, node, f'unit:{key}', 'patrol', form.owner)
        for post_key, post in sorted(units.contacts.posts.items()):
            holder = units.contacts.holders.get(post_key)
            if (holder is None or holder not in units.units or holder in units.retreats.active
                    or not units.contacts.present(holder, post.node)):
                continue
            owner = units.forms[holder].owner
            actor = sim.allegiances.commander(holder, owner)
            seasons = getattr(sim, 'seasons', None)
            nodes = ({post.node} if seasons is not None and seasons.fog_limited()
                     else {post.node, *self.neighbors.get(post.node, ())})
            for node in sorted(nodes):
                self.add(gathered, actor, node, f'post:{post_key}', 'post', owner)
        for entry in sim.current:
            if (entry['kind'] not in ('battle', 'contact') or not entry.get('rolls')
                    or entry.get('decision_source') == 'gm' or entry['subject'] not in sim.nodes):
                continue
            sides = entry.get('sides', {})
            for side, keys in sides.items():
                for key in keys:
                    if key not in units.forms:
                        continue
                    form = units.forms[key]
                    actor = sim.allegiances.commander(key, form.owner)
                    for other_side, other_keys in sides.items():
                        if other_side == form.owner:
                            continue
                        for other in other_keys:
                            if other in units.forms:
                                target_node = units.forms[other].node
                                self.add(gathered, actor, target_node, f'battle:{key}', 'battle', form.owner)
        self.observe_channels(gathered)
        for (actor, node), slot in sorted(gathered.items()):
            kind = max(slot['kinds'], key=lambda item: (self.reliability[item], item))
            report = {
                'actor': actor, 'node': node, 'observed': turn, 'kind': kind,
                'due': turn + self.delays[kind],
                'reliability': slot['reliability'], 'sources': sorted(slot['sources']),
                'holder': units.node_holder(node), 'units': slot['units'],
            }
            if self.mode == 'estimate':
                report['units'] = self._estimate_units(report['units'], actor, node, turn, kind, report['reliability'])
            self.pending.append(report)
            sim.note('recon_observed', actor, 'Дозор, пост или участник боя записал наблюдение',
                     report=report)
        self.observe_roads()
        self.deliver()

    def add_external_report(self, recipient, node, units_map, reliability, source, kind='agent', holder=None):
        require(kind in self.delays, f'Неизвестный вид разведывательного донесения {kind}')
        report = {
            'actor': recipient, 'node': node, 'observed': self.sim.turn, 'kind': kind,
            'due': self.sim.turn + self.delays[kind],
            'reliability': reliability, 'sources': [source],
            'holder': self.sim.units.node_holder(node) if holder is None else holder,
            'units': units_map,
        }
        self.pending.append(report)
        self.sim.note('recon_observed', recipient, 'Дозор, пост или участник боя записал наблюдение',
                      report=report)
        return report

    def observe_roads(self):
        if not self.fog_roads:
            return
        sim = self.sim
        units = sim.units
        gathered = {}
        incident = {}
        for edge_key, edge in sim.edges.items():
            for node in edge.nodes:
                incident.setdefault(node, set()).add(edge_key)
        for key, unit in sorted(units.units.items()):
            form = units.forms.get(key)
            if form is None or not form.troops:
                continue
            actor = sim.allegiances.commander(key, form.owner)
            if actor not in (sim.council.resources if sim.council else sim.wallets):
                continue
            observed_edges = set(incident.get(form.node, ()))
            if unit.edge is not None:
                observed_edges.add(unit.edge)
            for edge in sorted(observed_edges):
                slot = gathered.setdefault((actor, edge), None)
                row = {'actor': actor, 'edge': edge, 'open': edge not in sim.closed,
                       'observed': sim.turn, 'source': f'unit:{key}', 'carrier': 'unit'}
                if slot is None or slot['source'] > row['source']:
                    gathered[(actor, edge)] = row
        for caravan_key, caravan in sorted(sim.caravans.items()):
            actor = caravan.owner
            if actor not in (sim.council.resources if sim.council else sim.wallets):
                continue
            for edge, obs_turn in sorted(caravan.observed_roads.items()):
                slot = gathered.get((actor, edge))
                if slot is None or slot['carrier'] != 'unit' and obs_turn >= slot['observed']:
                    row = {'actor': actor, 'edge': edge, 'open': edge not in caravan.blocked,
                           'observed': obs_turn, 'source': f'caravan:{caravan_key}', 'carrier': 'caravan'}
                    gathered[(actor, edge)] = row
        for (actor, edge), row in sorted(gathered.items()):
            known = self.roads_known.get(actor, {}).get(edge)
            if known is not None and (row['observed'] < known['observed']
                                     or row['observed'] == known['observed'] and row['open'] == known['open']):
                continue
            if any(p['actor'] == actor and p['edge'] == edge and p['observed'] == row['observed']
                   for p in self.roads_pending):
                continue
            lag = self.caravan_report_delay if row['carrier'] == 'caravan' else self.delays['patrol']
            report = {'actor': actor, 'edge': edge, 'open': row['open'],
                      'observed': row['observed'], 'due': max(sim.turn, row['observed']) + lag,
                      'source': row['source']}
            self.roads_pending.append(report)
            sim.note('recon_road_observed', actor, 'Записано наблюдение состояния пути', report=report)

    def deliver_roads(self):
        if not self.fog_roads or not self.roads_pending:
            return
        turn = self.sim.turn
        due = sorted((row for row in self.roads_pending if row['due'] <= turn),
                     key=lambda row: (row['due'], row['actor'], row['edge'], row['observed']))
        if not due:
            return
        due_ids = {id(row) for row in due}
        self.roads_pending = [row for row in self.roads_pending if id(row) not in due_ids]
        for report in due:
            per_actor = self.roads_known.setdefault(report['actor'], {})
            existing = per_actor.get(report['edge'])
            accepted = existing is None or report['observed'] >= existing['observed']
            if accepted:
                per_actor[report['edge']] = {'open': report['open'], 'observed': report['observed'],
                                             'source': report['source']}
            self.sim.note('actor_road_report', report['actor'], 'Доставлено сведение о состоянии пути',
                          report=report, accepted=accepted)

    def roads_for(self, actor):
        return {edge: dict(info) for edge, info in sorted(self.roads_known.get(actor, {}).items())}

    def known_closed_edges(self, actor):
        return sorted(edge for edge, info in self.roads_known.get(actor, {}).items() if not info['open'])

    def deliver(self):
        if self.fog_roads:
            self.deliver_roads()
        if not self.pending:
            return
        turn = self.sim.turn
        due = sorted((row for row in self.pending if row['due'] <= turn),
                     key=lambda row: (row['due'], row['actor'], row['node']))
        if not due:
            return
        due_ids = {id(row) for row in due}
        self.pending = [row for row in self.pending if id(row) not in due_ids]
        for report in due:
            key = (report['actor'], report['node'])
            existing = self.known.get(key)
            accepted = existing is None or report['observed'] >= existing['observed']
            if accepted:
                self.known[key] = report
            self.sim.note('actor_recon', report['actor'], 'Доставлено донесение разведки о войсках',
                          report=report, accepted=accepted)

    def sides_at(self, actor, node):
        report = self.known.get((actor, node))
        if report is None:
            return None
        sides = {}
        for unit_key, info in sorted(report['units'].items()):
            sides.setdefault(info['owner'], []).append(unit_key)
        holder = report['holder']
        if holder is not None and holder not in sides and holder != report['actor']:
            sides[holder] = []
        return sides

    def visible(self, actor):
        result = {}
        for (owner, node), report in sorted(self.known.items()):
            if owner != actor:
                continue
            result[node] = {
                'observed': report['observed'], 'due': report['due'], 'kind': report['kind'],
                'reliability': report['reliability'], 'sources': list(report['sources']),
                'holder': report['holder'], 'sides': self.sides_at(actor, node) or {},
            }
        return result

    @staticmethod
    def _sort_key(report):
        return (report['due'], report['actor'], report['node'], report['observed'])

    @staticmethod
    def _road_sort_key(report):
        return (report['due'], report['actor'], report['edge'], report['observed'])

    def snapshot(self):
        result = {
            'pending': sorted(self.pending, key=self._sort_key),
            'known': [self.known[key] for key in sorted(self.known)],
        }
        if self.fog_roads:
            result['roads_pending'] = sorted(self.roads_pending, key=self._road_sort_key)
            result['roads_known'] = {actor: dict(sorted(edges.items()))
                                     for actor, edges in sorted(self.roads_known.items()) if edges}
        return result

    def restore(self, state, journal, planning):
        expected_keys = {'pending', 'known', 'roads_pending', 'roads_known'} if self.fog_roads else {'pending', 'known'}
        require(isinstance(state, dict) and set(state) == expected_keys
                and isinstance(state['pending'], list) and isinstance(state['known'], list)
                and (not self.fog_roads or isinstance(state['roads_pending'], list)
                     and isinstance(state['roads_known'], dict)),
                'Некорректное состояние разведданных в сохранении')
        known = {}
        pending = []
        roads_pending = []
        roads_known = {}
        rows = [(record['turn'], record['entries']) for record in journal] + [
            (self.sim.turn, planning)]
        valid_keys = {side for side in self.sim.wallets} | (
            set(self.sim.council.resources) if self.sim.council is not None else set())

        def check_info(info):
            if not isinstance(info, dict):
                return False
            if set(info) == {'owner', 'headcount'}:
                return isinstance(info['owner'], str) and integer(info['headcount'], 1)
            if set(info) == {'owner', 'headcount', 'low', 'high'}:
                return (isinstance(info['owner'], str) and integer(info['headcount'], 1)
                        and integer(info['low'], 1) and integer(info['high'], 1)
                        and info['low'] <= info['headcount'] <= info['high'])
            return False

        def check_report(report):
            require(isinstance(report, dict)
                    and set(report) == {'actor', 'node', 'observed', 'kind', 'due', 'reliability',
                                        'sources', 'holder', 'units'}
                    and report['actor'] in valid_keys and report['node'] in self.sim.nodes
                    and report['kind'] in self.delays
                    and integer(report['observed'], 1)
                    and integer(report['due'], report['observed'])
                    and integer(report['reliability']) and report['reliability'] <= 100
                    and isinstance(report['sources'], list) and report['sources']
                    and all(isinstance(item, str) and item for item in report['sources'])
                    and (report['holder'] is None or isinstance(report['holder'], str))
                    and isinstance(report['units'], dict)
                    and all(isinstance(key, str) and check_info(info)
                            for key, info in report['units'].items()),
                    'Некорректный отчёт разведки о войсках')

        for turn, entries in rows:
            for entry in entries:
                if entry['kind'] == 'recon_observed':
                    check_report(entry.get('report'))
                    require(entry['report']['observed'] == turn
                            and entry['report']['due'] == turn + self.delays[entry['report']['kind']]
                            and entry['report'] not in pending,
                            'Некорректная запись наблюдения разведки')
                    pending.append(entry['report'])
                elif entry['kind'] == 'actor_recon':
                    check_report(entry.get('report'))
                    report = entry['report']
                    require(report in pending and report['due'] <= turn
                            and type(entry.get('accepted')) is bool,
                            'Доставка разведданных не соответствует наблюдениям')
                    pending.remove(report)
                    key = (report['actor'], report['node'])
                    existing = known.get(key)
                    if entry['accepted']:
                        require(existing is None or report['observed'] >= existing['observed'],
                                'Старое донесение разведки вытеснило новое')
                        known[key] = report
                    else:
                        require(existing is not None and report['observed'] < existing['observed'],
                                'Неверно отклонено старое донесение разведки')
                elif entry['kind'] == 'recon_road_observed' and self.fog_roads:
                    rep = entry.get('report')
                    require(isinstance(rep, dict)
                            and set(rep) == {'actor', 'edge', 'open', 'observed', 'due', 'source'}
                            and rep['actor'] in valid_keys and rep['edge'] in self.sim.edges
                            and type(rep['open']) is bool and integer(rep['observed'], 1)
                            and integer(rep['due'], rep['observed']) and rep not in roads_pending,
                            'Некорректное наблюдение пути в журнале')
                    roads_pending.append(rep)
                elif entry['kind'] == 'actor_road_report' and self.fog_roads:
                    rep = entry.get('report')
                    require(isinstance(rep, dict) and rep in roads_pending and rep['due'] <= turn
                            and type(entry.get('accepted')) is bool,
                            'Некорректная доставка сведений о пути')
                    roads_pending.remove(rep)
                    per_actor = roads_known.setdefault(rep['actor'], {})
                    old = per_actor.get(rep['edge'])
                    if entry['accepted']:
                        require(old is None or rep['observed'] >= old['observed'], 'Устаревшие сведения пути приняты')
                        per_actor[rep['edge']] = {'open': rep['open'], 'observed': rep['observed'],
                                                  'source': rep['source']}

        pending.sort(key=self._sort_key)
        known_rows = [known[key] for key in sorted(known)]
        expected = {'pending': pending, 'known': known_rows}
        if self.fog_roads:
            roads_pending.sort(key=self._road_sort_key)
            expected.update({
                'roads_pending': roads_pending,
                'roads_known': {actor: dict(sorted(edges.items()))
                                for actor, edges in sorted(roads_known.items()) if edges},
            })
        require(state == expected
                and all(report['due'] > self.sim.turn for report in pending)
                and all(report['due'] > self.sim.turn for report in roads_pending),
                'Сохранённые разведданные расходятся с журналом')
        self.pending = [dict(row) for row in pending]
        self.known = {(row['actor'], row['node']): row for row in known_rows}
        self.roads_pending = [dict(row) for row in expected.get('roads_pending', [])]
        self.roads_known = {actor: {edge: dict(info) for edge, info in edges.items()}
                            for actor, edges in expected.get('roads_known', {}).items()}
