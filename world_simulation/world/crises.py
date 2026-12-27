"""Мировые события и свидетельства в общем календаре."""

from dataclasses import replace

from world_simulation.core.compat import legacy_kit_resource, parse_crisis_payload
from world_simulation.core.dispatcher import MessageQueue
from world_simulation.core.model import integer, named_records, require
from world_simulation.world.mobile_domain import MobileDomain
from world_simulation.world.equipment import Equipment
from world_simulation.world.progression import CrisisProgression
from world_simulation.world.records import (
    Personality, Kit, KitOrder, Condition, FrontTransfer, Crisis, Intervention, Front,
)


class World:
    def __init__(self, data, council, nodes, resources, stores):
        self.equipment = Equipment(self)
        self.progression = CrisisProgression(self)
        self.council = council
        self.resources = resources
        self.nodes = set(nodes)
        self.edges = data.get('edges', {})
        self.personalities = named_records(data, 'personalities', Personality) if 'personalities' in data else {}
        self.allocations: dict[str, KitOrder] = {}
        raw_kits = named_records(data, 'elite_kits', Kit) if 'elite_kits' in data else {}
        self.kits = {key: (kit if kit.resource is not None else replace(kit, resource=legacy_kit_resource()))
                     for key, kit in raw_kits.items()}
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
                    and isinstance(kit.mandate, str) and kit.mandate and isinstance(kit.resource, str) and kit.resource
                    and (kit.overload is None or isinstance(kit.overload, str))
                    and (kit.carrier is None or kit.carrier in self.personalities and kit.carrier not in carriers),
                    f'{key}: некорректный комплект или носитель')
            if kit.carrier is not None:
                carriers.add(kit.carrier)
        self.crises = (named_records({'crises': {key: parse_crisis_payload(row) for key, row in data['crises'].items()}},
                                     'crises', Crisis) if 'crises' in data else {})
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
                for source, amount in crisis.mana_loss.items()), f'{key}: неизвестный источник ресурса')
            require(isinstance(crisis.inventory_loss, dict) and all(
                resources is not None and store in stores and stores[store].resource in resources.crisis_losable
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
        primaries = [domain for domain in self.domains.values() if domain.primary]
        require(len(primaries) <= 1, 'Ожидался не более чем один основной мобильный домен')
        self.domain = primaries[0] if primaries else None
        council.domains = {domain.actor: domain for domain in self.domains.values()}
        require(len(council.domains) == len(self.domains), 'Одна угроза не может принадлежать двум фронтам')
        if self.domains:
            council.domain = self.domain
            council.handlers['domain'] = self.progression.execute_domain
        self.orders = [Intervention(**record) for record in data.get('crisis_orders', [])]
        require(all(kit.scene is None or kit.scene in self.crises and self.crises[kit.scene].scene is not None
                    for kit in self.kits.values()), 'Неизвестный мандат комплекта')
        self.progression.validate_orders(self.orders)
        self.kit_orders = [KitOrder(**record) for record in data.get('kit_orders', [])]
        self.kit_warehouses = {key: (store.owner, store.node, store.resource) for key, store in stores.items()}
        self.equipment.validate_kits(self.kit_orders)

    def succeed(self, parent, successors):
        self.heirs[parent] = list(successors)
        for successor in successors:
            self.reports.setdefault(successor, list(self.reports.get(parent, [])))

    def snapshot(self):
        roaming = {key: domain.snapshot() for key, domain in self.domains.items() if not domain.primary}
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
                and roaming.keys() == {key for key, domain in self.domains.items() if not domain.primary},
                'Некорректное состояние мобильных угроз')
        for key, saved in roaming.items():
            self.domains[key].restore(saved)
        self.allocations = named_records(state, 'allocations', KitOrder) if 'allocations' in state else {}
        self.equipment.validate_kits(self.allocations.values())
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

    def validate_kits(self, records):
        return self.equipment.validate_kits(records)

    def issue_kits(self, turn, stores, reserved_stock, note):
        return self.equipment.issue_kits(turn, stores, reserved_stock, note)

    def validate_orders(self, orders):
        return self.progression.validate_orders(orders)

    def apply_effects(self, key, changes, note, source):
        return self.progression.apply_effects(key, changes, note, source)

    def blocked_mines(self) -> set[str]:
        return self.progression.blocked_mines()

    def road_hazard(self, edge):
        return self.progression.road_hazard(edge)

    def step(self, turn, note, lose_inventory):
        return self.progression.step(turn, note, lose_inventory)
