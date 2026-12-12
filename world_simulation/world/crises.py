"""Мировые события и свидетельства в общем календаре."""

from dataclasses import dataclass, field

from world_simulation.world.darkness import MobileDomain
from world_simulation.core.dispatcher import MessageQueue
from world_simulation.core.model import combat_rating, integer, named_records, require
from world_simulation.economy.resources import CRYSTALS


@dataclass(frozen=True)
class Place:
    label: str
    source: str
    provenance: str
    terrain: str | None = None
    owner: str | None = None
    disputed: list[str] = field(default_factory=list)
    region: str | None = None
    defense_bonus: int | float = 0
    flank_bonus: int | float = 0
    siege_reduction: int | float = 0


@dataclass(frozen=True)
class Link:
    nodes: list[str]
    source: str
    provenance: str
    edge: str | None = None


def regional_map(data, nodes, edges, owners):
    require(set(data) == {'scale', 'places', 'links'} and data['scale'] == 'regional',
            'map: требуется региональная схема')
    places = named_records(data, 'places', Place)
    links = named_records(data, 'links', Link)
    require(set(places) == set(nodes), 'map: для каждого узла требуется описание')
    for key, place in places.items():
        require(isinstance(place.label, str) and bool(place.label) and isinstance(place.source, str)
                and bool(place.source) and place.provenance in ('canon', 'hypothesis', 'unknown')
                and (place.terrain is None or isinstance(place.terrain, str))
                and (place.region is None or isinstance(place.region, str) and place.region.strip())
                and (place.owner is None or place.owner in owners)
                and all(combat_rating(value) for value in
                        (place.defense_bonus, place.flank_bonus, place.siege_reduction))
                and place.siege_reduction <= place.defense_bonus
                and isinstance(place.disputed, list) and all(owner in owners for owner in place.disputed),
                f'{key}: некорректное описание узла')
    mapped_edges = set()
    for key, link in links.items():
        require(isinstance(link.nodes, list) and len(link.nodes) == 2 and link.nodes[0] != link.nodes[1]
                and all(node in places for node in link.nodes) and isinstance(link.source, str)
                and bool(link.source) and link.provenance in ('canon', 'hypothesis', 'unknown')
                and (link.edge is None or link.provenance != 'unknown' and link.edge in edges
                     and set(edges[link.edge].nodes) == set(link.nodes) and link.edge not in mapped_edges),
                f'{key}: неизвестную связь нельзя использовать как проезжее ребро')
        if link.edge is not None:
            mapped_edges.add(link.edge)
    require(mapped_edges == set(edges), 'map: не обозначено происхождение проезжего ребра')
    return data


SCALES = frozenset({'continental', 'regional', 'hex', 'pf2e'})


@dataclass(frozen=True)
class ScaleEvent:
    turn: int
    node: str
    scale: str


class Scales:
    def __init__(self, data, nodes):
        self.nodes = set(nodes)
        self.focus: dict[str, str] = {}
        self.events = [ScaleEvent(**record) for record in data.get('scale_events', [])]
        self.validate(self.events)

    def validate(self, events):
        seen = set()
        for event in events:
            key = (event.turn, event.node)
            require(integer(event.turn, 1) and event.node in self.nodes and event.scale in SCALES
                    and key not in seen, 'Некорректная или повторная смена масштаба')
            seen.add(key)

    def step(self, turn, note):
        for event in self.events:
            if event.turn == turn:
                self.focus[event.node] = event.scale
                note('scale', event.node, 'Изменён масштаб разрешения', scale=event.scale)

    def restore(self, focus):
        require(isinstance(focus, dict) and focus.keys() <= self.nodes
                and all(scale in SCALES for scale in focus.values()), 'Некорректный масштаб сохранения')
        self.focus = dict(focus)


@dataclass(frozen=True)
class Personality:
    source: str
    node: str | None
    capabilities: list[str]
    disabled: list[str]
    condition: str
    equipment: str | None = None


@dataclass(frozen=True)
class Kit:
    owner: str
    source: str
    mandate: str
    carrier: str | None = None
    resource: str = 'singularity'
    overload: str | None = None
    scene: str | None = None


@dataclass(frozen=True)
class KitOrder:
    turn: int
    kit: str
    authority: str
    carrier: str
    warehouse: str
    crisis: str
    action: str = 'issue'


@dataclass(frozen=True)
class Condition:
    actor: str
    resource: str
    minimum: int


@dataclass(frozen=True)
class FrontTransfer:
    sender: str
    recipient: str
    resource: str
    amount: int


