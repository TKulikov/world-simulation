from typing import TYPE_CHECKING

from world_simulation.core.model import integer, require

if TYPE_CHECKING:
    from world_simulation.world.crises import World


class CrisisProgression:
    def __init__(self, world: "World"):
        self.world = world

    def validate_orders(self, orders):
        world = self.world
        seen = set()
        for order in orders:
            require(integer(order.turn, 1) and order.crisis in world.crises
                    and order.decision in ('confirm', 'activate', 'resolve')
                    and (order.finding is None or isinstance(order.finding, str) and order.finding)
                    and (order.location is None or order.location in world.nodes)
                    and (order.public_report is None or isinstance(order.public_report, str) and order.public_report)
                    and (not order.effects or order.decision == 'resolve' and order.finding is not None)
                    and (order.decision != 'confirm' or order.finding is not None
                         and world.crises[order.crisis].confirmation is not None
                         and order.location is None and order.public_report is None)
                    and (order.turn, order.crisis) not in seen, 'Некорректное вмешательство ведущего')
            seen.add((order.turn, order.crisis))
            require(isinstance(order.effects, dict) and all(
                actor in world.council.resources and isinstance(changes, dict) and all(
                    resource in world.council.resources[actor] and type(delta) is int
                    for resource, delta in changes.items())
                for actor, changes in order.effects.items()), 'Некорректное последствие внешней сцены')

    def condition(self, condition):
        world = self.world
        return condition is not None and world.council.resources[condition.actor][condition.resource] >= condition.minimum

    def change(self, key, status, turn, source, note, public_report=None):
        world = self.world
        crisis = world.crises[key]
        front = world.fronts[key]
        front.status = status
        front.active_since = turn if status == 'active' else None
        front.next_turn = turn if status == 'active' and crisis.scene is None else None
        if status == 'resolved' and (domain := world.domains.get(key)):
            domain.pending = None
        note('front', key, 'Открыт фронт' if status == 'active' else 'Фронт разрешён',
             status=status, node=front.location or crisis.node, decision_source=source)
        self.notify(key, status, turn, public_report)

    def notify(self, key, status, turn, statement=None):
        world = self.world
        for actor, delay in sorted(world.crises[key].witnesses.items()):
            for recipient in world.heirs.get(actor, [actor]):
                world.messages.put(turn + delay, recipient, key, status, turn, statement)

    def apply_effects(self, key, changes, note, source):
        world = self.world
        for actor, effects in changes.items():
            pool = world.council.resources[actor]
            for resource, requested in effects.items():
                delta = max(-pool[resource], requested)
                pool[resource] += delta
                world.council.net_production[resource] = world.council.net_production.get(resource, 0) + delta
                note('crisis_effect', key, 'Последствие кризиса', actor=actor, resource=resource,
                     delta=delta, decision_source=source)

    def blocked_mines(self) -> set[str]:
        world = self.world
        return {mine for key, crisis in world.crises.items() if world.fronts[key].status == 'active'
                for mine in crisis.mine_blockade}

    def road_hazard(self, edge):
        world = self.world
        endpoints = world.edges[edge]['nodes']
        for key, domain in sorted(world.domains.items()):
            if world.fronts[key].status == 'active' and any(
                domain.sites[site].get('road_blockade') and domain.sites[site]['node'] in endpoints
                for site in domain.affected_sites()
            ):
                return key
        return None

    def execute_domain(self, actor, action):
        world = self.world
        domain = world.council.domains.get(actor)
        return domain is not None and domain.execute(actor, action)

    def formation_at_front(self, crisis):
        world = self.world
        units = world.council.units
        return next((key for key, unit in sorted(units.units.items())
                     if unit.target is None and units.forms[key].troops and units.forms[key].owner == crisis.subject
                     and units.forms[key].node == crisis.node), None)

    def step(self, turn, note, lose_inventory):
        world = self.world
        for order in world.orders:
            if order.turn != turn:
                continue
            crisis = world.crises[order.crisis]
            front = world.fronts[order.crisis]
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
        for key, crisis in sorted(world.crises.items()):
            front = world.fronts[key]
            triggers, counter = world.conditions[key]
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
            domain = world.domains.get(key)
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
            for move in world.transfers[key]:
                origin = world.council.resources[move.sender]
                destination = world.council.resources[move.recipient]
                amount = min(move.amount, origin[move.resource])
                origin[move.resource] -= amount
                destination[move.resource] += amount
                note('crisis_transfer', key, 'Запас перешёл между сторонами', sender=move.sender,
                     recipient=move.recipient, resource=move.resource, amount=amount)
            for source, amount in crisis.mana_loss.items():
                spent = world.resources.spend_source(source, amount)
                note('crisis_effect', key, world.resources.loss_text, source=source, amount=spent)
            for store, amount in crisis.inventory_loss.items():
                lost = lose_inventory(store, amount)
                note('crisis_effect', key, 'Утрачена добытая партия', store=store, amount=lost)
            front.changes += 1
            front.next_turn = turn + crisis.interval
            if turn != front.active_since:
                self.notify(key, 'active', turn)
        for _, _, actor, key, status, observed, statement in world.messages.ready(turn):
            evidence = {'crisis': key, 'status': status, 'observed': observed, 'turn': turn}
            if statement is not None:
                evidence['statement'] = statement
            if evidence in world.reports[actor][-1:]:
                continue
            world.reports[actor].append(evidence)
            world.council.incidents[actor][key] = status
            note('actor_incident', actor, 'Доставлено свидетельство о кризисе', **evidence)
