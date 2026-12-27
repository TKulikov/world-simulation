"""Кредит, проценты, просрочка, дефолт, залог, реструктуризация долга и денежная эмиссия с инфляцией."""

from dataclasses import replace

from world_simulation.core.model import integer, require
from world_simulation.economy.records import Debt


class Finance:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {
            'interest_rate', 'penalty_rate', 'default_after', 'default_rate_bonus', 'credit_ban',
            'rehabilitate_on_pay', 'loans', 'collateral', 'restructures', 'emissions', 'inflation',
        }, 'finance: неизвестные поля блока')
        for field in ('interest_rate', 'penalty_rate', 'default_rate_bonus'):
            val = data.get(field, 0)
            require(type(val) in (int, float) and 0 <= val and round(val, 5) == val,
                    f'finance.{field}: неотрицательное число до 5 знаков')
        self.interest_ppm = int(round(data.get('interest_rate', 0) * 1_000_000))
        self.penalty_ppm = int(round(data.get('penalty_rate', 0) * 1_000_000))
        self.default_bonus_ppm = int(round(data.get('default_rate_bonus', 0) * 1_000_000))
        self.default_after = data.get('default_after', 1)
        require(integer(self.default_after), 'finance.default_after: целое >= 0')
        self.credit_ban_flag = data.get('credit_ban', True)
        self.rehabilitate = data.get('rehabilitate_on_pay', True)
        require(type(self.credit_ban_flag) is bool and type(self.rehabilitate) is bool,
                'finance: credit_ban и rehabilitate_on_pay должны быть булевыми')

        collateral = data.get('collateral', {})
        require(isinstance(collateral, dict) and set(collateral) <= {'resource', 'amount'},
                'finance.collateral: поля resource и amount')
        self.default_collateral = None
        if collateral:
            require(isinstance(collateral.get('resource'), str) and collateral['resource']
                    and integer(collateral.get('amount'), 1), 'finance.collateral: неверные параметры залога')
            self.default_collateral = dict(collateral)

        self.loan_rates = {}
        self.loan_collateral = {}
        initial_loans = data.get('loans', [])
        require(isinstance(initial_loans, list), 'finance.loans: ожидается список')
        seen_ids = set()
        self.initial_loans = []
        for row in initial_loans:
            require(isinstance(row, dict) and set(row) <= {
                'id', 'debtor', 'creditor', 'principal', 'due', 'rate', 'collateral',
            }, 'finance.loans: неизвестные поля кредита')
            lid = row.get('id')
            debtor, creditor = row.get('debtor'), row.get('creditor')
            principal, due = row.get('principal'), row.get('due')
            rate = row.get('rate')
            require(isinstance(lid, str) and lid and lid not in seen_ids and debtor in sim.credit_limits
                    and creditor in sim.wallets and debtor in sim.wallets and debtor != creditor
                    and integer(principal, 1) and integer(due, 2)
                    and sim.wallets[creditor] >= principal
                    and (rate is None or (type(rate) in (int, float) and 0 <= rate and round(rate, 5) == rate)),
                    f'finance.loans.{lid}: некорректные условия (проверьте debtor в credit_limits, средства creditor, due >= 2)')
            seen_ids.add(lid)
            dkey = f'loan:{lid}'
            col = None
            if 'collateral' in row and row['collateral'] is not None:
                col = row['collateral']
                require(isinstance(col, dict) and set(col) == {'resource', 'amount'}
                        and isinstance(col['resource'], str) and col['resource'] and integer(col['amount'], 1),
                        f'finance.loans.{lid}.collateral: неверный залог')
                col = dict(col)
            elif self.default_collateral:
                col = dict(self.default_collateral)
            self.loan_collateral[dkey] = col
            if rate is not None:
                self.loan_rates[dkey] = int(round(rate * 1_000_000))
            self.initial_loans.append({'debt_key': dkey, 'debtor': debtor, 'creditor': creditor,
                                       'principal': principal, 'due': due, 'rate': rate})

        self.restructures = data.get('restructures', [])
        require(isinstance(self.restructures, list), 'finance.restructures: ожидается список')
        for row in self.restructures:
            require(isinstance(row, dict) and set(row) <= {'turn', 'debt', 'due', 'rate'}
                    and integer(row.get('turn'), 1) and isinstance(row.get('debt'), str)
                    and integer(row.get('due'), 2)
                    and (row.get('rate') is None or (type(row['rate']) in (int, float) and 0 <= row['rate'])),
                    'finance.restructures: неверная запись реструктуризации')

        self.emissions = data.get('emissions', [])
        require(isinstance(self.emissions, list), 'finance.emissions: ожидается список')
        for row in self.emissions:
            require(isinstance(row, dict) and set(row) <= {'turn', 'amount', 'recipient'}
                    and integer(row.get('turn'), 1) and integer(row.get('amount'), 1)
                    and row.get('recipient') in sim.wallets,
                    'finance.emissions: получатель должен быть в wallets, amount >= 1')

        infl = data.get('inflation')
        require(infl is None or (isinstance(infl, dict) and set(infl) <= {'threshold', 'sensitivity', 'window'}
                                 and type(infl.get('threshold', 0.05)) in (int, float) and infl.get('threshold', 0.05) >= 0
                                 and type(infl.get('sensitivity', 1.0)) in (int, float) and infl.get('sensitivity', 1.0) > 0
                                 and integer(infl.get('window', 5), 1)),
                'finance.inflation: неверные параметры')
        self.inflation_cfg = ({
            'threshold': float(infl.get('threshold', 0.05)),
            'sensitivity': float(infl.get('sensitivity', 1.0)),
            'window': infl.get('window', 5),
        } if infl is not None else None)

        self.loans_started = False
        self.interest = {}
        self.carry = {}
        self.rates = {}
        self.defaults = {}
        self.seized = []
        self.emitted_total = 0
        self.inflation_ppm = 1_000_000
        self.samples = []
        self.prev_y = 0

    # --- Методы для Trade и рынка ---

    def credit_banned(self, owner):
        return self.credit_ban_flag and owner in self.defaults

    def interest_of(self, debt_key):
        return self.interest.get(debt_key, 0)

    def total_due(self, debt_key, debt):
        return debt.principal + self.interest.get(debt_key, 0)

    def inflation_factor(self):
        return self.inflation_ppm / 1_000_000.0

    def on_debt_created(self, debt_key, debt):
        self.interest.setdefault(debt_key, 0)
        self.carry.setdefault(debt_key, 0)

    def on_debt_paid(self, debt_key, debt, amount):
        self.interest.pop(debt_key, None)
        self.carry.pop(debt_key, None)
        self.rates.pop(debt_key, None)

    def restructure(self, debt_key, new_due, rate=None):
        """Реструктуризация существующего долга: сдвиг срока и/или новая ставка (вызывается соглашением/тестом)."""
        require(debt_key in self.sim.debts, f'Нет долга {debt_key} для реструктуризации')
        debt = self.sim.debts[debt_key]
        require(integer(new_due, max(2, self.sim.turn)), 'restructure: срок должен быть >= max(2, текущий ход)')
        require(rate is None or (type(rate) in (int, float) and 0 <= rate and round(rate, 5) == rate),
                'restructure: неверная ставка')
        old_due = debt.due
        self.sim.debts[debt_key] = replace(debt, due=new_due)
        rate_ppm = int(round(rate * 1_000_000)) if rate is not None else None
        if rate_ppm is not None:
            self.rates[debt_key] = rate_ppm
        self.sim.note('debt_restructured', debt.debtor, 'Долг реструктурирован по соглашению сторон',
                      debt=debt_key, creditor=debt.creditor, previous_due=old_due, due=new_due,
                      rate=rate, interest_kept=self.interest.get(debt_key, 0))

    # --- Ход ---

    def begin_turn(self, turn, note):
        if turn == 1 and not self.loans_started:
            from dataclasses import asdict
            self.loans_started = True
            for loan in self.initial_loans:
                dkey = loan['debt_key']
                debt = Debt(loan['debtor'], loan['creditor'], loan['principal'], loan['due'])
                self.sim.debts[dkey] = debt
                self.sim.wallets[loan['creditor']] -= loan['principal']
                self.sim.wallets[loan['debtor']] += loan['principal']
                self.on_debt_created(dkey, debt)
                if self.loan_rates.get(dkey) is not None:
                    self.rates[dkey] = self.loan_rates[dkey]
                note('debt_created', loan['debtor'], 'Открыт сценарный кредит по договору', debt=dkey, **asdict(debt))

    def advance(self, turn, note):
        sim = self.sim
        # Плановые реструктуризации из сценария
        for row in self.restructures:
            if row['turn'] == turn:
                if row['debt'] in sim.debts:
                    self.restructure(row['debt'], row['due'], row.get('rate'))
                else:
                    note('debt_restructure_skipped', row['debt'], 'Реструктуризация пропущена: долг отсутствует',
                         debt=row['debt'], due=row['due'])

        # Эмиссия денег в кошельки
        for row in self.emissions:
            if row['turn'] == turn:
                sim.wallets[row['recipient']] += row['amount']
                self.emitted_total += row['amount']
                sim.money_external += row['amount']
                note('money_emitted', row['recipient'], 'Эмиссия денежных средств в казну актора',
                     recipient=row['recipient'], amount=row['amount'], total_emitted=self.emitted_total)

        # Проценты и просрочка, переход в дефолт
        default_debtors_now = set()
        for key, debt in sorted(sim.debts.items()):
            overdue_turns = turn - debt.due
            is_overdue = turn > debt.due
            ppm = self.rates.get(key, self.interest_ppm)
            dip = getattr(sim, 'diplomacy', None)
            if dip is not None:
                ppm = int(round(ppm * dip.credit_cost_factor(debt.debtor)))
            if is_overdue:
                ppm += self.penalty_ppm
            if is_overdue and overdue_turns >= self.default_after:
                default_debtors_now.add(debt.debtor)
            if is_overdue or debt.debtor in self.defaults:
                ppm += self.default_bonus_ppm
            acc = self.carry.get(key, 0) + debt.principal * ppm
            add_int = acc // 1_000_000
            self.carry[key] = acc % 1_000_000
            self.interest[key] = self.interest.get(key, 0) + add_int

        for debtor in sorted(default_debtors_now):
            if debtor not in self.defaults:
                self.defaults[debtor] = turn
                note('debt_default', debtor, 'Наступил дефолт по долговым обязательствам', debtor=debtor, since_turn=turn)

        # Залог по договору при дефолте (передача ресурса залога между пулами акторов без изменения общего пула)
        for key, debt in sorted(list(sim.debts.items())):
            if debt.debtor not in self.defaults or key in self.seized:
                continue
            col = self.loan_collateral.get(key, self.default_collateral)
            if col is None or sim.council is None:
                continue
            r = col['resource']
            pool_from = sim.council.resources.get(debt.debtor, {})
            pool_to = sim.council.resources.get(debt.creditor, {})
            if r not in pool_from or r not in pool_to:
                continue
            amount = min(col['amount'], max(0, pool_from[r]))
            if amount > 0:
                pool_from[r] -= amount
                pool_to[r] += amount
                self.seized.append(key)
                note('debt_collateral', debt.debtor, 'Взыскание залога по договору при дефолте',
                     debt=key, creditor=debt.creditor, resource=r, amount=amount)
        self.seized = sorted(set(self.seized))

        # Реабилитация кредитной репутации после погашения всех просроченных долгов
        if self.rehabilitate:
            for debtor in sorted(list(self.defaults)):
                still_overdue = any(d.debtor == debtor and turn > d.due for d in sim.debts.values())
                if not still_overdue:
                    del self.defaults[debtor]
                    note('credit_restored', debtor, 'Просроченные долги погашены, ограничения кредита сняты', debtor=debtor)

        # Денежная масса и инфляция от роста денег относительно потока выпуска
        if self.inflation_cfg is not None:
            money_supply = sum(sim.wallets.values())
            y_total = sum(sim.production.totals(turn).values())
            flow = max(0, y_total - self.prev_y)
            self.prev_y = y_total
            self.samples.append([turn, money_supply, flow])
            window = self.inflation_cfg['window']
            span = 2 * window
            if len(self.samples) > span:
                self.samples = self.samples[-span:]
            if len(self.samples) == span:
                m_old = self.samples[0][1]
                money_growth = (money_supply - m_old) / max(1, m_old)
                flow_first = sum(s[2] for s in self.samples[:window]) / window
                flow_second = sum(s[2] for s in self.samples[window:]) / window
                output_growth = (flow_second - flow_first) / max(1.0, flow_first)
                excess = money_growth - output_growth
                if excess > self.inflation_cfg['threshold']:
                    inc = int(round((excess - self.inflation_cfg['threshold']) * self.inflation_cfg['sensitivity'] * 1_000_000))
                    if inc > 0:
                        self.inflation_ppm += inc
                        note('money_inflation', 'finance', 'Рост цен из-за опережающей эмиссии денег',
                             money_growth=round(money_growth, 6), output_growth=round(output_growth, 6),
                             inflation=self.inflation_ppm / 1_000_000)

        note('finance_state', 'finance', 'Снимок долгов, процентов и денежной массы', turn=turn, snapshot=self._state_dict())

    # --- Снимок и восстановление ---

    def _state_dict(self):
        return {
            'loans_started': self.loans_started,
            'interest': dict(sorted(self.interest.items())),
            'carry': dict(sorted(self.carry.items())),
            'rates': dict(sorted(self.rates.items())),
            'defaults': dict(sorted(self.defaults.items())),
            'seized': sorted(self.seized),
            'emitted': self.emitted_total,
            'inflation_ppm': self.inflation_ppm,
            'samples': [list(s) for s in self.samples],
            'prev_y': self.prev_y,
        }

    def _set_state(self, state):
        self.loans_started = state['loans_started']
        self.interest = {k: v for k, v in state['interest'].items()}
        self.carry = {k: v for k, v in state['carry'].items()}
        self.rates = dict(state['rates'])
        self.defaults = dict(state['defaults'])
        self.seized = list(state['seized'])
        self.emitted_total = state['emitted']
        self.inflation_ppm = state['inflation_ppm']
        self.samples = [list(s) for s in state['samples']]
        self.prev_y = state['prev_y']

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {
            'loans_started', 'interest', 'carry', 'rates', 'defaults', 'seized', 'emitted', 'inflation_ppm', 'samples', 'prev_y',
        }, 'Некорректный снимок finance')
        last = None
        for record in journal:
            rows = [e for e in record['entries'] if e['kind'] == 'finance_state']
            require(len(rows) == 1 and rows[0].get('turn') == record['turn'], 'Должен быть один finance_state за ход')
            self._check_state(rows[0]['snapshot'])
            last = rows[0]['snapshot']
            require(record['state'].get('finance') == last, 'Снимок finance в итоге хода расходится с finance_state')
        in_plan_state = False
        for e in planning:
            if e['kind'] == 'finance_state':
                self._check_state(e['snapshot'])
                last = e['snapshot']
                in_plan_state = True
        if in_plan_state or not planning:
            if last is not None:
                require(state == last, 'Корневой снимок finance расходится с журналом')
            else:
                require(state == self._state_dict(), 'Начальный снимок finance расходится с модулем')
        else:
            self._check_state(state)
            require(state['loans_started'] == (self.sim.turn >= 1)
                    and set(state['interest']) <= set(self.sim.debts)
                    and set(state['rates']) <= set(self.sim.debts)
                    and all(integer(v, 1) for v in state['defaults'].values()),
                    'Корневой снимок finance на паузе противоречит журналу')

        emitted = sum(e['amount'] for rec in journal for e in rec['entries'] if e['kind'] == 'money_emitted')
        emitted += sum(e['amount'] for e in planning if e['kind'] == 'money_emitted')
        require(state['emitted'] == emitted, 'Сумма эмиссии не совпадает с журналом')
        self._set_state(state)

        # Проверка сроков долгов по журналу выдачи и реструктуризаций
        expected_dues = {}
        for rec in journal:
            for e in rec['entries']:
                if e['kind'] == 'debt_created':
                    expected_dues[e['debt']] = e['due']
                elif e['kind'] == 'debt_paid':
                    expected_dues.pop(e['debt'], None)
                elif e['kind'] == 'debt_restructured' and e['debt'] in expected_dues:
                    expected_dues[e['debt']] = e['due']
        for e in planning:
            if e['kind'] == 'debt_created':
                expected_dues[e['debt']] = e['due']
            elif e['kind'] == 'debt_paid':
                expected_dues.pop(e['debt'], None)
            elif e['kind'] == 'debt_restructured' and e['debt'] in expected_dues:
                expected_dues[e['debt']] = e['due']
        actual_dues = {k: d.due for k, d in self.sim.debts.items()}
        require(actual_dues == expected_dues, 'Сроки погашения долгов расходятся с журналом реструктуризаций')

    def _check_state(self, snap):
        require(type(snap.get('loans_started')) is bool, 'Неверный loans_started в finance_state')
        require(all(integer(v) for v in snap['interest'].values())
                and all(integer(v) for v in snap['carry'].values())
                and all(0 <= v < 1_000_000 for v in snap['carry'].values())
                and integer(snap['emitted']) and integer(snap['inflation_ppm'], 1_000_000)
                and isinstance(snap['defaults'], dict) and isinstance(snap['seized'], list)
                and isinstance(snap['samples'], list) and integer(snap.get('prev_y')), 'Неверные значения в finance_state')

    def visible(self, actor):
        own_debts = {k: {'debtor': d.debtor, 'creditor': d.creditor, 'principal': d.principal,
                         'due': d.due, 'interest': self.interest.get(k, 0), 'total': self.total_due(k, d)}
                     for k, d in sorted(self.sim.debts.items()) if actor in (d.debtor, d.creditor)}
        return {'debts': own_debts, 'credit_banned': self.credit_banned(actor),
                'inflation': self.inflation_factor() if self.inflation_cfg is not None else 1.0}
