"""Раненые в поле и на дороге: эвакуация, места в госпиталях, захват лечебных узлов и исходы лечения."""

from collections import deque
from random import Random

from world_simulation.core.model import integer, require
from world_simulation.forces.troops import distribute, rounded


BATCH_FIELDS = {'id', 'node', 'owner', 'troops', 'progress', 'ward', 'captured_by'}
OUTCOME_KEYS = ('full', 'limited', 'disabled')


def batch_size(batch):
    return sum(batch['troops'].values())


def unit_homes(sim):
    home = {key: row['node'] for key, row in sim.scenario.get('formations', {}).items()}
    records = list(sim.journal)
    for record in records:
        for entry in record['entries']:
            if entry['kind'] == 'unit_order' and entry.get('action') == 'split' and entry.get('applied'):
                if entry.get('target') not in home and entry['subject'] in home:
                    home[entry['target']] = home[entry['subject']]
    return home


def prob_ppm(row, label):
    require(isinstance(row, dict) and set(row) == set(OUTCOME_KEYS), f'{label}: нужны ключи full, limited, disabled')
    ppms = {}
    for key in OUTCOME_KEYS:
        value = row[key]
        require(type(value) in (int, float) and 0 <= value <= 1 and round(value, 6) == value,
                f'{label}.{key}: число 0..1 с точностью до 6 знаков')
        ppms[key] = int(round(value * 1_000_000))
    require(sum(ppms.values()) == 1_000_000, f'{label}: вероятности должны давать сумму 1')
    return ppms


