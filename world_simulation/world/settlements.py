"""Жители, мораль местного гарнизона и последствия смены контроля."""

from collections import Counter, defaultdict
from dataclasses import asdict

from world_simulation.forces.troops import rounded
from world_simulation.world.settlement_history import restore_settlements
from world_simulation.world.settlement_rules import SettlementState, read_settlements


class Settlements:
    def __init__(self, sim, data):
        self.sim = sim
        self.sites = read_settlements(sim, data)
        self.by_store = {site.store: node for node, site in self.sites.items()}
        self.states = {node: SettlementState(self.owner(node), site.morale.initial)
                       for node, site in self.sites.items()}
        self.supply_changes = defaultdict(dict)

    def owner(self, node):
        return self.sim.map['places'][node]['owner']

    def record_issue(self, key, issued):
        node = self.by_store.get(key)
        if node is None:
            return {}
        site, state = self.sites[node], self.states[node]
        was_short = bool(state.unserved)
        state.feed(site, issued)
        if was_short != bool(state.unserved):
            for actor in {state.holder, self.sim.stores[key].owner}:
                self.supply_changes[actor][node] = state.unserved
        return dict(civilians=dict(node=node, population=site.population, unserved=state.unserved,
                                   shortage_turns=state.shortage_turns))

    def report_supply(self):
        """Одно донесение на получателя после выдачи со всех складов."""
        for actor, changes in sorted(self.supply_changes.items()):
            if len(changes) == 1:
                (node, unserved), = changes.items()
                self.sim.note('settlement_report', actor,
                              'Жителям не хватило припасов' if unserved else 'Выдача жителям восстановлена',
                              node=node, unserved=unserved)
            else:
                self.sim.note('settlement_report', actor, 'Изменилась выдача жителям поселений',
                              unserved_by_node=changes)
        self.supply_changes.clear()

    def garrisons(self):
        totals, shortages = Counter(), Counter()
        units = self.sim.units
        if not self.sites:
            return totals, shortages
        for key, unit in units.units.items():
            form = units.forms[key]
            state = self.states.get(form.node)
            if (state and unit.mobility == 'ground' and form.owner == state.holder
                    and units.contacts.present(key, form.node)):
                count = sum(form.troops.values())
                totals[form.node] += count
                if unit.missed_streak:
                    shortages[form.node] += count
        return totals, shortages

    def defense(self, node, numerator, denominator=1):
        if node in self.states:
            return rounded(numerator * self.states[node].morale, denominator * 100)
        return rounded(numerator, denominator)

    def advance(self):
        """После снабжения обеих групп, до расчёта боя за узел."""
        totals, shortages = self.garrisons()
        for node, site in sorted(self.sites.items()):
            if self.sim.scales.focus.get(node) == 'pf2e':
                continue
            state = self.states[node]
            sieges = self.sim.units.sieges
            active = sieges.opposing(node, state.holder, established=True)
            isolated = bool(active) and sieges.isolated(node, state.holder, active.values())
            total, unsupplied = totals[node], shortages[node]
            before = state.morale
            losses = state.advance(site, bool(active), isolated, total, unsupplied)
            self.sim.note('garrison_morale', node, 'Учтено положение гарнизона',
                          holder=state.holder, before=before, morale=state.morale, losses=losses,
                          garrison=total, unsupplied=unsupplied, unserved=state.unserved,
                          siege_turns=state.siege_turns, isolation_turns=state.isolation_turns)

    def under_pressure(self, node):
        state = self.states[node]
        return (state.siege_turns > 0 and state.morale <= self.sites[node].morale.crisis_at
                and self.sim.scales.focus.get(node) != 'pf2e'
                and state.holder == self.sim.units.node_holder(node)
                and bool(self.sim.units.sieges.opposing(node, state.holder)))

    def crisis_for(self, key):
        units = self.sim.units
        if key not in units.units:
            return False
        form = units.forms[key]
        return (form.node in self.states and form.owner == self.states[form.node].holder
                and units.units[key].mobility == 'ground' and units.contacts.present(key, form.node)
                and self.sim.allegiances.commander(key, form.owner) == form.owner
                and self.under_pressure(form.node))

    def sync_control(self):
        """Гражданский титул может измениться и до военной фазы."""
        for node, site in sorted(self.sites.items()):
            state = self.states[node]
            owner, holder = self.owner(node), self.sim.units.node_holder(node)
            if state.holder == holder and (state.occupied_since is not None) == (holder != owner):
                continue
            previous = state.holder
            occupied = state.occupied_since is not None
            state.change_control(site, self.sim.turn, holder, owner)
            message = ('Поселение занято другой стороной' if holder != owner else
                       'Поселение освобождено' if occupied else 'У поселения сменился владелец')
            self.sim.note('settlement_control', node, message, previous=previous, holder=holder,
                          owner=owner, displaced=state.displaced, morale=state.morale)
            for actor in sorted({previous, holder, owner}):
                self.sim.note('settlement_report', actor, message, node=node, holder=holder, owner=owner)

    def finish(self):
        """Учитываем итог боя, капитуляции или решения ведущего только один раз."""
        if not self.sites:
            return
        self.sync_control()
        totals, _ = self.garrisons()
        changed = {e['subject'] for e in self.sim.current if e['kind'] == 'settlement_control'}
        for node, site in sorted(self.sites.items()):
            state = self.states[node]
            was_crisis = state.crisis
            returned = state.finish(site, besieged=bool(self.sim.units.sieges.opposing(node, state.holder)),
                                    paused=self.sim.scales.focus.get(node) == 'pf2e',
                                    defended=totals[node] > 0, changed=node in changed)
            if state.crisis and not was_crisis:
                self.sim.note('morale_crisis', state.holder, 'Гарнизон ожидает решения командира',
                              node=node, morale=state.morale, siege_turns=state.siege_turns,
                              isolation_turns=state.isolation_turns, unserved=state.unserved)
            if returned:
                self.sim.note('settlement_return', node, 'Жители вернулись домой',
                              returned=returned, displaced=state.displaced)

    def snapshot(self):
        return {node: asdict(state) for node, state in self.states.items()}

    def restore(self, state, journal, planning):
        self.states = restore_settlements(self, state, journal, planning)

    def summary(self, actor=None):
        result = {}
        totals, shortages = self.garrisons()
        for node, site in sorted(self.sites.items()):
            state = self.states[node]
            store = self.sim.stores[site.store]
            if actor not in (None, state.holder, store.owner):
                continue
            row = dict(owner=self.owner(node), holder=state.holder, occupied_since=state.occupied_since,
                       population=site.population, displaced=state.displaced, demand=site.demand,
                       unserved=state.unserved, shortage_turns=state.shortage_turns,
                       unserved_person_turns=state.unserved_person_turns)
            if actor in (None, store.owner):
                row.update(store=site.store, resource=store.resource,
                           available=store.grain - self.sim.trade.reserved_stock(site.store))
            if actor in (None, state.holder):
                row.update(garrison=totals[node], unsupplied=shortages[node], morale=state.morale,
                           crisis_at=site.morale.crisis_at, crisis=state.crisis and self.under_pressure(node),
                           siege_turns=state.siege_turns, isolation_turns=state.isolation_turns)
            result[node] = row
        return result
