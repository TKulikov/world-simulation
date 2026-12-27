"""Численность, подготовка и штат обычных формирований."""

from collections import Counter
from dataclasses import dataclass, replace
from fractions import Fraction
import re

from world_simulation.core.model import (
    COMBAT_SCALE, combat_points, combat_rating, combat_value, integer, named_records, require,
)


STANDARD = 'standard'


@dataclass(frozen=True)
class TroopType:
    branch: str
    quality: int | Fraction
    speed: int | None = None
    exposure: int = 1
    recruit_from: str | None = None
    training_turns: int = 0
    rations: int = 1


def rounded(numerator, denominator):
    return (2 * numerator + denominator) // (2 * denominator)


def distribute(counts, total, weights):
    """Метод наибольших остатков с ограничением числом людей каждого типа."""
    result = {}
    remaining = dict(counts)
    while total and remaining:
        divisor = sum(weights[key] for key in remaining)
        shares = {key: divmod(total * weights[key], divisor) for key in remaining}
        full = [key for key, (quota, _) in shares.items() if quota >= remaining[key]]
        if full:
            for key in full:
                result[key] = remaining.pop(key)
                total -= result[key]
            continue
        extra = total - sum(quota for quota, _ in shares.values())
        for index, key in enumerate(sorted(shares, key=lambda k: (-shares[k][1], k))):
            number = shares[key][0] + (index < extra)
            if number:
                result[key] = number
        break
    return result


class TroopBalance:
    """Сверка фактического состава с приёмом и выбытием по журналу."""

    def __init__(self, troops, formations):
        self.troops = troops
        self.formations = formations
        self.expected, self.limits = self.totals()
        self.history = {}

    def totals(self):
        people, limits = Counter(), Counter()
        for form in self.formations.values():
            people.update(form.troops or {})
            limits.update(form.branch_limits or {})
        return people, limits

    @staticmethod
    def changes(events):
        # Донесения дублируют исход того же боя и не меняют численность.
        for event in events:
            if event['kind'] in ('battle', 'contact', 'battle_stage'):
                wounded_map = event.get('wounded_troops', {})
                for key, lost in event.get('troop_losses', {}).items():
                    wounded = wounded_map.get(key, {})
                    if not wounded:
                        yield key, 'casualties', lost
                    else:
                        fatal = {kind: count - wounded.get(kind, 0) for kind, count in lost.items()
                                 if count - wounded.get(kind, 0) > 0}
                        if fatal:
                            yield key, 'casualties', fatal
                        yield key, 'wounded', wounded
            elif event['kind'] == 'unit_desertion':
                yield event['subject'], 'desertions', event['troop_losses']
            elif event['kind'] in ('transport_losses', 'unit_casualties'):
                yield event['subject'], 'casualties', event['troop_losses']
            elif event['kind'] == 'unit_taken_prisoner':
                yield event['subject'], 'captured', event['troops']
            elif event['kind'] == 'unit_captured':
                yield event['subject'], 'captured', event['troops']
            elif event['kind'] == 'unit_disarmed':
                yield event['subject'], 'demobilized', event['troops']
            elif event['kind'] == 'mobilization_discharged':
                yield event['subject'], 'discharged', event['troops']
            elif event['kind'] == 'service_demobilized':
                yield event['subject'], 'demobilized', event['troops']
            elif event['kind'] == 'unit_reinforced':
                yield event['subject'], 'recruited', {event['troop']: event['people']}
            elif event['kind'] == 'unit_sick':
                yield event['subject'], 'sick', event['troop_losses']
            elif event['kind'] == 'unit_sick_return':
                yield event['subject'], 'sick_return', event['troops']
            elif event['kind'] == 'unit_disease_death':
                yield event['subject'], 'disease_deaths', event['troop_losses']
            elif event['kind'] == 'unit_sick_invalid':
                yield event['subject'], 'sick_invalid', event['troop_losses']

    def record(self, events, *, saved_forms=None):
        forms = self.formations if saved_forms is None else saved_forms
        for event in events:
            if event['kind'] == 'unit_produced':
                counts = event['troops']
                owner = event['owner']
                require(isinstance(owner, str) and self.troops.valid_counts(counts),
                        'Некорректные данные производства формирования в журнале')
                self.expected.update(counts)
                self.history.setdefault(owner, {}).setdefault('recruited', Counter()).update(counts)
                self.limits.update(event.get('branch_limits') or {})
        for key, category, counts in self.changes(events):
            require(key in forms and self.troops.valid_counts(counts),
                    'Некорректное изменение численности формирования')
            owner = forms[key].owner if saved_forms is None else forms[key]['owner']
            self.history.setdefault(owner, {}).setdefault(category, Counter()).update(counts)
            if category in ('recruited', 'sick_return'):
                self.expected.update(counts)
            elif category in ('disease_deaths', 'sick_invalid'):
                pass
            else:
                self.expected.subtract(counts)

    def restore(self, journal):
        for turn in journal:
            state = turn['state']
            forms = state.get('units', state['contacts'])['formations']
            self.record(turn['entries'], saved_forms=forms)

    def matches(self):
        people, limits = self.totals()
        # Для старых пунктов предельная численность определяется на месте набора.
        return (self.expected == people and all(self.limits[key] == limits[key]
                for key in (self.limits.keys() | limits.keys()) - {STANDARD}))

    def summary(self):
        """Сторона учитывается на ходу события, даже при последующей смене владельца."""
        current = {}
        for form in self.formations.values():
            if form.troops is not None:
                current.setdefault(form.owner, Counter()).update(form.troops)
        result = {}
        for owner in sorted(current.keys() | self.history.keys()):
            totals = {'headcount': current.get(owner, {}), **self.history.get(owner, {})}
            result[owner] = {
                'troops': self._rows(totals),
                'branches': self._rows({key: self.troops.by_branch(counts) for key, counts in totals.items()}),
            }
        return result

    @staticmethod
    def _rows(totals):
        categories = ('headcount', 'casualties', 'desertions', 'recruited')
        if 'captured' in totals:
            categories += ('captured',)
        if 'demobilized' in totals:
            categories += ('demobilized',)
        if 'discharged' in totals:
            categories += ('discharged',)
        if 'wounded' in totals:
            categories += ('wounded',)
        for extra in ('sick', 'sick_return', 'sick_invalid', 'disease_deaths'):
            if extra in totals:
                categories += (extra,)
        names = {name for counts in totals.values() for name in counts}
        return {name: {category: totals.get(category, {}).get(name, 0) for category in categories}
                for name in sorted(names)}


