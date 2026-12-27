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
        pre_upt, pre_short = state.unserved_person_turns, state.shortage_turns
        state.feed(site, issued)
        dem = getattr(self.sim, 'demography', None)
        if dem is not None:
            dem.pre_issue(node, pre_upt, pre_short, issued)
        if was_short != bool(state.unserved):
            for actor in {state.holder, self.sim.stores[key].owner}:
                self.supply_changes[actor][node] = state.unserved
        return dict(civilians=dict(node=node, population=self.population(node), unserved=state.unserved,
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
            if (state and self.sim.mobility.ground_capable(key) and form.owner == state.holder
                    and key not in units.retreats.active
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
        dem = getattr(self.sim, 'demography', None)
        if dem is not None:
            dem.apply_baskets()
        totals, shortages = self.garrisons()
        for node, site in sorted(self.sites.items()):
            state = self.states[node]
            # При нулевом спросе склад не создаёт issue. Вчерашняя нехватка больше не действует.
            if not state.population(site):
                state.feed(site, 0)
            if self.sim.scales.is_tactical(node):
                continue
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
                and not self.sim.scales.is_tactical(node)
                and state.holder == self.sim.units.node_holder(node)
                and bool(self.sim.units.sieges.opposing(node, state.holder)))

    def crisis_for(self, key):
        units = self.sim.units
        if key not in units.units:
            return False
        form = units.forms[key]
        return (form.node in self.states and form.owner == self.states[form.node].holder
                and key not in units.retreats.active
                and self.sim.mobility.ground_capable(key) and units.contacts.present(key, form.node)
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

    def population(self, node):
        return self.states[node].population(self.sites[node])

    def demand(self, node):
        return self.sites[node].demand_for(self.population(node))

    def sync_demand(self):
        for node, site in self.sites.items():
            self.sim.stores[site.store].issue_per_turn = self.demand(node)

    def record_battles(self):
        """До sync_control держатель узла ещё указывает на оборонявшуюся сторону."""
        for event in self.sim.current:
            node = event['subject']
            if event['kind'] != 'battle' or node not in self.sites or not event.get('rolls'):
                continue
            site, state = self.sites[node], self.states[node]
            rules = site.aftermath
            if rules is None or self.sim.scales.is_tactical(node):
                continue
            defender = state.holder
            if self.sim.care is not None:
                wounded = {}
            else:
                losses = Counter()
                for key in event.get('sides', {}).get(defender, []):
                    lost = event.get('troop_losses', {}).get(key, {})
                    losses.update({kind: count for kind, count in lost.items() if count > 0})
                wounded = {kind: count // rules.wounded_divisor
                           for kind, count in sorted(losses.items()) if count >= rules.wounded_divisor}
            state.ruins += rules.ruin_per_battle
            if wounded:
                pool = state.wounded.setdefault(defender, {})
                for kind, count in wounded.items():
                    pool[kind] = pool.get(kind, 0) + count
            self.sim.note('settlement_aftermath', node, 'Последствия боя для поселения',
                          defender=defender, ruins=state.ruins, wounded=wounded)

    def restore_options(self, key, actor):
        units = self.sim.units
        if key not in units.units or key not in units.forms:
            return []
        form, unit = units.forms[key], units.units[key]
        node = form.node
        site, state = self.sites.get(node), self.states.get(node)
        if (site is None or site.aftermath is None or actor != form.owner or form.owner != state.holder
                or units.node_holder(node) != form.owner
                or not state.ruins or not self.sim.mobility.ground_capable(key) or unit.target is not None
                or unit.readiness <= 0 or unit.missed_streak or self.sim.scales.is_tactical(node)
                or key in units.marches or key in units.battles.assaults or key in units.retreats.active
                or (unit.reserve < unit.upkeep and units.depot(form, unit) is None)):
            return []
        store = self.sim.stores[site.store]
        if (store.owner != form.owner
                or store.grain - self.sim.trade.reserved_stock(site.store) < site.aftermath.rebuild_cost):
            return []
        return ['restore_settlement']

    def restore_work(self, key, order, note):
        units = self.sim.units
        if (order.target != units.forms[key].node
                or 'restore_settlement' not in self.restore_options(key, order.authority)):
            return False
        node = order.target
        site, state = self.sites[node], self.states[node]
        cost = site.aftermath.rebuild_cost
        if not self.sim.issue_inventory(site.store, cost):
            return False
        state.ruins = max(0, state.ruins - site.aftermath.rebuild_amount)
        note('settlement_restored', node, 'Выполнена смена восстановления поселения',
             unit=key, store=site.store, cost=cost, ruins=state.ruins)
        return True

    def move_refugees(self, changed):
        policy = getattr(self.sim, 'occupation_policy', None)
        for node, site in sorted(self.sites.items()):
            rules = site.aftermath
            if rules is None or not rules.refuge_nodes or self.sim.scales.is_tactical(node):
                continue
            state = self.states[node]
            if policy is not None and node in policy.rules:
                threatened = policy.refugee_pressure(node)
            else:
                threatened = state.occupied_since is not None or (state.siege_turns > 0 and bool(state.unserved))
            if threatened:
                remaining = site.population - sum(state.away.values())
                target = next((place for place in rules.refuge_nodes
                               if not self.sim.scales.is_tactical(place)), None)
                fled = min(rules.refuge_per_turn, remaining) if target else 0
                if not fled:
                    continue
                state.away[target] = state.away.get(target, 0) + fled
                self.states[target].sheltered += fled
                state.displaced = max(0, state.displaced - fled)
                self.sim.note('settlement_refuge', node, 'Жители покинули поселение',
                              origin=node, destination=target, fled=fled, sheltered=self.states[target].sheltered)
            elif (node not in changed and not state.unserved and state.away
                  and not self.sim.units.sieges.opposing(node, state.holder)
                  and (policy is None or policy.refugees_can_return(node))):
                budget = rules.refuge_per_turn
                for target in sorted(state.away):
                    if self.sim.scales.is_tactical(target):
                        continue
                    returned = min(budget, state.away[target])
                    if not returned:
                        continue
                    state.away[target] -= returned
                    if not state.away[target]:
                        del state.away[target]
                    self.states[target].sheltered -= returned
                    budget -= returned
                    self.sim.note('settlement_refuge', node, 'Беженцы вернулись домой',
                                  origin=node, destination=target, returned=returned,
                                  sheltered=self.states[target].sheltered)
                    if not budget:
                        break
        self.sync_demand()

    def heal_wounded(self):
        for node, site in sorted(self.sites.items()):
            rules = site.aftermath
            state = self.states[node]
            if (rules is None or self.sim.scales.is_tactical(node)
                    or state.siege_turns or state.unserved or not state.wounded):
                continue
            budget = rules.heal_per_turn
            for owner in sorted(state.wounded):
                pool = state.wounded[owner]
                for kind in sorted(pool):
                    healed = min(budget, pool[kind])
                    if not healed:
                        continue
                    pool[kind] -= healed
                    if not pool[kind]:
                        del pool[kind]
                    budget -= healed
                    self.sim.units.troops.return_to_reserve(self.sim.council, owner, kind, healed)
                    self.sim.note('settlement_healed', node, 'Раненые бойцы выздоровели',
                                  owner=owner, troop=kind, healed=healed)
                if not pool:
                    del state.wounded[owner]
                if not budget:
                    break

    def finish(self):
        """Учитываем итог боя, капитуляции или решения ведущего только один раз."""
        if not self.sites:
            return
        self.record_battles()
        self.sync_control()
        totals, _ = self.garrisons()
        changed = {e['subject'] for e in self.sim.current if e['kind'] == 'settlement_control'}
        for node, site in sorted(self.sites.items()):
            state = self.states[node]
            was_crisis = state.crisis
            returned = state.finish(site, besieged=bool(self.sim.units.sieges.opposing(node, state.holder)),
                                    paused=self.sim.scales.is_tactical(node),
                                    defended=totals[node] > 0, changed=node in changed)
            if state.crisis and not was_crisis:
                self.sim.note('morale_crisis', state.holder, 'Гарнизон ожидает решения командира',
                              node=node, morale=state.morale, siege_turns=state.siege_turns,
                              isolation_turns=state.isolation_turns, unserved=state.unserved)
            if returned:
                self.sim.note('settlement_return', node, 'Жители вернулись домой',
                              returned=returned, displaced=state.displaced)
        self.move_refugees(changed)
        self.heal_wounded()

    def record(self, node):
        row = asdict(self.states[node])
        if self.sites[node].aftermath is None:
            for key in ('wounded', 'away', 'sheltered', 'ruins'):
                del row[key]
        return row

    def snapshot(self):
        return {node: self.record(node) for node in self.states}

    def restore(self, state, journal, planning, dem_series=None):
        self.states = restore_settlements(self, state, journal, planning, dem_series=dem_series)

    def summary(self, actor=None):
        result = {}
        totals, shortages = self.garrisons()
        for node, site in sorted(self.sites.items()):
            state = self.states[node]
            store = self.sim.stores[site.store]
            if actor not in (None, state.holder, store.owner):
                continue
            row = dict(owner=self.owner(node), holder=state.holder, occupied_since=state.occupied_since,
                       population=self.population(node), displaced=state.displaced, demand=self.demand(node),
                       unserved=state.unserved, shortage_turns=state.shortage_turns,
                       unserved_person_turns=state.unserved_person_turns)
            if site.aftermath is not None:
                row.update(wounded=sum(sum(pool.values()) for pool in state.wounded.values()),
                           away=sum(state.away.values()), sheltered=state.sheltered, ruins=state.ruins)
            if actor in (None, store.owner):
                row.update(store=site.store, resource=store.resource,
                           available=store.grain - self.sim.trade.reserved_stock(site.store))
            if actor in (None, state.holder):
                row.update(garrison=totals[node], unsupplied=shortages[node], morale=state.morale,
                           crisis_at=site.morale.crisis_at, crisis=state.crisis and self.under_pressure(node),
                           siege_turns=state.siege_turns, isolation_turns=state.isolation_turns)
            result[node] = row
        return result
