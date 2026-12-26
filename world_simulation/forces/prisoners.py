"""Пленные по войне и исходной стороне. В строй они могут вернуться через новый набор."""

from collections import Counter


def take_counts(counts, limit):
    left = limit
    taken = {}
    for kind in sorted(counts):
        number = min(left, counts[kind])
        if number > 0:
            taken[kind] = number
            left -= number
        if left <= 0:
            break
    remaining = Counter(counts) - Counter(taken)
    return dict(sorted(taken.items())), dict(sorted(remaining.items()))


class Prisoners:
    def __init__(self, units):
        self.units = units
        self.held = {}

    def capture(self, key, war, captor, reason, note):
        units = self.units
        form = units.forms[key]
        troops = dict(form.troops)
        people = sum(troops.values())
        self.held.setdefault((war, form.owner), Counter()).update(troops)
        units.set_composition(key, units.troops.with_counts(form, {}))
        units.contacts.clear_losses(key)
        note('unit_captured', key, 'Оставшиеся бойцы попали в плен',
             war=war, owner=form.owner, captor=captor, node=form.node, reason=reason,
             troops=troops, branches=units.troops.by_branch(troops), people=people)
        commander = units.simulation.allegiances.commander(key, form.owner)
        for actor in sorted({form.owner, commander}):
            note('field_report', actor, 'Бойцы попали в плен', war=war, unit=key,
                 node=form.node, captor=captor, people=people)
        note('field_report', captor, 'Приняты пленные', war=war, node=form.node,
             owner=form.owner, people=people)

    def release(self, note):
        sim = self.units.simulation
        for war, owner in sorted(self.held):
            if sim.wars.states[war].status != 'peace':
                continue
            troops = self.held.pop((war, owner))
            reserves = Counter()
            for kind, count in sorted(troops.items()):
                resource = self.units.troops.return_to_reserve(sim.council, owner, kind, count)
                if resource:
                    reserves[resource] += count
            people = sum(troops.values())
            note('prisoners_released', owner, 'Пленные освобождены при заключении мира',
                 war=war, troops=dict(troops), people=people, reserves=dict(reserves),
                 demobilized=people - sum(reserves.values()))
            captor = next(side for side in sim.wars.rules[war].parties if side != owner)
            note('field_report', captor, 'Пленные отпущены при заключении мира',
                 war=war, owner=owner, released=people)

    def exchange(self, war, owner, limit, note, accord, index, start):
        held = self.held.get((war, owner))
        if not held or limit <= 0:
            return 0
        troops, remaining = take_counts(held, limit)
        if remaining:
            self.held[(war, owner)] = Counter(remaining)
        else:
            del self.held[(war, owner)]
        reserves = {}
        for kind, count in troops.items():
            resource = self.units.troops.return_to_reserve(self.units.simulation.council, owner, kind, count)
            if resource:
                reserves[resource] = reserves.get(resource, 0) + count
        people = sum(troops.values())
        note('prisoners_exchanged', owner, 'Пленные возвращены по обмену до мира',
             war=war, troops=troops, people=people, reserves=dict(sorted(reserves.items())),
             demobilized=people - sum(reserves.values()), accord=accord, start=start, index=index)
        captor = next(side for side in self.units.simulation.wars.rules[war].parties if side != owner)
        note('field_report', captor, 'Пленные переданы по обмену', war=war, owner=owner,
             released=people, accord=accord)
        return people

    def snapshot(self):
        result = {}
        for (war, owner), counts in sorted(self.held.items()):
            result.setdefault(war, {})[owner] = dict(counts)
        return result

    def visible(self, actor):
        result = {}
        for (war, owner), counts in sorted(self.held.items()):
            if actor not in self.units.simulation.wars.rules[war].parties:
                continue
            row = result.setdefault(war, {})
            if actor == owner:
                row['own'] = dict(counts)
            else:
                row['held'] = sum(counts.values())
        return result
