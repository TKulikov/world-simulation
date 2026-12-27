"""Движение и учёт обычных формирований на общей карте."""

from dataclasses import asdict, replace

from world_simulation.core.graph import distance_graph
from world_simulation.core.model import combat_rating, integer, named_records, require
from world_simulation.forces.battles import OCCUPATION, Battles
from world_simulation.forces.coordination import Coordination
from world_simulation.forces.encounters import Formation
from world_simulation.forces.fatigue import Fatigue
from world_simulation.forces.field_battle import FieldBattle
from world_simulation.forces.movement import Movement
from world_simulation.forces.orders import UnitCommands
from world_simulation.forces.organization import UnitOrganization
from world_simulation.forces.records import Unit, UnitOrder, LocalMarch
from world_simulation.forces.reinforcements import Reinforcements
from world_simulation.forces.retreats import Retreats
from world_simulation.forces.sieges import Sieges
from world_simulation.forces.supply import UnitSupply
from world_simulation.forces.supply_crisis import SupplyCrises


class Units:
    def __init__(self, data, simulation):
        self.movement = Movement(self)
        self.commands = UnitCommands(self)
        self.organization = UnitOrganization(self)
        self.simulation = simulation
        self.contacts = simulation.contacts
        self.contacts.units = self
        self.troops = self.contacts.troops
        self.forms = self.contacts.formations
        self.units = named_records(data, 'units', Unit)
        self.supply = UnitSupply(self, data)
        self.supply_crises = SupplyCrises(self, data)
        self.graph = distance_graph((edge.nodes, edge.cost) for edge in simulation.edges.values())
        self.distances = {}
        self.orders = [UnitOrder(**record) for record in data.get('unit_orders', [])]
        self.planned_orders: list[UnitOrder] = []
        self.reinforcements = Reinforcements(self, data)
        self.marches: dict[str, LocalMarch] = {}
        self.battles = Battles(self)
        self.sieges = Sieges(self)
        self.retreats = Retreats(self)
        self.origin = {key: self.forms[key].owner for key in self.units if key in self.forms}
        for key, unit in self.units.items():
            if 'readiness' not in data['units'][key] and key in self.forms:
                unit.readiness = self.forms[key].combat
            require(key in self.forms and self.forms[key].scale == 'ordinary'
                    and self.validate_unit(unit) and unit.readiness <= self.forms[key].combat
                    and unit.edge is None and unit.target is None and unit.progress == 0 and not unit.retreating
                    and unit.missed_streak == 0 and unit.recovery_remaining == 0,
                    f'{key}: некорректный профиль формирования')
            if unit.profile in self.supply.rations_per_supply:
                upkeep = self.supply.upkeep(unit.profile, self.forms[key].troops)
                require('upkeep' not in data['units'][key] or unit.upkeep == upkeep,
                        f'{key}: upkeep не соответствует составу (ожидается {upkeep})')
                unit.upkeep = upkeep
            card = self.forms[key].card
            require(card is None or isinstance(card, dict) and set(card) == {'id', 'source', 'movement'}
                    and card['id'] == key and isinstance(card['source'], str) and card['source']
                    and card['movement'] == [unit.speed, self.forms[key].control, unit.capacity],
                    f'{key}: профиль не совпадает с исходной карточкой')
        self.coordination = Coordination(self, data.get('group_orders', []), data.get('group_order_templates', {}))
        self.command_serial = 0
        self.command_pending: list[dict] = []
        self.field_battle = FieldBattle(self, data['field_battle']) if 'field_battle' in data else None
        self.fatigue = Fatigue(self, data['fatigue']) if 'fatigue' in data else None
        self.declared_profiles = self.commands.validate_orders(self.orders)

    @property
    def reinforcement_transfers(self):
        return self.reinforcements.transfers

    @property
    def reinforcement_sites(self):
        return self.reinforcements.sites

    def has_pending_delayed(self, key, target=None):
        return any(row['order'].get('unit') == key
                   and (target is None or row['order'].get('target') == target)
                   for row in self.command_pending)

    def set_composition(self, key, form):
        """Обновляем зависимые показатели до следующей проверки приказа или снабжения."""
        self.forms[key] = form
        unit = self.units[key]
        unit.readiness = min(unit.readiness, form.combat)
        if unit.profile in self.supply.rations_per_supply:
            unit.upkeep = self.supply.upkeep(unit.profile, form.troops)
        care = getattr(self.simulation, 'care', None)
        if care is not None:
            care.on_composition(key, form)

    def node_holder(self, node):
        return self.contacts.node_holder(node)

    def fort_holder(self, node):
        forts = self.simulation.fortifications
        if forts is not None and node in forts.sites and forts.current(node) is not None:
            return self.node_holder(node)
        return None

    def entry_restricted(self, node, owner):
        if self.contacts.claims.get(node, {}).get(OCCUPATION) not in (None, owner):
            return True
        wars = self.simulation.wars
        return (self.fort_holder(node) not in (None, owner)
                or wars.enabled and wars.hostile(owner, self.node_holder(node)))

    def conflict_limit(self, key, node, opponent):
        """Сторона в бою определяется владельцем, полномочия проверяем и для его командира."""
        sim = self.simulation
        if not sim.wars.enabled:
            return None
        owner = self.forms[key].owner
        commander = sim.allegiances.commander(key, owner)
        if not sim.wars.hostile(owner, opponent) or commander == opponent:
            return 'Нет действующей войны с указанной стороной'
        if self.node_holder(node) not in (None, owner, opponent):
            return 'Узел удерживает третья сторона'
        if not sim.politics.allows_move(owner, node, self.units[key]):
            return 'Нет политического мандата на занятие узла'
        return None

    def known_opponents(self, key, node, actor=None):
        form = self.forms[key]
        if self.simulation.recon is not None:
            commander = actor if actor is not None else self.simulation.allegiances.commander(key, form.owner)
            report = self.simulation.recon.known.get((commander, node))
            if report is None:
                return []
            sides = {info['owner'] for info in report['units'].values()}
            if report['holder'] is not None:
                sides.add(report['holder'])
            wars = self.simulation.wars
            return sorted(side for side in sides if side != form.owner
                          and (not wars.enabled or wars.hostile(form.owner, side))
                          and self.simulation.politics.allows_move(form.owner, node, self.units[key]))
        holder = self.node_holder(node)
        irregular = getattr(self.simulation, 'irregular', None)
        opponents = {holder} if holder not in (None, form.owner) else set()
        opponents.update(other.owner for other_key, other in self.forms.items()
                         if other.owner != form.owner and other.scale == 'ordinary'
                         and self.contacts.present(other_key, node)
                         and (irregular is None or irregular.visible_to(other_key, form.owner)))
        return sorted(side for side in opponents if not self.conflict_limit(key, node, side))

    def conflict_options(self, key, actor):
        form, unit = self.forms[key], self.units[key]
        if ((self.simulation.morale is not None and not self.simulation.morale.can_assault(key))
                or not self.battles.ready(key)
                or self.simulation.allegiances.commander(key, form.owner) != actor):
            return {}, None
        edges = sorted({edge for route in unit.routes
                        if self.route_allowed(route, form.owner, known=True)
                        for edge in self.simulation.routes[route].edges
                        if all(self.simulation.politics.allows_move(form.owner, node, unit)
                               for node in self.simulation.edges[edge].nodes if node != form.node)})
        candidates = {form.node}
        for edge in edges:
            left, right = self.simulation.edges[edge].nodes
            if self.simulation.wars.enabled and form.node not in (left, right):
                continue
            candidates.add(right if left == form.node else left)
        targets = {node: sides for node in sorted(candidates)
                   if (sides := self.known_opponents(key, node, actor))}
        siege = self.sieges.active.get(key)
        prepare = (siege.target if siege is not None and self.sieges.established.get(key) == siege
                   and siege.prepared_turn is None and self.sieges.works_value(siege.target) else None)
        return targets, prepare

    def validate_unit(self, unit):
        return (isinstance(unit.role, str) and bool(unit.role) and isinstance(unit.profile, str)
                and bool(unit.profile) and integer(unit.speed) and integer(unit.capacity)
                and integer(unit.reserve) and unit.reserve <= unit.capacity
                and combat_rating(unit.readiness) and integer(unit.upkeep, 1)
                and type(unit.retreating) is bool and integer(unit.missed_streak)
                and integer(unit.recovery_remaining)
                and unit.recovery_remaining <= self.supply_crises.recovery_turns(unit)
                and (unit.review_after is None or integer(unit.review_after, 1)) and isinstance(unit.routes, list)
                and unit.mobility in ('ground', 'flight', 'naval')
                and all(route in self.simulation.routes for route in unit.routes))

    def step(self, turn, note, rested=()):
        self.movement.arrived = set()
        self.movement.moved = set()
        rested = set(rested)
        orders = [order for order in self.orders if order.turn == turn]
        orders.extend(self.planned_orders)
        scheduled_now = {order.unit for order in orders}
        self.planned_orders.clear()
        cmd = getattr(self.simulation, 'command', None)
        if self.command_pending:
            due_now = [row for row in self.command_pending if row['due'] <= turn]
            if due_now:
                self.command_pending = [row for row in self.command_pending if row['due'] > turn]
                for row in sorted(due_now, key=lambda r: r['token']):
                    order = replace(UnitOrder(**row['order']), turn=turn)
                    applied = self.issue(order.unit, order, note, bypass_delay=True)
                    note('unit_order', order.unit, 'Исполнен приказ, полученный с задержкой', action=order.action,
                         applied=applied, target=order.target, token=row['token'], delivered=True,
                         **({'opponent': order.opponent} if order.opponent is not None else {}))
                    if applied:
                        scheduled_now.add(order.unit)
        if cmd is not None and cmd.delegates:
            for order in cmd.auto_orders(turn, scheduled_now):
                orders.append(order)
                scheduled_now.add(order.unit)
        forts = self.simulation.fortifications
        previous_damage = forts.damage_taken.copy() if forts is not None and forts.sites else {}
        arrivals = (self.movement.recent_arrivals() if (
            self.coordination.has_arrival_condition() or any(
                order.when and 'opponent_arrived' in order.when for order in orders)) else set())
        ordered_now = set()
        surrenders = []
        repairs = []
        construction = []
        restoration = []
        reinforcements = []
        resupplies = []
        for order in orders:
            if order.action == 'surrender_unit':
                self.retreats.surrenders.append(order)
            elif order.action == 'surrender':
                surrenders.append(order)
            elif order.action == 'repair_fort':
                repairs.append(order)
            elif order.action == 'build_fort':
                construction.append(order)
            elif order.action == 'restore_settlement':
                restoration.append(order)
            elif order.action == 'reinforce':
                reinforcements.append(order)
            elif order.action == 'resupply':
                resupplies.append(order)
            else:
                condition_met = order.when is None or (order.opponent, order.target) in arrivals
                applied = self.commands.resolve_order(order, note, condition_met=condition_met, rested=rested)
                if applied:
                    ordered_now.add(order.unit)
                if applied and order.action == 'rest':
                    rested.add(order.unit)
        self.coordination.run(turn, note, arrivals, ordered_now)
        self.retreats.start(note)
        self.movement.resume_marches(turn, rested, note)
        if self.simulation.morale is not None:
            self.simulation.morale.prepare_battles(note)
        arrivals = self.movement.advance_assaults(turn, note)
        occupied = self.movement.resolve_crossings(turn, note)
        blocked = self.movement.blocked_moves()
        recruiting = {order.unit for order in reinforcements} | self.reinforcement_transfers.keys()
        unit_items = sorted(self.units.items())
        if self.simulation.capacity is not None:
            unit_items.sort(key=lambda item: (
                item[0] not in self.retreats.active, item[1].progress == 0, item[0]))
        naval = getattr(self.simulation, 'naval', None)
        on_water = ({key: unit.edge for key, unit in self.units.items() if unit.edge in naval.water}
                    if naval is not None else {})
        for key, unit in unit_items:
            if not self.forms[key].troops and key not in recruiting and turn > self.contacts.legacy_through:
                continue
            escorts = self.simulation.convoys.escorts if self.simulation.convoys is not None else {}
            assault_arrival = (False if key in escorts else
                               self.movement.advance_unit(key, unit, arrivals, note,
                                                          fought=key in occupied, blocked=key in blocked))
            if key not in rested:
                self.supply.consume(key, unit, assault_arrival, arrivals, note)
        if naval is not None:
            naval.after_movement(on_water, note)
        wf = getattr(self.simulation, 'warfare', None)
        if wf is not None:
            wf.after_movement(note)
        if self.fatigue is not None:
            for key in sorted(self.movement.moved):
                self.fatigue.apply(key, 'march', self.fatigue.cfg['march_loss'], note)
            shortage_keys = {entry['subject'] for entry in self.simulation.current
                             if entry['kind'] == 'unit_shortage'}
            for key in sorted(shortage_keys):
                self.fatigue.apply(key, 'shortage', self.fatigue.cfg['shortage_loss'], note)
        if self.simulation.convoys is not None:
            self.simulation.convoys.sync(note)
        if self.simulation.gear is not None:
            self.simulation.gear.service(note)
        self.simulation.settlements.advance()
        if forts is not None and forts.sites:
            forts.maintain(note)
        mark = len(self.simulation.current)
        self.battles.step(turn, arrivals, occupied, note)
        if self.fatigue is not None:
            battle_keys = {key for event in self.simulation.current[mark:]
                           if event['kind'] in ('battle', 'contact', 'battle_stage') and event.get('rolls')
                           for keys in event.get('sides', {}).values() for key in keys}
            for key in sorted(battle_keys):
                if key in self.units:
                    self.fatigue.apply(key, 'battle', self.fatigue.cfg['battle_loss'], note)
            self.fatigue.review_draws(mark, note)
        if self.simulation.morale is not None:
            self.simulation.morale.review_draws(mark, note)
        if self.field_battle is not None:
            self.field_battle.prune()
        self.contacts.node_meetings(turn, occupied, note)
        for order in surrenders:
            self.commands.resolve_order(order, note)
        for order in sorted(repairs, key=lambda order: (order.target, order.unit)):
            self.commands.resolve_order(order, note)
        for order in sorted(construction, key=lambda order: (order.target, order.unit)):
            self.commands.resolve_order(order, note)
        for order in sorted(restoration, key=lambda order: (order.target, order.unit)):
            self.commands.resolve_order(order, note)
        if forts is not None and forts.sites:
            forts.report_damage(previous_damage, note)
        self.supply.distribute(resupplies, note)
        self.reinforcements.advance_reinforcements(turn, note)
        for order in sorted(reinforcements, key=lambda order: (order.target, order.unit)):
            self.commands.resolve_order(order, note)
        return occupied

    def snapshot(self):
        return {'units': {key: {field: value for field, value in asdict(unit).items()
                                if (field != 'mobility' or value != 'ground')
                                and (field != 'recovery_remaining' or value)}
                          for key, unit in self.units.items()},
                'formations': {key: asdict(form) for key, form in self.forms.items()},
                **self.retreats.snapshot(),
                **self.reinforcements.snapshot(),
                **({'assaults': self.battles.snapshot()} if self.battles.assaults else {}),
                **({'disputes': self.battles.disputes_snapshot()} if self.battles.disputes else {}),
                **({'sieges': self.sieges.snapshot()} if self.sieges.active else {}),
                **({'marches': {key: asdict(march) for key, march in self.marches.items()}}
                   if self.marches else {}),
                **({'group_orders': self.coordination.snapshot()} if self.coordination.active else {}),
                **({'command_orders': {'serial': self.command_serial,
                                      'pending': [dict(row) for row in self.command_pending]}}
                   if getattr(self.simulation, 'command', None) is not None else {}),
                **({'defend_state': self.field_battle.snapshot()}
                   if self.field_battle is not None and self.field_battle.defend else {}),
                **({'fatigue': self.fatigue.snapshot()}
                   if self.fatigue is not None and self.fatigue.snapshot() else {})}

    def restore(self, state):
        units = named_records(state, 'units', Unit)
        forms = named_records(state, 'formations', Formation)
        for key, form in forms.items():
            require(form.scale in ('ordinary', 'unknown', 'exceptional') and form.node in self.simulation.nodes
                    and integer(form.control) and (key not in units or form.scale == 'ordinary'),
                    'Некорректное состояние формирования в сохранении')
            forms[key] = self.troops.prepare(key, form, saved=True)
        marches = named_records(state, 'marches', LocalMarch) if 'marches' in state else {}
        require(units.keys() <= forms.keys() and all(self.validate_unit(unit)
                    and combat_rating(forms[key].combat) and unit.readiness <= forms[key].combat
                    and (unit.edge is None and unit.target is None and unit.progress == 0
                         or unit.mobility == 'flight' and unit.edge is None and isinstance(unit.target, str)
                         and unit.target != forms[key].node
                         and unit.target in self.movement.air_distances(forms[key].node) and integer(unit.progress)
                         and unit.progress < self.movement.air_distances(forms[key].node)[unit.target]
                         or unit.mobility in ('ground', 'naval') and unit.edge in self.simulation.edges
                         and unit.target in self.simulation.edges[unit.edge].nodes
                         and forms[key].node in self.simulation.edges[unit.edge].nodes
                         and forms[key].node != unit.target and integer(unit.progress)
                         and unit.progress < (self.simulation.seasons.edge_cost(unit.edge)
                                              if getattr(self.simulation, 'seasons', None) is not None
                                              else self.simulation.edges[unit.edge].cost))
                    for key, unit in units.items()), 'Некорректное состояние формирований')
        for key, unit in units.items():
            require(unit.profile == self.declared_profiles.get(key),
                    f'{key}: изменился профиль снабжения формирования')
            if unit.profile in self.supply.rations_per_supply:
                require('upkeep' in state['units'][key]
                        and unit.upkeep == self.supply.upkeep(unit.profile, forms[key].troops),
                        f'{key}: сохранённый расход upkeep не соответствует составу')
        for key, march in marches.items():
            require(key in units and self.simulation.mobility.can_march(key)
                    and isinstance(march.authority, str) and bool(march.authority)
                    and march.action in ('move', 'retreat', 'march') and isinstance(march.path, list) and march.path,
                    'Некорректный маршрут формирования в сохранении')
            unit = units[key]
            if march.action == 'march':
                path = [forms[key].node, *march.path]
                require(all(isinstance(node, str) and node in self.simulation.nodes for node in path)
                        and len(set(path)) == len(path)
                        and all(b in self.graph.get(a, {}) for a, b in zip(path, path[1:]))
                        and (unit.target is None or unit.target == march.path[0]) and not unit.retreating,
                        'Некорректный маршрут марша в сохранении')
                continue
            prefix = [forms[key].node] if unit.target is None else [forms[key].node, unit.target]
            require(self.movement.local_path([*prefix, *march.path])
                    and (unit.target is None or unit.retreating == (march.action == 'retreat')),
                    'Некорректный маршрут формирования в сохранении')
        self.units = units
        self.marches = marches
        self.forms.clear()
        self.forms.update(forms)
        self.reinforcements.restore(state)
        if 'assaults' in state:
            self.battles.restore(state)
        if 'disputes' in state:
            self.battles.restore_disputes(state['disputes'])
        self.coordination.restore(state.get('group_orders', {}))
        if getattr(self.simulation, 'command', None) is not None:
            saved_cmd = state.get('command_orders')
            require(isinstance(saved_cmd, dict) and set(saved_cmd) == {'serial', 'pending'}
                    and integer(saved_cmd['serial']) and isinstance(saved_cmd['pending'], list),
                    'Некорректное состояние задержанных приказов')
            self.command_serial = saved_cmd['serial']
            self.command_pending = [dict(row) for row in saved_cmd['pending']]
        if self.field_battle is not None:
            self.field_battle.restore(state.get('defend_state', {}))

    def air_distances(self, node):
        return self.movement.air_distances(node)

    def allowed(self, unit, edge, owner):
        return self.movement.allowed(unit, edge, owner)

    def deploy(self, actor, key, target, turn, note):
        return self.movement.deploy(actor, key, target, turn, note)

    def depot(self, form, unit):
        return self.supply.depot(form, unit)

    def known_moves(self, actor):
        return self.movement.known_moves(actor)

    def route_allowed(self, route, owner, *, known=False):
        return self.movement.route_allowed(route, owner, known=known)

    def key_of(self, unit_obj):
        import weakref
        idx = getattr(self, '_unit_obj_index', None)
        if idx is None:
            idx = {}
            self._unit_obj_index = idx
        cand = idx.get(id(unit_obj))
        if cand is not None and cand[0]() is unit_obj and self.units.get(cand[1]) is unit_obj:
            return cand[1]
        for key, other in self.units.items():
            if other is unit_obj:
                idx[id(unit_obj)] = (weakref.ref(unit_obj), key)
                return key
        return None

    def stop(self, unit):
        return self.movement.stop(unit)

    def issue(self, key, order, note, *, continuing=False, from_schedule=False, bypass_delay=False):
        return self.commands.issue(key, order, note, continuing=continuing, from_schedule=from_schedule,
                                   bypass_delay=bypass_delay)

    def validate_orders(self, orders):
        return self.commands.validate_orders(orders)
