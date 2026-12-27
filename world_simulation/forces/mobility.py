"""Профили боевых и гарнизонных свойств формирований поверх способа хода."""

from dataclasses import dataclass

from world_simulation.core.model import require


@dataclass(frozen=True)
class Profile:
    locomotion: str
    assault: bool
    garrison: bool
    march: bool


DEFAULTS = {
    'ground': Profile('ground', True, True, True),
    'flight': Profile('flight', False, False, False),
    'naval': Profile('naval', False, False, False),
}


class MobilityProfiles:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'profiles', 'units'},
                'movement_domains: допустимы поля profiles и units')
        raw_profiles = data.get('profiles', {})
        assigned = data.get('units', {})
        require(isinstance(raw_profiles, dict) and isinstance(assigned, dict),
                'movement_domains: profiles и units должны быть объектами')
        self.profiles = {}
        for name, row in raw_profiles.items():
            require(isinstance(name, str) and name and isinstance(row, dict)
                    and set(row) <= {'locomotion', 'assault', 'garrison', 'march'},
                    f'{name}: некорректный профиль подвижности')
            locomotion = row.get('locomotion', 'ground')
            require(locomotion in DEFAULTS, f'{name}: неизвестный способ хода {locomotion}')
            base = DEFAULTS[locomotion]
            flags = {key: row.get(key, getattr(base, key))
                     for key in ('assault', 'garrison', 'march')}
            require(all(type(value) is bool for value in flags.values()), f'{name}: флаги профиля должны быть bool')
            profile = Profile(locomotion, flags['assault'], flags['garrison'], flags['march'])
            require(not profile.march or profile.locomotion == 'ground',
                    f'{name}: многорёберный марш возможен только для способа хода ground')
            self.profiles[name] = profile
        roster = sim.units
        for key, name in assigned.items():
            require(roster is not None and key in roster.units and name in self.profiles,
                    f'movement_domains: неизвестный отряд или профиль {key}={name}')
        self.assigned = dict(assigned)
        self._profiles_by_locomotion = {
            'ground': DEFAULTS['ground'], 'flight': DEFAULTS['flight'], 'naval': DEFAULTS['naval'],
        }

    def profile(self, key):
        if key in self.assigned:
            return self.profiles[self.assigned[key]]
        unit = self.sim.units.units.get(key) if self.sim.units is not None else None
        locomotion = unit.mobility if unit is not None else 'ground'
        return self._profiles_by_locomotion.get(locomotion, DEFAULTS['ground'])

    def can_assault(self, key):
        return self.profile(key).assault

    def can_march(self, key):
        return self.profile(key).march

    def ground_capable(self, key):
        return self.profile(key).garrison
