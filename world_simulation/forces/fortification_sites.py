"""Сценарные уровни укреплений. Номер 0 означает площадку без постройки."""

from dataclasses import dataclass, field, replace

from world_simulation.core.model import combat_rating, integer, named_records, require


@dataclass(frozen=True)
class Construction:
    turns: int
    cost: int
    workers: int


@dataclass(frozen=True)
class FortLevel:
    name: str
    defense_bonus: int | float
    durability: int | float
    garrison_capacity: int
    garrison_minimum: int = 1
    resistance: int = 0
    resistance_by_park: dict[str, int] = field(default_factory=dict)
    build: Construction | None = None
    upkeep: int = 0
    wear: int | float = 0


@dataclass(frozen=True)
class FortSite:
    levels: list[FortLevel]
    level: int = 1
    damage: int | float = 0
    store: str | None = None


def _level(node, number, record, parks):
    label = f'fortifications.{node}.levels[{number - 1}]'
    level = named_records({label: {node: record}}, label, FortLevel)[node]
    require(isinstance(level.name, str) and level.name.strip()
            and combat_rating(level.defense_bonus) and level.defense_bonus > 0
            and combat_rating(level.durability) and level.durability > 0,
            f'{label}: нужны название, положительные defense_bonus и durability')
    require(integer(level.garrison_capacity, 1) and integer(level.garrison_minimum, 1)
            and level.garrison_minimum <= level.garrison_capacity,
            f'{label}: минимум гарнизона должен быть в пределах garrison_capacity')
    require(integer(level.resistance) and level.resistance <= 100
            and isinstance(level.resistance_by_park, dict)
            and all(park in parks and integer(value) and value <= 100
                    for park, value in level.resistance_by_park.items()),
            f'{label}: resistance и resistance_by_park требуют целых процентов 0–100 и известных парков')
    require(integer(level.upkeep) and combat_rating(level.wear)
            and bool(level.upkeep) == bool(level.wear),
            f'{label}: для содержания нужны положительные upkeep и wear вместе')
    if level.build is not None:
        build = named_records({'build': {node: level.build}}, 'build', Construction)[node]
        require(all(integer(value, 1) for value in (build.turns, build.cost, build.workers)),
                f'{label}: для build нужны целые положительные turns, cost и workers')
        level = replace(level, build=build)
    return level


def read_sites(simulation):
    data = simulation.scenario
    if 'fortifications' not in data:
        return {}
    sites = named_records(data, 'fortifications', FortSite)
    parks = data.get('siege_parks', {})
    require(isinstance(parks, dict), 'siege_parks: ожидается объект')
    for node, site in sites.items():
        require(node in simulation.nodes and isinstance(site.levels, list) and site.levels
                and integer(site.level) and site.level <= len(site.levels),
                f'{node}: для fortifications нужны известный узел, список levels и допустимый level')
        levels = [_level(node, i, raw, parks) for i, raw in enumerate(site.levels, 1)]
        require(all(level.build is not None for level in levels[site.level:]),
                f'{node}: для каждого следующего уровня нужен build')
        if site.store is not None or any(level.build or level.upkeep for level in levels):
            require(isinstance(site.store, str) and site.store in simulation.stores
                    and simulation.stores[site.store].node == node,
                    f'{node}: для строительства и содержания нужен местный склад store')
        initial = levels[site.level - 1] if site.level else None
        require(combat_rating(site.damage) and site.damage <= (initial.durability if initial else 0),
                f'{node}: начальный damage превышает прочность или имеет неверный формат')
        place = simulation.map['places'][node]
        require('defense_bonus' not in place or place['defense_bonus'] == (initial.defense_bonus if initial else 0),
                f'{node}: defense_bonus карты должен совпадать с начальным уровнем укреплений')
        require(all(place.get('siege_reduction', 0) <= level.defense_bonus for level in levels),
                f'{node}: siege_reduction превышает defense_bonus одного из уровней')
        sites[node] = replace(site, levels=levels)
    return sites
