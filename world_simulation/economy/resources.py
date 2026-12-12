"""Физические партии кристаллов и мана, привязанная к источнику."""

from dataclasses import dataclass, field

from world_simulation.core.model import integer, named_records, require


CRYSTALS = frozenset({'crystal', 'dead_crystal', 'singularity'})


@dataclass
class Mine:
    store: str
    remaining: int
    batch: int
    interval: int
    starts: int = 1


@dataclass
class Source:
    node: str
    owner: str
    capacity: int
    available: int
    access: list[str] = field(default_factory=list)
    recovery: int = 0


class Resources:
    def __init__(self, data, stores, nodes, actors):
        self.mines = named_records(data, 'mines', Mine) if 'mines' in data else {}
        self.sources = named_records(data, 'mana_sources', Source) if 'mana_sources' in data else {}
        self.spent = {key: 0 for key in self.sources}
        self.recovered = {key: 0 for key in self.sources}
        self.destroyed: dict[str, int] = {}
        self.initial_mana = {key: source.available for key, source in self.sources.items()}
        for key, mine in self.mines.items():
            require(mine.store in stores and stores[mine.store].resource in CRYSTALS
                    and integer(mine.remaining) and integer(mine.batch, 1)
                    and integer(mine.interval, 1) and integer(mine.starts, 1), f'{key}: некорректная добыча')
        for key, source in self.sources.items():
            require(source.node in nodes and source.owner in actors and integer(source.capacity, 1)
                    and integer(source.available) and source.available <= source.capacity
                    and integer(source.recovery) and isinstance(source.access, list)
                    and all(actor in actors for actor in source.access), f'{key}: некорректный источник маны')

    def advance(self, turn, stores, note, blocked=(), *, allows_output=None):
        for key, mine in sorted(self.mines.items()):
            if key in blocked or turn < mine.starts or (turn - mine.starts) % mine.interval:
                continue
            amount = min(mine.remaining, mine.batch)
            if amount:
                if allows_output is not None and not allows_output(mine.store, amount, 'extraction', mine=key):
                    continue
                mine.remaining -= amount
                store = stores[mine.store]
                store.grain += amount
                note('extraction', key, 'Добыта партия', store=mine.store, resource=store.resource, amount=amount)
        for key, source in self.sources.items():
            recovered = min(source.recovery, source.capacity - source.available)
            source.available += recovered
            self.recovered[key] += recovered

    def known_mana(self, actor):
        return {key: source.available for key, source in self.sources.items()
                if actor == source.owner or actor in source.access}

    def spend_mana(self, key, amount) -> int:
        source = self.sources[key]
        spent = min(amount, source.available)
        source.available -= spent
        self.spent[key] += spent
        return spent

    def balance_ok(self):
        return all(0 <= source.available <= source.capacity
                   and source.available + self.spent[key] == self.initial_mana[key] + self.recovered[key]
                   for key, source in self.sources.items())

    def snapshot(self):
        return {'ore': {key: mine.remaining for key, mine in self.mines.items()},
                'mana': {key: source.available for key, source in self.sources.items()},
                'spent': dict(self.spent), 'recovered': dict(self.recovered),
                **({'destroyed': dict(self.destroyed)} if self.destroyed else {})}

    def restore(self, snapshot):
        require(set(snapshot['ore']) == set(self.mines)
                and all(set(snapshot[key]) == set(self.sources) for key in ('mana', 'spent', 'recovered'))
                and all(integer(value) for values in snapshot.values() for value in values.values()),
                'Некорректное состояние кристаллов или маны')
        for key, amount in snapshot['ore'].items():
            self.mines[key].remaining = amount
        for key, amount in snapshot['mana'].items():
            self.sources[key].available = amount
        self.destroyed = snapshot.get('destroyed', {})
        require(self.destroyed.keys() <= CRYSTALS, 'Некорректный вид утраченной партии')
        self.spent = snapshot['spent']
        self.recovered = snapshot['recovered']
        require(self.balance_ok(), 'Нарушен баланс источника маны')
