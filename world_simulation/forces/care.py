"""Раненые в поле и на дороге: эвакуация, места в госпиталях, захват лечебных узлов и возврат в резерв."""

from collections import deque

from world_simulation.core.model import integer, require


BATCH_FIELDS = {'id', 'node', 'owner', 'troops', 'progress', 'ward', 'captured_by'}


def batch_size(batch):
    return sum(batch['troops'].values())


class WoundedCare:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'percent', 'heal_turns', 'field_heal_turns', 'hospitals'}
                and sim.units is not None, 'wounded: допустимы percent, heal_turns, field_heal_turns, hospitals и раздел units')
        percent = data.get('percent', 50)
        heal_turns = data.get('heal_turns', 3)
        field_heal_turns = data.get('field_heal_turns', heal_turns * 3)
        hospitals = data.get('hospitals', {})
        require(integer(percent) and percent <= 100 and integer(heal_turns, 1)
                and integer(field_heal_turns, 1) and field_heal_turns >= heal_turns
                and isinstance(hospitals, dict) and hospitals
                and all(isinstance(node, str) and node in sim.nodes and integer(places, 1)
                        for node, places in hospitals.items()),
                'wounded: нужны percent 0..100, heal_turns >= 1, field_heal_turns >= heal_turns и непустой hospitals с местами >= 1')
        self.percent = percent
        self.heal_turns = heal_turns
        self.field_heal_turns = field_heal_turns
        self.hospitals = dict(sorted(hospitals.items()))
        self.batches = {}

    def hostile(self, holder, owner):
        wars = self.sim.wars
        return holder is not None and holder != owner and wars.enabled and wars.hostile(holder, owner)

    def ward_people(self, hospital, except_batch=None):
        return sum(batch_size(row) for key, row in self.batches.items()
                   if key != except_batch and row['ward'] and row['node'] == hospital)

    def holders(self, owner):
        units = self.sim.units
        return {node: not self.hostile(units.node_holder(node), owner) for node in self.hospitals}

    def next_hop_to_hospital(self, batch):
        sim = self.sim
        units = sim.units
        owner = batch['owner']
        blocked_edges = sim.closed
        graph = {}
        for edge_key, edge in sim.edges.items():
            if edge_key in blocked_edges or sim.road_hazard(edge_key) is not None:
                continue
            left, right = edge.nodes
            if sim.scales.focus.get(left) == 'pf2e' or sim.scales.focus.get(right) == 'pf2e':
                continue
            graph.setdefault(left, []).append(right)
            graph.setdefault(right, []).append(left)
        queue = deque([(batch['node'], ())])
        seen = {batch['node']}
        while queue:
            node, path = queue.popleft()
            if node in self.hospitals and node != batch['node']:
                holder = units.node_holder(node)
                safe = not self.hostile(holder, owner)
                if safe and self.ward_people(node) + batch_size(batch) <= self.hospitals[node]:
                    return path[0] if path else node
            for neighbor in sorted(graph.get(node, ())):
                if neighbor in seen:
                    continue
                holder = units.node_holder(neighbor)
                if self.hostile(holder, owner):
                    continue
                seen.add(neighbor)
                queue.append((neighbor, path + (neighbor,)))
        return None

    def evacuate(self, key, note, hospital=None):
        batch = self.batches.get(key)
        if batch is None or batch['ward']:
            return False
        target = hospital if hospital is not None else self.next_hop_to_hospital(batch)
        if target is None or target == batch['node']:
            return False
        origin = batch['node']
        batch['node'] = target
        note('care_evacuated', batch['owner'], 'Раненые эвакуированы на следующий участок пути',
             batch=key, origin=origin, destination=target, people=batch_size(batch))
        return True

    def advance(self, note):
        units = self.sim.units
        groups = {}
        for event in self.sim.current:
            wounded_map = event.get('wounded_troops')
            if not wounded_map or event['kind'] not in ('battle', 'contact'):
                continue
            sides = event.get('sides', {})
            location = event['subject'] if event['subject'] in self.sim.nodes else None
            for unit_key, counts in wounded_map.items():
                if unit_key not in units.forms or not counts:
                    continue
                owner = next((side for side, keys in sides.items() if unit_key in keys),
                             units.forms[unit_key].owner)
                node = location or units.forms[unit_key].node
                pool = groups.setdefault((node, owner), {})
                for kind, number in counts.items():
                    pool[kind] = pool.get(kind, 0) + number
        turn = self.sim.turn
        for (node, owner), counts in sorted(groups.items()):
            batch_id = f'{node}|{owner}|{turn}'
            self.batches[batch_id] = {
                'id': batch_id, 'node': node, 'owner': owner, 'troops': dict(sorted(counts.items())),
                'progress': 0, 'ward': False, 'captured_by': None,
            }

        healed = []
        for batch_id in sorted(list(self.batches)):
            batch = self.batches[batch_id]
            owner = batch['owner']
            holder = units.node_holder(batch['node'])
            wars = self.sim.wars
            if batch['captured_by'] is not None:
                captor = batch['captured_by']
                if not wars.enabled or not wars.hostile(captor, owner) or not self.hostile(holder, owner):
                    old_captor = batch['captured_by']
                    batch['captured_by'] = None
                    note('care_released', owner, 'Раненые освобождены из-под контроля противника', batch=batch_id,
                         hospital=batch['node'] if batch['node'] in self.hospitals else None,
                         previous=old_captor, people=batch_size(batch))
                else:
                    continue

            if batch['node'] in self.hospitals and not batch['ward']:
                if self.hostile(holder, owner):
                    batch['captured_by'] = holder
                    note('care_captured', owner, 'Раненые захвачены противником при контроле госпиталя',
                         batch=batch_id, hospital=batch['node'], holder=holder, people=batch_size(batch),
                         troops=dict(batch['troops']))
                    continue
                if self.ward_people(batch['node'], except_batch=batch_id) + batch_size(batch) <= self.hospitals[batch['node']]:
                    batch['ward'] = True

            if batch['ward']:
                if self.hostile(holder, owner):
                    batch['ward'] = False
                    if batch['captured_by'] is None and holder is not None:
                        batch['captured_by'] = holder
                        note('care_captured', owner, 'Госпиталь с ранеными захвачен противником',
                             batch=batch_id, hospital=batch['node'], holder=holder, people=batch_size(batch),
                             troops=dict(batch['troops']))
                        continue
                batch['progress'] += 1
                if batch['progress'] >= self.heal_turns:
                    healed.append(batch_id)
            else:
                if batch['node'] not in self.hospitals:
                    self.evacuate(batch_id, note)
                batch['progress'] += 1
                if batch['progress'] >= self.field_heal_turns:
                    healed.append(batch_id)

        for batch_id in healed:
            batch = self.batches.pop(batch_id)
            troops = dict(batch['troops'])
            reserves = {}
            for kind, count in sorted(troops.items()):
                resource = units.troops.return_to_reserve(self.sim.council, batch['owner'], kind, count)
                if resource:
                    reserves[resource] = reserves.get(resource, 0) + count
            people = batch_size(batch)
            note('care_healed', batch['owner'], 'Раненые выздоровели и возвращены в резерв',
                 batch=batch_id, hospital=batch['node'] if batch['ward'] else None, owner=batch['owner'],
                 troops=troops, people=people, reserves=reserves,
                 demobilized=people - sum(reserves.values()))

        note('care_state', 'wounded', 'Состояние полевого ухода за ход', turn=turn,
             batches={key: self._copy_batch(self.batches[key]) for key in sorted(self.batches)})

    @staticmethod
    def _copy_batch(row):
        return {**row, 'troops': dict(row['troops'])}

    def snapshot(self):
        return {key: self._copy_batch(row) for key, row in sorted(self.batches.items())}

    def totals(self, owner=None):
        people = sum(batch_size(row) for row in self.batches.values()
                     if owner is None or row['owner'] == owner)
        wards = sum(batch_size(row) for row in self.batches.values()
                    if row['ward'] and (owner is None or row['owner'] == owner))
        return {'people': people, 'in_wards': wards, 'batches': sum(
            1 for row in self.batches.values() if owner is None or row['owner'] == owner)}

    def restore(self, state, journal):
        require(isinstance(state, dict), 'Некорректный реестр раненых в сохранении')
        last_batches = None
        batch_troops = {}
        healed_ids = set()
        for record in journal:
            rows = [row for row in record['entries'] if row['kind'] == 'care_state']
            require(len(rows) == 1 and rows[0].get('turn') == record['turn'],
                    'Запись состояния раненых должна быть одна за ход')
            candidate = rows[0]['batches']
            self.validate_batches(candidate)
            last_batches = candidate
            for batch_id, batch in candidate.items():
                batch_troops.setdefault(batch_id, dict(batch['troops']))
                require(batch_troops[batch_id] == batch['troops'],
                        'Состав партии раненых изменился в журнале')
            for entry in record['entries']:
                if entry['kind'] == 'care_healed':
                    batch_id = entry.get('batch')
                    require(batch_id in batch_troops and batch_id not in healed_ids
                            and entry.get('troops') == batch_troops[batch_id]
                            and entry.get('people') == sum(batch_troops[batch_id].values()),
                            'Возврат раненых в резерв не соответствует партии')
                    healed_ids.add(batch_id)
        require((last_batches or {}) == state
                and healed_ids == set(batch_troops) - set((last_batches or {}).keys()),
                'Сохранённые раненые расходятся с журналом')
        self.batches = {key: self._copy_batch(row) for key, row in (last_batches or {}).items()}

    def validate_batches(self, candidate):
        require(isinstance(candidate, dict), 'Некорректный список партий раненых')
        for key, row in candidate.items():
            require(isinstance(row, dict) and set(row) == BATCH_FIELDS and row['id'] == key
                    and isinstance(row['node'], str) and row['node'] in self.sim.nodes
                    and isinstance(row['owner'], str) and self.sim.units.troops.valid_counts(row['troops'])
                    and integer(row['progress']) and type(row['ward']) is bool
                    and (row['captured_by'] is None or isinstance(row['captured_by'], str))
                    and (not row['ward'] or row['node'] in self.hospitals),
                    f'{key}: некорректная запись раненых')
