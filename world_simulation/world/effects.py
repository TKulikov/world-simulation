"""Декларативные сценарные эффекты из универсальных примитивов изменения мира."""

from dataclasses import dataclass, replace

from world_simulation.core.model import combat_points, combat_value, integer, require


OPS = frozenset({'actor_resource', 'store_loss', 'unit_readiness', 'unit_relocate', 'close_edge', 'open_edge'})
TARGET_KINDS = frozenset({'node', 'unit', 'actor', 'edge'})


@dataclass(frozen=True)
class EffectEvent:
    turn: int
    effect: str
    actor: str
    target: str | None = None

    def record(self):
        return effect_event_record(self)


def effect_event_record(event: EffectEvent) -> dict:
    row = {'turn': event.turn, 'effect': event.effect, 'actor': event.actor}
    if event.target is not None:
        row['target'] = event.target
    return row


class Effects:
    def __init__(self, sim, scenario):
        self.sim = sim
        data = scenario.get('effects', {})
        require(isinstance(data, dict) and data, 'effects: ожидается непустой объект эффектов')
        self.defs = {}
        for key, row in data.items():
            self._validate_def(key, row)
            self.defs[key] = row
        self.events = []
        for row in scenario.get('effect_events', []):
            require(isinstance(row, dict) and {'turn', 'effect', 'actor'} <= set(row) <= EffectEvent.__dataclass_fields__.keys(),
                    'effect_events: некорректные поля события эффекта')
            self.events.append(EffectEvent(**row))
        self.validate_events(self.events)
        if sim.council is not None:
            for actor, actions in sim.council.actions.items():
                for action in actions:
                    if action.kind != 'effect':
                        continue
                    row = self.defs.get(action.resource)
                    require(row is not None and ('actors' not in row or actor in row['actors'])
                            and action.cost == row.get('cost', {})
                            and action.mana == row.get('source_cost', {}),
                            f'{action.id}: действие эффекта не совпадает с описанием эффекта')
        self.last_used: dict[str, int] = {}
        self.effect_closures: dict[str, int] = {}

    def _validate_def(self, key, row):
        allowed = {'actors', 'target', 'target_in', 'hostile_only', 'cost', 'source_cost', 'cooldown',
                   'per_actor', 'primitives', 'label'}
        require(isinstance(key, str) and key and isinstance(row, dict)
                and 'primitives' in row and set(row) <= allowed, f'{key}: неверные поля эффекта')
        sim = self.sim
        require(('actors' not in row or isinstance(row['actors'], list) and row['actors']
                 and all(isinstance(a, str) for a in row['actors'])), f'{key}: неверный список actors')
        require((row.get('target') is None or row['target'] in TARGET_KINDS), f'{key}: неизвестный тип цели target')
        require(('target_in' not in row or isinstance(row['target_in'], list) and row['target_in']
                 and all(isinstance(t, str) for t in row['target_in'])), f'{key}: неверный target_in')
        require(type(row.get('hostile_only', False)) is bool and type(row.get('per_actor', True)) is bool,
                f'{key}: флаги должны быть bool')
        require(integer(row.get('cooldown', 0)), f'{key}: cooldown должен быть целым >= 0')
        cost, source_cost = row.get('cost', {}), row.get('source_cost', {})
        require(isinstance(cost, dict) and all(isinstance(r, str) and r and integer(v, 1) for r, v in cost.items())
                and (not cost or sim.council is not None), f'{key}: неверный cost или нет акторов council')
        require(isinstance(source_cost, dict) and all(isinstance(s, str) and s and integer(v, 1)
                                                     for s, v in source_cost.items()),
                f'{key}: неверный source_cost')
        if source_cost:
            require(sim.resources is not None and set(source_cost) <= set(sim.resources.sources),
                    f'{key}: source_cost ссылается на неизвестный источник')
        people_resources = set(sim.mobilization.kinds_by_resource) if sim.mobilization is not None else set()
        require(not (set(cost) & people_resources), f'{key}: ресурс набора нельзя тратить как абстрактный запас')
        require(isinstance(row['primitives'], list) and row['primitives'], f'{key}: пустой список примитивов')
        for prim in row['primitives']:
            self._validate_prim(key, prim)

    def _validate_prim(self, effect_key, prim):
        require(isinstance(prim, dict) and 'op' in prim and prim['op'] in OPS, f'{effect_key}: неизвестная операция эффекта')
        op = prim['op']
        sim = self.sim
        if op == 'actor_resource':
            people_resources = set(sim.mobilization.kinds_by_resource) if sim.mobilization is not None else set()
            require(set(prim) <= {'op', 'resource', 'delta', 'who'} and 'resource' in prim and 'delta' in prim
                    and isinstance(prim['resource'], str) and prim['resource'] and type(prim['delta']) is int
                    and prim['delta'] != 0 and prim['resource'] not in people_resources
                    and prim.get('who', 'caster') in ('caster', 'target')
                    and sim.council is not None, f'{effect_key}: неверный примитив actor_resource')
        elif op == 'store_loss':
            require(set(prim) <= {'op', 'store', 'amount'} and 'store' in prim and 'amount' in prim
                    and prim['store'] in sim.stores and integer(prim['amount'], 1),
                    f'{effect_key}: неверный примитив store_loss')
        elif op == 'unit_readiness':
            delta = prim.get('delta')
            require(set(prim) <= {'op', 'delta', 'unit'} and type(delta) in (int, float)
                    and delta != 0 and abs(round(delta * 10) - delta * 10) < 1e-6
                    and ('unit' not in prim or isinstance(prim['unit'], str)) and sim.units is not None,
                    f'{effect_key}: неверный примитив unit_readiness')
        elif op == 'unit_relocate':
            require(set(prim) <= {'op', 'to', 'unit'} and 'to' in prim and prim['to'] in sim.nodes
                    and ('unit' not in prim or isinstance(prim['unit'], str)) and sim.units is not None,
                    f'{effect_key}: неверный примитив unit_relocate')
        elif op == 'close_edge':
            require(set(prim) <= {'op', 'edge', 'duration'} and prim.get('edge') in sim.edges
                    and integer(prim.get('duration'), 1), f'{effect_key}: неверный примитив close_edge')
        elif op == 'open_edge':
            require(set(prim) <= {'op', 'edge'} and prim.get('edge') in sim.edges,
                    f'{effect_key}: неверный примитив open_edge')

    def validate_events(self, events):
        seen = set()
        valid_actors = (set(self.sim.council.resources) if self.sim.council is not None else set(self.sim.wallets))
        for event in events:
            identity = (event.turn, event.effect, event.actor, event.target)
            require(integer(event.turn, 1) and event.effect in self.defs and event.actor in valid_actors
                    and (event.target is None or isinstance(event.target, str)) and identity not in seen,
                    'effect_events: некорректное или повторное событие эффекта')
            seen.add(identity)

    def _cd_key(self, actor, effect_id, row):
        return f'{actor}/{effect_id}' if row.get('per_actor', True) else effect_id

    def unavailable(self, actor, action):
        if action.kind != 'effect':
            return None
        reason = self._plan(actor, action.resource, action.target, self.sim.turn, action=action)
        return reason[0] if reason is not None and reason[0] is not None else None

    def _target_side(self, kind, target):
        units = self.sim.units
        if kind == 'actor':
            return target
        if kind == 'unit':
            return self.sim.units.forms[target].owner
        if kind == 'node' and units is not None:
            return units.node_holder(target)
        return None

    def _plan(self, actor, effect_id, target, turn, action=None):
        """Возвращает (None, подготовленные_данные) или (причина_отказа, None) без изменения мира."""
        row = self.defs.get(effect_id)
        if row is None:
            return 'Неизвестный сценарный эффект', None
        know = getattr(self.sim, 'knowledge', None)
        if know is not None and not know.effect_unlocked(actor, effect_id):
            return 'Эффект ещё не открыт развитием возможностей', None
        valid_actors = (set(self.sim.council.resources) if self.sim.council is not None else set(self.sim.wallets))
        if actor not in valid_actors or ('actors' in row and actor not in row['actors']):
            return 'Актор не имеет полномочий на этот эффект', None
        kind = row.get('target')
        if kind == 'node' and target not in self.sim.nodes or kind == 'actor' and (
                self.sim.council is None or target not in self.sim.council.resources) or (
                kind == 'edge' and target not in self.sim.edges) or (
                kind == 'unit' and (self.sim.units is None or target not in self.sim.units.units)) or (
                kind is None and target is not None):
            return 'Недопустимая цель эффекта', None
        if 'target_in' in row and target not in row['target_in']:
            return 'Цель не входит в допустимый список эффекта', None
        if row.get('hostile_only'):
            side = self._target_side(kind, target)
            wars = self.sim.wars
            if side is None or not (wars.hostile(actor, side) if wars.enabled else side != actor):
                return 'Цель не является противником исполнителя', None
        ckey = self._cd_key(actor, effect_id, row)
        last = self.last_used.get(ckey)
        if last is not None and turn - last < row.get('cooldown', 0):
            return 'Эффект ещё не перезарядился', None

        cost, source_cost = row.get('cost', {}), row.get('source_cost', {})
        if action is not None:
            if action.resource != effect_id or action.cost != cost or action.mana != source_cost:
                return 'Стоимость действия не совпадает со стоимостью эффекта', None
        else:
            if cost:
                council = self.sim.council
                pool = council.resources.get(actor, {})
                for resource, amount in cost.items():
                    if resource not in pool or pool[resource] - council.retained.get(actor, {}).get(resource, 0) < amount:
                        return f'Недостаточно ресурса {resource} для эффекта', None
            if source_cost:
                if self.sim.resources is None:
                    return 'Нет источников ресурсов для эффекта', None
                available = self.sim.resources.accessible_sources(actor)
                for source, amount in source_cost.items():
                    if available.get(source, 0) < amount:
                        return f'Недостаточно ресурса источника {source} для эффекта', None

        pool_deltas = {}
        for prim in row['primitives']:
            op = prim['op']
            if op == 'actor_resource':
                recipient = actor if prim.get('who', 'caster') == 'caster' else target
                council = self.sim.council
                if council is None or recipient not in council.resources or prim['resource'] not in council.resources[recipient]:
                    return 'Эффект ссылается на неизвестный ресурс актора', None
                pool_key = (recipient, prim['resource'])
                total = pool_deltas.get(pool_key, 0) + prim['delta']
                if council.resources[recipient][prim['resource']] + total < 0:
                    return f'Недостаточно ресурса {prim["resource"]} у цели эффекта', None
                pool_deltas[pool_key] = total
            elif op in ('unit_readiness', 'unit_relocate'):
                unit_key = prim.get('unit', target if kind == 'unit' else None)
                if unit_key is None or self.sim.units is None or unit_key not in self.sim.units.units:
                    return 'Не найден отряд-цель эффекта', None
                form = self.sim.units.forms[unit_key]
                if op == 'unit_relocate':
                    if (form.node == prim['to'] or self.sim.scales.is_tactical(form.node)
                            or self.sim.scales.is_tactical(prim['to'])):
                        return 'Перемещение отряда в этот узел сейчас недоступно', None
        return None, (cost, source_cost, pool_deltas)

    def _apply(self, actor, effect_id, target, turn, prepared, action_mode, note):
        cost, source_cost, pool_deltas = prepared
        row = self.defs[effect_id]
        council = self.sim.council
        sim = self.sim
        if not action_mode:
            for resource, amount in cost.items():
                pool = council.resources[actor]
                pool[resource] -= amount
                council.net_production[resource] = council.net_production.get(resource, 0) - amount
            for source, amount in source_cost.items():
                sim.resources.spend_source(source, amount)
                note(sim.resources.spend_event, actor, sim.resources.spend_text, source=source, amount=amount)

        applied = []
        for prim in row['primitives']:
            op = prim['op']
            if op == 'actor_resource':
                recipient = actor if prim.get('who', 'caster') == 'caster' else target
                pool = council.resources[recipient]
                pool[prim['resource']] += prim['delta']
                council.net_production[prim['resource']] = council.net_production.get(prim['resource'], 0) + prim['delta']
                applied.append({'op': op, 'actor': recipient, 'resource': prim['resource'], 'delta': prim['delta']})
            elif op == 'store_loss':
                lost = sim.inventory.lose_inventory(prim['store'], prim['amount'])
                applied.append({'op': op, 'store': prim['store'], 'amount': prim['amount'], 'lost': lost})
            elif op == 'unit_readiness':
                unit_key = prim.get('unit', target if row.get('target') == 'unit' else None)
                unit = sim.units.units[unit_key]
                form = sim.units.forms[unit_key]
                before = unit.readiness
                points = max(0, min(combat_points(form.combat),
                                    combat_points(before) + int(round(prim['delta'] * 10))))
                unit.readiness = combat_value(points)
                applied.append({'op': op, 'unit': unit_key, 'before': before, 'readiness': unit.readiness})
            elif op == 'unit_relocate':
                unit_key = prim.get('unit', target if row.get('target') == 'unit' else None)
                units = sim.units
                form = units.forms[unit_key]
                old_node = form.node
                unit = units.units[unit_key]
                units.stop(unit)
                units.marches.pop(unit_key, None)
                units.battles.cancel(unit_key)
                units.sieges.cancel(unit_key, note)
                units.contacts.vacate(unit_key, note)
                if units.field_battle is not None:
                    units.field_battle.clear_defend(unit_key)
                units.forms[unit_key] = replace(form, node=prim['to'])
                note('unit_move', unit_key, 'Формирование перемещено эффектом', node=prim['to'], reason='effect')
                applied.append({'op': op, 'unit': unit_key, 'from': old_node, 'to': prim['to']})
            elif op == 'close_edge':
                edge = prim['edge']
                until = turn + prim['duration'] - 1
                sim.closed.add(edge)
                self.effect_closures[edge] = max(self.effect_closures.get(edge, 0), until)
                applied.append({'op': op, 'edge': edge, 'until': self.effect_closures[edge]})
            elif op == 'open_edge':
                edge = prim['edge']
                sim.closed.discard(edge)
                self.effect_closures.pop(edge, None)
                applied.append({'op': op, 'edge': edge})

        ckey = self._cd_key(actor, effect_id, row)
        self.last_used[ckey] = turn
        note('effect_applied', effect_id, 'Применён сценарный эффект', effect=effect_id, actor=actor,
             target=target, turn=turn, cooldown_key=ckey, primitives=applied)

    def apply_action(self, actor, action):
        planned = self._plan(actor, action.resource, action.target, self.sim.turn, action=action)
        if planned[0] is not None:
            self.sim.note('effect_blocked', action.resource, planned[0], effect=action.resource,
                          actor=actor, target=action.target)
            return False
        self._apply(actor, action.resource, action.target, self.sim.turn, planned[1], True, self.sim.note)
        return True

    def apply_scheduled(self, event, turn, note):
        planned = self._plan(event.actor, event.effect, event.target, turn, action=None)
        if planned[0] is not None:
            note('effect_blocked', event.effect, planned[0], effect=event.effect,
                 actor=event.actor, target=event.target)
            return False
        self._apply(event.actor, event.effect, event.target, turn, planned[1], False, note)
        return True

    def advance_turn(self, turn, note):
        for edge, until in sorted(self.effect_closures.items()):
            if until < turn:
                self.effect_closures.pop(edge)
                self.sim.closed.discard(edge)
                note('effect_expired', edge, 'Истёк срок эффекта на пути', edge=edge, until=until)
        for event in self.events:
            if event.turn == turn:
                self.apply_scheduled(event, turn, note)

    def visible(self, actor):
        result = {}
        for key, row in sorted(self.defs.items()):
            if 'actors' in row and actor not in row['actors']:
                continue
            last = self.last_used.get(self._cd_key(actor, key, row))
            cooldown = row.get('cooldown', 0)
            remaining = max(0, cooldown - (self.sim.turn - last)) if last is not None else 0
            result[key] = {'target': row.get('target'), 'cooldown_remaining': remaining}
        return result

    def snapshot(self):
        return {'last_used': dict(sorted(self.last_used.items())),
                'effect_closures': dict(sorted(self.effect_closures.items()))}

    def restore(self, state, journal, planning=()):
        require(isinstance(state, dict) and set(state) == {'last_used', 'effect_closures'},
                'Некорректное состояние эффектов в сохранении')
        last_used, closures = {}, {}
        records = list(journal) + ([{'turn': self.sim.turn, 'entries': planning}] if planning else [])
        for record in records:
            turn = record['turn']
            for event in record['entries']:
                if event['kind'] == 'effect_applied':
                    ckey = event.get('cooldown_key')
                    require(isinstance(ckey, str) and event.get('turn') == turn
                            and event.get('effect') in self.defs
                            and isinstance(event.get('primitives'), list),
                            'Некорректная запись применения эффекта в журнале')
                    last_used[ckey] = turn
                    for prim in event['primitives']:
                        if prim.get('op') == 'close_edge':
                            edge = prim.get('edge')
                            require(edge in self.sim.edges and integer(prim.get('until'), 1),
                                    'Некорректное закрытие ребра эффектом в журнале')
                            closures[edge] = max(closures.get(edge, 0), prim['until'])
                        elif prim.get('op') == 'open_edge':
                            closures.pop(prim.get('edge'), None)
                elif event['kind'] == 'effect_expired':
                    closures.pop(event.get('edge'), None)
        require(state == {'last_used': last_used, 'effect_closures': closures}
                and set(closures) <= self.sim.closed,
                'Сохранённое состояние эффектов расходится с журналом')
        self.last_used, self.effect_closures = last_used, closures
