"""Сезонный приход зерна в склады."""

from datetime import date, timedelta

from model import integer, require


class GrainHarvests:
    def __init__(self, start, days_per_turn, stores, schedule):
        require(isinstance(schedule, dict), 'grain_harvests: нужен календарь по складам')
        self.start = start
        self.days_per_turn = days_per_turn
        self.schedule = {}
        months = {str(month) for month in range(1, 13)}
        for key, batches in schedule.items():
            require(key in stores and stores[key].resource == 'grain'
                    and isinstance(batches, dict) and batches and batches.keys() <= months
                    and all(integer(amount, 1) for amount in batches.values()),
                    f'{key}: укажите зерновой склад и положительные партии по месяцам')
            self.schedule[key] = {int(month): amount for month, amount in batches.items()}

    def arrivals(self, store, first_turn, last_turn):
        if store not in self.schedule or first_turn > last_turn:
            return
        first_day = self.start + timedelta(days=self.days_per_turn * (first_turn - 1))
        last_day = self.start + timedelta(days=self.days_per_turn * last_turn - 1)
        for year in range(first_day.year, last_day.year + 1):
            for month, amount in sorted(self.schedule[store].items()):
                day = date(year, month, 1)
                if first_day <= day <= last_day:
                    yield (day - self.start).days // self.days_per_turn + 1, amount

    def total_through(self, turn):
        if not self.schedule or not turn:
            return 0
        last = self.start + timedelta(days=self.days_per_turn * turn - 1)
        total = 0
        for batches in self.schedule.values():
            for month, amount in batches.items():
                first_year = self.start.year + int((month, 1) < (self.start.month, self.start.day))
                last_year = last.year - int(month > last.month)
                total += max(0, last_year - first_year + 1) * amount
        return total

    def advance(self, turn, stores, note):
        for key in sorted(self.schedule):
            for _, amount in self.arrivals(key, turn, turn):
                store = stores[key]
                store.grain += amount
                note('grain_harvest', key, 'Принят местный урожай',
                     owner=store.owner, node=store.node, amount=amount)
