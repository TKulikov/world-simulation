"""Проверка сохранения и восстановление состояния без повторного расчёта ходов."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.core.archive import expand_archive_data
from world_simulation.core.model import integer, named_records, require
from world_simulation.core.persistence import read_checkpoint
from world_simulation.economy.records import Debt, Depot, Reservation, Store
from world_simulation.forces.legacy import upgrade_formations
from world_simulation.forces.coordination import check_delayed_orders, check_group_orders
from world_simulation.forces.retreat_history import restore_retreats
from world_simulation.forces.sieges import check_surrender_depots
from world_simulation.politics.splits import parse_split
from world_simulation.politics.war_history import restore_wars
from world_simulation.strategy.plans import CONTEXT
from world_simulation.transport.records import Caravan, Evacuation

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


class CheckpointReader:
    def __init__(self, factory: type[Simulation]):
        self.factory = factory

    def load(self, document: dict) -> Simulation:
        if type(document.get('version')) is int and document['version'] == 1:
            turn = document['turn']
            require(integer(turn), 'Неверный номер хода в сохранении версии 1')
            simulation = self.factory(document['scenario'])
            if simulation.contacts is not None:
                document = deepcopy(document)
                upgrade_formations(simulation, document)
                simulation.contacts.legacy_through = turn
            simulation.run(turn)
            require(document['state'] == simulation.snapshot() and document['journal'] == simulation.journal,
                    'Сохранение версии 1 создано с несовместимыми правилами')
            return simulation

        data = deepcopy(read_checkpoint(document))
        if 'archive' in data:
            data = expand_archive_data(data)
        simulation = self.factory(data['scenario'])
        simulation.turn = data['turn']
        state = data['state']
        planning = 'planning' in data
        require(integer(simulation.turn)
                and (not planning or 'strategy' in data and isinstance(data['planning'], list)),
                'Некорректный ход или стратегическая фаза')
        completed = simulation.turn - int(planning)
        require(integer(completed) and isinstance(data['journal'], list)
                and len(data['journal']) == completed, 'Некорректный ход или журнал')
        require(not data['journal'] or (data['journal'][-1]['turn'] == completed
                and (planning or data['journal'][-1]['state'] == state)), 'Журнал и состояние расходятся')
        simulation.pending_days = data.get('pending_days', 0)
        require(integer(simulation.pending_days) and simulation.pending_days < simulation.days_per_turn,
                'Некорректный остаток игровых дней')
        optional_state = {'reservations', 'evacuations', 'debts', 'scales', 'surveys', 'political_splits',
                          'store_losses', 'money_external'}
        require(set(state) - optional_state - simulation.politics.state_fields == set(simulation.snapshot()),
                'Неизвестный состав сохранённого состояния')
        simulation.politics.restore(state)
        if simulation.pockets is not None:
            previous = data['journal'][-1]['state'] if completed else {}
            simulation.pockets.restore(state['pockets'], previous, completed)
        self._trade(simulation, state)
        self._inventory(simulation, state)
        self._communications(simulation, data, completed)
        if simulation.wars.enabled:
            # До структурных расколов доступны исходные полномочия сторон.
            restore_wars(simulation, data)
        if simulation.warfare is not None:
            simulation.warfare.restore(state.get('warfare'), data['journal'], data.get('planning', ()))
        self._actors(simulation, state)
        self._world(simulation, state, completed, data['journal'], data.get('planning', ()))
        if data['version'] == 2 and simulation.contacts is not None:
            upgrade_formations(simulation, data)
            simulation.contacts.legacy_through = completed
        elif 'legacy_contacts_through' in data:
            require(simulation.contacts is not None and integer(data['legacy_contacts_through'], 1)
                    and data['legacy_contacts_through'] <= completed, 'Некорректная граница старых столкновений')
            simulation.contacts.legacy_through = data['legacy_contacts_through']
        if simulation.knowledge is not None:
            simulation.knowledge.restore(state.get('knowledge'), data['journal'], data.get('planning', ()))
        self._forces(simulation, data)
        if simulation.diplomacy is not None:
            simulation.diplomacy.restore_map(data['journal'], data.get('planning', ()))
        if simulation.institutions is not None:
            simulation.institutions.restore_map(data['journal'], data.get('planning', ()), state.get('institutions'))
        dem_series, dem_final = (simulation.demography.restore_prepare(data['journal'], data.get('planning', ()))
                                 if simulation.demography is not None else (None, None))
        if simulation.settlements.sites:
            simulation.settlements.restore(state, data['journal'], data.get('planning', ()), dem_series=dem_series)
        if simulation.demography is not None:
            simulation.demography.finish_restore(dem_final, state.get('demography'))
        if simulation.infrastructure is not None:
            simulation.infrastructure.restore(state.get('infrastructure'), data['journal'], simulation.turn)
        if simulation.climate is not None:
            simulation.climate.restore(state.get('climate'), data['journal'], completed)
        if simulation.labor is not None:
            simulation.labor.restore(state.get('labor'), data['journal'], data.get('planning', ()))
        if simulation.recipes is not None:
            simulation.recipes.restore(state.get('recipes'), data['journal'], data.get('planning', ()))
        if simulation.market_pricing is not None:
            simulation.market_pricing.restore(state.get('market_pricing'), data['journal'], data.get('planning', ()),
                                              state.get('reservations', {}))
        if simulation.fiscal is not None:
            simulation.fiscal.restore(state.get('fiscal'), data['journal'], data.get('planning', ()))
        if simulation.finance is not None:
            simulation.finance.restore(state.get('finance'), data['journal'], data.get('planning', ()))
        ext_in = sum(e['amount'] for r in data['journal'] for e in r['entries'] if e['kind'] == 'money_emitted')
        ext_in += sum(e['amount'] for e in data.get('planning', ()) if e['kind'] == 'money_emitted')
        ext_out = sum(e['amount'] for r in data['journal'] for e in r['entries'] if e['kind'] == 'fiscal_external')
        ext_out += sum(e['amount'] for e in data.get('planning', ()) if e['kind'] == 'fiscal_external')
        require(state.get('money_external', 0) == ext_in - ext_out, 'Баланс внешней эмиссии денег расходится с журналом')
        simulation.money_external = ext_in - ext_out
        if simulation.society is not None:
            simulation.society.restore(state.get('society'), data['journal'], data.get('planning', ()))
        if simulation.institutions is not None:
            simulation.institutions.restore(state.get('institutions'), data['journal'], data.get('planning', ()))
        if simulation.diplomacy is not None:
            simulation.diplomacy.restore(state.get('diplomacy'), data['journal'], data.get('planning', ()))
        if simulation.unions is not None:
            simulation.unions.restore(state.get('unions'), data['journal'], data.get('planning', ()))
        if simulation.war_dynamics is not None:
            simulation.war_dynamics.restore(state.get('war_dynamics'), data['journal'], data.get('planning', ()))
        if simulation.war_cost is not None and simulation.war_cost.mode == 'incremental':
            simulation.war_cost.restore(state.get('war_cost'), data['journal'], data.get('planning', ()))
        if getattr(simulation, 'generations', None) is not None:
            simulation.generations.restore(state.get('generations'), data['journal'], data.get('planning', ()))
        require(simulation.balance_ok(), 'Контрольная точка нарушает баланс ресурсов')
        simulation.journal = data['journal']
        if 'strategy' in data:
            simulation.strategy.restore(data['strategy'])
            if data['version'] == 2 and simulation.contacts is not None and simulation.strategy.context_version == 2:
                # Открытый ручной выбор тоже требует прежнего снимка до конца своего хода.
                simulation.strategy.context_v2_through = simulation.turn
                simulation.strategy.context_version = CONTEXT
        require(planning == (simulation.strategy.waiting is not None),
                'Ожидающий выбор не соответствует стратегической фазе')
        if planning:
            simulation.strategy.paused = True
            simulation.current = data['planning']
        return simulation

    @staticmethod
    def _trade(simulation: Simulation, state: dict) -> None:
        if 'reservations' in state:
            simulation.reservations = named_records(state, 'reservations', Reservation)
            require(simulation.version == 2 and all(
                key in simulation.caravans and record.offer in simulation.offers
                and integer(record.expires, simulation.turn) and integer(record.arrival, record.expires)
                for key, record in simulation.reservations.items()), 'Некорректное резервирование партии')
        if 'debts' in state:
            simulation.debts = named_records(state, 'debts', Debt)
            require(simulation.version == 2 and all(
                debt.debtor in simulation.credit_limits and debt.creditor in simulation.wallets
                and debt.debtor != debt.creditor and integer(debt.principal, 1) and integer(debt.due, 2)
                for debt in simulation.debts.values()), 'Некорректная запись о долге')
        if 'evacuations' in state:
            simulation.evacuations = named_records(state, 'evacuations', Evacuation)
            passengers = {ride.passenger for ride in simulation.evacuations.values()}
            require(simulation.version == 2 and len(passengers) == len(simulation.evacuations)
                    and not passengers & simulation.evacuations.keys()
                    and all(key in simulation.caravans and ride.passenger in simulation.caravans
                            and ride.haven in simulation.nodes and integer(ride.price)
                            for key, ride in simulation.evacuations.items()),
                    'Некорректная запись об оплаченной перевозке')

    @staticmethod
    def _inventory(simulation: Simulation, state: dict) -> None:
        require(set(state['wallets']) == set(simulation.wallets)
                and all(integer(amount) for amount in state['wallets'].values()), 'Неверные остатки казны')
        simulation.wallets = dict(state['wallets'])
        losses = state.get('store_losses', {})
        require(isinstance(losses, dict) and all(isinstance(r, str) and integer(v) for r, v in losses.items()),
                'Некорректный учёт потерянных запасов эффектов')
        simulation.inventory.extra_destroyed = dict(losses)
        store_resources = {key: store.resource for key, store in simulation.stores.items()}
        initial_depots = simulation.depots
        caravan_resources = {key: store_resources[caravan.destination] for key, caravan in simulation.caravans.items()}
        for key, model in (('stores', Store), ('caravans', Caravan), ('depots', Depot)):
            if key not in state:
                continue
            records = named_records(state, key, model)
            require(set(records) == set(getattr(simulation, key)), f'Изменился состав записей {key}')
            setattr(simulation, key, records)
        for key, store in simulation.stores.items():
            require(store.resource == store_resources[key]
                    and all(integer(amount) for amount in (store.grain, store.issued, store.missed)),
                    'Неверный ресурс, остаток или выдача склада')
        for key, caravan in simulation.caravans.items():
            require(caravan.node in simulation.nodes and caravan.destination in store_resources
                    and store_resources[caravan.destination] == caravan_resources[key]
                    and integer(caravan.cargo) and integer(caravan.reserve)
                    and (caravan.origin_store is None or caravan.origin_store in store_resources
                         and store_resources[caravan.origin_store] == caravan_resources[key])
                    and (caravan.help_since is None or simulation.version == 2
                         and integer(caravan.help_since, 1) and caravan.help_since <= simulation.turn)
                    and (caravan.edge is None and caravan.heading is None and caravan.progress == 0
                         or caravan.edge in simulation.edges and caravan.heading in simulation.nodes
                         and integer(caravan.progress, 1) and caravan.progress < simulation.edges[caravan.edge].cost
                         and caravan.node in simulation.edges[caravan.edge].nodes),
                    'Некорректное положение, груз или резерв обоза')
        for key, depot in simulation.depots.items():
            initial = initial_depots[key]
            require(integer(depot.stock), 'Неверный остаток профильного склада')
            require(depot.node == initial.node and depot.profile == initial.profile,
                    f'{key}: изменился узел или профиль склада')
            require(integer(depot.field_issue_per_turn) and depot.field_issue_per_turn == initial.field_issue_per_turn,
                    f'{key}: изменился лимит полевой выдачи склада')
        require(all(integer(amount) for amount in state.get('consumed_supply', {}).values()),
                'Неверный расход профильного обеспечения')

    @staticmethod
    def _communications(simulation: Simulation, data: dict, completed: int) -> None:
        state = data['state']
        simulation.closed = set(state['closed_edges'])
        require(simulation.closed <= simulation.edges.keys(), 'Неизвестное закрытое ребро')
        for event in sorted(simulation.permit_events, key=lambda event: event.turn):
            if event.turn <= simulation.turn:
                simulation.fleet.reports.apply_permit_event(event)
        entries = [tuple(entry) for entry in data['queue']]
        for _, _, kind, recipient, target, value, observed in entries:
            require(recipient in simulation.caravans and type(value) is bool
                    and integer(observed, 1) and observed <= simulation.turn
                    and (kind == 'road' and target in simulation.edges
                         or kind in ('permit', 'permit_request', 'permit_timeout', 'permit_policy')
                         and target in simulation.routes),
                    'Неверное сообщение в очереди')
        simulation.messages.restore(entries, data['serial'], simulation.turn)
        if simulation.market_delay:
            market = state['market']
            bulletins = [tuple(row) if len(row) == 4 else (*row, {}) for row in market['queue']]
            require(all(key in simulation.offers and type(available) is bool
                        for listing in [market['listings'], *(row[2] for row in bulletins)]
                        for key, available in listing.items()), 'Некорректное сведение о рынке')
            levels = market.get('depots', {})
            require(all(key in simulation.depots and integer(amount)
                        for listing in [levels, *(row[3] for row in bulletins)]
                        for key, amount in listing.items()), 'Некорректное сведение о мобильном снабжении')
            simulation.market = market['listings']
            simulation.reported_depots = levels
            # Market bulletins are delivered after strategic planning.
            simulation.market_bulletins.restore(bulletins, market['serial'], completed)
        simulation.consumed_supply = state.get('consumed_supply', {})

    @staticmethod
    def _actors(simulation: Simulation, state: dict) -> None:
        if simulation.council is not None:
            simulation.politics.splits = [parse_split(**record) for record in state.get('political_splits', [])]
            require(all(split.turn <= simulation.turn and split.actor in simulation.politics.profiles
                        for split in simulation.politics.splits), 'Некорректный итог кризиса власти')
            splits = simulation.splits + simulation.politics.splits
            simulation.succession.validate_splits(splits, state.get('units', {}).get('formations', {}))
            for split in sorted(splits, key=lambda item: item.turn):
                if split.turn <= simulation.turn:
                    simulation.apply_split(split, structural=True)
            for split in simulation.politics.splits:
                simulation.politics.partition.transfer_control(split)
            simulation.council.restore(state['council'], simulation.turn, require)

    @staticmethod
    def _world(simulation: Simulation, state: dict, completed: int, journal: list, planning: list = ()) -> None:
        if 'surveys' in state:
            require(simulation.surveys is not None and simulation.units is not None, 'Неизвестный реестр разведки')
            survey_owners = {**simulation.units.origin,
                             **{order.target: order.authority for order in simulation.units.orders
                                if order.action == 'split' and order.turn <= simulation.turn}}
            simulation.surveys.restore(state['surveys'], simulation.turn, survey_owners)
        simulation.scales.restore(state.get('scales', {}))
        if simulation.resources is not None:
            simulation.resources.restore(state['resources'])
        if simulation.production.sites:
            simulation.production.restore(state['production'], simulation.turn, journal, planning)
        if simulation.depot_supply.rules:
            simulation.depot_supply.restore(state['depot_replenishment'], completed)
        if simulation.world is not None:
            simulation.world.restore(state['world'], simulation.turn)

    @staticmethod
    def _forces(simulation: Simulation, data: dict) -> None:
        state = data['state']
        if simulation.units is not None:
            for record in data['journal']:
                for event in record['entries']:
                    if event['kind'] == 'formation_split':
                        key = event.get('target')
                        require(isinstance(key, str) and isinstance(event.get('profile'), str)
                                and isinstance(event.get('owner'), str), 'Некорректное событие formation_split')
                        simulation.units.declared_profiles[key] = event['profile']
                        simulation.units.origin[key] = event['owner']
            simulation.units.restore(state['units'])
        if simulation.contacts is not None:
            simulation.contacts.restore(state['contacts'], require)
            simulation.contacts.balance.restore(data['journal'])
            require(simulation.contacts.balance.matches(),
                    'Нарушен баланс численности или штата формирований')
            if 'pending' not in state['contacts'] and not simulation.wars.enabled:
                for record in data['journal']:
                    for event in record['entries']:
                        key = (event['subject'], event.get('objective'))
                        if event['kind'] == 'contact_pending':
                            template = next((item for item in simulation.contacts.events
                                             if (item.node, item.objective) == key), None)
                            if template is not None:
                                simulation.contacts.pending[key] = sorted(template.sides)
                        elif event['kind'] == 'contact':
                            simulation.contacts.pending.pop(key, None)
        if simulation.war_goals is not None:
            simulation.war_goals.restore(state.get('war_goals'), data['journal'])
        if simulation.allegiances.enabled:
            simulation.allegiances.restore(state['allegiances'], data['journal'])
        if simulation.fortifications is not None:
            simulation.fortifications.restore(state['fortifications'], data['journal'])
        if simulation.units is not None:
            check_surrender_depots(simulation, data)
            check_group_orders(simulation.units, data['journal'], state['units'])
            check_delayed_orders(simulation.units, data['journal'], state['units'])
            if simulation.units.fatigue is not None:
                simulation.units.fatigue.restore(state['units'].get('fatigue', {}), data['journal'])
            if simulation.morale is not None:
                simulation.morale.restore(state.get('morale'), data['journal'])
            if simulation.service is not None:
                simulation.service.restore(state.get('service'), data['journal'])
            restore_retreats(simulation.units.retreats, data)
            expected_disputes = simulation.units.battles.disputes_from_journal(data['journal'])
            require({node: asdict(row) for node, row in expected_disputes.items()}
                    == state['units'].get('disputes', {}), 'Спорные штурмы расходятся с журналом')
            if 'sieges' in state['units']:
                simulation.units.sieges.restore(state['units'])
            if simulation.wars.enabled:
                require(all(not simulation.units.battles.interruption(key, assault)
                            for key, assault in simulation.units.battles.assaults.items()),
                        'Сохранённый штурм противоречит состоянию войны')
        if simulation.gear is not None:
            simulation.gear.restore(state.get('gear'), data['journal'])
        if simulation.convoys is not None:
            simulation.convoys.restore(state.get('convoys'), data['journal'])
        if simulation.care is not None:
            simulation.care.restore(state.get('care'), data['journal'])
        if simulation.disabled_pool is not None:
            simulation.disabled_pool.restore(state.get('disabled_pool'), data['journal'])
        if simulation.disease is not None:
            simulation.disease.restore(state.get('disease'), data['journal'])
        if simulation.mobilization is not None:
            simulation.mobilization.restore(state.get('mobilization'), data['journal'])
        if simulation.war_support is not None:
            simulation.war_support.restore(state.get('war_support'), data['journal'])
        if simulation.occupation_policy is not None:
            simulation.occupation_policy.restore(state.get('occupation_policy'), data['journal'],
                                                data.get('planning', ()))
        if simulation.obligations is not None:
            simulation.obligations.restore(state.get('obligations'), data['journal'],
                                          data.get('planning', ()))
        if simulation.irregular is not None:
            simulation.irregular.restore(state.get('irregular'), data['journal'])
        if simulation.effects is not None:
            simulation.effects.restore(state.get('effects'), data['journal'], data.get('planning', ()))
        if simulation.covert is not None:
            simulation.covert.restore(state.get('covert'), data['journal'], data.get('planning', ()))
        if simulation.siege_parks is not None:
            simulation.siege_parks.restore(state['siege_parks'])
        if simulation.recon is not None:
            simulation.recon.restore(state.get('recon'), data['journal'], data.get('planning', ()))
