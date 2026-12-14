"""Условия жизни поселения и изменения за одну фазу хода."""

from dataclasses import asdict, dataclass, replace

from world_simulation.core.model import integer, named_records, require
from world_simulation.forces.troops import rounded


@dataclass(frozen=True)
class Morale:
    initial: int
    crisis_at: int
    siege_loss: int
    isolation_loss: int
    civilian_shortage_loss: int
    garrison_shortage_loss: int
    recovery: int


@dataclass(frozen=True)
class Occupation:
    displaced: int
    return_per_turn: int


@dataclass(frozen=True)
class Settlement:
    store: str
    population: int
    people_per_unit: int
    morale: Morale
    occupation: Occupation | None = None

    @property
    def demand(self):
        return -(-self.population // self.people_per_unit)


def read_settlements(sim, data):
    if 'settlements' not in data:
        return {}
    require(sim.map is not None and 'units' in data,
            'settlements требует региональной карты и формирований')
    sites = named_records(data, 'settlements', Settlement)
    for node, site in sites.items():
        require(node in sim.nodes and isinstance(site.store, str) and site.store in sim.stores
                and sim.stores[site.store].node == node
                and sim.stores[site.store].owner == sim.map['places'][node].get('owner'),
                f'{node}: нужен местный склад владельца поселения на карте')
        require(integer(site.population, 1) and integer(site.people_per_unit, 1),
                f'{node}: нужны положительные целые population и people_per_unit')
        store = sim.stores[site.store]
        require(store.issue_per_turn in (0, site.demand),
                f'{node}: issue_per_turn должен соответствовать потребности жителей ({site.demand})')
        # Этой же нормой пользуются прогноз поставок и обычная выдача после разгрузки.
        store.issue_per_turn = site.demand
        morale = named_records({'morale': {node: site.morale}}, 'morale', Morale)[node]
        require(all(integer(value) and value <= 100 for value in asdict(morale).values())
                and morale.crisis_at < morale.initial,
                f'{node}: morale требует целых значений 0–100 и crisis_at ниже initial')
        occupation = None
        if site.occupation is not None:
            occupation = named_records({'occupation': {node: site.occupation}}, 'occupation', Occupation)[node]
            require(integer(occupation.displaced, 1) and occupation.displaced <= site.population
                    and integer(occupation.return_per_turn, 1),
                    f'{node}: для occupation нужны displaced в пределах населения и положительный return_per_turn')
        sites[node] = replace(site, morale=morale, occupation=occupation)
    return sites


@dataclass
class SettlementState:
    holder: str
    morale: int
    siege_turns: int = 0
    isolation_turns: int = 0
    crisis: bool = False
    unserved: int = 0
    shortage_turns: int = 0
    unserved_person_turns: int = 0
    occupied_since: int | None = None
    displaced: int = 0

    def feed(self, site, issued):
        self.unserved = max(0, site.population - site.people_per_unit * issued)
        self.unserved_person_turns += self.unserved
        self.shortage_turns = self.shortage_turns + 1 if self.unserved else 0

    def advance(self, site, besieged, isolated, garrison, unsupplied):
        self.siege_turns = self.siege_turns + 1 if besieged else 0
        self.isolation_turns = self.isolation_turns + 1 if isolated else 0
        rules = site.morale
        losses = dict(siege=rules.siege_loss if besieged else 0,
                      isolation=rules.isolation_loss if isolated else 0,
                      civilians=rounded(rules.civilian_shortage_loss * self.unserved, site.population),
                      garrison=rounded(rules.garrison_shortage_loss * unsupplied, garrison) if garrison else 0)
        if not besieged and not self.unserved and not unsupplied:
            self.morale = min(rules.initial, self.morale + rules.recovery)
        elif garrison:
            self.morale = max(0, self.morale - sum(losses.values()))
        return losses if garrison else dict.fromkeys(losses, 0)

    def change_control(self, site, turn, holder, owner):
        if self.holder != holder:
            self.morale = site.morale.initial
            self.siege_turns = self.isolation_turns = 0
            self.crisis = False
        self.holder = holder
        self.occupied_since = turn if holder != owner else None
        if self.occupied_since and site.occupation:
            self.displaced = min(site.population, self.displaced + site.occupation.displaced)

    def finish(self, site, *, besieged, paused, defended, changed):
        if not besieged:
            self.siege_turns = self.isolation_turns = 0
        self.crisis = (self.siege_turns > 0 and not paused and defended
                       and self.morale <= site.morale.crisis_at)
        if self.displaced and not (besieged or paused or changed or self.unserved):
            returned = min(self.displaced, site.occupation.return_per_turn)
            self.displaced -= returned
            return returned
        return 0
