"""Согласованные приказы нескольких отрядов с общим сроком, резервом и отменой."""

from copy import deepcopy
from dataclasses import asdict, dataclass

from world_simulation.core.model import integer, require
from world_simulation.forces.records import UnitOrder


MAIN_ACTIONS = ('move', 'march', 'attack', 'besiege', 'defend', 'retreat')
FALLBACK_ACTIONS = MAIN_ACTIONS + ('stop', 'rest', 'hold')
CLOSE_EVENTS = ('group_order_issued', 'group_order_fallback', 'group_order_cancelled')


@dataclass(frozen=True)
class GroupDirective:
    id: str
    turn: int
    authority: str
    units: list[str]
    action: str
    deadline: int
    target: str | None = None
    opponent: str | None = None
    committed: bool = False
    delay: int = 0
    when: dict | None = None
    fallback: dict | None = None


class Coordination:
    def __init__(self, units, records, templates=None):
        self.units = units
        self.sim = units.simulation
        require(isinstance(records, list) and all(isinstance(row, dict) for row in records),
                'group_orders: ожидаются записи')
        self.initial = {}
        for row in records:
            gid, directive = self.read(row)
            require(gid not in self.initial, f'Повторный id группового приказа: {gid}')
            self.initial[gid] = directive
        self.templates = {}
        for key, row in (templates or {}).items():
            require(isinstance(key, str) and key and isinstance(row, dict)
                    and 'duration' in row and integer(row['duration'], 1),
                    f'{key}: некорректный шаблон группового приказа')
            payload = {k: deepcopy(v) for k, v in row.items() if k != 'duration'}
            payload.update({'id': key, 'turn': 1, 'deadline': row['duration'], 'authority': 'template_author'})
            payload.setdefault('delay', 0)
            self.read(payload, template=True)
            require(row['duration'] > payload['delay'], f'{key}: duration должно быть больше delay')
            self.templates[key] = deepcopy(row)
        self.created_ids = set(self.initial)
        self.created_defs = {}
        self.active = dict(self.initial)

    def issue_template(self, authority, template_id, note):
        template = self.templates.get(template_id)
        gid = f'{template_id}@{self.sim.turn}'
        if template is None or gid in self.created_ids:
            note('group_order_blocked', template_id, 'Групповой приказ нельзя создать: нет шаблона или повтор id',
                 reason='template' if template is None else 'duplicate', authority=authority)
            return False
        forms = self.units.forms
        if any(key not in forms or self.sim.allegiances.commander(key, forms[key].owner) != authority
               for key in template['units']):
            note('group_order_blocked', template_id, 'Актор не командует всеми отрядами группового приказа',
                 reason='command', authority=authority)
            return False
        directive = GroupDirective(
            id=gid, turn=self.sim.turn, authority=authority, units=list(template['units']),
            action=template['action'], deadline=self.sim.turn + template['duration'] - 1,
            target=template.get('target'), opponent=template.get('opponent'),
            committed=template.get('committed', False), delay=template.get('delay', 0),
            when=deepcopy(template.get('when')), fallback=deepcopy(template.get('fallback')),
        )
        self.read(asdict(directive))
        self.active[gid] = directive
        self.created_defs[gid] = directive
        self.created_ids.add(gid)
        note('group_order_created', gid, 'Создан групповой приказ актором', directive=asdict(directive))
        return True

    def read(self, row, template=False):
        fields = set(GroupDirective.__dataclass_fields__)
        require(isinstance(row.get('id'), str) and bool(row['id'])
                and set(row) <= fields and {'id', 'authority', 'units', 'action', 'deadline'} <= set(row),
                'Некорректные поля group_orders')
        directive = GroupDirective(**{key: deepcopy(value) for key, value in row.items()})
        units = self.units
        actors = set(units.simulation.wallets)
        if units.simulation.council is not None:
            actors.update(units.simulation.council.resources)
        when = directive.when
        fallback = directive.fallback
        require((template or directive.authority in actors) and isinstance(directive.units, list)
                and len(directive.units) >= 2 and len(set(directive.units)) == len(directive.units)
                and all(key in units.units for key in directive.units)
                and directive.action in MAIN_ACTIONS and integer(directive.turn, 1)
                and integer(directive.delay) and integer(directive.deadline, directive.turn + directive.delay)
                and type(directive.committed) is bool and (not directive.committed or directive.action == 'attack')
                and (directive.target in self.sim.nodes if directive.action != 'defend' or directive.target is not None
                     else True)
                and (directive.target is None or directive.target in self.sim.nodes)
                and (isinstance(directive.opponent, str) and directive.opponent in actors
                     or directive.opponent is None)
                and (directive.action not in ('attack', 'besiege') or directive.opponent is not None)
                and (when is None or isinstance(when, dict) and bool(when)
                     and set(when) <= {'opponent_arrived', 'all_at'}
                     and ('opponent_arrived' not in when or when['opponent_arrived'] is True)
                     and ('all_at' not in when or when['all_at'] in self.sim.nodes)
                     and ('opponent_arrived' not in when or directive.opponent is not None))
                and (fallback is None or isinstance(fallback, dict)
                     and set(fallback) <= {'action', 'target', 'opponent', 'committed'}
                     and isinstance(fallback.get('action'), str) and fallback['action'] in FALLBACK_ACTIONS
                     and (fallback.get('target') is None or fallback['target'] in self.sim.nodes)
                     and (fallback.get('opponent') is None or fallback['opponent'] in actors)
                     and type(fallback.get('committed', False)) is bool
                     and (fallback['action'] not in ('attack', 'besiege') or fallback.get('opponent') is not None)),
                f'Некорректный групповой приказ {row["id"]}')
        return row['id'], directive

    def has_arrival_condition(self):
        return any(d.when and 'opponent_arrived' in d.when for d in self.active.values())

    def _issue(self, directive, action, target, opponent, committed, note, kind, extra):
        units = self.units
        budget = getattr(self.sim, 'order_budget', None)
        results = {}
        for key in directive.units:
            form = units.forms[key]
            unit_target = target
            if action in ('defend', 'rest') and unit_target is None:
                unit_target = form.node
            elif action in ('stop', 'hold'):
                unit_target = None
            applied = units.issue(key, UnitOrder(self.sim.turn, directive.authority, key, action,
                                                 unit_target, opponent=opponent, committed=committed),
                                  note)
            results[key] = applied
            note('unit_order', key, 'Исполнение группового приказа', action=action, applied=applied,
                 target=unit_target, group=directive.id,
                 **({'opponent': opponent} if opponent is not None else {}))
        if budget is not None:
            budget.consume_group(directive.authority, len(directive.units))
        del self.active[directive.id]
        note(kind, directive.id, 'Групповой приказ завершён' if kind != 'group_order_cancelled'
             else 'Групповой приказ отменён', action=action, results=results, **extra)
        return True

    def _close_cancel(self, directive, reason, note):
        gid = directive.id
        del self.active[gid]
        note('group_order_cancelled', gid, 'Групповой приказ отменён', reason=reason)

    def cancel(self, authority, gid, note):
        directive = self.active.get(gid)
        if directive is None or directive.authority != authority:
            return False
        self._close_cancel(directive, 'order', note)
        return True

    def can_dispatch(self, directive, ordered):
        budget = getattr(self.sim, 'order_budget', None)
        budget_ok = budget is None or budget.can_group(directive.authority, len(directive.units))
        return budget_ok and not (set(directive.units) & ordered)

    def run(self, turn, note, arrivals, ordered):
        for gid in sorted(list(self.active)):
            directive = self.active[gid]
            if turn < directive.turn + directive.delay:
                continue
            missing = [key for key in directive.units
                       if key not in self.units.units or not self.units.forms[key].troops]
            if missing:
                self._close_cancel(directive, 'units', note)
                continue
            wrong_command = any(
                self.sim.allegiances.commander(key, self.units.forms[key].owner) != directive.authority
                for key in directive.units)
            if wrong_command:
                self._close_cancel(directive, 'command', note)
                continue
            when = directive.when or {}
            met = True
            if 'opponent_arrived' in when:
                met = met and (directive.opponent, directive.target) in arrivals
            if 'all_at' in when:
                met = met and all(self.units.contacts.present(key, when['all_at'])
                                  for key in directive.units)
            if met and turn <= directive.deadline:
                if self.can_dispatch(directive, ordered):
                    self._issue(directive, directive.action, directive.target, directive.opponent,
                                directive.committed, note, 'group_order_issued', {'reason': 'condition'})
                else:
                    note('group_order_deferred', gid, 'Групповой приказ ждёт ресурса дел', reason='priority')
            elif turn >= directive.deadline:
                if self.can_dispatch(directive, ordered):
                    fallback = directive.fallback
                    if fallback is None:
                        self._close_cancel(directive, 'deadline', note)
                    else:
                        self._issue(directive, fallback['action'], fallback.get('target'),
                                    fallback.get('opponent'), fallback.get('committed', False),
                                    note, 'group_order_fallback', {'reason': 'deadline'})
                else:
                    note('group_order_deferred', gid, 'Резервный приказ ждёт ресурса дел', reason='priority')

    def snapshot(self):
        return {gid: asdict(directive) for gid, directive in sorted(self.active.items())}

    def restore(self, state):
        require(isinstance(state, dict), 'Некорректный реестр групповых приказов')
        restored = {}
        for gid, row in state.items():
            if isinstance(row, dict) and 'id' not in row:
                row = {'id': gid, **row}
            else:
                require(isinstance(row, dict) and row.get('id') == gid,
                        'Идентификатор группового приказа не совпадает с ключом')
            _, directive = self.read(row)
            restored[gid] = directive
        self.active = restored


