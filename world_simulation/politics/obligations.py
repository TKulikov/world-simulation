"""Обязательства соглашений: отвод войск, передача контроля, обмен пленными и сроки выплат."""

from dataclasses import replace

from world_simulation.core.model import integer, require
from world_simulation.forces.battles import OCCUPATION


def pid_key(accord, start, index):
    return f'{accord}@{start}:{index}'


class Obligations:
    FIELDS = ('withdraw', 'control', 'exchange', 'payments')

    def __init__(self, sim):
        self.sim = sim
        self.terms = sim.allegiances.accords.terms
        require(sim.units is not None and sim.contacts is not None,
                'Обязательства отвода войск, контроля и пленных требуют units и карту столкновений')
        self.applied = {}
        self.paid = {}
        self.exchanged = {}
        self.defaulted = []

    def active(self):
        accords = self.sim.allegiances.accords
        for key, term in sorted(self.terms.items()):
            if not any(getattr(term, field) for field in self.FIELDS):
                continue
            talks = accords.talks.get(key)
            if accords.active(key, talks):
                yield key, term, accords.start(key, talks)

    def advance(self, note):
        sim = self.sim
        units = sim.units
        for key, term, start in self.active():
            if term.withdraw or term.control:
                if start not in self.applied.get(key, []):
                    for rule in term.withdraw:
                        for unit_key in sorted(sim.units.units):
                            form = sim.units.forms.get(unit_key)
                            unit = sim.units.units.get(unit_key)
                            if (form is None or unit is None or form.owner != rule['side']
                                    or form.node != rule['from'] or unit.target is not None
                                    or unit_key in units.retreats.active
                                    or sim.scales.focus.get(rule['from']) == 'pf2e'):
                                continue
                            units = sim.units
                            units.stop(unit)
                            units.marches.pop(unit_key, None)
                            units.battles.cancel(unit_key)
                            units.sieges.cancel(unit_key, note)
                            units.contacts.vacate(unit_key, note)
                            if units.field_battle is not None:
                                units.field_battle.clear_defend(unit_key)
                            units.forms[unit_key] = replace(form, node=rule['to'])
                            note('unit_move', unit_key, 'Отвод войск по условиям соглашения',
                                 node=rule['to'], reason='accord_withdraw', accord=key)
                    for rule in term.control:
                        node, side = rule['node'], rule['side']
                        sim.contacts.claims.setdefault(node, {})[OCCUPATION] = side
                        note('occupation_control', node, 'Передача военного контроля по соглашению',
                             accord=key, holder=side, recipients=term.parties)
                    self.applied.setdefault(key, []).append(start)
                    note('obligation_once', key, 'Исполнены разовые условия соглашения',
                         accord=key, start=start, recipients=term.parties)

            for index, rule in enumerate(term.exchange):
                total_done = self.exchanged.get(pid_key(key, start, index), 0)
                remaining_quota = max(0, rule['count'] - total_done)
                if not remaining_quota:
                    continue
                limit = min(remaining_quota, rule.get('per_turn', rule['count']))
                got = sim.units.retreats.prisoners.exchange(
                    rule['war'], rule['owner'], limit, note, key, index, start)
                if got:
                    self.exchanged[pid_key(key, start, index)] = total_done + got

            for index, rule in enumerate(term.payments):
                pkey = pid_key(key, start, index)
                if pkey in self.defaulted:
                    continue
                due_turn = min(rule.get('due_turn', start + term.duration - 1), start + term.duration - 1)
                paid_before = self.paid.get(pkey, 0)
                if paid_before < rule['amount'] and sim.turn <= due_turn:
                    want = min(rule.get('per_turn', rule['amount']), rule['amount'] - paid_before)
                    amount = min(want, max(0, sim.wallets.get(rule['payer'], 0)))
                    if amount > 0:
                        sim.wallets[rule['payer']] -= amount
                        sim.wallets[rule['payee']] += amount
                        total_after = paid_before + amount
                        remaining = rule['amount'] - total_after
                        note('obligation_payment', rule['payer'], 'Выплата по условиям соглашения',
                             accord=key, start=start, index=index, payment=pkey,
                             payer=rule['payer'], payee=rule['payee'], amount=amount,
                             total=rule['amount'], total_paid=total_after, remaining=remaining,
                             due_turn=due_turn, recipients=term.parties)
                        self.paid[pkey] = total_after
                        paid_before = total_after
                if sim.turn >= due_turn and paid_before < rule['amount']:
                    missing = rule['amount'] - paid_before
                    self.defaulted.append(pkey)
                    note('obligation_default', rule['payer'], 'Нарушен срок выплаты по соглашению',
                         accord=key, start=start, index=index, payment=pkey,
                         missing=missing, due_turn=due_turn, recipients=term.parties)

    @staticmethod
    def apply_replay(entry, state):
        kind = entry['kind']
        if kind == 'obligation_once':
            accord, start = entry.get('accord'), entry.get('start')
            require(isinstance(accord, str) and integer(start, 1)
                    and start not in state['applied'].get(accord, []),
                    'Повторное или неверное разовое применение соглашения')
            state['applied'].setdefault(accord, []).append(start)
        elif kind == 'obligation_payment':
            accord, start, index = entry.get('accord'), entry.get('start'), entry.get('index')
            pkey = pid_key(accord, start, index)
            before = state['paid'].get(pkey, 0)
            amount = entry.get('amount')
            require(integer(amount, 1) and before + amount == entry.get('total_paid')
                    and integer(entry.get('total'), 1)
                    and entry.get('remaining') == entry['total'] - entry['total_paid']
                    and entry['remaining'] >= 0 and entry.get('payment') == pkey,
                    'Некорректная запись выплаты по соглашению')
            state['paid'][pkey] = before + amount
        elif kind == 'obligation_default':
            pkey = entry.get('payment')
            require(isinstance(pkey, str) and pkey not in state['defaulted']
                    and integer(entry.get('missing'), 1),
                    'Некорректная запись нарушения срока выплаты')
            state['defaulted'].append(pkey)
        elif kind == 'prisoners_exchanged':
            accord, start, index = entry.get('accord'), entry.get('start'), entry.get('index')
            require(isinstance(accord, str) and integer(start, 1) and integer(index),
                    'Некорректная ссылка обмена пленными')
            tkey = pid_key(accord, start, index)
            state['exchanged'][tkey] = state['exchanged'].get(tkey, 0) + entry['people']

    def snapshot(self):
        return {
            'applied': {key: list(starts) for key, starts in sorted(self.applied.items())},
            'paid': dict(sorted(self.paid.items())),
            'exchanged': dict(sorted(self.exchanged.items())),
            'defaulted': list(self.defaulted),
        }

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {'applied', 'paid', 'exchanged', 'defaulted'},
                'Некорректное состояние обязательств соглашений')
        rebuilt = {'applied': {}, 'paid': {}, 'exchanged': {}, 'defaulted': []}
        for record in journal:
            turn = record['turn']
            for entry in record['entries']:
                if entry['kind'] in ('obligation_once', 'obligation_payment',
                                     'obligation_default', 'prisoners_exchanged'):
                    self._validate_replay(entry, turn, rebuilt)
                    self.apply_replay(entry, rebuilt)
        for entry in planning:
            if entry['kind'] in ('obligation_once', 'obligation_payment',
                                 'obligation_default', 'prisoners_exchanged'):
                self._validate_replay(entry, self.sim.turn, rebuilt)
                self.apply_replay(entry, rebuilt)
        require(rebuilt == state, 'Сохранённые обязательства соглашений расходятся с журналом')
        self.applied = {key: list(rows) for key, rows in rebuilt['applied'].items()}
        self.paid = dict(rebuilt['paid'])
        self.exchanged = dict(rebuilt['exchanged'])
        self.defaulted = list(rebuilt['defaulted'])

    def _validate_replay(self, entry, turn, rebuilt):
        terms = self.terms
        kind = entry['kind']
        if kind == 'obligation_once':
            term = terms.get(entry.get('accord'))
            require(term is not None and (term.withdraw or term.control),
                    'Неизвестное соглашение в разовом обязательстве')
        elif kind == 'prisoners_exchanged':
            term = terms.get(entry.get('accord'))
            index = entry.get('index')
            require(term is not None and integer(index) and 0 <= index < len(term.exchange)
                    and integer(entry.get('people'), 1)
                    and rebuilt['exchanged'].get(pid_key(entry['accord'], entry['start'], index), 0)
                    + entry['people'] <= term.exchange[index]['count'],
                    'Обмен пленными превышает условия соглашения')
        else:
            term = terms.get(entry.get('accord'))
            index = entry.get('index')
            require(term is not None and integer(index) and 0 <= index < len(term.payments)
                    and integer(entry.get('start'), 1),
                    'Неизвестный пункт выплаты в соглашении')
            p = term.payments[index]
            pkey = pid_key(entry['accord'], entry['start'], index)
            if kind == 'obligation_payment':
                require(entry.get('payer') == p['payer'] and entry.get('payee') == p['payee']
                        and entry.get('total') == p['amount'] and pkey not in rebuilt['defaulted'],
                        'Условия выплаты в журнале расходятся со сценарием')
            else:
                require(entry.get('missing') == p['amount'] - rebuilt['paid'].get(pkey, 0),
                        'Остаток невыплаченной суммы расходится с журналом')

    def summary(self, actor=None):
        accords = self.sim.allegiances.accords
        result = {}
        for key, term in sorted(self.terms.items()):
            if not any(getattr(term, field) for field in self.FIELDS):
                continue
            if actor is not None and key not in accords.visible(actor):
                continue
            talks = accords.talks.get(key)
            active = accords.active(key, talks)
            result[key] = {
                'active': active,
                'paid': {pid: amount for pid, amount in self.paid.items() if pid.startswith(f'{key}@')},
                'exchanged': {tid: amount for tid, amount in self.exchanged.items() if tid.startswith(f'{key}@')},
                'defaulted': [pid for pid in self.defaulted if pid.startswith(f'{key}@')],
            }
        return result
