"""Общий календарь и разрешение ходов симуляции."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from world_simulation.actors.choices import Split
from world_simulation.core.checkpoints import SimulationCheckpoint
from world_simulation.core.dispatcher import MessageQueue, OrderBudget
from world_simulation.core.events import ScenarioEvents
from world_simulation.core.reporting import SimulationReports
from world_simulation.core.restore import CheckpointReader
from world_simulation.core.scenario import ScenarioLoader
from world_simulation.core.validation import ScenarioValidator
from world_simulation.economy.inventory import Inventory
from world_simulation.economy.records import Reservation
from world_simulation.economy.trade import Trade
from world_simulation.politics.splits import ActorSplits
from world_simulation.strategy.plans import StrategicOrder
from world_simulation.transport.fleet import Fleet
from world_simulation.transport.records import Caravan, Evacuation, Journey, Order


class Simulation:
    """Общий календарь, журнал и точка входа в подсистемы одной партии."""

    def __init__(self, scenario: dict):
        self.validation = ScenarioValidator(self)
        self.succession = ActorSplits(self)
        self.event_feed = ScenarioEvents(self)
        self.fleet = Fleet(self)
        self.trade = Trade(self)
        self.inventory = Inventory(self)
        self.checkpoints = SimulationCheckpoint(self)
        self.reporting = SimulationReports(self)
        self.effects = None
        self.covert = None
        self.space = None
        self.climate = None
        self.infrastructure = None
        self.closed: set[str] = set()
        self.money_external = 0
        self.archive_rules = None
        self.generations = None
        ScenarioLoader(self).load(scenario)
        self.order_budget = None
        self.pending_days = 0
        self.turn = 0
        self.messages = MessageQueue()
        self.current: list[dict] = []
        self.executing_order: str | None = None
        self.journal: list[dict] = []
        self.reservations: dict[str, Reservation] = {}
        self.evacuations: dict[str, Evacuation] = {}
        self.initial_money = sum(self.wallets.values())
        self.consumed_supply: dict[str, int] = {}
        self.initial_supply = self.fleet.supply.supply_totals()
        self.initial_inventory = self.inventory.inventory_totals()

    def _extra_wars_protections(self, turn: int) -> dict:
        result = {}
        for mod_name in ('diplomacy', 'unions'):
            mod = getattr(self, mod_name, None)
            if mod is not None:
                for war_key, rows in mod.protections(turn).items():
                    result.setdefault(war_key, {}).update(rows)
        return result

    def note(self, kind: str, subject: str, text: str, **data: Any) -> None:
        if self.version == 2 and self.executing_order is not None:
            data.setdefault('order_id', self.executing_order)
        self.current.append({'kind': kind, 'subject': subject, 'text': text, **data})

    @property
    def queue(self) -> list[tuple]:
        return self.messages.entries

    def road_hazard(self, edge: str) -> str | None:
        return self.world.road_hazard(edge) if self.world is not None else None

    def apply_actor_order(self, draft) -> bool:
        self.executing_order = draft.id
        try:
            if isinstance(draft.payload, StrategicOrder):
                return self.strategy.execute(draft.payload)
            return self.council.execute(draft.subject, draft.payload)
        finally:
            self.executing_order = None

    def defer_actor_order(self, draft) -> None:
        text = ('Превышен бюджет командования на ход'
                if self.order_budget is not None and self.order_budget.rules else 'Новое дело уже занято')
        self.note('actor_blocked', draft.subject, text, order_id=draft.id)

    def begin_turn(self) -> None:
        self.turn += 1
        self.current = []
        if self.capacity is not None:
            self.capacity.reset_turn()
        if self.seasons is not None:
            self.seasons.begin_turn(self.note)
        if self.wars.enabled:
            extra_prot = self._extra_wars_protections(self.turn)
            protections = self.allegiances.accords.protections(self.turn)
            for war_key, rows in extra_prot.items():
                protections.setdefault(war_key, {}).update(rows)
            self.wars.advance(self.turn, protections, self.note)
            if extra_prot:
                extra_rows = {w: {k: [p, e] for k, (p, e) in rows.items()} for w, rows in extra_prot.items()}
                self.note('war_protections', 'wars', 'Дополнительные соглашения о мире или перемирии на этот ход',
                          protections=extra_rows)
            self.allegiances.devastation.prune()
            if self.units is not None:
                self.units.retreats.prisoners.release(self.note)
            if self.contacts is not None:
                self.contacts.prune_combats(self.note)
        if self.obligations is not None:
            self.obligations.advance(self.note)
        if self.recon is not None:
            self.recon.deliver()
        if self.climate is not None:
            self.climate.advance_turn(self.turn, self.note)
        if self.infrastructure is not None:
            self.infrastructure.advance_turn(self.turn, self.note)
        if self.demography is not None:
            self.demography.begin_turn(self.turn, self.note)
        self.production.advance(self.turn)
        if self.labor is not None:
            self.labor.begin_turn(self.turn, self.note)
        if self.society is not None:
            self.society.begin_turn(self.turn, self.note)
        if self.institutions is not None:
            self.institutions.advance(self.turn, self.note)
        if self.generations is not None:
            self.generations.advance_personnel(self.turn, self.note)
        if self.knowledge is not None:
            self.knowledge.begin_turn(self.turn, self.note)
        if self.diplomacy is not None:
            self.diplomacy.begin_turn(self.turn, self.note)
        if self.unions is not None:
            self.unions.begin_turn(self.turn, self.note)
        if self.war_dynamics is not None:
            self.war_dynamics.begin_turn(self.turn, self.note)
        if self.recipes is not None:
            self.recipes.advance(self.turn, self.note)
        if self.finance is not None:
            self.finance.begin_turn(self.turn, self.note)
        if self.market_pricing is not None:
            self.market_pricing.advance_turn(self.turn, self.note)
        self.scales.step(self.turn, self.note)
        if self.effects is not None:
            self.effects.advance_turn(self.turn, self.note)
        if self.warfare is not None:
            self.warfare.begin_turn(self.turn, self.note)
        if self.covert is not None:
            self.covert.advance_turn(self.turn, self.note)
        if self.surveys is not None:
            self.surveys.step(self.turn, self.note)
        self.fleet.reports.deliver()
        self.trade.settle()
        if self.world is not None:
            self.world.step(self.turn, self.note, self.inventory.lose_inventory)
            self.world.issue_kits(self.turn, self.stores, self.trade.reserved_stock, self.note)
        if self.resources is not None:
            blocked_mines = self.world.blocked_mines() if self.world is not None else set()
            self.resources.advance(self.turn, self.stores, self.note, blocked_mines,
                                   allows_output=self.production.allows_output)
        if self.council is not None:
            for split in self.splits:
                if split.turn == self.turn:
                    self.succession.apply_split(split)
            self.politics.advance()
            self.council.advance(self.turn, self.note)
            self.allegiances.feudal.advance_tribute(self.note)
        self.settlements.sync_control()
        if self.units is not None:
            self.units.retreats.prune(self.note)
        self._finish_operations()
        for report in self.actor_reports:
            if report.turn == self.turn:
                self.note('actor_evidence', report.actor, 'Доставлено донесение ведущего',
                          report=report.record())

    def _finish_operations(self) -> None:
        if self.units is not None:
            self.units.battles.prune(self.note)
            self.units.sieges.prune(self.note)
        if self.siege_parks is not None:
            self.siege_parks.prune(self.note)
        if self.strategy.enabled:
            self.strategy.finish()

    def step(self) -> None:
        if not self.strategy.paused:
            self.begin_turn()
        first_day = self.start + timedelta(days=self.days_per_turn * (self.turn - 1))
        last_day = first_day + timedelta(days=self.days_per_turn - 1)
        if self.units is not None:
            self.units.sieges.prepare(self.note)
        actor_orders = []
        if self.council is not None:
            self.council.note = self.note
            actor_orders = self.strategy.plan_turn()
        orders, caravan_orders = self.fleet.plan()

        cmd = getattr(self, 'command', None)
        budget = OrderBudget(cmd.budget if cmd is not None else None)
        self.order_budget = budget
        for draft in actor_orders:
            budget.dispatch(draft, self.apply_actor_order, self.defer_actor_order)
        self.settlements.sync_control()
        self.fleet.dispatch(caravan_orders, budget)
        self.fleet.finish(orders)
        occupied = (self.units.step(self.turn, self.note, self.strategy.rested)
                    if self.units is not None else None)
        self.order_budget = None
        self.allegiances.devastation.advance()
        if self.contacts is not None:
            self.contacts.step(self.turn, self.note,
                               self.scales.tactical_nodes(),
                               occupied)
            if self.warfare is not None:
                self.warfare.after_contacts(self.turn, self.note)
            if self.units is not None:
                self.units.retreats.advance(self.note)
            if self.service is not None:
                self.service.advance(self.note)
            if self.disease is not None:
                self.disease.advance(self.note)
            if self.mobilization is not None:
                self.mobilization.advance(self.note)
            if self.morale is not None:
                self.morale.advance(self.note)
            if self.war_support is not None:
                self.war_support.desertions(self.note)
            self.contacts.balance.record(self.current)
            if not self.contacts.balance.matches():
                raise RuntimeError('Нарушен баланс численности или штата формирований')
        self._finish_operations()
        if self.war_dynamics is not None:
            self.war_dynamics.advance_turn(self.note)
        self.settlements.finish()
        if self.demography is not None:
            self.demography.end_turn(self.turn, self.note)
        if self.war_goals is not None:
            self.war_goals.advance()
        if self.occupation_policy is not None:
            self.occupation_policy.advance(self.note)
        if self.irregular is not None:
            self.irregular.advance(self.note)
        if self.pockets is not None:
            self.pockets.advance(self.note)
        if self.care is not None:
            self.care.advance(self.note)
        if self.disabled_pool is not None:
            self.disabled_pool.advance(self.note)
        if self.recon is not None:
            self.recon.observe()
        if self.convoys is not None:
            self.convoys.advance(self.note)
        if self.war_support is not None:
            self.war_support.advance(self.note)
        if self.market_pricing is not None:
            self.market_pricing.end_turn(self.note)
        if self.fiscal is not None:
            self.fiscal.advance(self.note)
        if self.finance is not None:
            self.finance.advance(self.turn, self.note)
        if self.diplomacy is not None:
            self.diplomacy.end_turn(self.note)
        if self.council is not None and not self.council.balance_ok():
            raise RuntimeError('Нарушен баланс ресурсов акторов')
        if not self.inventory.balance_ok():
            raise RuntimeError('Нарушился баланс запасов или платежей')
        self.journal.append({
            'turn': self.turn,
            'start': first_day.isoformat(),
            'end': last_day.isoformat(),
            'entries': self.current,
            'state': self.checkpoints.snapshot(),
        })

    @classmethod
    def restore(cls, document: dict) -> Simulation:
        return CheckpointReader(cls).load(document)

    def run(self, turns: int) -> None:
        for _ in range(turns):
            self.step()

    def add_events(self, document: dict) -> None:
        return self.event_feed.add_events(document)

    def apply_split(self, split: Split, structural: bool = False) -> None:
        return self.succession.apply_split(split, structural)

    def observe_road(
        self, key: str, caravan: Caravan, edge: str, open_now: bool, observed: int, *, direct: bool = False,
    ) -> None:
        return self.fleet.reports.observe_road(key, caravan, edge, open_now, observed, direct=direct)

    def path(
        self, caravan: Caravan, destination: str, *, delay: int = 0,
        proposed: str | None = None, required_edge: str | None = None,
        terminal_cost: int = 0,
    ) -> Journey | None:
        return self.fleet.navigation.path(
            caravan, destination, delay=delay, proposed=proposed,
            required_edge=required_edge, terminal_cost=terminal_cost,
        )

    def treaty_permits(self, caravan: Caravan, *, known: bool) -> dict[str, int]:
        return self.fleet.navigation.treaty_permits(caravan, known=known)

    def available_funds(self, owner: str, except_key: str | None = None) -> int:
        return self.trade.available_funds(owner, except_key)

    def execute(self, key: str, order: Order) -> bool:
        return self.fleet.execution.execute(key, order)

    def upkeep(self, orders: dict[str, Order]) -> None:
        return self.fleet.supply.upkeep(orders)

    def issue_inventory(self, key: str, amount: int) -> bool:
        return self.inventory.issue_inventory(key, amount)

    def lose_inventory(self, key: str, amount: int) -> int:
        return self.inventory.lose_inventory(key, amount)

    def inventory_totals(self) -> dict[str, int]:
        return self.inventory.inventory_totals()

    def inventory_losses(self) -> dict[str, int]:
        result = dict(self.inventory.extra_destroyed)
        if self.resources is not None:
            for resource, amount in self.resources.destroyed.items():
                result[resource] = result.get(resource, 0) + amount
        return result

    def balance_ok(self) -> bool:
        return self.inventory.balance_ok() and (
            self.contacts is None or self.contacts.balance.matches()) and (
            getattr(self, 'mobilization', None) is None or self.mobilization.balanced())

    def snapshot(self) -> dict:
        return self.checkpoints.snapshot()

    def save(self) -> dict:
        return self.checkpoints.save()

    def commitments(self, actor: str | None = None) -> list[dict]:
        return self.reporting.commitments(actor)

    def summary(self) -> dict:
        return self.reporting.summary()

    def inspect(self, actor: str | None, with_journal: bool) -> dict:
        return self.reporting.inspect(actor, with_journal)
