"""Тайные операции акторов: внедрение агентов, диверсии и дезинформация через универсальные правила."""

import random

from world_simulation.core.graph import distance_graph, shortest_distances
from world_simulation.core.model import integer, require


OP_KINDS = frozenset({'move_agent', 'spy', 'sabotage', 'disinform'})
TARGET_KINDS = frozenset({'store', 'edge', 'source', 'production'})


class Covert:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'agents', 'operations', 'report_delay'}
                and isinstance(data.get('agents'), dict) and data['agents']
                and isinstance(data.get('operations'), dict) and data['operations'],
                'covert: требуются непустые agents и operations')
        require(sim.council is not None, 'covert требует акторов council')
        self.report_delay = data.get('report_delay', 1)
        has_spy = any(isinstance(r, dict) and r.get('kind') == 'spy' for r in data['operations'].values())
        require(integer(self.report_delay) and (not has_spy or sim.recon is not None),
                'covert: операции spy требуют раздела reconnaissance и целый report_delay')
        actors = set(sim.council.resources)
        self.agent_defs = {}
        self.agents_state = {}
        for aid, row in data['agents'].items():
            require(isinstance(aid, str) and aid and isinstance(row, dict)
                    and set(row) <= {'owner', 'node', 'skill'} and {'owner', 'node', 'skill'} <= row.keys()
                    and row['owner'] in actors and row['node'] in sim.nodes
                    and integer(row['skill']) and row['skill'] <= 100,
                    f'{aid}: некорректный агент covert')
            self.agent_defs[aid] = dict(row)
            self.agents_state[aid] = {'node': row['node'], 'ready_turn': 1}
        self.operations = {}
        for key, row in data['operations'].items():
            require(isinstance(key, str) and key and isinstance(row, dict)
                    and set(row) <= {'agent', 'kind', 'target_kind', 'target', 'amount', 'duration',
                                     'recipient', 'fake_side', 'headcount', 'count', 'reliability',
                                     'report_kind', 'range', 'chance', 'cooldown', 'cost'},
                    f'{key}: неизвестные поля операции covert')
            kind = row.get('kind')
            agent = row.get('agent')
            require(kind in OP_KINDS and agent in self.agent_defs
                    and integer(row.get('cooldown', 1), 1)
                    and isinstance(row.get('cost', {}), dict)
                    and all(isinstance(r, str) and r and integer(v, 1) for r, v in row.get('cost', {}).items()),
                    f'{key}: неверный вид операции, агент, cooldown или cost')
            for field in ('amount', 'duration', 'headcount', 'count', 'range'):
                if field in row:
                    require(integer(row[field], 1), f'{key}: {field} должен быть целым >= 1')
            if 'chance' in row:
                require(integer(row['chance']) and row['chance'] <= 100, f'{key}: chance в пределах 0..100')
            if kind in ('move_agent', 'spy'):
                pass
            elif kind == 'sabotage':
                require(row.get('target_kind') in TARGET_KINDS, f'{key}: неверный target_kind диверсии')
                tk = row['target_kind']
                fixed = row.get('target')
                require('target' not in row or self._target_known(tk, fixed), f'{key}: неизвестная цель диверсии')
                if tk in ('store', 'source'):
                    require(integer(row.get('amount'), 1), f'{key}: для диверсии товара/источника нужен amount >= 1')
                if tk in ('edge', 'production'):
                    require(integer(row.get('duration'), 1), f'{key}: для блокады/остановки нужен duration >= 1')
            elif kind == 'disinform':
                recipient = row.get('recipient')
                fake_side = row.get('fake_side')
                aowner = self.agent_defs[agent]['owner']
                require(recipient in actors and fake_side in actors and recipient != fake_side
                        and recipient != aowner and integer(row.get('headcount'), 1)
                        and integer(row.get('count', 1), 1)
                        and integer(row.get('reliability', 80)) and row.get('reliability', 80) <= 100
                        and (row.get('report_kind', 'patrol') in ('patrol', 'post', 'battle')),
                        f'{key}: некорректные параметры дезинформации')
            if row.get('cost'):
                aowner = self.agent_defs[agent]['owner']
                pool = sim.council.resources[aowner]
                require(all(r in pool for r in row['cost']), f'{key}: ресурс стоимости отсутствует у владельца агента')
            self.operations[key] = dict(row)
        for actor, actions in sim.council.actions.items():
            for action in actions:
                if action.kind != 'covert':
                    continue
                op = self.operations.get(action.resource)
                require(op is not None and self.agent_defs[op['agent']]['owner'] == actor
                        and action.cost == op.get('cost', {}),
                        f'{action.id}: действие covert не совпадает с владельцем агента или стоимостью')
        if sim.recon is not None and 'agent' not in sim.recon.delays:
            sim.recon.register_kind('agent', self.report_delay, 95)
        self.closures = {}
        self.blocked_sites = {}
        self.graph = distance_graph(((edge.nodes, 1) for edge in sim.edges.values()))

    def _target_known(self, target_kind, target):
        sim = self.sim
        if not isinstance(target, str):
            return False
        if target_kind == 'store':
            return target in sim.stores
        if target_kind == 'edge':
            return target in sim.edges
        if target_kind == 'source':
            return sim.resources is not None and target in sim.resources.sources
        if target_kind == 'production':
            return target in sim.production.sites
        return False

    def unavailable(self, actor, action):
        if action.kind != 'covert':
            return None
        reason = self._check(actor, action.resource, action.target, action.cost)
        return reason

    def _check(self, actor, op_key, target, cost):
        op = self.operations.get(op_key)
        if op is None:
            return 'Неизвестная тайная операция'
        agent_id = op['agent']
        adef = self.agent_defs[agent_id]
        if adef['owner'] != actor:
            return 'Агент принадлежит другой стороне'
        state = self.agents_state[agent_id]
        if self.sim.turn < state['ready_turn']:
            return 'Агент ещё не завершил предыдущую задачу'
        if dict(cost) != dict(op.get('cost', {})):
            return 'Стоимость действия не совпадает с описанием операции'
        kind = op['kind']
        if kind == 'move_agent':
            if target not in self.sim.nodes or target == state['node'] or self.sim.scales.is_tactical(target):
                return 'Недопустимый узел перемещения агента'
            rng_limit = op.get('range', 2)
            hops = shortest_distances(self.graph, state['node']).get(target)
            if hops is None or hops > rng_limit:
                return 'Узел назначения агента вне досягаемости'
        elif kind == 'spy':
            if target != state['node'] or target not in self.sim.nodes:
                return 'Агент должен находиться в узле сбора сведений'
            if self.sim.recon is None:
                return 'Разведывательный реестр не включён'
        elif kind == 'sabotage':
            real_target = op.get('target', target)
            if op.get('target') is not None and target is not None and target != op['target']:
                return 'Цель диверсии не совпадает с операцией'
            if not self._target_known(op['target_kind'], real_target):
                return 'Неизвестная цель диверсии'
            if state['node'] not in self._target_area(op['target_kind'], real_target):
                return 'Агент слишком далеко от цели диверсии для установки'
        elif kind == 'disinform':
            if target not in self.sim.nodes or self.sim.recon is None:
                return 'Неизвестный узел для дезинформации'
        return None

    def _target_node(self, target_kind, target):
        sim = self.sim
        if target_kind in ('store', 'production'):
            return sim.stores[target].node
        if target_kind == 'source':
            return sim.resources.sources[target].node
        return None

    def _target_area(self, target_kind, target):
        if target_kind == 'edge':
            area = set()
            for node in self.sim.edges[target].nodes:
                area.update(self._adjacent_inclusive(node))
            return area
        tnode = self._target_node(target_kind, target)
        return self._adjacent_inclusive(tnode) if tnode else set()

    def _adjacent_inclusive(self, node):
        return {node, *self.graph.get(node, {})}

    def advance_turn(self, turn, note):
        effects = getattr(self.sim, 'effects', None)
        for edge, until in sorted(list(self.closures.items())):
            if until < turn:
                del self.closures[edge]
                if effects is None or edge not in effects.effect_closures:
                    self.sim.closed.discard(edge)
                note('covert_expired', edge, 'Истёк срок саботажного закрытия пути', target_kind='edge', target=edge, until=until)
        for site, until in sorted(list(self.blocked_sites.items())):
            if until < turn:
                del self.blocked_sites[site]
                note('covert_expired', site, 'Возобновлено производство после саботажа',
                     target_kind='production', target=site, until=until)

    def production_blocked(self, store_key):
        return store_key in self.blocked_sites

    def apply_action(self, actor, action):
        reason = self._check(actor, action.resource, action.target, action.cost)
        if reason is not None:
            self.sim.note('covert_blocked', action.resource, reason, operation=action.resource,
                          actor=actor, target=action.target)
            return False
        op = self.operations[action.resource]
        agent_id = op['agent']
        turn = self.sim.turn
        if op['kind'] == 'sabotage':
            chance = op.get('chance', 75)
            rng = random.Random(f'{self.sim.scenario.get("seed", 0)}|covert|{turn}|{action.resource}|{action.target}')
            roll = rng.randint(1, 100)
            if roll > chance:
                self.sim.note('covert_failed', action.resource, 'Тайная операция сорвалась при проверке',
                              operation=action.resource, actor=actor, agent=agent_id,
                              roll=roll, chance=chance)
                return False

        results = []
        kind = op['kind']
        state = self.agents_state[agent_id]
        if kind == 'move_agent':
            old = state['node']
            state['node'] = action.target
            results.append({'kind': 'move_agent', 'agent': agent_id, 'from': old, 'to': action.target})
        elif kind == 'spy':
            units_map = self.sim.recon._units_at(action.target, actor)
            self.sim.recon.add_external_report(actor, action.target, units_map, 100,
                                               f'agent:{agent_id}', kind='agent')
            results.append({'kind': 'spy', 'agent': agent_id, 'node': action.target,
                            'spotted': len(units_map)})
        elif kind == 'sabotage':
            tk = op['target_kind']
            real_target = op.get('target', action.target)
            if tk == 'store':
                lost = self.sim.inventory.lose_inventory(real_target, op['amount'])
                results.append({'kind': 'sabotage_store', 'target': real_target,
                                'amount': op['amount'], 'lost': lost})
            elif tk == 'source':
                drained = self.sim.resources.spend_source(real_target, op['amount'])
                self.sim.note(self.sim.resources.spend_event, actor, self.sim.resources.spend_text,
                              source=real_target, amount=drained)
                results.append({'kind': 'sabotage_source', 'target': real_target, 'drained': drained})
            elif tk == 'edge':
                until = turn + op['duration'] - 1
                self.sim.closed.add(real_target)
                self.closures[real_target] = max(self.closures.get(real_target, 0), until)
                results.append({'kind': 'sabotage_edge', 'target': real_target,
                                'until': self.closures[real_target]})
            elif tk == 'production':
                until = turn + op['duration'] - 1
                self.blocked_sites[real_target] = max(self.blocked_sites.get(real_target, 0), until)
                results.append({'kind': 'sabotage_production', 'target': real_target,
                                'until': self.blocked_sites[real_target]})
            infra = getattr(self.sim, 'infrastructure', None)
            if infra is not None:
                infra.damage_target(real_target, self.sim.note, 'sabotage')
                if tk in ('store', 'production'):
                    infra.damage_target(self.sim.stores[real_target].node, self.sim.note, 'sabotage')
        elif kind == 'disinform':
            recipient = op['recipient']
            fake_owner = op['fake_side']
            count = op.get('count', 1)
            per_unit = op['headcount']
            fake_units = {
                f'contact-{action.resource}-{turn}-{i}': {
                    'owner': fake_owner, 'headcount': per_unit,
                }
                for i in range(count)
            }
            report_kind = op.get('report_kind', 'patrol')
            self.sim.recon.add_external_report(
                recipient, action.target, fake_units, op.get('reliability', 80),
                f'{report_kind}:observation', kind=report_kind)
            self.sim.note('covert_disinfo', actor, 'Подброшено ложное наблюдение в канал противника',
                          operation=action.resource, agent=agent_id, recipient=recipient,
                          node=action.target, fake_side=fake_owner, fake_units=len(fake_units))
            results.append({'kind': 'disinform', 'recipient': recipient, 'node': action.target,
                            'count': len(fake_units)})

        ready_turn = turn + op.get('cooldown', 1)
        state['ready_turn'] = ready_turn
        self.sim.note('covert_applied', action.resource, 'Тайная операция выполнена', operation=action.resource,
                      actor=actor, agent=agent_id, turn=turn, ready_turn=ready_turn, results=results)
        return True

    def visible(self, actor):
        result = {}
        for aid, adef in self.agent_defs.items():
            if adef['owner'] != actor:
                continue
            result[aid] = {'node': self.agents_state[aid]['node'],
                           'ready_turn': self.agents_state[aid]['ready_turn']}
        return result

    def snapshot(self):
        return {
            'agents': {aid: dict(row) for aid, row in sorted(self.agents_state.items())},
            'closures': dict(sorted(self.closures.items())),
            'blocked_sites': dict(sorted(self.blocked_sites.items())),
        }

    def restore(self, state, journal, planning=()):
        require(isinstance(state, dict) and set(state) == {'agents', 'closures', 'blocked_sites'},
                'Некорректное состояние тайных операций в сохранении')
        agents = {aid: {'node': row['node'], 'ready_turn': 1} for aid, row in self.agent_defs.items()}
        closures, blocked = {}, {}
        records = list(journal) + ([{'turn': self.sim.turn, 'entries': planning}] if planning else [])
        for record in records:
            turn = record['turn']
            for entry in record['entries']:
                if entry['kind'] == 'covert_applied':
                    op = self.operations.get(entry.get('operation'))
                    aid = entry.get('agent')
                    require(op is not None and aid in self.agent_defs and entry.get('turn') == turn
                            and entry.get('actor') == self.agent_defs[aid]['owner']
                            and integer(entry.get('ready_turn'), turn + 1),
                            'Некорректная запись тайной операции в журнале')
                    agents[aid]['ready_turn'] = entry['ready_turn']
                    for res in entry.get('results', []):
                        rkind = res.get('kind')
                        if rkind == 'move_agent':
                            agents[aid]['node'] = res['to']
                        elif rkind == 'sabotage_edge':
                            closures[res['target']] = max(closures.get(res['target'], 0), res['until'])
                        elif rkind == 'sabotage_production':
                            blocked[res['target']] = max(blocked.get(res['target'], 0), res['until'])
                elif entry['kind'] == 'covert_expired':
                    if entry.get('target_kind') == 'edge':
                        closures.pop(entry.get('target'), None)
                    elif entry.get('target_kind') == 'production':
                        blocked.pop(entry.get('target'), None)
        expected = {'agents': agents, 'closures': closures, 'blocked_sites': blocked}
        require(state == expected, 'Сохранённое состояние тайных операций расходится с журналом')
        self.agents_state = agents
        self.closures = closures
        self.blocked_sites = blocked
