"""Необратимые инвалиды, демобилизованные из строя, и их трудовая отдача."""

from world_simulation.core.model import integer, require


def clean_nested(data):
    return {key: {name: value for name, value in sorted(row.items()) if value}
            for key, row in sorted(data.items()) if any(value for value in row.values())}


class DisabledPool:
    def __init__(self, sim, work_factor=0.5):
        self.sim = sim
        require(type(work_factor) in (int, float) and 0 <= work_factor <= 1
                and round(work_factor, 3) == work_factor,
                'disabled_work_factor: число 0..1 с точностью до тысячных')
        self.factor_milli = int(round(work_factor * 1000))
        self.persons = {}
        self.work_milli = {}
        self.produced = {}

    def add(self, owner, kind, count):
        if count <= 0:
            return
        row = self.persons.setdefault(owner, {})
        row[kind] = row.get(kind, 0) + count

    def kinds_for_resource(self, resource):
        return {kind for kind, troop in self.sim.units.troops.types.items()
                if troop.recruit_from == resource}

    def persons_for_resource(self, resource):
        kinds = self.kinds_for_resource(resource)
        return sum(count for row in self.persons.values() for kind, count in row.items() if kind in kinds)

    def produced_for_resource(self, resource):
        return sum(row.get(resource, 0) for row in self.produced.values())

    def _labor_plan(self):
        return self._plan_from(self.persons, self.work_milli)

    def advance(self, note):
        plan, new_milli = self._labor_plan()
        council = self.sim.council
        self.work_milli = new_milli
        for (owner, resource), (amount, people) in sorted(plan.items()):
            council.resources[owner][resource] += amount
            council.net_production[resource] = council.net_production.get(resource, 0) + amount
            row = self.produced.setdefault(owner, {})
            row[resource] = row.get(resource, 0) + amount
            note('disabled_labor', owner, 'Отдача труда демобилизованных инвалидов',
                 owner=owner, resource=resource, amount=amount, people=people)

    def summary(self):
        people = sum(count for row in self.persons.values() for count in row.values())
        produced = sum(value for row in self.produced.values() for value in row.values())
        return {'people': people, 'work_factor': self.factor_milli / 1000, 'produced': produced}

    def snapshot(self):
        return {
            'persons': clean_nested(self.persons),
            'work_milli': clean_nested(self.work_milli),
            'produced': clean_nested(self.produced),
        }

    def _apply_adds(self, entries, persons):
        for entry in entries:
            kind_name = entry['kind']
            if kind_name == 'care_outcome':
                owner = entry['owner']
                for kind, count in entry['disabled'].items():
                    require(kind in self.sim.units.troops.types and integer(count, 1),
                            'Некорректная инвалидность в исходе лечения')
                    persons.setdefault(owner, {})[kind] = persons.setdefault(owner, {}).get(kind, 0) + count
            elif kind_name == 'unit_sick_invalid':
                owner = entry['owner']
                for kind, count in entry['troop_losses'].items():
                    require(kind in self.sim.units.troops.types and integer(count, 1),
                            'Некорректная инвалидность от болезни')
                    persons.setdefault(owner, {})[kind] = persons.setdefault(owner, {}).get(kind, 0) + count

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) == {'persons', 'work_milli', 'produced'},
                'Некорректное состояние реестра инвалидов')
        persons, work_milli, produced = {}, {}, {}
        for record in journal:
            self._apply_adds(record['entries'], persons)
            plan, expected_milli = self._plan_from(persons, work_milli)
            labor_events = [e for e in record['entries'] if e['kind'] == 'disabled_labor']
            actual_plan = {(e['owner'], e['resource']): (e['amount'], e['people']) for e in labor_events}
            require(len(labor_events) == len(actual_plan) and actual_plan == plan
                    and all(integer(e.get('amount'), 1) and integer(e.get('people'), 1) for e in labor_events),
                    'Отдача труда инвалидов расходится с расчётом')
            work_milli = expected_milli
            produced = {owner: dict(row) for owner, row in produced.items()}
            for (owner, resource), (amount, _) in plan.items():
                produced.setdefault(owner, {})[resource] = produced.get(owner, {}).get(resource, 0) + amount
        expected = {'persons': clean_nested(persons), 'work_milli': work_milli,
                    'produced': clean_nested(produced)}
        require(state == expected, 'Реестр инвалидов расходится с журналом')
        self.persons = {owner: dict(row) for owner, row in expected['persons'].items()}
        self.work_milli = {owner: dict(row) for owner, row in expected['work_milli'].items()}
        self.produced = {owner: dict(row) for owner, row in expected['produced'].items()}

    def _plan_from(self, persons, work_milli):
        sim = self.sim
        grouped = {}
        for owner, row in persons.items():
            for kind, count in row.items():
                resource = sim.units.troops.types[kind].recruit_from
                if resource and resource in sim.council.resources.get(owner, {}):
                    grouped[(owner, resource)] = grouped.get((owner, resource), 0) + count
        plan = {}
        new_milli = {}
        for (owner, resource), people in sorted(grouped.items()):
            milli = work_milli.get(owner, {}).get(resource, 0) + people * self.factor_milli
            amount = milli // 1000
            new_milli.setdefault(owner, {})[resource] = milli % 1000
            if amount:
                plan[(owner, resource)] = (amount, people)
        return plan, clean_nested(new_milli)
