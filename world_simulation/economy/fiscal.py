"""Фискальная модель: налоги, пошлины, натуральные и денежные подати, расходы казны и эффективность сбора."""

from world_simulation.core.model import integer, require


class Fiscal:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'polities'}, 'fiscal: неизвестные поля')
        raw = data.get('polities')
        require(isinstance(raw, dict) and raw and set(raw) <= set(sim.wallets),
                'fiscal.polities: ключи должны быть акторами из wallets')
        self.polities = {}
        for actor, row in sorted(raw.items()):
            treasury = row.get('treasury', actor)
            require(isinstance(treasury, str) and treasury in sim.wallets,
                    f'fiscal.{actor}.treasury: кошелёк должен быть в wallets')
            require(isinstance(row, dict) and set(row) <= {
                'production_tax', 'trade_duty', 'money_levy', 'in_kind_tribute',
                'efficiency', 'max_collect_per_turn', 'overload_rate', 'tax_drag', 'expenses', 'treasury',
            }, f'fiscal.{actor}: неизвестные поля политии')
            eff = row.get('efficiency', 1.0)
            require(type(eff) in (int, float) and 0 <= eff <= 1 and round(eff, 4) == eff,
                    f'fiscal.{actor}.efficiency: 0..1')
            cap = row.get('max_collect_per_turn')
            require(cap is None or integer(cap, 1), f'fiscal.{actor}.max_collect_per_turn: >= 1 или null')
            overload = row.get('overload_rate', 0.3)
            drag = row.get('tax_drag', 1.0)
            require(type(overload) in (int, float) and 0 < overload <= 1
                    and type(drag) in (int, float) and 0 <= drag, f'fiscal.{actor}: неверные overload_rate/tax_drag')

            ptax = row.get('production_tax')
            ptax_clean = None
            if ptax is not None:
                require(isinstance(ptax, dict) and set(ptax) <= {'rate', 'unit_value'}
                        and type(ptax.get('rate')) in (int, float) and 0 <= ptax['rate'] <= 1
                        and isinstance(ptax.get('unit_value', {}), dict)
                        and all(isinstance(r, str) and integer(v, 1) for r, v in ptax.get('unit_value', {}).items()),
                        f'fiscal.{actor}.production_tax: неверные поля')
                ptax_clean = {'rate': float(ptax['rate']), 'rate_ppm': int(round(ptax['rate'] * 1_000_000)),
                              'unit_value': dict(sorted(ptax.get('unit_value', {}).items()))}

            tduty = row.get('trade_duty')
            tduty_clean = None
            if tduty is not None:
                require(isinstance(tduty, dict) and set(tduty) <= {'rate', 'min_fee'}
                        and type(tduty.get('rate')) in (int, float) and 0 <= tduty['rate'] <= 1
                        and integer(tduty.get('min_fee', 0)),
                        f'fiscal.{actor}.trade_duty: неверные поля')
                tduty_clean = {'rate': float(tduty['rate']), 'rate_ppm': int(round(tduty['rate'] * 1_000_000)),
                               'min_fee': tduty.get('min_fee', 0)}

            mlevy = row.get('money_levy')
            mlevy_clean = None
            if mlevy is not None:
                require(isinstance(mlevy, dict) and set(mlevy) <= {'amount', 'interval', 'starts'}
                        and integer(mlevy.get('amount'), 1) and integer(mlevy.get('interval', 5), 1)
                        and integer(mlevy.get('starts', 1), 1), f'fiscal.{actor}.money_levy: неверные поля')
                mlevy_clean = {'amount': mlevy['amount'], 'interval': mlevy.get('interval', 5),
                               'starts': mlevy.get('starts', 1)}

            klevy = row.get('in_kind_tribute')
            klevy_clean = None
            if klevy is not None:
                require(isinstance(klevy, dict) and set(klevy) <= {'store', 'per_settlement', 'interval', 'starts'}
                        and klevy.get('store') in sim.stores and integer(klevy.get('per_settlement'), 1)
                        and integer(klevy.get('interval', 5), 1) and integer(klevy.get('starts', 1), 1),
                        f'fiscal.{actor}.in_kind_tribute: неверные поля')
                klevy_clean = {'store': klevy['store'], 'per_settlement': klevy['per_settlement'],
                               'interval': klevy.get('interval', 5), 'starts': klevy.get('starts', 1)}

            expenses = row.get('expenses', {})
            require(isinstance(expenses, dict) and set(expenses) <= {
                'admin_per_node', 'army_per_soldier', 'fort_per_site', 'court_cost', 'projects', 'recipients',
            }, f'fiscal.{actor}.expenses: неизвестные поля')
            recipients = expenses.get('recipients', {})
            require(isinstance(recipients, dict) and all(k in ('admin', 'army', 'fort', 'court') for k in recipients)
                    and all(v in sim.wallets for v in recipients.values()),
                    f'fiscal.{actor}.expenses.recipients: получатели должны быть в wallets')
            for field in ('admin_per_node', 'army_per_soldier', 'fort_per_site', 'court_cost'):
                require(integer(expenses.get(field, 0)), f'fiscal.{actor}.expenses.{field}: целое >= 0')
            projects = expenses.get('projects', [])
            require(isinstance(projects, list), f'fiscal.{actor}.expenses.projects: список')
            clean_projects = []
            pnames = set()
            for p in projects:
                require(isinstance(p, dict) and set(p) <= {'name', 'cost', 'interval', 'recipient'}
                        and isinstance(p.get('name'), str) and p['name'] and p['name'] not in pnames
                        and integer(p.get('cost'), 1) and integer(p.get('interval', 1), 1)
                        and (p.get('recipient') is None or p['recipient'] in sim.wallets),
                        f'fiscal.{actor}.expenses.projects: неверный проект')
                pnames.add(p['name'])
                clean_projects.append({'name': p['name'], 'cost': p['cost'],
                                       'interval': p.get('interval', 1), 'recipient': p.get('recipient')})
            self.polities[actor] = {
                'treasury': treasury,
                'production_tax': ptax_clean, 'trade_duty': tduty_clean,
                'money_levy': mlevy_clean, 'in_kind_tribute': klevy_clean,
                'efficiency': float(eff), 'eff_ppm': int(round(eff * 1_000_000)), 'cap': cap,
                'overload_rate': float(overload), 'tax_drag': float(drag),
                'expenses': {
                    'admin_per_node': expenses.get('admin_per_node', 0),
                    'army_per_soldier': expenses.get('army_per_soldier', 0),
                    'fort_per_site': expenses.get('fort_per_site', 0),
                    'court_cost': expenses.get('court_cost', 0),
                    'projects': clean_projects, 'recipients': dict(sorted(recipients.items())),
                },
            }
        self.collected_total = 0
        self.spent_total = 0
        self.external_total = 0

    # --- Вспомогательные расчёты (чистые функции конфигурации и состояния) ---

    def _holder(self, node):
        sim = self.sim
        if sim.units is not None:
            return sim.units.node_holder(node)
        return sim.map['places'][node].get('owner') if sim.map is not None else None

    def _held_nodes(self, actor):
        return sorted(node for node in self.sim.nodes if self._holder(node) == actor)

    def output_factor(self, node):
        polity = self.polities.get(self._holder(node))
        if polity is None or polity['production_tax'] is None:
            return 1.0
        rate = polity['production_tax']['rate']
        if rate <= polity['overload_rate']:
            return 1.0
        factor = 1.0 - polity['tax_drag'] * (rate / polity['overload_rate'] - 1.0)
        return max(0.1, round(factor, 6))

    def duty_for(self, offer_key):
        offer = self.sim.offers[offer_key]
        node = self.sim.stores[offer.source].node
        polity = self.polities.get(self._holder(node))
        if polity is None or polity['trade_duty'] is None:
            return 0
        price = self.sim.trade.price_of(offer_key)
        td = polity['trade_duty']
        return max(td['min_fee'], (price * td['rate_ppm']) // 1_000_000)

    def collect_trade_duty(self, offer_key, buyer):
        duty = self.duty_for(offer_key)
        if duty <= 0:
            return
        offer = self.sim.offers[offer_key]
        polity = self._holder(self.sim.stores[offer.source].node)
        treasury = self.polities[polity]['treasury']
        if buyer not in self.sim.wallets or buyer == treasury:
            return
        pay = min(duty, max(0, self.sim.wallets[buyer]))
        if pay <= 0:
            return
        self.sim.wallets[buyer] -= pay
        self.sim.wallets[treasury] += pay
        self.collected_total += pay
        self.sim.note('fiscal_duty', treasury, 'Взимание торговой пошлины с покупателя',
                      offer=offer_key, source=offer.source, payer=buyer, treasury=treasury, amount=pay)

    # --- Ход ---

    def advance(self, note):
        sim = self.sim
        turn = sim.turn
        prod_by_store = {}
        for e in sim.current:
            if e['kind'] in ('production', 'grain_harvest', 'extraction', 'recipe_output') and e.get('subject') in sim.stores:
                store = sim.stores[e['subject']]
                res = store.resource
                prod_by_store.setdefault(e['subject'], {})
                prod_by_store[e['subject']][res] = prod_by_store[e['subject']].get(res, 0) + e['amount']

        inst = getattr(sim, 'institutions', None)
        soc = getattr(sim, 'society', None)
        for actor, cfg in sorted(self.polities.items()):
            held = self._held_nodes(actor)
            # 1. Налог с выпуска
            ptax = cfg['production_tax']
            treasury_w = cfg['treasury']
            if ptax is not None:
                assessed_by_payer = {}
                gross_assessed = 0
                for skey, amounts in sorted(prod_by_store.items()):
                    store = sim.stores[skey]
                    if store.node not in held:
                        continue
                    payer = store.owner
                    if payer not in sim.wallets or payer == treasury_w:
                        continue
                    val = sum(amount * ptax['unit_value'].get(res, 1) for res, amount in amounts.items())
                    assessed = (val * ptax['rate_ppm']) // 1_000_000
                    if inst is not None or soc is not None:
                        tf = (inst.tax_factor(store.node) if inst is not None else 1.0)
                        if soc is not None:
                            tf *= soc.tax_policy_factor(store.node)
                        assessed = int(assessed * tf)
                    if assessed > 0:
                        assessed_by_payer[payer] = assessed_by_payer.get(payer, 0) + assessed
                        gross_assessed += assessed
                cap_left = cfg['cap'] if cfg['cap'] is not None else None
                paid_by = {}
                for payer in sorted(assessed_by_payer):
                    net = (assessed_by_payer[payer] * cfg['eff_ppm']) // 1_000_000
                    pay = min(net, max(0, sim.wallets[payer]))
                    if cap_left is not None:
                        pay = min(pay, cap_left)
                        cap_left -= pay
                    if pay > 0:
                        sim.wallets[payer] -= pay
                        sim.wallets[treasury_w] += pay
                        paid_by[payer] = pay
                self.collected_total += sum(paid_by.values())
                if gross_assessed or paid_by:
                    note('fiscal_tax', actor, 'Взимание налога с выпуска',
                         polity=actor, treasury=treasury_w, assessed=gross_assessed, collected=sum(paid_by.values()),
                         paid_by=paid_by, efficiency=cfg['efficiency'], cap=cfg['cap'])

            # 2. Периодический денежный сбор с поселений
            ml = cfg['money_levy']
            if ml is not None and turn >= ml['starts'] and (turn - ml['starts']) % ml['interval'] == 0:
                paid_by = {}
                assessed_total = 0
                for node in held:
                    if node not in sim.settlements.sites:
                        continue
                    payer = sim.stores[sim.settlements.sites[node].store].owner
                    if payer not in sim.wallets or payer == treasury_w:
                        continue
                    amount_node = ml['amount'] if inst is None else int(ml['amount'] * inst.tax_factor(node))
                    assessed_total += amount_node
                    pay = min(amount_node, max(0, sim.wallets[payer]))
                    if pay > 0:
                        sim.wallets[payer] -= pay
                        sim.wallets[treasury_w] += pay
                        paid_by[payer] = paid_by.get(payer, 0) + pay
                self.collected_total += sum(paid_by.values())
                note('fiscal_levy', actor, 'Периодический денежный сбор с поселений',
                     polity=actor, treasury=treasury_w, assessed=assessed_total, collected=sum(paid_by.values()), paid_by=paid_by)

            # 3. Натуральная подать между складами (сумма товара в мире неизменна)
            kl = cfg['in_kind_tribute']
            if kl is not None and turn >= kl['starts'] and (turn - kl['starts']) % kl['interval'] == 0:
                dst = sim.stores[kl['store']]
                moved = {}
                total_units = 0
                for node in held:
                    if node not in sim.settlements.sites:
                        continue
                    src_key = sim.settlements.sites[node].store
                    src = sim.stores[src_key]
                    if src.resource != dst.resource or src_key == kl['store']:
                        continue
                    free = max(0, src.grain - sim.trade.reserved_stock(src_key))
                    take = min(kl['per_settlement'], free)
                    if take > 0:
                        src.grain -= take
                        dst.grain += take
                        moved[node] = take
                        total_units += take
                note('fiscal_tribute', actor, 'Перенос натуральной подати на склад казны',
                     polity=actor, store=kl['store'], resource=dst.resource, total=total_units, by_node=moved)

            # 4. Расходы казны
            exp = cfg['expenses']
            items = []
            nodes_held = self._held_nodes(actor)
            army_people = 0
            if sim.units is not None:
                army_people = sum(sum(f.troops.values()) for f in sim.units.forms.values() if f.owner == actor)
            fort_count = 0
            forts = getattr(sim, 'fortifications', None)
            if forts is not None and getattr(forts, 'sites', None):
                fort_count = sum(1 for node in forts.sites if self._holder(node) == actor)
            exp_defs = [
                ('admin', exp['admin_per_node'] * len(nodes_held), exp['recipients'].get('admin')),
                ('army', exp['army_per_soldier'] * army_people, exp['recipients'].get('army')),
                ('fort', exp['fort_per_site'] * fort_count, exp['recipients'].get('fort')),
                ('court', exp['court_cost'], exp['recipients'].get('court')),
            ]
            for p in exp['projects']:
                if turn % p['interval'] == 0:
                    exp_defs.append((f'project:{p["name"]}', p['cost'], p['recipient']))
            for name, due, recipient in exp_defs:
                if due <= 0:
                    continue
                pay = min(due, max(0, sim.wallets[treasury_w]))
                short = due - pay
                if pay > 0:
                    sim.wallets[treasury_w] -= pay
                    if recipient is not None and recipient != treasury_w:
                        sim.wallets[recipient] += pay
                    elif recipient is None:
                        self.external_total += pay
                        sim.money_external -= pay
                        note('fiscal_external', actor, 'Внешнее списание расходов казны из денежного оборота',
                             polity=actor, item=name, amount=pay)
                items.append({'item': name, 'due': due, 'paid': pay, 'unpaid': short,
                              'recipient': recipient})
                self.spent_total += pay
            if items:
                note('fiscal_budget', actor, 'Исполнение бюджета расходов казны',
                     polity=actor, treasury=treasury_w, wallet=sim.wallets[treasury_w], items=items,
                     paid=sum(i['paid'] for i in items), unpaid=sum(i['unpaid'] for i in items))

        note('fiscal_state', 'fiscal', 'Снимок фискальных итогов за ход', turn=turn, snapshot=self._state_dict())

    # --- Снимок и восстановление ---

    def _state_dict(self):
        return {'collected': self.collected_total, 'spent': self.spent_total, 'external': self.external_total}

    def _set_state(self, state):
        self.collected_total = state['collected']
        self.spent_total = state['spent']
        self.external_total = state['external']

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning):
        require(isinstance(state, dict) and set(state) == {'collected', 'spent', 'external'}
                and all(integer(v) for v in state.values()), 'Некорректный снимок fiscal')
        collected, spent, external = 0, 0, 0
        last = None
        for record in journal:
            rows = [e for e in record['entries'] if e['kind'] == 'fiscal_state']
            require(len(rows) == 1 and rows[0]['turn'] == record['turn'], 'Должен быть один fiscal_state за ход')
            for e in record['entries']:
                kind = e['kind']
                if kind in ('fiscal_duty',):
                    collected += e['amount']
                elif kind in ('fiscal_tax', 'fiscal_levy'):
                    collected += e['collected']
                elif kind == 'fiscal_budget':
                    spent += e['paid']
                elif kind == 'fiscal_external':
                    external += e['amount']
            last = rows[0]['snapshot']
        for e in planning:
            if e['kind'] == 'fiscal_duty':
                collected += e['amount']
            elif e['kind'] in ('fiscal_tax', 'fiscal_levy'):
                collected += e['collected']
            elif e['kind'] == 'fiscal_budget':
                spent += e['paid']
            elif e['kind'] == 'fiscal_external':
                external += e['amount']
            elif e['kind'] == 'fiscal_state':
                last = e['snapshot']
        expected = {'collected': collected, 'spent': spent, 'external': external}
        require(state == expected and (last is None or last == expected),
                'Фискальный снимок расходится с событиями журнала')
        self._set_state(state)
        return external

    def visible(self, actor):
        if actor not in self.polities:
            return {}
        cfg = self.polities[actor]
        return {'polity': actor, 'treasury': self.polities[actor]['treasury'],
                'held_nodes': self._held_nodes(actor),
                'wallet': self.sim.wallets.get(self.polities[actor]['treasury'], 0),
                'production_tax_rate': cfg['production_tax']['rate'] if cfg['production_tax'] else 0,
                'collected_total': self.collected_total, 'spent_total': self.spent_total}