class WoundedCare:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'percent', 'heal_turns', 'field_heal_turns', 'hospitals', 'outcomes',
        } and sim.units is not None, 'wounded: допустимы percent, heal_turns, field_heal_turns, hospitals, outcomes')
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
        self.outcomes = None
        if 'outcomes' in data:
            raw = data['outcomes']
            require(isinstance(raw, dict) and set(raw) <= {
                'field', 'hospital', 'captured', 'limited_assault_factor', 'limited_march_factor',
                'disabled_work_factor',
            }, 'wounded.outcomes: неизвестные поля')
            defaults = {
                'field': {'full': 0.5, 'limited': 0.3, 'disabled': 0.2},
                'hospital': {'full': 0.8, 'limited': 0.15, 'disabled': 0.05},
                'captured': {'full': 0.35, 'limited': 0.35, 'disabled': 0.3},
            }
            probs = {name: prob_ppm(raw.get(name, defaults[name]), f'wounded.outcomes.{name}')
                     for name in ('field', 'hospital', 'captured')}
            require(probs['hospital']['disabled'] <= probs['field']['disabled']
                    and probs['hospital']['disabled'] + probs['hospital']['limited']
                    <= probs['field']['disabled'] + probs['field']['limited'],
                    'wounded.outcomes: госпиталь должен снижать долю тяжёлых исходов относительно полевого лечения')
            factors = {}
            for name, default in (('limited_assault_factor', 0.6), ('limited_march_factor', 0.5),
                                  ('disabled_work_factor', 0.5)):
                value = raw.get(name, default)
                require(type(value) in (int, float) and 0 <= value <= 1 and round(value, 3) == value,
                        f'wounded.outcomes.{name}: число 0..1 с точностью до тысячных')
                factors[name] = value
            self.outcomes = {'probs': probs, **factors}
            self.rng = Random(sim.scenario['seed'] * 1000003 + 5202)
            self.limited_pool = {}
            self.unit_limited = {}
            self.carry_milli = {}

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

    def on_composition(self, key, form):
        if self.outcomes is None or key not in self.unit_limited:
            return
        row = {kind: min(count, form.troops.get(kind, 0))
               for kind, count in self.unit_limited[key].items() if min(count, form.troops.get(kind, 0)) > 0}
        if row:
            self.unit_limited[key] = row
        else:
            self.unit_limited.pop(key, None)

    def on_split(self, parent, child, moved):
        if self.outcomes is None:
            return
        lim = self.unit_limited.get(parent, {})
        form_people = self.sim.units.forms[parent].troops or {}
        child_lim = {}
        for kind, count in lim.items():
            old_n = form_people.get(kind, 0)
            mv_n = moved.get(kind, 0)
            take = min(mv_n, rounded(count * mv_n, old_n)) if old_n and mv_n else 0
            if take:
                child_lim[kind] = take
                lim[kind] -= take
        lim = {kind: n for kind, n in lim.items() if n > 0}
        if lim:
            self.unit_limited[parent] = lim
        else:
            self.unit_limited.pop(parent, None)
        if child_lim:
            self.unit_limited[child] = child_lim

    def on_merge(self, target, other):
        if self.outcomes is None:
            return
        combined = dict(self.unit_limited.get(target, {}))
        for kind, count in self.unit_limited.pop(other, {}).items():
            combined[kind] = combined.get(kind, 0) + count
        if combined:
            self.unit_limited[target] = combined
        else:
            self.unit_limited.pop(target, None)
        self.carry_milli.pop(other, None)

    def take_limited(self, kind, people):
        if self.outcomes is None or people <= 0:
            return 0
        take = min(people, self.limited_pool.get(kind, 0))
        if take:
            left = self.limited_pool[kind] - take
            if left:
                self.limited_pool[kind] = left
            else:
                del self.limited_pool[kind]
        return take

    def limited_count(self, key):
        return sum(self.unit_limited.get(key, {}).values()) if self.outcomes is not None else 0

    def assault_points(self, key, points, attacking):
        limited = self.limited_count(key)
        if not attacking or not limited or points <= 0:
            return points
        total = sum(self.sim.units.forms[key].troops.values())
        if total <= 0:
            return points
        factor_milli = int(round(self.outcomes['limited_assault_factor'] * 1000))
        weight_milli = (total - limited) * 1000 + limited * factor_milli
        return max(1, rounded(points * weight_milli, 1000 * total))

    def march_step(self, key, speed):
        limited = self.limited_count(key)
        if self.outcomes is None or not limited or speed <= 0:
            return speed
        total = sum(self.sim.units.forms[key].troops.values())
        if total <= 0:
            return speed
        factor_milli = int(round(self.outcomes['limited_march_factor'] * 1000))
        weight_milli = (total - limited) * 1000 + limited * factor_milli
        denom = 1000 * total
        milli = self.carry_milli.get(key, 0) + speed * weight_milli
        step = milli // denom
        self.carry_milli[key] = milli % denom
        return step

    @staticmethod
    def _draw_counts(rng, troops, table):
        result = {kind: {name: 0 for name in OUTCOME_KEYS} for kind in troops}
        for kind in sorted(troops):
            full, limited = table['full'], table['full'] + table['limited']
            row = result[kind]
            for _ in range(troops[kind]):
                value = rng.randrange(1_000_000)
                name = 'full' if value < full else 'limited' if value < limited else 'disabled'
                row[name] += 1
        return {kind: row for kind, row in result.items() if any(row.values())}

    def advance(self, note):
        units = self.sim.units
        groups = {}
        homes_by_group = {}
        homes = unit_homes(self.sim) if self.outcomes is not None else {}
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
                if self.outcomes is not None:
                    hpool = homes_by_group.setdefault((node, owner), {})
                    hnode = homes.get(unit_key, node)
                    wcount = sum(counts.values())
                    hpool[hnode] = hpool.get(hnode, 0) + wcount
        turn = self.sim.turn
        for (node, owner), counts in sorted(groups.items()):
            batch_id = f'{node}|{owner}|{turn}'
            self.batches[batch_id] = {
                'id': batch_id, 'node': node, 'owner': owner, 'troops': dict(sorted(counts.items())),
                'progress': 0, 'ward': False, 'captured_by': None,
            }
            if self.outcomes is not None:
                self.batches[batch_id]['homes'] = dict(sorted(homes_by_group[(node, owner)].items()))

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
            people = batch_size(batch)
            if self.outcomes is not None:
                holder_now = units.node_holder(batch['node'])
                setting = ('hospital' if holder_now == batch['owner'] else 'captured') if batch['ward'] else 'field'
                counts = self._draw_counts(self.rng, troops, self.outcomes['probs'][setting])
                full = {kind: row['full'] for kind, row in counts.items() if row['full']}
                limited = {kind: row['limited'] for kind, row in counts.items() if row['limited']}
                disabled = {kind: row['disabled'] for kind, row in counts.items() if row['disabled']}
                reserves = {}
                extra_disabled = {}

                def to_reserve(kind, count):
                    resource = units.troops.return_to_reserve(self.sim.council, batch['owner'], kind, count)
                    if not resource:
                        return False
                    reserves[resource] = reserves.get(resource, 0) + count
                    return True

                for kind, count in full.items():
                    if not to_reserve(kind, count):
                        extra_disabled[kind] = extra_disabled.get(kind, 0) + count
                for kind, count in limited.items():
                    if to_reserve(kind, count):
                        self.limited_pool[kind] = self.limited_pool.get(kind, 0) + count
                    else:
                        extra_disabled[kind] = extra_disabled.get(kind, 0) + count
                merged_disabled = dict(disabled)
                for kind, count in extra_disabled.items():
                    merged_disabled[kind] = merged_disabled.get(kind, 0) + count
                for kind, count in sorted(merged_disabled.items()):
                    self.sim.disabled_pool.add(batch['owner'], kind, count)
                disabled_total = sum(merged_disabled.values())
                disabled_by_node = distribute(batch['homes'], disabled_total, batch['homes']) if disabled_total else {}
                note('care_outcome', batch['owner'], 'Раненые завершили лечение с разделёнными исходами',
                     batch=batch_id, hospital=batch['node'] if batch['ward'] else None,
                     owner=batch['owner'], setting=setting, troops=troops, homes=dict(batch['homes']),
                     full=full, limited=limited,
                     disabled=merged_disabled, people=people, reserves=reserves,
                     disabled_by_node=disabled_by_node, demobilized=disabled_total)
                continue

            reserves = {}
            for kind, count in sorted(troops.items()):
                resource = units.troops.return_to_reserve(self.sim.council, batch['owner'], kind, count)
                if resource:
                    reserves[resource] = reserves.get(resource, 0) + count
            note('care_healed', batch['owner'], 'Раненые выздоровели и возвращены в резерв',
                 batch=batch_id, hospital=batch['node'] if batch['ward'] else None, owner=batch['owner'],
                 troops=troops, people=people, reserves=reserves,
                 demobilized=people - sum(reserves.values()))

        if self.outcomes is not None:
            note('care_state', 'wounded', 'Состояние полевого ухода за ход', turn=turn,
                 batches={key: self._copy_batch(self.batches[key]) for key in sorted(self.batches)},
                 limited_pool=dict(sorted(self.limited_pool.items())),
                 unit_limited={key: dict(sorted(row.items())) for key, row in sorted(self.unit_limited.items()) if row},
                 carry_milli={key: value for key, value in sorted(self.carry_milli.items()) if value})
        else:
            note('care_state', 'wounded', 'Состояние полевого ухода за ход', turn=turn,
                 batches={key: self._copy_batch(self.batches[key]) for key in sorted(self.batches)})

    @staticmethod
    def _copy_batch(row):
        result = {**row, 'troops': dict(row['troops'])}
        if 'homes' in row:
            result['homes'] = dict(row['homes'])
        return result

    def snapshot(self):
        if self.outcomes is None:
            return {key: self._copy_batch(row) for key, row in sorted(self.batches.items())}
        version, words, gauss = self.rng.getstate()
        return {
            'batches': {key: self._copy_batch(row) for key, row in sorted(self.batches.items())},
            'rng': [version, list(words), gauss],
            'limited_pool': dict(sorted(self.limited_pool.items())),
            'unit_limited': {key: dict(sorted(row.items())) for key, row in sorted(self.unit_limited.items()) if row},
            'carry_milli': {key: value for key, value in sorted(self.carry_milli.items()) if value},
        }

    def totals(self, owner=None):
        people = sum(batch_size(row) for row in self.batches.values()
                     if owner is None or row['owner'] == owner)
        wards = sum(batch_size(row) for row in self.batches.values()
                    if row['ward'] and (owner is None or row['owner'] == owner))
        result = {'people': people, 'in_wards': wards, 'batches': sum(
            1 for row in self.batches.values() if owner is None or row['owner'] == owner)}
        if self.outcomes is not None:
            result['limited'] = sum(count for key, row in self.unit_limited.items()
                                    if (owner is None or key in self.sim.units.forms
                                        and self.sim.units.forms[key].owner == owner)
                                    for count in row.values())
        return result

    def describe_unit(self, key):
        if self.outcomes is None:
            return {}
        return {'limited': self.limited_count(key)}

    def restore(self, state, journal):
        if self.outcomes is None:
            self._restore_legacy(state, journal)
            return
        require(isinstance(state, dict) and set(state) == {
            'batches', 'rng', 'limited_pool', 'unit_limited', 'carry_milli',
        }, 'Некорректное состояние раненых с исходами в сохранении')
        last_batches, last_extra = None, None
        batch_troops, batch_homes = {}, {}
        discharged_ids = set()
        replay_rng = Random(self.sim.scenario['seed'] * 1000003 + 5202)
        limited_pool = {}
        for record in journal:
            rows = [row for row in record['entries'] if row['kind'] == 'care_state']
            require(len(rows) == 1 and rows[0].get('turn') == record['turn'],
                    'Запись состояния раненых должна быть одна за ход')
            candidate = rows[0]['batches']
            self.validate_batches(candidate)
            last_batches = candidate
            last_extra = rows[0]
            for batch_id, batch in candidate.items():
                batch_troops.setdefault(batch_id, dict(batch['troops']))
                batch_homes.setdefault(batch_id, dict(batch.get('homes', {})))
                require(batch_troops[batch_id] == batch['troops'],
                        'Состав партии раненых изменился в журнале')
            for entry in record['entries']:
                if entry['kind'] == 'care_outcome':
                    batch_id = entry.get('batch')
                    if batch_id not in batch_troops and isinstance(entry.get('troops'), dict):
                        batch_troops[batch_id] = dict(entry['troops'])
                        batch_homes[batch_id] = dict(entry.get('homes') or {})
                    troops = batch_troops.get(batch_id)
                    require(isinstance(troops, dict) and batch_id not in discharged_ids
                            and isinstance(entry.get('homes'), dict)
                            and entry['homes'] == batch_homes.get(batch_id)
                            and sum(entry['homes'].values()) == sum(troops.values())
                            and self.sim.units.troops.valid_counts(troops)
                            and entry.get('troops') == troops and integer(entry.get('people'))
                            and entry['people'] == sum(troops.values())
                            and isinstance(entry.get('setting'), str)
                            and entry['setting'] in ('field', 'hospital', 'captured'),
                            'Исход раненых не соответствует партии')
                    for name in OUTCOME_KEYS:
                        row = entry.get(name)
                        require(isinstance(row, dict) and all(k in troops and integer(n, 1)
                                                             for k, n in row.items()),
                                'Некорректные исходы лечения')
                    for kind, total in troops.items():
                        require(entry['full'].get(kind, 0) + entry['limited'].get(kind, 0)
                                + entry['disabled'].get(kind, 0) == total,
                                'Исходы лечения не сохраняют число людей в типе войск')
                    expected_draw = self._draw_counts(replay_rng, troops,
                                                      self.outcomes['probs'][entry['setting']])
                    actual_draw = {kind: {name: entry[name].get(kind, 0) for name in OUTCOME_KEYS}
                                   for kind in troops if any(entry[name].get(kind, 0) for name in OUTCOME_KEYS)}
                    expected_clean = {kind: row for kind, row in expected_draw.items()}
                    require(actual_draw == expected_clean, 'Результат лечения расходится с вероятностями и seed')
                    for kind, count in entry['limited'].items():
                        limited_pool[kind] = limited_pool.get(kind, 0) + count
                    disabled_total = sum(entry['disabled'].values())
                    require(entry.get('disabled_by_node', {}) == (
                        distribute(batch_homes[batch_id], disabled_total, batch_homes[batch_id])
                        if disabled_total else {}), 'Инвалидность по родным узлам не сходится')
                    discharged_ids.add(batch_id)
                elif entry['kind'] == 'unit_reinforced':
                    kind, people = entry.get('troop'), entry.get('people')
                    take = min(people, limited_pool.get(kind, 0))
                    require(entry.get('limited', 0) == take, 'Выдача ограниченно годных при наборе не сходится')
                    if take:
                        limited_pool[kind] -= take
                        if not limited_pool[kind]:
                            del limited_pool[kind]
        version, words, gauss = replay_rng.getstate()
        expected_rng = [version, list(words), gauss]
        forms = self.sim.units.forms
        for unit_key, row in state['unit_limited'].items():
            require(unit_key in forms and isinstance(row, dict)
                    and all(kind in forms[unit_key].troops and integer(n, 1)
                            and n <= forms[unit_key].troops[kind] for kind, n in row.items()),
                    'Ограниченно годные в строю превышают состав формирования')
        require(last_batches is not None or (not state['batches'] and not state['carry_milli']
                                            and not state['unit_limited'] and not state['limited_pool']),
                'Раненые есть без записи care_state')
        require((last_batches or {}) == state['batches']
                and (last_extra['limited_pool'] if last_extra else {}) == state['limited_pool']
                and (last_extra['unit_limited'] if last_extra else {}) == state['unit_limited']
                and (last_extra['carry_milli'] if last_extra else {}) == state['carry_milli']
                and state['limited_pool'] == limited_pool
                and state['rng'] == expected_rng,
                'Сохранённые раненые или исходы расходятся с журналом')
        self.batches = {key: self._copy_batch(row) for key, row in state['batches'].items()}
        self.rng.setstate((state['rng'][0], tuple(state['rng'][1]), state['rng'][2]))
        self.limited_pool = dict(state['limited_pool'])
        self.unit_limited = {key: dict(row) for key, row in state['unit_limited'].items()}
        self.carry_milli = dict(state['carry_milli'])

    def _restore_legacy(self, state, journal):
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
                    if batch_id not in batch_troops and isinstance(entry.get('troops'), dict):
                        batch_troops[batch_id] = dict(entry['troops'])
                    require(batch_id in batch_troops and batch_id not in healed_ids
                            and self.sim.units.troops.valid_counts(batch_troops[batch_id])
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
        fields = OUTCOME_BATCH_FIELDS if self.outcomes is not None else BATCH_FIELDS
        for key, row in candidate.items():
            require(isinstance(row, dict) and set(row) == fields and row['id'] == key
                    and isinstance(row['node'], str) and row['node'] in self.sim.nodes
                    and isinstance(row['owner'], str) and self.sim.units.troops.valid_counts(row['troops'])
                    and integer(row['progress']) and type(row['ward']) is bool
                    and (row['captured_by'] is None or isinstance(row['captured_by'], str))
                    and (not row['ward'] or row['node'] in self.hospitals),
                    f'{key}: некорректная запись раненых')
            if self.outcomes is not None:
                require(isinstance(row['homes'], dict) and row['homes']
                        and all(isinstance(n, str) and integer(v, 1) for n, v in row['homes'].items())
                        and sum(row['homes'].values()) == batch_size(row),
                        f'{key}: некорректное распределение раненых по родным узлам')


OUTCOME_BATCH_FIELDS = BATCH_FIELDS | {'homes'}