@dataclass(frozen=True)
class Crisis:
    subject: str
    node: str
    source: str
    mode: str
    earliest: int
    interval: int
    effects: dict[str, dict[str, int]]
    witnesses: dict[str, int]
    domain: dict | None = None
    trigger: Condition | None = None
    trigger_all: list[dict] = field(default_factory=list)
    counter: Condition | None = None
    mana_loss: dict[str, int] = field(default_factory=dict)
    inventory_loss: dict[str, int] = field(default_factory=dict)
    scene: str | None = None
    author_intent: str | None = None
    toward: str | None = None
    confirmation: str | None = None
    presence_required: str | None = None
    mine_blockade: list[str] = field(default_factory=list)
    transfers: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Intervention:
    turn: int
    crisis: str
    decision: str
    finding: str | None = None
    location: str | None = None
    public_report: str | None = None
    effects: dict[str, dict[str, int]] = field(default_factory=dict)


@dataclass
class Front:
    status: str = 'possible'
    next_turn: int | None = None
    changes: int = 0
    confirmation: str | None = None
    outcome: str | None = None
    active_since: int | None = None
    location: str | None = None


class World:
    def __init__(self, data, council, nodes, resources, stores):
        self.council = council
        self.resources = resources
        self.nodes = set(nodes)
        self.edges = data.get('edges', {})
        self.personalities = named_records(data, 'personalities', Personality) if 'personalities' in data else {}
        self.allocations: dict[str, KitOrder] = {}
        self.kits = named_records(data, 'elite_kits', Kit) if 'elite_kits' in data else {}
        actors = council.resources if council is not None else {}
        for key, person in self.personalities.items():
            require(key in actors and isinstance(person.source, str) and person.source
                    and (person.node is None or person.node in nodes)
                    and all(isinstance(value, list) and all(isinstance(name, str) and name for name in value)
                            for value in (person.capabilities, person.disabled))
                    and not set(person.capabilities) & set(person.disabled)
                    and isinstance(person.condition, str) and person.condition
                    and (person.equipment is None or isinstance(person.equipment, str)),
                    f'{key}: некорректный профиль исключительной личности')
        carriers = set()
        for key, kit in self.kits.items():
            require(kit.owner in actors and isinstance(kit.source, str) and kit.source
                    and isinstance(kit.mandate, str) and kit.mandate and kit.resource == 'singularity'
                    and (kit.overload is None or isinstance(kit.overload, str))
                    and (kit.carrier is None or kit.carrier in self.personalities and kit.carrier not in carriers),
                    f'{key}: некорректный комплект или носитель')
            if kit.carrier is not None:
                carriers.add(kit.carrier)
        self.crises = named_records(data, 'crises', Crisis) if 'crises' in data else {}
        self.fronts = {key: Front() for key in self.crises}
        self.messages = MessageQueue()
        self.reports = {actor: [] for actor in council.resources} if council else {}
        self.heirs: dict[str, list[str]] = {}
        self.conditions = {}
        self.transfers = {}
        for key, crisis in self.crises.items():
            require(council is not None and crisis.subject in council.resources and crisis.node in nodes
                    and isinstance(crisis.source, str) and bool(crisis.source)
                    and crisis.mode in ('conditional', 'prepared', 'formation_presence')
                    and integer(crisis.earliest, 1) and integer(crisis.interval, 1)
                    and isinstance(crisis.trigger_all, list)
                    and (crisis.mode != 'conditional' or crisis.trigger is not None or crisis.trigger_all)
                    and (crisis.mode != 'formation_presence' or council.units is not None
                         and crisis.trigger is None and not crisis.trigger_all)
                    and (crisis.presence_required is None or crisis.mode == 'formation_presence'
                         and isinstance(crisis.presence_required, str) and crisis.presence_required.strip())
                    and (crisis.toward is None or crisis.toward in self.nodes and crisis.toward != crisis.node)
                    and (crisis.scene is None or isinstance(crisis.scene, str) and crisis.scene)
                    and (crisis.author_intent is None or crisis.mode == 'prepared'
                         and isinstance(crisis.author_intent, str) and crisis.author_intent)
                    and (crisis.scene is None or not crisis.effects and not crisis.mana_loss and not crisis.inventory_loss
                         and not crisis.mine_blockade and not crisis.transfers)
                    and (crisis.confirmation is None or crisis.mode == 'prepared'
                         and isinstance(crisis.confirmation, str) and crisis.confirmation)
                    and isinstance(crisis.effects, dict) and isinstance(crisis.witnesses, dict),
                    f'{key}: некорректный кризис')
            for actor, changes in crisis.effects.items():
                require(actor in council.resources and isinstance(changes, dict) and all(
                    resource in council.resources[actor] and type(delta) is int
                    for resource, delta in changes.items()), f'{key}: некорректные эффекты')
            require(all(actor in self.reports and integer(delay) for actor, delay in crisis.witnesses.items()),
                    f'{key}: некорректный список свидетелей')
            require(isinstance(crisis.mana_loss, dict) and all(
                resources is not None and source in resources.sources and integer(amount, 1)
                for source, amount in crisis.mana_loss.items()), f'{key}: неизвестный источник маны')
            require(isinstance(crisis.inventory_loss, dict) and all(
                resources is not None and store in stores and stores[store].resource in CRYSTALS
                and integer(amount, 1) for store, amount in crisis.inventory_loss.items()),
                f'{key}: некорректная утрата партии')
            require(isinstance(crisis.mine_blockade, list) and all(
                resources is not None and mine in resources.mines for mine in crisis.mine_blockade),
                f'{key}: некорректная остановка добычи')
            require(isinstance(crisis.transfers, list), f'{key}: некорректный перенос запаса')
            moves = [FrontTransfer(**row) for row in crisis.transfers]
            require(all(move.sender != move.recipient and move.sender in council.resources
                        and move.recipient in council.resources
                        and move.resource in council.resources[move.sender]
                        and move.resource in council.resources[move.recipient]
                        and integer(move.amount, 1) for move in moves),
                    f'{key}: несовместимые запасы для переноса')
            self.transfers[key] = moves
            triggers = [Condition(**item) for item in crisis.trigger_all]
            if crisis.trigger is not None:
                triggers.append(Condition(**crisis.trigger))
            counter = Condition(**crisis.counter) if crisis.counter is not None else None
            for condition in (*triggers, counter):
                if condition is not None:
                    require(condition.actor in council.resources
                            and condition.resource in council.resources[condition.actor]
                            and integer(condition.minimum, 1), f'{key}: некорректное условие')
            self.conditions[key] = triggers, counter
        self.domains = {key: MobileDomain(self, key, crisis.domain)
                        for key, crisis in self.crises.items() if crisis.domain}
        darkness = [domain for domain in self.domains.values() if domain.kind == 'darkness']
        require(len(darkness) <= 1, 'Ожидался один разлив тьмы')
        self.domain = darkness[0] if darkness else None
        council.domains = {domain.actor: domain for domain in self.domains.values()}
        require(len(council.domains) == len(self.domains), 'Одна угроза не может принадлежать двум фронтам')
        if self.domains:
            council.domain = self.domain
            council.handlers['domain'] = self.execute_domain
        self.orders = [Intervention(**record) for record in data.get('crisis_orders', [])]
        require(all(kit.scene is None or kit.scene in self.crises and self.crises[kit.scene].scene is not None
                    for kit in self.kits.values()), 'Неизвестный мандат комплекта')
        self.validate_orders(self.orders)
        self.kit_orders = [KitOrder(**record) for record in data.get('kit_orders', [])]
        self.kit_warehouses = {key: (store.owner, store.node, store.resource) for key, store in stores.items()}
        self.validate_kits(self.kit_orders)

    def validate_kits(self, records):
        seen = set()
        for order in records:
            kit = self.kits.get(order.kit)
            person = self.personalities.get(order.carrier)
            warehouse = self.kit_warehouses.get(order.warehouse)
            key = (order.turn, order.kit)
            require(integer(order.turn, 1) and key not in seen and kit is not None
                    and order.authority == kit.owner and person is not None
                    and (kit.carrier is None or order.carrier == kit.carrier)
                    and warehouse == (kit.owner, person.node, kit.resource)
                    and order.crisis in self.crises and kit.scene == order.crisis
                    and order.action in ('issue', 'return'), 'Некорректный приказ о комплекте или сингулярности')
            seen.add(key)

    def issue_kits(self, turn, stores, reserved_stock, note):
        for order in self.kit_orders:
            if order.turn != turn:
                continue
            store = stores[order.warehouse]
            current = self.allocations.get(order.kit)
            if order.action == 'issue' and current is None and self.fronts[order.crisis].status == 'active':
                if (store.grain > reserved_stock(order.warehouse)
                        and not any(item.carrier == order.carrier for item in self.allocations.values())):
                    store.grain -= 1
                    self.allocations[order.kit] = order
                    note('kit_ready', order.kit, 'Комплект выдан носителю по мандату',
                         carrier=order.carrier, crisis=order.crisis)
                    continue
            if (order.action == 'return' and current is not None and current.carrier == order.carrier
                    and current.crisis == order.crisis):
                store.grain += 1
                del self.allocations[order.kit]
                note('kit_return', order.kit, 'Сингулярность возвращена на склад', warehouse=order.warehouse)
                continue
            note('kit_blocked', order.kit, 'Выдача или возврат комплекта невозможны')

    def validate_orders(self, orders):
        seen = set()
        for order in orders:
            require(integer(order.turn, 1) and order.crisis in self.crises
                    and order.decision in ('confirm', 'activate', 'resolve')
                    and (order.finding is None or isinstance(order.finding, str) and order.finding)
                    and (order.location is None or order.location in self.nodes)
                    and (order.public_report is None or isinstance(order.public_report, str) and order.public_report)
                    and (not order.effects or order.decision == 'resolve' and order.finding is not None)
                    and (order.decision != 'confirm' or order.finding is not None
                         and self.crises[order.crisis].confirmation is not None
                         and order.location is None and order.public_report is None)
                    and (order.turn, order.crisis) not in seen, 'Некорректное вмешательство ведущего')
            seen.add((order.turn, order.crisis))
            require(isinstance(order.effects, dict) and all(
                actor in self.council.resources and isinstance(changes, dict) and all(
                    resource in self.council.resources[actor] and type(delta) is int
                    for resource, delta in changes.items())
                for actor, changes in order.effects.items()), 'Некорректное последствие внешней сцены')

    def condition(self, condition):
        return condition is not None and self.council.resources[condition.actor][condition.resource] >= condition.minimum

    def change(self, key, status, turn, source, note, public_report=None):
        crisis = self.crises[key]
        front = self.fronts[key]
        front.status = status
        front.active_since = turn if status == 'active' else None
        front.next_turn = turn if status == 'active' and crisis.scene is None else None
        if status == 'resolved' and (domain := self.domains.get(key)):
            domain.pending = None
        note('front', key, 'Открыт фронт' if status == 'active' else 'Фронт разрешён',
             status=status, node=front.location or crisis.node, decision_source=source)
        self.notify(key, status, turn, public_report)

    def notify(self, key, status, turn, statement=None):
        for actor, delay in sorted(self.crises[key].witnesses.items()):
            for recipient in self.heirs.get(actor, [actor]):
                self.messages.put(turn + delay, recipient, key, status, turn, statement)

    def succeed(self, parent, successors):
        self.heirs[parent] = list(successors)
        for successor in successors:
            self.reports.setdefault(successor, list(self.reports.get(parent, [])))

    def apply_effects(self, key, changes, note, source):
        for actor, effects in changes.items():
            pool = self.council.resources[actor]
            for resource, requested in effects.items():
                delta = max(-pool[resource], requested)
                pool[resource] += delta
                self.council.net_production[resource] = self.council.net_production.get(resource, 0) + delta
                note('crisis_effect', key, 'Последствие кризиса', actor=actor, resource=resource,
                     delta=delta, decision_source=source)

    def blocked_mines(self) -> set[str]:
        return {mine for key, crisis in self.crises.items() if self.fronts[key].status == 'active'
                for mine in crisis.mine_blockade}

    def road_hazard(self, edge):
        endpoints = self.edges[edge]['nodes']
        for key, domain in sorted(self.domains.items()):
            if self.fronts[key].status == 'active' and any(
                domain.sites[site].get('road_blockade') and domain.sites[site]['node'] in endpoints
                for site in domain.affected_sites()
            ):
                return key
        return None

    def execute_domain(self, actor, action):
        domain = self.council.domains.get(actor)
        return domain is not None and domain.execute(actor, action)

    def formation_at_front(self, crisis):
        units = self.council.units
        return next((key for key, unit in sorted(units.units.items())
                     if unit.target is None and units.forms[key].owner == crisis.subject
                     and units.forms[key].node == crisis.node), None)

    def step(self, turn, note, lose_inventory):
        for order in self.orders:
            if order.turn != turn:
                continue
            crisis = self.crises[order.crisis]
            front = self.fronts[order.crisis]
            if order.decision == 'confirm':
                front.confirmation = order.finding
                note('front_confirmation', order.crisis, 'Ведущий подтвердил условие', finding=order.finding)
                continue
            if (order.decision == 'activate' and crisis.presence_required is not None
                    and self.formation_at_front(crisis) is None):
                note('front_blocked', order.crisis, crisis.presence_required)
                continue
            if order.decision == 'activate' and (turn < crisis.earliest or crisis.confirmation and not front.confirmation):
                note('front_blocked', order.crisis, 'Условия активации ещё не выполнены',
                     condition=crisis.confirmation, earliest=crisis.earliest)
                continue
            status = 'active' if order.decision == 'activate' else 'resolved'
            if front.status != status:
                if status == 'resolved':
                    front.outcome = order.finding
                    self.apply_effects(order.crisis, order.effects, note, 'gm')
                if order.location is not None:
                    front.location = order.location
                self.change(order.crisis, status, turn, 'gm', note, order.public_report)
        for key, crisis in sorted(self.crises.items()):
            front = self.fronts[key]
            triggers, counter = self.conditions[key]
            if (front.status == 'possible' and crisis.mode == 'conditional'
                    and turn >= crisis.earliest and all(self.condition(trigger) for trigger in triggers)):
                self.change(key, 'active', turn, 'simulation', note)
            if (front.status == 'possible' and crisis.mode == 'formation_presence'
                    and turn >= crisis.earliest):
                unit = self.formation_at_front(crisis)
                if unit is not None:
                    self.change(key, 'active', turn, 'simulation', note)
                    note('front_presence', key, 'Формирование находится в районе фронта',
                         unit=unit, node=crisis.node)
            domain = self.domains.get(key)
            if domain and front.status == 'active':
                domain.advance(turn, note)
            if front.status != 'active' or front.next_turn is None or front.next_turn > turn:
                continue
            if self.condition(counter):
                self.change(key, 'resolved', turn, 'simulation', note)
                continue
            if domain:
                domain.spread(turn, note)
            self.apply_effects(key, crisis.effects, note, 'simulation')
            for move in self.transfers[key]:
                origin = self.council.resources[move.sender]
                destination = self.council.resources[move.recipient]
                amount = min(move.amount, origin[move.resource])
                origin[move.resource] -= amount
                destination[move.resource] += amount
                note('crisis_transfer', key, 'Запас перешёл между сторонами', sender=move.sender,
                     recipient=move.recipient, resource=move.resource, amount=amount)
            for source, amount in crisis.mana_loss.items():
                spent = self.resources.spend_mana(source, amount)
                note('crisis_effect', key, 'Истощена мана источника', source=source, amount=spent)
            for store, amount in crisis.inventory_loss.items():
                lost = lose_inventory(store, amount)
                note('crisis_effect', key, 'Утрачена добытая партия', store=store, amount=lost)
            front.changes += 1
            front.next_turn = turn + crisis.interval
            if turn != front.active_since:
                self.notify(key, 'active', turn)
        for _, _, actor, key, status, observed, statement in self.messages.ready(turn):
            evidence = {'crisis': key, 'status': status, 'observed': observed, 'turn': turn}
            if statement is not None:
                evidence['statement'] = statement
            if evidence in self.reports[actor][-1:]:
                continue
            self.reports[actor].append(evidence)
            self.council.incidents[actor][key] = status
            note('actor_incident', actor, 'Доставлено свидетельство о кризисе', **evidence)

    def snapshot(self):
        roaming = {key: domain.snapshot() for key, domain in self.domains.items() if domain.kind == 'roaming'}
        return {
            **({'domain': self.domain.snapshot()} if self.domain else {}),
            **({'mobile_threats': roaming} if roaming else {}),
            **({'allocations': {key: vars(order).copy() for key, order in self.allocations.items()}}
               if self.allocations else {}),
            'fronts': {key: vars(front).copy() for key, front in self.fronts.items()},
            'reports': {actor: list(rows) for actor, rows in self.reports.items()},
            **({'heirs': {key: list(value) for key, value in sorted(self.heirs.items())}}
               if self.heirs else {}),
            'queue': [list(row) for row in sorted(self.messages.entries)],
            'serial': self.messages.serial,
        }

    def restore(self, state, turn):
        fronts = named_records(state, 'fronts', Front)
        require(set(fronts) == set(self.crises) and set(state['reports']) == set(self.reports),
                'Некорректное состояние мировых фронтов')
        require(all(front.status in ('possible', 'active', 'resolved') and integer(front.changes)
                    and (front.location is None or front.location in self.nodes)
                    and (integer(front.next_turn, turn + 1) if front.status == 'active' and self.crises[key].scene is None
                         else front.next_turn is None) for key, front in fronts.items()), 'Некорректный срок фронта')
        self.fronts = fronts
        heirs = state.get('heirs', {})
        require(all(parent in self.council.resources and isinstance(value, list) and value
                    and all(heir in self.council.resources for heir in value)
                    for parent, value in heirs.items()), 'Некорректные наследники свидетелей')
        self.heirs = {key: list(value) for key, value in heirs.items()}
        if self.domain:
            self.domain.restore(state["domain"])
        roaming = state.get('mobile_threats', {})
        require(isinstance(roaming, dict)
                and roaming.keys() == {key for key, domain in self.domains.items() if domain.kind == 'roaming'},
                'Некорректное состояние мобильных угроз')
        for key, saved in roaming.items():
            self.domains[key].restore(saved)
        self.allocations = named_records(state, 'allocations', KitOrder) if 'allocations' in state else {}
        self.validate_kits(self.allocations.values())
        require(all(order.kit == key and order.action == 'issue' and order.turn <= turn
                    for key, order in self.allocations.items())
                and len({order.carrier for order in self.allocations.values()}) == len(self.allocations),
                'Некорректное состояние комплектов')
        self.reports = state['reports']
        for actor, rows in self.reports.items():
            for row in rows:
                self.council.incidents[actor][row['crisis']] = row['status']
        self.messages.restore([tuple(row) if len(row) == 7 else (*row, None) for row in state['queue']],
                              state['serial'], turn)