class Troops:
    def __init__(self, data):
        self.scale = data.get('troop_scale', COMBAT_SCALE)
        require(integer(self.scale, COMBAT_SCALE) and self.scale % COMBAT_SCALE == 0,
                'troop_scale: требуется положительное число бойцов, кратное десяти')
        self.types = named_records(data, 'troop_types', TroopType) if 'troop_types' in data else {}
        for key, troop in self.types.items():
            require(integer(troop.rations, 1), f'{key}: rations должно быть положительным целым числом')
            require(key.strip() and key != STANDARD and not key.startswith(f'{STANDARD}@')
                    and isinstance(troop.branch, str)
                    and troop.branch.strip() and troop.branch != STANDARD
                    and integer(troop.quality, 1) and integer(troop.exposure, 1)
                    and (troop.speed is None or integer(troop.speed, 1))
                    and integer(troop.training_turns)
                    and (troop.recruit_from is None and not troop.training_turns
                         or isinstance(troop.recruit_from, str) and troop.recruit_from.strip()),
                    f'{key}: некорректный профиль troop_types или занятое имя standard')
        self.types[STANDARD] = TroopType(STANDARD, 100)
        self.branches = {troop.branch for troop in self.types.values()}
        self.legacy_batches = {}

    def standard_batch(self, points, number):
        """Прежние пункты независимо задавали силу партии и число добровольцев."""
        quality = Fraction(100 * self.standard_count(points), number)
        if quality == 100:
            return STANDARD
        key = f'{STANDARD}@{quality}'
        self.types[key] = TroopType(STANDARD, quality)
        return key

    def known(self, key):
        if key in self.types:
            return True
        # Восстанавливаем только те уровни, которые разрешены старыми пунктами.
        if not isinstance(key, str) or not re.fullmatch(r'standard@[0-9]+(?:/[1-9][0-9]*)?', key):
            return False
        quality = Fraction(key.split('@')[1])
        for people, maximum in self.legacy_batches.items():
            points = quality * people / self.standard_count(100)
            if points.denominator == 1 and 0 < points <= maximum:
                return self.standard_batch(int(points), people) == key
        return False

    def valid_counts(self, counts):
        return (isinstance(counts, dict) and all(self.known(key) for key in counts)
                and all(integer(value, 1) for value in counts.values()))

    def by_branch(self, counts):
        result = Counter()
        for key, count in counts.items():
            result[self.types[key].branch] += count
        return dict(result)

    def return_to_reserve(self, council, owner, kind, count):
        """После выздоровления или освобождения люди возвращаются в резерв своего типа."""
        resource = self.types[kind].recruit_from
        if not resource or council is None or resource not in council.resources.get(owner, {}):
            return None
        council.resources[owner][resource] += count
        council.net_production[resource] = council.net_production.get(resource, 0) + count
        return resource

    def weight(self, counts):
        return sum(self.types[key].quality * count for key, count in counts.items())

    def combat(self, counts):
        if not counts:
            return 0
        points = rounded(self.weight(counts) * COMBAT_SCALE, self.scale * 100)
        return combat_value(max(1, points))

    def standard_count(self, points):
        return points * (self.scale // COMBAT_SCALE)

    def prepare(self, key, form, *, saved=False):
        if form.scale != 'ordinary':
            require(form.troops is None and form.branch_limits is None and combat_rating(form.combat)
                    and form.combat <= 3, f'{key}: состав доступен только для обычных формирований')
            return form
        counts = form.troops
        if counts is None:
            require(not saved and combat_rating(form.combat) and form.combat <= 3
                    and form.branch_limits is None, f'{key}: нужны troops или исходная боевая сила')
            number = self.standard_count(combat_points(form.combat))
            counts = {STANDARD: number} if number else {}
        require(self.valid_counts(counts), f'{key}: troops требует известные типы и целую численность')
        occupied = self.by_branch(counts)
        limits = form.branch_limits
        if limits is None and not saved:
            limits = occupied
        require(isinstance(limits, dict) and limits.keys() <= self.branches
                and all(integer(n, 1) for n in limits.values())
                and all(limits.get(branch, 0) >= n for branch, n in occupied.items()),
                f'{key}: branch_limits не соответствует составу')
        combat = self.combat(counts)
        require(form.combat is None and not saved or combat_rating(form.combat) and form.combat == combat,
                f'{key}: боевая сила combat не соответствует составу troops (ожидается {combat})')
        return replace(form, troops=counts, branch_limits=limits, combat=combat)

    def speed(self, form, unit):
        if not form.troops:
            return 0
        return min([unit.speed] + [self.types[key].speed for key in form.troops
                                   if self.types[key].speed is not None])

    def describe(self, form):
        number = sum(form.troops.values())
        return dict(headcount=number, troops=dict(form.troops), branches=self.by_branch(form.troops),
                    branch_limits=dict(form.branch_limits), combat=form.combat,
                    quality=rounded(self.weight(form.troops), number) if number else 0)

    def with_counts(self, form, counts, **changes):
        return replace(form, troops=dict(counts), combat=self.combat(counts), **changes)

    def losses(self, form, number, *, desertion=False):
        counts = form.troops
        weights = {key: n * (1 if desertion else self.types[key].exposure)
                   for key, n in counts.items()}
        lost = distribute(counts, number, weights)
        remaining = Counter(counts) - Counter(lost)
        return self.with_counts(form, remaining), lost

    def engaged(self, form, points):
        if not points:
            return 0
        return max(1, rounded(sum(form.troops.values()) * points, combat_points(form.combat)))
