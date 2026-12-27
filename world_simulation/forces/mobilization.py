"""Мобилизация и демобилизация: население, занятость, казна, срок службы и баланс людей."""

from collections import Counter

from world_simulation.core.model import integer, require


class Mobilization:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) == {'sites'}
                and isinstance(data['sites'], dict) and data['sites'],
                'mobilization: нужен непустой объект sites')
        require(sim.council is not None and sim.units is not None and sim.units.troops.types,
                'mobilization требует council, units и troop_types')
        units = sim.units
        self.sites_rules = {}
        self.rules = {}
        self.workers = {}
        for node, row in sorted(data['sites'].items()):
            require(node in sim.nodes and node in units.reinforcements.sites
                    and isinstance(row, dict)
                    and set(row) <= {'troop', 'workers', 'money_per_person', 'service_turns', 'settlement'}
                    and isinstance(row.get('troop'), str) and row['troop'] in units.reinforcements.sites[node],
                    f'{node}: мобилизация задаётся для вида troop из reinforcement_sites')
            kind = row['troop']
            site = units.reinforcements.sites[node][kind]
            terms = site.recruitment
            require(terms is not None and row['troop'] in units.troops.types,
                    f'{node}: для мобилизации нужен ресурсный набор по типу войск')
            troop = units.troops.types[kind]
            workers = row.get('workers', 0)
            money = row.get('money_per_person', 0)
            service = row.get('service_turns')
            settlement = row.get('settlement')
            require(integer(workers) and integer(money)
                    and (service is None or integer(service, 1))
                    and (settlement is None or settlement in sim.settlements.sites),
                    f'{node}: некорректные workers, money_per_person, service_turns или settlement')
            pools = sim.council.resources
            owners_to_check = {terms.actor, *terms.authorized}
            require(all(owner in pools and terms.resource in pools[owner] for owner in owners_to_check),
                    f'{node}: ресурс набора должен существовать у владельца резерва и разрешённых сторон')
            require(workers <= pools[terms.actor][terms.resource]
                    - sim.council.retained[terms.actor].get(terms.resource, 0),
                    f'{node}: workers не могут превышать свободный резерв')
            if money:
                require(terms.actor in sim.wallets, f'{node}: получатель оплаты набора должен быть в wallets')
            rule = {'troop': kind, 'resource': terms.resource, 'actor': terms.actor,
                    'workers': workers, 'money_per_person': money,
                    'service_turns': service, 'settlement': settlement}
            self.sites_rules[node] = rule
            self.rules[(node, kind)] = rule
            self.workers[node] = workers
            pools[terms.actor][terms.resource] -= workers
            sim.council.net_production[terms.resource] = (
                sim.council.net_production.get(terms.resource, 0) - workers)

        for form in sim.units.forms.values():
            for kind, count in (form.troops or {}).items():
                if count <= 0:
                    continue
                resource = units.troops.types[kind].recruit_from
                if resource in {r['resource'] for r in self.sites_rules.values()}:
                    require(resource in sim.council.resources.get(form.owner, {}),
                            'Все владельцы строя с ресурсом мобилизации должны иметь этот ресурс в council')

        self.cohorts = {}
        self.paid = {}
        self.kinds_by_resource = {
            resource: {kind for kind, troop in units.troops.types.items()
                       if troop.recruit_from == resource}
            for resource in {rule['resource'] for rule in self.sites_rules.values()}
        }
        self.initial_totals = {
            resource: sim.council.initial_resources.get(resource, 0)
            + self._formation_count(kinds) for resource, kinds in self.kinds_by_resource.items()
        }

    def _formation_count(self, kinds):
        return sum(count for form in self.sim.units.forms.values() if form.troops
                   for kind, count in form.troops.items() if kind in kinds)

    def limit_people(self, node, kind, people, owner):
        rule = self.rules.get((node, kind))
        if rule is None:
            return people, None
        if rule['resource'] not in self.sim.council.resources.get(owner, {}):
            return 0, 'reserve'
        bounds = []
        if rule['settlement'] is not None and self.sim.settlements is not None:
            bounds.append(('population', self.sim.settlements.population(rule['settlement'])))
            dem = getattr(self.sim, 'demography', None)
            if dem is not None:
                bounds.append(('labor', dem.working_people(rule['settlement'])))
            labor_mod = getattr(self.sim, 'labor', None)
            if labor_mod is not None and (rule['settlement'] or node) in self.sim.nodes:
                bounds.append(('labor', labor_mod.free_for_new(rule['settlement'] or node, 'military')))
        if rule['money_per_person']:
            bounds.append(('money', max(0, self.sim.wallets.get(owner, 0) // rule['money_per_person'])))
        limit, reason = people, None
        if bounds:
            b_reason, b_cap = min(bounds, key=lambda item: item[1])
            limit = min(people, max(0, b_cap))
            reason = b_reason if limit <= 0 else None
        war_support = getattr(self.sim, 'war_support', None)
        if war_support is not None:
            limit, s_reason = war_support.limit_recruitment(node, limit, owner)
            if s_reason is not None:
                reason = s_reason
        return limit, (reason if limit <= 0 else None)

    def charge(self, node, kind, people, payer, note, unit_key):
        rule = self.rules.get((node, kind))
        if rule is None or not rule['money_per_person']:
            return True
        amount = rule['money_per_person'] * people
        payee = rule['actor']
        if self.sim.wallets.get(payer, 0) < amount or payee not in self.sim.wallets:
            return False
        self.sim.wallets[payer] -= amount
        self.sim.wallets[payee] += amount
        note('mobilization_payment', unit_key, 'Оплата мобилизационного набора из казны',
             node=node, troop=kind, people=people, amount=amount, payer=payer, payee=payee)
        return True

    @staticmethod
    def _consume_cohort(cohorts, unit_key, removed):
        rows = cohorts.get(unit_key, [])
        remaining = []
        to_remove = Counter(removed)
        for row in sorted(rows, key=lambda item: item['due']):
            kind = row['kind']
            take = min(row['people'], to_remove.get(kind, 0))
            left = row['people'] - take
            to_remove[kind] -= take
            if left > 0:
                remaining.append({'kind': kind, 'people': left, 'due': row['due']})
        remaining.sort(key=lambda item: item['due'])
        if remaining:
            cohorts[unit_key] = remaining
        else:
            cohorts.pop(unit_key, None)

    def on_merge(self, target, absorbed):
        if absorbed not in self.cohorts:
            return
        rows = self.cohorts.pop(absorbed) + self.cohorts.get(target, [])
        self.cohorts[target] = sorted(rows, key=lambda item: item['due'])

    def _apply_event(self, entry, turn, cohorts, paid, *, live, note):
        kind = entry['kind']
        unit_key = entry['subject']
        if kind == 'mobilization_payment':
            paid[unit_key] = {'amount': entry['amount'], 'payer': entry['payer'], 'payee': entry['payee']}
        elif kind == 'unit_reinforced':
            rule = self.rules.get((entry.get('node'), entry.get('troop')))
            if rule is not None and rule['service_turns'] is not None:
                cohorts.setdefault(unit_key, []).append({
                    'kind': entry['troop'], 'people': entry['people'],
                    'due': turn + rule['service_turns'],
                })
            paid.pop(unit_key, None)
        elif kind == 'unit_reinforcement_cancelled':
            record = paid.pop(unit_key, None)
            if record is not None and live:
                payer, payee = record['payer'], record['payee']
                amount = min(record['amount'], self.sim.wallets.get(payee, 0))
                if amount > 0:
                    self.sim.wallets[payee] -= amount
                    self.sim.wallets[payer] += amount
                    note('mobilization_refunded', unit_key, 'Возврат оплаты отменённого пополнения',
                         amount=amount, payer=payer, payee=payee)
        elif kind == 'mobilization_discharged':
            self._consume_cohort(cohorts, unit_key, entry['removed'])

    def advance(self, note):
        units = self.sim.units
        cohorts, paid = self.cohorts, self.paid
        for entry in list(self.sim.current):
            if entry['kind'] in ('mobilization_payment', 'unit_reinforced',
                                 'unit_reinforcement_cancelled'):
                self._apply_event(entry, self.sim.turn, cohorts, paid, live=True, note=note)

        turn = self.sim.turn
        for unit_key in sorted(list(cohorts)):
            rows = cohorts[unit_key]
            if unit_key not in units.units:
                del cohorts[unit_key]
                continue
            due = [row for row in rows if row['due'] <= turn]
            if not due:
                continue
            form = units.forms[unit_key]
            avail = Counter(form.troops or {})
            to_return = {}
            removed = Counter()
            for row in sorted(due, key=lambda item: item['due']):
                kind, count = row['kind'], row['people']
                removed[kind] += count
                take = min(count, avail[kind])
                avail[kind] -= take
                if take:
                    to_return[kind] = to_return.get(kind, 0) + take
            self._consume_cohort(cohorts, unit_key, removed)
            if to_return:
                if self.sim.service is not None:
                    self.sim.service.on_discharge(unit_key, to_return, note)
                counts = Counter(form.troops) - Counter(to_return)
                units.set_composition(unit_key, units.troops.with_counts(form, dict(counts)))
                reserves = {}
                for kind, count in sorted(to_return.items()):
                    resource = units.troops.return_to_reserve(self.sim.council, form.owner, kind, count)
                    if resource:
                        reserves[resource] = reserves.get(resource, 0) + count
                people = sum(to_return.values())
                note('mobilization_discharged', unit_key, 'Демобилизация по окончанию срока службы',
                     owner=form.owner, node=form.node, troops=dict(sorted(to_return.items())),
                     removed=dict(sorted(removed.items())), people=people,
                     reserves=dict(sorted(reserves.items())),
                     demobilized=people - sum(reserves.values()))

    def _history_sum(self, category, kinds):
        history = self.sim.contacts.balance.history
        return sum(counts.get(kind, 0) for counts in (
            row.get(category, {}) for row in history.values()) for kind in kinds)

    def ledger(self, resource):
        sim = self.sim
        units = sim.units
        kinds = self.kinds_by_resource[resource]
        employed = sum(rule['workers'] for rule in self.sites_rules.values()
                       if rule['resource'] == resource)
        pool = sum(pool.get(resource, 0) for pool in sim.council.resources.values())
        formation = self._formation_count(kinds)
        prisoners = sum(count for counts in units.retreats.prisoners.held.values()
                        for kind, count in counts.items() if kind in kinds)
        wounded_care = (sum(count for batch in sim.care.batches.values()
                            for kind, count in batch['troops'].items() if kind in kinds)
                        if sim.care is not None else 0)
        wounded_settlement = (sum(count for state in sim.settlements.states.values()
                                  for pool in state.wounded.values()
                                  for kind, count in pool.items() if kind in kinds)
                              if sim.settlements is not None else 0)
        casualties = self._history_sum('casualties', kinds)
        desertions = self._history_sum('desertions', kinds)
        total = (employed + pool + formation + prisoners + wounded_care
                 + wounded_settlement + casualties + desertions)
        result = {
            'employed': employed, 'pool': pool, 'formation': formation,
            'prisoners': prisoners, 'wounded': wounded_care + wounded_settlement,
            'casualties': casualties, 'desertions': desertions,
            'total': total, 'initial': self.initial_totals[resource],
        }
        disease = getattr(sim, 'disease', None)
        pool_disabled = getattr(sim, 'disabled_pool', None)
        if disease is not None:
            sick_n = sum(count for row in disease.sick.values()
                         for kind, count in row.items() if kind in kinds)
            dead_n = self._history_sum('disease_deaths', kinds)
            result['sick'] = sick_n
            result['disease_deaths'] = dead_n
            total += sick_n + dead_n
        if pool_disabled is not None:
            disabled_n = sum(count for row in pool_disabled.persons.values()
                             for kind, count in row.items() if kind in kinds)
            made = pool_disabled.produced_for_resource(resource)
            result['disabled'] = disabled_n
            result['produced'] = made
            total += disabled_n
        result['total'] = total
        return result

    def balanced(self):
        return all(row['total'] == row['initial'] + row.get('produced', 0) for row in (
            self.ledger(resource) for resource in self.kinds_by_resource))

    def snapshot(self):
        return {
            'workers': {node: count for node, count in sorted(self.workers.items()) if count},
            'cohorts': {unit: [dict(row) for row in rows]
                        for unit, rows in sorted(self.cohorts.items())},
            'paid': {unit: dict(row) for unit, row in sorted(self.paid.items())},
        }

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) == {'workers', 'cohorts', 'paid'},
                'Некорректное состояние мобилизации в сохранении')
        expected_workers = {node: count for node, count in sorted(self.workers.items()) if count}
        require(state['workers'] == expected_workers, 'Занятость мобилизации расходится со сценарием')
        cohorts, paid = {}, {}
        for record in journal:
            turn = record['turn']
            for entry in record['entries']:
                if entry['kind'] in ('mobilization_payment', 'unit_reinforced',
                                     'unit_reinforcement_cancelled', 'mobilization_discharged'):
                    self._apply_event(entry, turn, cohorts, paid, live=False, note=None)
        require(isinstance(state['cohorts'], dict) and isinstance(state['paid'], dict)
                and cohorts == state['cohorts'] and paid == state['paid'],
                'Сроки службы или оплата мобилизации расходятся с журналом')
        self.cohorts = {unit: [dict(row) for row in rows] for unit, rows in cohorts.items()}
        self.paid = {unit: dict(row) for unit, row in paid.items()}

    def summary(self, actor=None):
        rows = []
        for node, rule in sorted(self.sites_rules.items()):
            if actor is not None and rule['actor'] != actor:
                continue
            row = {'node': node, 'troop': rule['troop'], 'workers': rule['workers'],
                   'money_per_person': rule['money_per_person']}
            if rule['settlement'] is not None and self.sim.settlements is not None:
                row['population'] = self.sim.settlements.population(rule['settlement'])
                dem = getattr(self.sim, 'demography', None)
                if dem is not None:
                    row['labor'] = dem.working_people(rule['settlement'])
            if actor is None or rule['actor'] == actor:
                row['resource'] = rule['resource']
            rows.append(row)
        result = {'sites': rows}
        if actor is None:
            result['ledger'] = {resource: self.ledger(resource)
                                for resource in sorted(self.kinds_by_resource)}
        return result
