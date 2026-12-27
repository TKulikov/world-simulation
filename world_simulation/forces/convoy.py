"""Сопровождение конкретного обоза отрядом и перехват грузов воюющими сторонами."""

from dataclasses import replace

from world_simulation.core.model import combat_points, combat_value, integer, require


ESCORT_END_REASONS = ('unloaded', 'order', 'lost', 'retreat')


class Convoys:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'return_percent', 'loss_percent'}
                and sim.units is not None, 'convoys: допустимы return_percent, loss_percent и раздел units')
        returned = data.get('return_percent', 0)
        lost = data.get('loss_percent', 0)
        require(integer(returned) and returned <= 100 and integer(lost) and lost <= 100
                and returned + lost <= 100,
                'convoys: return_percent и loss_percent — целые 0..100 с суммой не более 100')
        self.return_percent = returned
        self.loss_percent = lost
        self.escorts = {}
        self.lost = {}
        self.held = {}

    def start_escort(self, unit_key, caravan_key, note):
        units = self.units()
        caravan = self.sim.caravans.get(caravan_key)
        if (caravan is None or unit_key not in units.units or not units.forms[unit_key].troops
                or not self.sim.mobility.ground_capable(unit_key)
                or self.sim.scales.is_tactical(units.forms[unit_key].node)):
            return False
        units.stop(units.units[unit_key])
        units.marches.pop(unit_key, None)
        units.battles.cancel(unit_key)
        units.sieges.cancel(unit_key, note)
        units.contacts.vacate(unit_key, note)
        self.escorts[unit_key] = caravan_key
        note('escort_started', unit_key, 'Отряд назначен сопровождать конкретный обоз',
             caravan=caravan_key, node=units.forms[unit_key].node)
        self.sync(note)
        return True

    def end_escort(self, unit_key, note, reason):
        if unit_key not in self.escorts:
            return False
        caravan_key = self.escorts.pop(unit_key)
        note('escort_ended', unit_key, 'Сопровождение обоза завершено', caravan=caravan_key, reason=reason)
        return True

    def units(self):
        return self.sim.units

    def sync(self, note):
        units = self.units()
        for unit_key in sorted(list(self.escorts)):
            caravan_key = self.escorts[unit_key]
            if (unit_key not in units.units or not units.forms[unit_key].troops
                    or unit_key in units.retreats.active or caravan_key not in self.sim.caravans):
                self.end_escort(unit_key, note, 'lost')
                continue
            caravan = self.sim.caravans[caravan_key]
            unit = units.units[unit_key]
            form = units.forms[unit_key]
            units.stop(unit)
            units.marches.pop(unit_key, None)
            if form.node != caravan.node:
                units.forms[unit_key] = replace(form, node=caravan.node)
                note('unit_move', unit_key, 'Отряд сопровождения перешёл к узлу обоза',
                     node=caravan.node, caravan=caravan_key)
            form = units.forms[unit_key]
            if caravan.edge is not None:
                unit.edge = caravan.edge
                unit.target = caravan.heading
                unit.progress = caravan.progress

    def escort_strength(self, caravan_key, node):
        units = self.units()
        total = 0
        count = 0
        for unit_key, bound in self.escorts.items():
            if (bound == caravan_key and unit_key in units.units
                    and units.contacts.present(unit_key, node)
                    and units.units[unit_key].readiness > 0
                    and unit_key not in units.retreats.active):
                total += combat_points(units.units[unit_key].readiness)
                count += 1
        return total, count

    def advance(self, note):
        unloaded = {entry['subject'] for entry in self.sim.current if entry['kind'] == 'unload'}
        for unit_key in sorted(list(self.escorts)):
            if self.escorts[unit_key] in unloaded:
                self.end_escort(unit_key, note, 'unloaded')
        units = self.units()
        wars = self.sim.wars
        for caravan_key, caravan in sorted(self.sim.caravans.items()):
            if (caravan.cargo <= 0 or caravan.edge is not None
                    or self.sim.scales.is_tactical(caravan.node)):
                continue
            by_owner = {}
            for key, unit in units.units.items():
                form = units.forms[key]
                if (form.owner == caravan.owner or not wars.enabled or not wars.hostile(form.owner, caravan.owner)
                        or not self.sim.mobility.ground_capable(key) or unit.target is not None or unit.readiness <= 0
                        or key in units.retreats.active or key in self.escorts
                        or not units.contacts.present(key, caravan.node)):
                    continue
                slot = by_owner.setdefault(form.owner, [0, []])
                slot[0] += combat_points(unit.readiness)
                slot[1].append(key)
            if not by_owner:
                continue
            captor, (raider_points, raiders) = min(
                by_owner.items(), key=lambda item: (-item[1][0], item[0]))
            escort_points, escort_count = self.escort_strength(caravan_key, caravan.node)
            if escort_points > 0 and escort_points >= raider_points:
                note('convoy_defended', caravan_key, 'Сопровождение удержало груз при перехвате',
                     node=caravan.node, captor=captor, raiders=sorted(raiders),
                     escort_units=escort_count, escort_strength=combat_value(escort_points),
                     attacker_strength=combat_value(raider_points))
                continue
            amount = caravan.cargo
            resource = self.sim.stores[caravan.destination].resource
            returned = amount * self.return_percent // 100
            lost = amount * self.loss_percent // 100
            captured = amount - returned - lost
            caravan.cargo = 0
            store_key = None
            if returned:
                store_key = caravan.origin_store
                if (store_key not in self.sim.stores
                        or self.sim.stores[store_key].resource != resource):
                    self.held[resource] = self.held.get(resource, 0) + returned
                    store_key = None
                else:
                    self.sim.stores[store_key].grain += returned
            self.lost[resource] = self.lost.get(resource, 0) + lost
            self.held[resource] = self.held.get(resource, 0) + captured
            note('convoy_intercepted', caravan_key, 'Груз перехвачен воюющей стороной',
                 node=caravan.node, captor=captor, raiders=sorted(raiders),
                 amount=amount, returned=returned, lost=lost, captured=captured,
                 resource=resource, store=store_key)
            self.lost = {k: v for k, v in self.lost.items() if v}

    def outside_store_totals(self):
        result = {}
        for source in (self.lost, self.held):
            for resource, amount in source.items():
                if amount:
                    result[resource] = result.get(resource, 0) + amount
        return result

    def snapshot(self):
        return {'escorts': dict(sorted(self.escorts.items())),
                'lost': dict(sorted(self.lost.items())),
                'held': dict(sorted(self.held.items()))}

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) == {'escorts', 'lost', 'held'},
                'Некорректное состояние сопровождения обозов в сохранении')
        replayed_escorts = {}
        lost, held = {}, {}
        for record in journal:
            for entry in record['entries']:
                kind = entry['kind']
                if kind == 'escort_started':
                    unit_key, caravan_key = entry['subject'], entry.get('caravan')
                    require(isinstance(unit_key, str) and unit_key not in replayed_escorts
                            and isinstance(caravan_key, str) and caravan_key in self.sim.caravans,
                            'Некорректное начало сопровождения в журнале')
                    replayed_escorts[unit_key] = caravan_key
                elif kind == 'escort_ended':
                    unit_key = entry['subject']
                    require(unit_key in replayed_escorts and entry.get('reason') in ESCORT_END_REASONS
                            and replayed_escorts[unit_key] == entry.get('caravan'),
                            'Некорректное завершение сопровождения в журнале')
                    del replayed_escorts[unit_key]
                elif kind == 'convoy_intercepted':
                    resource = entry.get('resource')
                    amount, returned, lost_part, captured = (
                        entry.get('amount'), entry.get('returned'), entry.get('lost'), entry.get('captured'))
                    require(isinstance(resource, str) and integer(amount, 1)
                            and all(integer(x) for x in (returned, lost_part, captured))
                            and returned + lost_part + captured == amount,
                            'Некорректный учёт перехваченного груза в журнале')
                    if lost_part:
                        lost[resource] = lost.get(resource, 0) + lost_part
                    if returned and entry.get('store') is None:
                        held[resource] = held.get(resource, 0) + returned
                    if captured:
                        held[resource] = held.get(resource, 0) + captured
        require(replayed_escorts == state['escorts']
                and dict(sorted(lost.items())) == state['lost']
                and dict(sorted(held.items())) == state['held'],
                'Сопровождение или баланс перехваченного груза расходятся с журналом')
        self.escorts = dict(replayed_escorts)
        self.lost = {key: value for key, value in state['lost'].items() if value}
        self.held = {key: value for key, value in state['held'].items() if value}
