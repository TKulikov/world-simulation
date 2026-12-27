"""Сезонный приход зерна в склады."""

from datetime import date, timedelta

from world_simulation.core.model import integer, require


class GrainHarvests:
    def __init__(self, start, days_per_turn, stores, schedule, factor_fn=None):
        self.factor_fn = factor_fn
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
                    batch_turn = (day - self.start).days // self.days_per_turn + 1
                    if self.factor_fn is not None:
                        amount_out = int(round(amount * self.factor_fn(store, batch_turn)))
                        if amount_out <= 0:
                            continue
                        yield batch_turn, amount_out
                    else:
                        yield batch_turn, amount

    def total_through(self, store, turn):
        if self.factor_fn is not None:
            return sum(amount for _, amount in self.arrivals(store, 1, turn))
        if store not in self.schedule or not turn:
            return 0
        last = self.start + timedelta(days=self.days_per_turn * turn - 1)
        total = 0
        for month, amount in self.schedule[store].items():
            first_year = self.start.year + int((month, 1) < (self.start.month, self.start.day))
            last_year = last.year - int(month > last.month)
            total += max(0, last_year - first_year + 1) * amount
        return total
