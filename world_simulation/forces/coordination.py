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
    def __init__(self, units, records):
        self.units = units
        self.sim = units.simulation
        require(isinstance(records, list) and all(isinstance(row, dict) for row in records),
                'group_orders: ожидаются записи')
        self.initial = {}
        for row in records:
            gid, directive = self.read(row)
            require(gid not in self.initial, f'Повторный id группового приказа: {gid}')
            self.initial[gid] = directive
        self.active = dict(self.initial)

    def read(self, row):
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
        require(directive.authority in actors and isinstance(directive.units, list)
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
            budget.assigned.add(directive.authority)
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
        budget_ok = budget is None or directive.authority not in budget.assigned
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
            require(gid in self.initial and asdict(directive) == asdict(self.initial[gid]),
                    f'{gid}: параметры группового приказа изменились в сохранении')
            restored[gid] = directive
        self.active = restored


def check_group_orders(units, journal, saved_state):
    coordination = units.coordination
    expected = {gid: asdict(row) for gid, row in coordination.initial.items()}
    for record in journal:
        for entry in record['entries']:
            if entry['kind'] in CLOSE_EVENTS:
                require(entry['subject'] in expected, 'Повторное закрытие группового приказа')
                del expected[entry['subject']]
    require(saved_state.get('group_orders', {}) == expected
            and coordination.snapshot() == expected,
            'Активные групповые приказы расходятся с журналом')
