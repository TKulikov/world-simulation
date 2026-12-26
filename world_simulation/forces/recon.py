"""Разведданные о войсках от дозоров, постов и участников боёв с доставкой и давностью."""

from dataclasses import dataclass

from world_simulation.core.model import integer, require


class Recon:
    def __init__(self, sim, data):
        self.sim = sim
        require(sim.units is not None and sim.map is not None,
                'reconnaissance требует региональную карту map и units')
        raw = data if isinstance(data, dict) else {}
        require(isinstance(raw, dict)
                and set(raw) <= {'delivery_delay', 'delays', 'watch_roles', 'watch_units', 'reliability'},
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
        self.watch_roles = tuple(sorted(set(roles)))
        self.watch_units = tuple(sorted(set(watch_units)))
        self.delays = delays
        self.reliability = reliability
        self.neighbors = {}
        for link in sim.map['links'].values():
            left, right = link['nodes']
            self.neighbors.setdefault(left, set()).add(right)
            self.neighbors.setdefault(right, set()).add(left)
        self.pending = []
        self.known = {}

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
        if self.sim.scales.focus.get(node) == 'pf2e':
            return
        key = (actor, node)
        slot = gathered.setdefault(key, {'sources': set(), 'reliability': 0, 'units': {}, 'kinds': set()})
        slot['kinds'].add(kind)
        slot['sources'].add(source)
        base_reliability = self.reliability[kind]
        if kind in ('patrol', 'post') and getattr(self.sim, 'seasons', None) is not None:
            base_reliability = self.sim.seasons.patrol_reliability(base_reliability)
        slot['reliability'] = max(slot['reliability'], base_reliability)
        slot['units'].update(self._units_at(node, exclude_owner))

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
        for (actor, node), slot in sorted(gathered.items()):
            kind = max(slot['kinds'], key=lambda item: (self.reliability[item], item))
            report = {
                'actor': actor, 'node': node, 'observed': turn, 'kind': kind,
                'due': turn + self.delays[kind],
                'reliability': slot['reliability'], 'sources': sorted(slot['sources']),
                'holder': units.node_holder(node), 'units': slot['units'],
            }
            self.pending.append(report)
            sim.note('recon_observed', actor, 'Дозор, пост или участник боя записал наблюдение',
                     report=report)
        self.deliver()

    def deliver(self):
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

    def snapshot(self):
        return {
            'pending': sorted(self.pending, key=self._sort_key),
            'known': [self.known[key] for key in sorted(self.known)],
        }

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {'pending', 'known'}
                and isinstance(state['pending'], list) and isinstance(state['known'], list),
                'Некорректное состояние разведданных в сохранении')
        known = {}
        pending = []
        rows = [(record['turn'], record['entries']) for record in journal] + [
            (self.sim.turn, planning)]
        valid_keys = {side for side in self.sim.wallets} | (
            set(self.sim.council.resources) if self.sim.council is not None else set())

        def check_report(report):
            require(isinstance(report, dict)
                    and set(report) == {'actor', 'node', 'observed', 'kind', 'due', 'reliability',
                                        'sources', 'holder', 'units'}
                    and report['actor'] in valid_keys and report['node'] in self.sim.nodes
                    and report['kind'] in ('patrol', 'post', 'battle')
                    and integer(report['observed'], 1)
                    and integer(report['due'], report['observed'])
                    and integer(report['reliability']) and report['reliability'] <= 100
                    and isinstance(report['sources'], list) and report['sources']
                    and all(isinstance(item, str) and item for item in report['sources'])
                    and (report['holder'] is None or isinstance(report['holder'], str))
                    and isinstance(report['units'], dict)
                    and all(isinstance(key, str) and isinstance(info, dict)
                            and set(info) == {'owner', 'headcount'}
                            and isinstance(info['owner'], str) and integer(info['headcount'], 1)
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
        pending.sort(key=self._sort_key)
        known_rows = [known[key] for key in sorted(known)]
        require(all(report['due'] > self.sim.turn for report in pending)
                and state['pending'] == pending and state['known'] == known_rows,
                'Сохранённые разведданные расходятся с журналом')
        self.pending = [dict(row) for row in pending]
        self.known = {(row['actor'], row['node']): row for row in known_rows}
