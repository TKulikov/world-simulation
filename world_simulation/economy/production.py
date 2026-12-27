"""Выпуск на местные склады и его доступность при смене контроля."""

from dataclasses import dataclass

from world_simulation.core.model import integer, named_records, require
from world_simulation.forces.battles import OCCUPATION


@dataclass(frozen=True)
class ProductionSite:
    amount: int = 0
    interval: int = 1
    starts: int = 1

    def arrivals(self, first, last):
        first = max(first, self.starts)
        first += (self.starts - first) % self.interval
        if self.amount:
            for turn in range(first, last + 1, self.interval):
                yield turn, self.amount

    def total_through(self, turn):
        return self.amount * max(0, (turn - self.starts) // self.interval + 1)


class Production:
    def __init__(self, sim, scenario):
        self.sim = sim
        self.sites = (named_records(scenario, 'production_sites', ProductionSite)
                      if 'production_sites' in scenario else {})
        mine_stores = {mine.store for mine in sim.resources.mines.values()} if sim.resources else set()
        for key, site in self.sites.items():
            require(key in sim.stores and integer(site.amount) and integer(site.interval, 1)
                    and integer(site.starts, 1)
                    and (site.amount > 0 or (site.interval == site.starts == 1
                                             and (key in sim.harvests.schedule or key in mine_stores))),
                    f'{key}: production_sites требует существующий склад и выпуск, урожай или добычу')
        self.produced = dict.fromkeys(self.sites, 0)
        self.consumed_inputs: dict[str, int] = {}

    def foreign_holder(self, key):
        if key not in self.sites:
            return None
        sim = self.sim
        store = sim.stores[key]
        holder = sim.map['places'][store.node].get('owner') if sim.map is not None else None
        if sim.contacts is not None:
            holder = sim.contacts.claims.get(store.node, {}).get(OCCUPATION, holder)
        return holder if holder != store.owner else None

    def allows_output(self, key, amount, source, **details):
        disease = getattr(self.sim, 'disease', None)
        if disease is not None and disease.block_production(self.sim.stores[key].node):
            store = self.sim.stores[key]
            self.sim.note('production_blocked', key, 'Выпуск снижен из-за эпидемии в поселении',
                          owner=store.owner, holder=self.sim.units.node_holder(store.node),
                          node=store.node, resource=store.resource, amount=amount, source=source,
                          reason='disease', **details)
            return False
        covert = getattr(self.sim, 'covert', None)
        if covert is not None and covert.production_blocked(key):
            store = self.sim.stores[key]
            self.sim.note('production_blocked', key, 'Выпуск приостановлен после диверсии',
                          owner=store.owner, holder=self.sim.units.node_holder(store.node) if self.sim.units else store.owner,
                          node=store.node, resource=store.resource, amount=amount, source=source,
                          reason='sabotage', **details)
            return False
        policy = getattr(self.sim, 'occupation_policy', None)
        override = policy.production_allowed(key) if policy is not None else None
        if override is not None:
            if override:
                return True
            store = self.sim.stores[key]
            self.sim.note('production_blocked', key, 'Выпуск недоступен из-за условий удержания узла',
                          owner=store.owner, holder=self.sim.units.node_holder(store.node),
                          node=store.node, resource=store.resource, amount=amount,
                          source=source, reason='occupation_policy', **details)
            return False
        holder = self.foreign_holder(key)
        if holder is None:
            return True
        store = self.sim.stores[key]
        self.sim.note('production_blocked', key, 'Выпуск недоступен из-за контроля узла',
                      owner=store.owner, holder=holder, node=store.node, resource=store.resource,
                      amount=amount, source=source, **details)
        return False

    def receive(self, key, amount, kind, message):
        if not self.allows_output(key, amount, kind):
            return
        store = self.sim.stores[key]
        store.grain += amount
        if key in self.produced:
            self.produced[key] += amount
        details = {'resource': store.resource} if kind == 'production' else {}
        self.sim.note(kind, key, message, owner=store.owner, node=store.node, amount=amount, **details)

    def advance(self, turn):
        for key in sorted(self.sim.harvests.schedule):
            for _, amount in self.sim.harvests.arrivals(key, turn, turn):
                self.receive(key, amount, 'grain_harvest', 'Принят местный урожай')
        for key, site in sorted(self.sites.items()):
            for _, amount in site.arrivals(turn, turn):
                self.receive(key, amount, 'production', 'Принята партия местного выпуска')

    def arrivals(self, key, first, last):
        policy = getattr(self.sim, 'occupation_policy', None)
        override = policy.production_allowed(key) if policy is not None else None
        if (override is True) or (override is None and self.foreign_holder(key) is None):
            yield from self.sim.harvests.arrivals(key, first, last)
            if key in self.sites:
                yield from self.sites[key].arrivals(first, last)

    def totals(self, turn):
        totals = {}
        for key in self.sim.harvests.schedule.keys() - self.sites.keys():
            totals['grain'] = totals.get('grain', 0) + self.sim.harvests.total_through(key, turn)
        for key, amount in self.produced.items():
            resource = self.sim.stores[key].resource
            totals[resource] = totals.get(resource, 0) + amount
        rec = getattr(self.sim, 'recipes', None)
        if rec is not None:
            for resource, amount in rec.total_out.items():
                totals[resource] = totals.get(resource, 0) + amount
        return totals

    def restore(self, state, turn, journal=None, planning=()):
        dem = getattr(self.sim, 'demography', None)
        tiered = dem is not None and dem.tiers_cfg is not None and journal is not None
        sums = {}
        if tiered:
            batches = [record['entries'] for record in journal] + [planning]
            for entries in batches:
                for entry in entries:
                    if entry['kind'] in ('production', 'grain_harvest') and entry.get('subject') in self.sites:
                        sums[entry['subject']] = sums.get(entry['subject'], 0) + entry['amount']
        require(isinstance(state, dict) and state.keys() == self.sites.keys()
                and all(integer(amount) and (
                    amount == sums.get(key, 0) if tiered else
                    amount <= (self.sites[key].total_through(turn)
                               + self.sim.harvests.total_through(key, turn)))
                        for key, amount in state.items()), 'Некорректный учёт выпуска')
        self.produced = dict(state)
