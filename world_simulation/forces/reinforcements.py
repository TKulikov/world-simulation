"""Набор из резервов акторов, подготовка и подвоз пополнений."""

from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from world_simulation.core.graph import distance_graph, shortest_distances
from world_simulation.core.model import (
    combat_points, combat_rating, combat_value, integer, named_records, require,
)
from world_simulation.forces.records import (
    Recruitment, ReinforcementSite, ReinforcementTransfer, TroopSource,
)
from world_simulation.forces.troops import STANDARD

if TYPE_CHECKING:
    from world_simulation.forces.formations import Units


class Reinforcements:
    def __init__(self, roster: "Units", data: dict):
        self.roster = roster
        self.transfers: dict[str, ReinforcementTransfer] = {}
        self.sites: dict[str, dict[str | None, ReinforcementSite]] = {}
        sites = data.get('reinforcement_sites', {})
        require(isinstance(sites, dict), 'reinforcement_sites: ожидается объект')
        for node, record in sites.items():
            require(node in roster.simulation.nodes and isinstance(record, dict),
                    'Для пополнения нужен известный узел и описание пункта')
            self.sites[node] = self.read_site(node, record)
            for site in self.sites[node].values():
                self.validate_site(node, site)

    def read_site(self, node, record):
        if 'troops' not in record:
            site = named_records({'reinforcement_sites': {node: record}},
                                 'reinforcement_sites', ReinforcementSite)[node]
            require(combat_rating(site.amount) and combat_rating(site.max_combat)
                    and 0 < site.amount <= site.max_combat,
                    f'{node}: для пополнения нужны размер и предел боевой силы')
            if site.recruitment is not None:
                terms = named_records({'recruitment': {node: site.recruitment}},
                                      'recruitment', Recruitment)[node]
                site = replace(site, recruitment=terms)
            return {None: site}

        require(record.keys() == {'troops'} and record['troops'],
                f'{node}: укажите варианты набора troops без общей прибавки к боевой силе')
        options = {}
        for kind, source in named_records(record, 'troops', TroopSource).items():
            troop = self.roster.troops.types.get(kind)
            require(troop is not None and troop.recruit_from is not None and integer(source.amount, 1),
                    f'{node}: для {kind} нужны резерв recruit_from и положительный размер набора')
            terms = Recruitment(source.actor, troop.recruit_from, source.amount, source.authorized,
                                source.origin, source.speed)
            options[kind] = ReinforcementSite(source.store, source.cost, source.amount, None, terms)
        return options

    def validate_site(self, node, site):
        simulation = self.roster.simulation
        require(isinstance(site.store, str) and site.store in simulation.stores
                and simulation.stores[site.store].node == node and integer(site.cost, 1),
                f'{node}: для пополнения нужны местный склад и стоимость')
        terms = site.recruitment
        if terms is None:
            return
        pools = simulation.council.resources if simulation.council is not None else {}
        require(isinstance(terms.actor, str) and terms.actor in pools
                and isinstance(terms.resource, str) and terms.resource in pools[terms.actor]
                and integer(terms.cost, 1) and isinstance(terms.authorized, list)
                and all(isinstance(actor, str) and actor != terms.actor
                        and (actor in pools or actor in simulation.wallets) for actor in terms.authorized)
                and len(set(terms.authorized)) == len(terms.authorized),
                f'{node}: для набора нужны ресурс местного актора, стоимость и допустимые стороны')
        require((terms.origin is None or isinstance(terms.origin, str) and terms.origin in simulation.nodes)
                and integer(terms.speed, 1) and (terms.origin is not None or terms.speed == 1),
                f'{node}: для подвоза нужны известный узел резерва и положительная целая скорость')
        if site.max_combat is not None:
            batches = self.roster.troops.legacy_batches
            batches[terms.cost] = max(batches.get(terms.cost, 0), combat_points(site.amount))

    def reinforcement_delay(self, unit, owner, origin, node, speed):
        roster = self.roster
        sim = roster.simulation
        if origin is None or origin == node:
            return 0
        seasons = getattr(sim, 'seasons', None)
        graph = distance_graph(
            (edge.nodes, seasons.edge_cost(key) if seasons is not None else edge.cost)
            for key, edge in sim.edges.items()
            if roster.movement.allowed(unit, key, owner)
            and all(roster.node_holder(end) in (None, owner) and not sim.scales.is_tactical(end)
                    for end in edge.nodes)
        )
        distance = shortest_distances(graph, origin, node).get(node)
        return None if distance is None else (distance + speed - 1) // speed

    def delay(self, unit, owner, node, kind):
        terms = self.sites[node][kind].recruitment
        if terms is None:
            return 0
        travel = self.reinforcement_delay(unit, owner, terms.origin, node, terms.speed)
        training = self.roster.troops.types[kind].training_turns if kind is not None else 0
        return None if travel is None else travel + training

    def available(self, terms, *, arriving):
        council = self.roster.simulation.council
        free = (council.resources[terms.actor][terms.resource]
                - council.retained[terms.actor].get(terms.resource, 0))
        if not arriving:
            for transfer in self.transfers.values():
                other = self.sites[transfer.node][transfer.troop].recruitment
                if (other.actor, other.resource) == (terms.actor, terms.resource):
                    free -= transfer.people if transfer.people is not None else other.cost
        return free

    def can_receive(self, key, node, site):
        roster = self.roster
        sim = roster.simulation
        form, unit = roster.forms[key], roster.units[key]
        holder = roster.node_holder(node)
        terms = site.recruitment
        return (form.node == node and unit.target is None and key not in roster.marches
                and key not in roster.retreats.active
                and key not in roster.battles.assaults and not sim.scales.is_tactical(node)
                and sim.stores[site.store].owner == form.owner and holder in (None, form.owner)
                and (terms is None or form.owner == terms.actor
                     or holder == form.owner and form.owner in terms.authorized))

    def options(self, key, actor):
        """Командиру доступны местные варианты набора без остатков чужого резерва."""
        roster = self.roster
        form = roster.forms[key]
        counts = roster.troops.by_branch(form.troops)
        options = {}
        for kind, site in self.sites.get(form.node, {}).items():
            if kind is None or not self.can_receive(key, form.node, site):
                continue
            troop = roster.troops.types[kind]
            vacant = form.branch_limits.get(troop.branch, 0) - counts.get(troop.branch, 0)
            if vacant > 0:
                options[kind] = dict(branch=troop.branch, quality=troop.quality, vacancies=vacant,
                                     amount=site.amount, cost=site.cost, training_turns=troop.training_turns)
                if site.recruitment.actor == actor:
                    options[kind]['resource'] = site.recruitment.resource
        return options

    def reinforce(self, key, node, note, kind=None, *, arriving=False):
        roster = self.roster
        sim = roster.simulation
        form, unit = roster.forms[key], roster.units[key]
        site = self.sites.get(node, {}).get(kind)
        if (site is None or unit.missed_streak or key in self.transfers and not arriving
                or not self.can_receive(key, node, site)):
            return False
        terms = site.recruitment
        delay = 0 if arriving else self.delay(unit, form.owner, node, kind)
        if delay is None:
            return False
        store = sim.stores[site.store]
        counts, limits = dict(form.troops), dict(form.branch_limits)
        current = combat_points(form.combat)
        if kind is None:
            # В старом формате размер партии задан в боевой силе, резерв — в единицах ресурса.
            gain = min(combat_points(site.amount), combat_points(site.max_combat) - current)
            if gain <= 0 or limits.keys() - {STANDARD}:
                return False
            people = terms.cost if terms is not None else 0
            if terms is not None and self.available(terms, arriving=arriving) < people:
                return False
            cost = site.cost
            if terms is not None and sim.turn > roster.contacts.legacy_through:
                number = people
            else:
                number = roster.troops.standard_count(gain)
            added = roster.troops.standard_batch(gain, number)
            counts[added] = counts.get(added, 0) + number
            limits[STANDARD] = max(limits.get(STANDARD, 0), sum(counts.values()))
        else:
            branch = roster.troops.types[kind].branch
            vacancies = limits.get(branch, 0) - roster.troops.by_branch(counts).get(branch, 0)
            free = self.available(terms, arriving=arriving)
            people = min(vacancies, site.amount, free)
            if arriving:
                promised = self.transfers[key].people
                if people < promised:
                    return False
                people = promised
            elif not delay:
                stock = store.grain - sim.trade.reserved_stock(site.store)
                people = min(people, stock // site.cost)
            limit_reason = None
            if not arriving and sim.mobilization is not None:
                people, limit_reason = sim.mobilization.limit_people(node, kind, people, form.owner)
            if people <= 0:
                reason = limit_reason or ('branch_full' if vacancies <= 0 else 'reserve' if free <= 0 else 'stock')
                reasons = {'branch_full': 'В этом роде войск нет свободных мест',
                           'reserve': 'Нет доступных людей нужной подготовки',
                           'stock': 'Недостаточно снаряжения для набора',
                           'population': 'Свободное население поселения не позволяет набор',
                           'labor': 'В поселении недостаточно трудоспособных жителей',
                           'money': 'Казна не покрывает оплату мобилизации',
                           'war_support': 'Поддержка войны в регионе набора слишком низка'}
                note('unit_recruitment_blocked', key, reasons[reason],
                     node=node, troop=kind, branch=branch, reason=reason)
                return False
            cost = site.cost * people
            added = kind
            counts[kind] = counts.get(kind, 0) + people

        if delay:
            if kind is not None and sim.mobilization is not None:
                if not sim.mobilization.charge(node, kind, people, form.owner, note, key):
                    return False
            due = sim.turn + delay
            self.transfers[key] = ReinforcementTransfer(node, form.owner, sim.turn, due, kind,
                                                        people if kind is not None else None)
            message = 'Назначено пополнение' if kind is not None else 'Назначен подвоз пополнения'
            note('unit_reinforcement_dispatched', key, message,
                 origin=terms.origin or node, node=node, due=due, people=people,
                 **({'troop': kind, 'training_turns': roster.troops.types[kind].training_turns}
                    if kind is not None else {}))
            return True
        if not sim.issue_inventory(site.store, cost):
            return False
        if kind is not None and sim.mobilization is not None:
            if not sim.mobilization.charge(node, kind, people, form.owner, note, key):
                sim.stores[site.store].grain += cost
                return False
        recruitment = {}
        if terms is not None:
            council = sim.council
            council.resources[terms.actor][terms.resource] -= people
            net = council.net_production
            net[terms.resource] = net.get(terms.resource, 0) - people
            recruitment = {'recruitment': {'actor': terms.actor, 'resource': terms.resource, 'spent': people}}
        care = getattr(sim, 'care', None)
        service = getattr(sim, 'service', None)
        limited_n = care.take_limited(added, people) if care is not None and care.outcomes is not None else 0
        veteran_n = service.on_reinforce(key, added, people, node, note) if service is not None else 0
        after = roster.troops.with_counts(form, counts, branch_limits=limits)
        roster.set_composition(key, after)
        note('unit_reinforced', key, 'Формирование получило пополнение', node=node,
             store=site.store, resource=store.resource, spent=cost,
             troop=added, people=sum(counts.values()) - sum(form.troops.values()),
             headcount=sum(counts.values()), gained=combat_value(combat_points(after.combat) - current),
             combat=after.combat, readiness=unit.readiness,
             **({'limited': limited_n} if care is not None and care.outcomes is not None else {}),
             **({'veteran_people': veteran_n} if service is not None else {}),
             **recruitment)
        return True

    def cancel(self, key, note, reason):
        transfer = self.transfers.pop(key, None)
        if transfer is None:
            return False
        message = ('Подвоз пополнения отменён приказом' if reason == 'order'
                   else 'Пополнение отменено после потери позиции')
        note('unit_reinforcement_cancelled', key, message, node=transfer.node, reason=reason,
             **({'troop': transfer.troop, 'people': transfer.people} if transfer.troop else {}))
        return True

    def advance_reinforcements(self, turn, note):
        roster = self.roster
        transfers = self.transfers
        for key, transfer in sorted(transfers.items(), key=lambda item: (item[1].due, item[0])):
            node, kind = transfer.node, transfer.troop
            detail = {'troop': kind, 'people': transfer.people} if kind is not None else {}
            unit, form = roster.units.get(key), roster.forms.get(key)
            delay = None
            if (unit is not None and form.owner == transfer.owner
                    and self.can_receive(key, node, self.sites[node][kind])):
                delay = self.delay(unit, form.owner, node, kind)
            if delay is not None:
                due = max(transfer.due, transfer.started + delay)
                if due > turn:
                    if due != transfer.due:
                        transfers[key] = replace(transfer, due=due)
                        note('unit_reinforcement_delayed', key, 'Срок подвоза увеличен',
                             node=node, due=due, **detail)
                    continue
                cap = getattr(roster.simulation, 'capacity', None)
                if cap is not None:
                    terms = self.sites[node][kind].recruitment
                    origin = terms.origin if terms is not None else None
                    path = cap.reinforcement_edges(roster, unit, form.owner, origin, node)
                    edges_ok = path is not None and all(
                        cap.take('reinforcement', key, edge_key) for edge_key in path)
                    if not edges_ok:
                        due_next = turn + 1
                        transfers[key] = replace(transfer, due=due_next)
                        reason = 'capacity' if path is not None else 'road'
                        note('unit_reinforcement_delayed', key,
                             'Подвоз задержан пропускной способностью или закрытой дорогой',
                             node=node, due=due_next, reason=reason, **detail)
                        continue
                if self.reinforce(key, node, note, kind, arriving=True):
                    del transfers[key]
                    continue
            del transfers[key]
            message = 'Пополнение отменено' if kind is not None else 'Подвоз пополнения отменён'
            note('unit_reinforcement_cancelled', key, message, node=node, **detail)

    def snapshot(self):
        if not self.transfers:
            return {}
        return {'reinforcement_transfers': {
            key: {k: v for k, v in asdict(value).items() if v is not None}
            for key, value in self.transfers.items()}}

    def restore(self, state):
        transfers = (named_records(state, 'reinforcement_transfers', ReinforcementTransfer)
                     if 'reinforcement_transfers' in state else {})
        for key, transfer in transfers.items():
            node, kind = transfer.node, transfer.troop
            require(isinstance(node, str) and node in self.sites
                    and (kind is None or isinstance(kind, str)) and kind in self.sites[node]
                    and key in self.roster.units and transfer.owner == self.roster.forms[key].owner
                    and self.roster.forms[key].node == node
                    and integer(transfer.started, 1) and integer(transfer.due, transfer.started + 1)
                    and transfer.started <= self.roster.simulation.turn <= transfer.due,
                    'Некорректная запись о подвозе пополнения')
            site = self.sites[node][kind]
            terms = site.recruitment
            remote = terms is not None and terms.origin not in (None, node)
            if kind is None:
                require(remote and transfer.people is None, 'Для подвоза пополнения нужен удалённый резерв')
            else:
                troop = self.roster.troops.types[kind]
                form = self.roster.forms[key]
                vacant = (form.branch_limits.get(troop.branch, 0)
                          - self.roster.troops.by_branch(form.troops).get(troop.branch, 0))
                require(integer(transfer.people, 1) and transfer.people <= min(site.amount, vacant)
                        and (transfer.due >= transfer.started + troop.training_turns + 1 if remote
                             else transfer.due == transfer.started + troop.training_turns),
                        'Некорректное число бойцов или срок подготовки пополнения')
        self.transfers = transfers