@dataclass(frozen=True)
class SurveyRequest:
    actor: str
    unit: str
    link: str
    turn: int


@dataclass(frozen=True)
class SurveyResult:
    turn: int
    actor: str
    link: str
    finding: str


class Surveys:
    """A request records an information gap without changing the route graph."""

    def __init__(self, map_data, actors, records):
        self.actors = set(actors)
        self.links = {
            key: tuple(link['nodes']) for key, link in map_data['links'].items()
            if link.get('edge') is None and link['provenance'] == 'unknown'
        }
        self.requests: dict[tuple[str, str], SurveyRequest] = {}
        self.findings: dict[tuple[str, str], SurveyResult] = {}
        self.results = [SurveyResult(**record) for record in records]
        self.validate(self.results)

    def validate(self, records):
        seen = set()
        for row in records:
            key = (row.turn, row.actor, row.link)
            require(integer(row.turn, 1) and row.actor in self.actors and row.link in self.links
                    and isinstance(row.finding, str) and row.finding and key not in seen,
                    'Некорректный результат разведки')
            seen.add(key)

    def step(self, turn, note):
        for result in self.results:
            if result.turn != turn:
                continue
            key = (result.actor, result.link)
            if key not in self.requests:
                note('survey_rejected', result.actor, 'Нет открытого запроса разведки', link=result.link)
                continue
            del self.requests[key]
            self.findings[key] = result
            note('actor_survey', result.actor, 'Получен результат разведки',
                 link=result.link, finding=result.finding)

    def available(self, actor):
        return frozenset(link for link in self.links if (actor, link) not in self.requests and (actor, link) not in self.findings)

    def request(self, actor, link, unit, turn, note):
        if link not in self.available(actor):
            return False
        self.requests[(actor, link)] = SurveyRequest(actor, unit, link, turn)
        note('actor_survey', actor, 'Открыт запрос разведки неизвестной связи', link=link, unit=unit)
        return True

    def open_requests(self):
        return [vars(row).copy() for _, row in sorted(self.requests.items())]

    def snapshot(self):
        return {'requests': self.open_requests(),
                'findings': [vars(row).copy() for _, row in sorted(self.findings.items())]}

    def restore(self, state, turn, owners):
        requests = [SurveyRequest(**row) for row in state['requests']]
        self.requests = {(row.actor, row.link): row for row in requests}
        require(len(self.requests) == len(requests) and all(
            row.link in self.links and owners.get(row.unit) == row.actor and integer(row.turn, 1)
            and row.turn <= turn for row in requests), 'Некорректный запрос разведки')

        findings = [SurveyResult(**row) for row in state['findings']]
        self.validate(findings)
        self.findings = {(row.actor, row.link): row for row in findings}
        require(len(self.findings) == len(findings) and not self.findings.keys() & self.requests.keys()
                and all(row.turn <= turn and row in self.results for row in findings),
                'Некорректный сохранённый результат разведки')
