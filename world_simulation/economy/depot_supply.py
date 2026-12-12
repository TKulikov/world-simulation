"""Пополнение профильных складов из местных товарных запасов."""

from dataclasses import dataclass

from world_simulation.core.model import integer, named_records, require


@dataclass(frozen=True)
class Replenishment:
    store: str
    cost: int
    amount: int


class DepotSupply:
    def __init__(self, sim, scenario):
        self.sim = sim
        self.rules = (named_records(scenario, 'depot_replenishment', Replenishment)
                      if 'depot_replenishment' in scenario else {})
        for key, rule in self.rules.items():
            require(key in sim.depots and isinstance(rule.store, str) and rule.store in sim.stores
                    and integer(rule.cost, 1) and integer(rule.amount, 1)
                    and sim.depots[key].node == sim.stores[rule.store].node
                    and sim.depots[key].owner == sim.stores[rule.store].owner,
                    f'{key}: depot_replenishment требует местный склад того же владельца и положительные партии')
        self.batches = dict.fromkeys(self.rules, 0)

    def requested(self, store):
        return sum(rule.cost for key, rule in self.rules.items()
                   if rule.store == store
                   and self.sim.depots[key].owner == self.sim.stores[store].owner)

    def advance(self):
        sim = self.sim
        for key, rule in sorted(self.rules.items()):
            store, depot = sim.stores[rule.store], sim.depots[key]
            if store.owner != depot.owner or not sim.issue_inventory(rule.store, rule.cost):
                continue
            depot.stock += rule.amount
            self.batches[key] += 1
            sim.note('depot_replenished', key, 'Профильный склад получил обеспечение',
                     node=depot.node, owner=depot.owner, store=rule.store, resource=store.resource,
                     spent=rule.cost, profile=depot.profile, amount=rule.amount, stock=depot.stock)

    def totals(self):
        totals = {}
        for key, count in self.batches.items():
            profile = self.sim.depots[key].profile
            totals[profile] = totals.get(profile, 0) + count * self.rules[key].amount
        return totals

    def restore(self, state, completed):
        require(isinstance(state, dict) and state.keys() == self.rules.keys()
                and all(integer(count) and count <= completed for count in state.values()),
                'Некорректный учёт пополнения профильных складов')
        self.batches = dict(state)
