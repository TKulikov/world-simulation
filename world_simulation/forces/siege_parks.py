"""Учтённые осадные парки и развёртывание на удерживаемых подходах."""

from dataclasses import asdict, dataclass

from world_simulation.core.model import combat_rating, integer, named_records, require


@dataclass(frozen=True)
class ParkDefinition:
    store: str
    damage: int | float
    cost: int
    deploy_turns: int


@dataclass(frozen=True)
class ParkDeployment:
    target: str
    edge: str
    owner: str
    opponent: str
    authority: str
    started: int
    ready_turn: int


class SiegeParks:
    def __init__(self, simulation, definitions):
        self.sim = simulation
        require(simulation.units is not None, 'siege_parks: нужны наземные формирования')
        self.units = simulation.units
        self.definitions = named_records({'siege_parks': definitions}, 'siege_parks', ParkDefinition)
        for key, definition in self.definitions.items():
            require(key in self.units.units and self.units.units[key].mobility == 'ground'
                    and isinstance(definition.store, str) and definition.store in simulation.stores
                    and combat_rating(definition.damage) and definition.damage > 0
                    and integer(definition.cost, 1) and integer(definition.deploy_turns, 1),
                    f'{key}: некорректный профиль осадного парка')
        self.active: dict[str, ParkDeployment] = {}

    def approaches(self, key, target, *, established=False):
        if key not in self.definitions or key not in self.units.units:
            return
        unit, form = self.units.units[key], self.units.forms[key]
        if (not self.units.battles.ready(key) or unit.target is not None or unit.missed_streak
                or key in self.units.contacts.holders.values()):
            return
        sieges = self.units.sieges
        for holder, siege in sorted(sieges.active.items()):
            if (siege.owner == form.owner and siege.target == target
                    and form.node in self.sim.edges[siege.edge].nodes and form.node != target
                    and sieges.can_hold(holder, siege)
                    and (not established or sieges.established.get(holder) == siege
                         and self.units.allowed(unit, siege.edge, form.owner))):
                yield siege

    def matches(self, key, deployment, *, established=False):
        return any((siege.edge, siege.owner, siege.opponent)
                   == (deployment.edge, deployment.owner, deployment.opponent)
                   for siege in self.approaches(key, deployment.target, established=established))

    def supplied(self, key):
        unit = self.units.units[key]
        return unit.reserve >= unit.upkeep or self.units.depot(self.units.forms[key], unit) is not None

    def deploy(self, key, order, note):
        if key in self.active or self.sim.fortifications is None:
            return False
        siege = next(self.approaches(key, order.target, established=True), None)
        if (siege is None or not self.supplied(key)
                or not self.sim.fortifications.remaining(order.target)):
            return False
        definition = self.definitions[key]
        deployment = ParkDeployment(order.target, siege.edge, siege.owner, siege.opponent, order.authority,
                                    order.turn, order.turn + definition.deploy_turns)
        self.active[key] = deployment
        note('park_deployed', key, 'Начато развёртывание осадного парка', **asdict(deployment))
        return True

    def use(self, key, order, note):
        deployment = self.active.get(key)
        if (deployment is None or order.target != deployment.target or order.turn < deployment.ready_turn
                or self.sim.scales.focus.get(order.target) == 'pf2e'
                or order.authority != deployment.authority or not self.matches(key, deployment, established=True)
                or not self.supplied(key) or not self.sim.fortifications.remaining(order.target)):
            return False
        definition = self.definitions[key]
        store = self.sim.stores[definition.store]
        if (store.node != self.units.forms[key].node or store.owner != deployment.owner
                or not self.sim.issue_inventory(definition.store, definition.cost)):
            return False
        damage = self.sim.fortifications.damage(order.target, definition.damage, note, park=key)
        note('park_used', key, 'Осадный парк применён', target=order.target,
             store=definition.store, resource=store.resource, amount=definition.cost, damage=damage)
        return True

    def cancel(self, key, note):
        deployment = self.active.pop(key, None)
        if deployment is not None:
            note('park_folded', key, 'Осадный парк снят с позиции', target=deployment.target, edge=deployment.edge)

    def valid(self, key, deployment):
        if not self.matches(key, deployment):
            return False
        form = self.units.forms[key]
        return deployment.authority == self.sim.allegiances.commander(key, form.owner)

    def prune(self, note):
        for key, deployment in sorted(self.active.items()):
            if not self.valid(key, deployment):
                self.cancel(key, note)

    def snapshot(self):
        return {key: asdict(deployment) for key, deployment in self.active.items()}

    def restore(self, state):
        active = named_records({'siege_parks': state}, 'siege_parks', ParkDeployment)
        require(all(key in self.definitions and integer(record.started, 1)
                    and record.started <= self.sim.turn
                    and integer(record.ready_turn, 1)
                    and record.ready_turn == record.started + self.definitions[key].deploy_turns
                    and self.valid(key, record) for key, record in active.items()),
                'Некорректное развёртывание осадного парка')
        self.active = active
