"""Извлекаемые партии на складах и восполняемые источники ресурсов."""

from dataclasses import dataclass, field

from world_simulation.core.compat import (
    legacy_resource_state_key, legacy_sources_field, source_loss_text, source_spend_event, source_spend_text,
)
from world_simulation.core.model import integer, named_records, require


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
    resource: str | None = None


class Resources:
    def __init__(self, data, stores, nodes, actors):
        from world_simulation.core.compat import LEGACY_EXTRACT_RESOURCES

        raw_extract = data.get('extractable_resources', sorted(LEGACY_EXTRACT_RESOURCES))
        raw_losable = data.get('losable_resources', sorted(LEGACY_EXTRACT_RESOURCES))
        for label, raw in (('extractable_resources', raw_extract), ('losable_resources', raw_losable)):
            require(isinstance(raw, list) and raw and all(isinstance(item, str) and item for item in raw),
                    f'{label}: ожидается непустой список имён ресурсов')
        self.extractable = frozenset(raw_extract)
        self.crisis_losable = frozenset(raw_losable)
        self.losable = self.crisis_losable | {store.resource for store in stores.values()}
        self.generic = any(key in data for key in ('resource_sources', 'extractable_resources', 'losable_resources'))
        self.spend_event = source_spend_event(self.generic)
        self.spend_text = source_spend_text(self.generic)
        self.loss_text = source_loss_text(self.generic)
        self.state_key = legacy_resource_state_key()
        self.mines = named_records(data, 'mines', Mine) if 'mines' in data else {}
        self.sources = (named_records(data, legacy_sources_field(), Source)
                        if legacy_sources_field() in data else {})
        if 'resource_sources' in data:
            extra = named_records(data, 'resource_sources', Source)
            require(not (set(extra) & set(self.sources)), 'Повторный ключ источника ресурса')
            self.sources.update(extra)
        self.spent = {key: 0 for key in self.sources}
        self.recovered = {key: 0 for key in self.sources}
        self.destroyed: dict[str, int] = {}
        self.initial_available = {key: source.available for key, source in self.sources.items()}
        for key, mine in self.mines.items():
            require(mine.store in stores and stores[mine.store].resource in self.extractable
                    and integer(mine.remaining) and integer(mine.batch, 1)
                    and integer(mine.interval, 1) and integer(mine.starts, 1), f'{key}: некорректная добыча')
        for key, source in self.sources.items():
            require(source.node in nodes and source.owner in actors and integer(source.capacity, 1)
                    and integer(source.available) and source.available <= source.capacity
                    and integer(source.recovery) and isinstance(source.access, list)
                    and (source.resource is None or isinstance(source.resource, str) and source.resource)
                    and all(actor in actors for actor in source.access), f'{key}: некорректный источник ресурса')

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

    def accessible_sources(self, actor):
        return {key: source.available for key, source in self.sources.items()
                if actor == source.owner or actor in source.access}

    def spend_source(self, key, amount) -> int:
        source = self.sources[key]
        spent = min(amount, source.available)
        source.available -= spent
        self.spent[key] += spent
        return spent

    def known_mana(self, actor):
        return self.accessible_sources(actor)

    def spend_mana(self, key, amount) -> int:
        return self.spend_source(key, amount)

    def balance_ok(self):
        return all(0 <= source.available <= source.capacity
                   and source.available + self.spent[key] == self.initial_available[key] + self.recovered[key]
                   for key, source in self.sources.items())

    def snapshot(self):
        return {'ore': {key: mine.remaining for key, mine in self.mines.items()},
                self.state_key: {key: source.available for key, source in self.sources.items()},
                'spent': dict(self.spent), 'recovered': dict(self.recovered),
                **({'destroyed': dict(self.destroyed)} if self.destroyed else {})}

    def restore(self, snapshot):
        require(isinstance(snapshot, dict)
                and set(snapshot) in ({'ore', self.state_key, 'spent', 'recovered'},
                                      {'ore', self.state_key, 'spent', 'recovered', 'destroyed'})
                and set(snapshot['ore']) == set(self.mines)
                and all(set(snapshot[key]) == set(self.sources) for key in (self.state_key, 'spent', 'recovered'))
                and all(integer(value) for values in snapshot.values() for value in values.values()),
                'Некорректное состояние добычи или источников ресурса')
        for key, amount in snapshot['ore'].items():
            self.mines[key].remaining = amount
        for key, amount in snapshot[self.state_key].items():
            self.sources[key].available = amount
        self.destroyed = snapshot.get('destroyed', {})
        require(self.destroyed.keys() <= self.losable, 'Некорректный вид утраченной партии')
        self.spent = snapshot['spent']
        self.recovered = snapshot['recovered']
        require(self.balance_ok(), 'Нарушен баланс источника ресурса')
