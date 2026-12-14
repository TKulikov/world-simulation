"""Прочность, гарнизон и работы в узлах региональной карты."""

from collections import Counter
from dataclasses import asdict, dataclass

from world_simulation.core.model import (
    combat_points, combat_rating, combat_value, integer, named_records, require,
)
from world_simulation.forces.fortification_sites import read_sites
from world_simulation.forces.troops import rounded


@dataclass(frozen=True)
class Repair:
    store: str
    cost: int
    amount: int | float


@dataclass
class SiteState:
    level: int
    progress: int = 0


class Fortifications:
    def __init__(self, simulation, repairs):
        self.sim = simulation
        require(simulation.map is not None and simulation.units is not None,
                'Укрепления требуют региональной карты и формирований')
        self.sites = read_sites(simulation)
        self.states = {node: SiteState(site.level) for node, site in self.sites.items()}
        self.damage_taken = {node: combat_points(site.damage) for node, site in self.sites.items() if site.damage}
        self.repairs = named_records({'fortification_repairs': repairs}, 'fortification_repairs', Repair)
        self.worked = set()
        for node, repair in self.repairs.items():
            require(node in simulation.nodes and (node in self.sites or self.capacity(node) > 0)
                    and isinstance(repair.store, str) and repair.store in simulation.stores
                    and simulation.stores[repair.store].node == node
                    and integer(repair.cost, 1) and combat_rating(repair.amount) and repair.amount > 0,
                    f'{node}: для ремонта нужны укрепления, местный склад, стоимость и сила ремонта')

    def current(self, node):
        state = self.states[node]
        return self.sites[node].levels[state.level - 1] if state.level else None

    def next_level(self, node):
        index = self.states[node].level
        levels = self.sites[node].levels
        return levels[index] if index < len(levels) else None

    def capacity(self, node):
        if node in self.sites:
            level = self.current(node)
            return combat_points(level.durability) if level else 0
        return combat_points(self.sim.map['places'][node].get('defense_bonus', 0))

    def remaining(self, node):
        return self.capacity(node) - self.damage_taken.get(node, 0)

    def available_people(self, key):
        units = self.sim.units
        unit = units.units[key]
        if unit.target is not None or unit.missed_streak or not units.battles.ready(key):
            return 0
        return units.troops.engaged(units.forms[key], combat_points(unit.readiness))

    def garrison(self, node, owner):
        units = self.sim.units
        return sum(self.available_people(key) for key in units.units
                   if units.forms[key].node == node and units.forms[key].owner == owner)

    def defense(self, node, people):
        if node not in self.sites:
            return self.sim.settlements.defense(node, self.remaining(node))
        level = self.current(node)
        if level is None or people < level.garrison_minimum:
            return 0
        staffed = min(people, level.garrison_capacity)
        # Все ограничения применяются до единственного округления в десятых.
        return self.sim.settlements.defense(node, combat_points(level.defense_bonus) * self.remaining(node) * staffed,
                                            self.capacity(node) * level.garrison_capacity)

    def condition(self, node, people=None):
        if node not in self.sites:
            return dict(defense=combat_value(self.defense(node, 0)))
        if people is None:
            people = self.garrison(node, self.sim.units.node_holder(node))
        return dict(durability=combat_value(self.remaining(node)), garrison=people,
                    defense=combat_value(self.defense(node, people)))

    def damage(self, node, amount, note, *, park=None):
        if not self.remaining(node):
            return 0
        points = combat_points(amount)
        details = {}
        if node in self.sites and park is not None:
            level = self.current(node)
            resistance = level.resistance_by_park.get(park, level.resistance)
            points = rounded(points * (100 - resistance), 100)
            details = dict(park=park, incoming=amount, resistance=resistance)
        applied = min(self.remaining(node), points)
        if applied <= 0:
            if details:
                note('fortification_damage', node, 'Прочность укреплений не изменилась',
                     damage=0, **details, **self.condition(node))
            return 0
        self.damage_taken[node] = self.damage_taken.get(node, 0) + applied
        note('fortification_damage', node, 'Укрепления повреждены',
             damage=combat_value(applied), **details, **self.condition(node))
        return combat_value(applied)

    def maintain(self, note):
        """Содержание построенного уровня после выдачи снабжения, до боя за узел."""
        self.worked.clear()
        for node, site in sorted(self.sites.items()):
            level = self.current(node)
            if (not level or not level.upkeep or not self.remaining(node)
                    or self.sim.scales.focus.get(node) == 'pf2e'):
                continue
            holder = self.sim.units.node_holder(node)
            store = self.sim.stores[site.store]
            if holder == store.owner and self.sim.issue_inventory(site.store, level.upkeep):
                note('fortification_upkeep', node, 'Оплачено содержание укреплений',
                     store=site.store, spent=level.upkeep)
            else:
                lost = min(self.remaining(node), combat_points(level.wear))
                self.damage_taken[node] = self.damage_taken.get(node, 0) + lost
                note('fortification_wear', node, 'Износ укреплений без содержания',
                     store=site.store, reason='control' if holder != store.owner else 'stock',
                     damage=combat_value(lost), **self.condition(node))

    def local_crew(self, key, node):
        units = self.sim.units
        form = units.forms[key]
        return (form.node == node and units.node_holder(node) == form.owner
                and units.units[key].target is None and units.battles.ready(key)
                and key not in units.marches and key not in units.battles.assaults
                and self.sim.scales.focus.get(node) != 'pf2e')

    def report_damage(self, previous, note):
        """Одно донесение держателю о потерях прочности, оставшихся после ремонта."""
        for node in sorted(self.sites):
            lost = self.damage_taken.get(node, 0) - previous.get(node, 0)
            holder = self.sim.units.node_holder(node)
            if lost > 0 and holder is not None:
                note('fortification_report', holder, 'Укрепления требуют ремонта', node=node,
                     lost=combat_value(lost), durability=combat_value(self.remaining(node)))

    def options(self, key, actor):
        """Доступ к местным работам без прогноза подвоза, боя и расхода на этом ходу."""
        form = self.sim.units.forms[key]
        node = form.node
        if node not in self.sites or actor != form.owner or not self.local_crew(key, node):
            return []
        options = []
        site = self.sites[node]
        if self.next_level(node) and self.sim.stores[site.store].owner == actor:
            options.append('build_fort')
        repair = self.repairs.get(node)
        if repair and node in self.damage_taken and self.sim.stores[repair.store].owner == actor:
            options.append('repair_fort')
        return options

    def build(self, key, order, note):
        node = order.target
        if node != self.sim.units.forms[key].node or 'build_fort' not in self.options(key, order.authority):
            return False
        target = self.next_level(node)
        site = self.sites[node]
        crew = self.available_people(key)
        build = target.build
        if node in self.worked:
            reason = 'busy'
        elif self.damage_taken.get(node):
            reason = 'damaged'
        elif self.sim.units.units[key].missed_streak:
            reason = 'supply'
        elif crew < build.workers:
            reason = 'workers'
        elif not self.sim.issue_inventory(site.store, build.cost):
            reason = 'stock'
        else:
            state = self.states[node]
            self.worked.add(node)
            state.progress += 1
            note('fortification_work', node, 'Завершена строительная смена', unit=key,
                 store=site.store, spent=build.cost, workers=build.workers, level=state.level + 1,
                 name=target.name, progress=state.progress, turns=build.turns)
            if state.progress == build.turns:
                state.level += 1
                state.progress = 0
                note('fortification_built', node, 'Завершено строительство укреплений',
                     unit=key, name=target.name, level=state.level, **self.condition(node))
            return True
        note('fortification_work_blocked', node, 'Строительная смена не состоялась', unit=key, reason=reason)
        return False

    def repair(self, key, order, note):
        sim = self.sim
        units = sim.units
        form, unit = units.forms[key], units.units[key]
        node = order.target
        repair = self.repairs.get(node)
        if node in self.sites and 'repair_fort' not in self.options(key, order.authority):
            return False
        if (repair is None or node != form.node or unit.target is not None or not units.battles.ready(key)
                or unit.missed_streak or sim.scales.focus.get(node) == 'pf2e'):
            return False
        holder = units.node_holder(node)
        damage = self.damage_taken.get(node, 0)
        store = sim.stores[repair.store]
        if (holder != form.owner or store.owner != form.owner or not damage
                or not sim.issue_inventory(repair.store, repair.cost)):
            return False
        restored = min(damage, combat_points(repair.amount))
        if damage == restored:
            del self.damage_taken[node]
        else:
            self.damage_taken[node] = damage - restored
        note('fortification_repaired', node, 'Укрепления отремонтированы',
             unit=key, store=repair.store, spent=repair.cost, repaired=combat_value(restored),
             **self.condition(node))
        return True

    def snapshot(self):
        damage = dict(self.damage_taken)
        if not self.sites:
            return damage
        return {'damage': damage, 'sites': {node: asdict(state) for node, state in self.states.items()}}

    def describe(self, node, actor, people):
        state = self.states[node]
        data = dict(level=state.level, progress=state.progress,
                    damage=combat_value(self.damage_taken.get(node, 0)), **self.condition(node, people))
        level = self.current(node)
        if level:
            data.update(name=level.name, max_durability=level.durability, defense_bonus=level.defense_bonus,
                        resistance=level.resistance, garrison_minimum=level.garrison_minimum,
                        garrison_capacity=level.garrison_capacity,
                        vacancies=max(0, level.garrison_capacity - data['garrison']))
            if level.upkeep:
                data.update(upkeep=level.upkeep, wear=level.wear)
            if actor is None and level.resistance_by_park:
                data['resistance_by_park'] = dict(level.resistance_by_park)
        target = self.next_level(node)
        if target:
            data['next'] = dict(name=target.name, defense_bonus=target.defense_bonus,
                                durability=target.durability, resistance=target.resistance,
                                garrison_capacity=target.garrison_capacity,
                                garrison_minimum=target.garrison_minimum, **asdict(target.build))
            if target.upkeep:
                data['next'].update(upkeep=target.upkeep, wear=target.wear)
        store = self.sites[node].store
        if store and (actor is None or self.sim.stores[store].owner == actor):
            data['materials'] = self.materials(store)
        repair = self.repairs.get(node)
        if repair and (actor is None or self.sim.stores[repair.store].owner == actor):
            data['repair'] = dict(cost=repair.cost, amount=repair.amount, **self.materials(repair.store))
        return data

    def materials(self, key):
        store = self.sim.stores[key]
        return dict(store=key, resource=store.resource, available=store.grain - self.sim.trade.reserved_stock(key))

    def summary(self, actor=None):
        result = {}
        if actor is None:
            result = {node: {'damage': combat_value(damage), 'defense': combat_value(self.defense(node, 0))}
                      for node, damage in sorted(self.damage_taken.items()) if node not in self.sites}
        if not self.sites:
            return result
        units = self.sim.units
        holders = {node: units.node_holder(node) for node in self.sites}
        people = Counter()
        for key in units.units:
            form = units.forms[key]
            if form.owner == holders.get(form.node) and actor in (None, form.owner):
                people[form.node] += self.available_people(key)
        for node, holder in sorted(holders.items()):
            if actor is None or holder == actor:
                result[node] = self.describe(node, actor, people[node])
        return result

    def restore(self, state, journal=()):
        if self.sites:
            require(isinstance(state, dict) and state.keys() == {'damage', 'sites'},
                    'Некорректный формат состояния укреплений')
            sites = named_records(state, 'sites', SiteState)
            require(sites.keys() == self.sites.keys(), 'Изменился список площадок укреплений')
            self.states = sites
            for node, saved in sites.items():
                site = self.sites[node]
                repair = self.repairs.get(node)
                require((site.store is None or self.sim.stores[site.store].node == node)
                        and (repair is None or self.sim.stores[repair.store].node == node),
                        f'{node}: изменилось положение склада укреплений')
                require(integer(saved.level, site.level) and saved.level <= len(site.levels)
                        and integer(saved.progress), f'{node}: некорректный уровень или прогресс укреплений')
                target = self.next_level(node)
                require(saved.progress < (target.build.turns if target else 1),
                        f'{node}: некорректный прогресс укреплений')
            state = state['damage']
        require(isinstance(state, dict)
                and all(node in self.sim.nodes and integer(damage, 1) and damage <= self.capacity(node)
                        for node, damage in state.items()), 'Некорректное состояние укреплений')
        self.damage_taken = dict(state)
        if self.sites:
            self.check_history(journal)

    def check_history(self, journal):
        shifts = dict.fromkeys(self.sites, 0)
        damage = {node: combat_points(site.damage) for node, site in self.sites.items()}
        expenses = Counter()
        for turn in journal:
            worked = set()
            for event in turn['entries']:
                node = event['subject']
                if node not in self.sites:
                    continue
                if event['kind'] in ('fortification_work', 'fortification_upkeep', 'fortification_repaired'):
                    repair = self.repairs.get(node)
                    store = self.sites[node].store
                    if event['kind'] == 'fortification_repaired':
                        store = repair.store if repair else None
                    require(store and event.get('store') == store and integer(event.get('spent'), 1),
                            f'{node}: неверный расход на укрепления в журнале')
                    expenses[store] += event['spent']
                if event['kind'] == 'fortification_work':
                    require(node not in worked, f'{node}: повтор строительной смены')
                    worked.add(node)
                    shifts[node] += 1
                elif event['kind'] in ('fortification_damage', 'fortification_wear'):
                    require(combat_rating(event.get('damage')), 'Некорректный урон в журнале')
                    damage[node] += combat_points(event['damage'])
                elif event['kind'] == 'fortification_repaired':
                    require(combat_rating(event.get('repaired')), 'Некорректный ремонт в журнале')
                    damage[node] -= combat_points(event['repaired'])
        for node, site in self.sites.items():
            state = self.states[node]
            built = sum(level.build.turns for level in site.levels[site.level:state.level])
            require(shifts[node] == built + state.progress and damage[node] == self.damage_taken.get(node, 0),
                    f'{node}: состояние укреплений расходится с журналом')
        require(all(self.sim.stores[key].issued >= spent for key, spent in expenses.items()),
                'Выдача склада не покрывает расход на укрепления')