def check_group_orders(units, journal, saved_state):
    coordination = units.coordination
    expected = {gid: asdict(row) for gid, row in coordination.initial.items()}
    created_ids = set(coordination.initial)
    for record in journal:
        for entry in record['entries']:
            if entry['kind'] == 'group_order_created':
                gid = entry.get('subject')
                row = entry.get('directive')
                require(isinstance(gid, str) and gid not in created_ids and isinstance(row, dict)
                        and row.get('id') == gid and row.get('turn') == record['turn'],
                        'Некорректное создание группового приказа в журнале')
                _, directive = coordination.read(row)
                require(asdict(directive) == row, 'Поля группового приказа в журнале расходятся с моделью')
                created_ids.add(gid)
                expected[gid] = row
            elif entry['kind'] in CLOSE_EVENTS:
                require(entry['subject'] in expected, 'Повторное закрытие группового приказа')
                del expected[entry['subject']]
    coordination.created_ids = created_ids
    require(saved_state.get('group_orders', {}) == expected
            and coordination.snapshot() == expected,
            'Активные групповые приказы расходятся с журналом')


def check_delayed_orders(units, journal, state):
    command_orders = state.get('command_orders')
    require(units.simulation.command is None and command_orders is None
            or units.simulation.command is not None and isinstance(command_orders, dict)
            and set(command_orders) == {'serial', 'pending'},
            'Некорректная запись задержанных приказов в снимке')
    if units.simulation.command is None:
        return
    pending = {}
    serial = 0
    for record in journal:
        for entry in record['entries']:
            if entry['kind'] == 'unit_order_delayed':
                token = entry.get('token')
                require(integer(token, 1) and token > serial and token not in pending
                        and integer(entry.get('due'), record['turn'] + 1)
                        and isinstance(entry.get('order'), dict) and entry['order'].get('unit') == entry['subject'],
                        'Некорректная запись задержки приказа')
                serial = token
                pending[token] = entry
            elif entry['kind'] == 'unit_order' and entry.get('delivered'):
                token = entry.get('token')
                require(token in pending and pending[token]['due'] == record['turn']
                        and entry['subject'] == pending[token]['subject'],
                        'Доставка задержанного приказа не совпадает с журналом')
                del pending[token]
    expected_pending = [{'token': token, 'due': entry['due'], 'order': entry['order']}
                        for token, entry in sorted(pending.items())]
    require(command_orders['serial'] == serial and command_orders['pending'] == expected_pending
            and units.command_serial == serial
            and units.command_pending == expected_pending,
            'Задержанные приказы в сохранении расходятся с журналом')
