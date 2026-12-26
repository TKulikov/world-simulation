"""Потери продовольствия при подтверждённом враждебном присутствии."""

from dataclasses import asdict, dataclass

from world_simulation.core.dispatcher import record_id
from world_simulation.core.model import integer, require


DEVASTATION_ACTIONS = ('halt_devastation',)


@dataclass(frozen=True)
class HostilePresence:
    actor: str
    target: str
    started: int


class Devastation:
    def __init__(self, simulation, data):
        self.sim = simulation
        self.food = data.get('food_reserves', {})
        self.active = {}
        require(isinstance(self.food, dict) and (
            not self.food or simulation.council is not None and simulation.units is not None and simulation.map
        ), 'Для разорения нужны формирования, стратегические запасы и карта')
        for owner, record in self.food.items():
            require(owner in simulation.council.resources and isinstance(record, dict)
                    and record.keys() == {'resource', 'loss_per_turn'}
                    and isinstance(record['resource'], str)
                    and record['resource'] in simulation.council.resources[owner]
                    and integer(record['loss_per_turn'], 1),
                    f'{owner}: некорректный запас продовольствия для разорения')

    def present(self, key, record):
        units = self.sim.units
        unit = units.units.get(key)
        if unit is None or unit.target is not None or unit.readiness == 0:
            return False
        form = units.forms[key]
        return form.owner == record.actor and self.sim.map['places'][form.node].get('owner') == record.target

    def record_raid(self, actor, action):
        if action.target not in self.food:
            return
        key = action.station.unit
        previous = self.active.get(key)
        if previous is None or (previous.actor, previous.target) != (actor, action.target):
            presence = HostilePresence(actor, action.target, self.sim.turn)
            if self.present(key, presence):
                self.active[key] = presence

    def permitted(self, actor, action):
        units = self.sim.units
        return (action.target in self.food and action.target != actor
                and action.resource in units.units and units.forms[action.resource].owner == actor)

    def unavailable(self, actor, action):
        current = self.active.get(action.resource)
        if not self.permitted(actor, action) or current is None or (current.actor, current.target) != (actor, action.target):
            return 'формирование не разоряет территорию этой стороны'
        return None

    def apply(self, actor, action):
        if self.unavailable(actor, action) is not None:
            return False
        del self.active[action.resource]
        self.sim.note('devastation', actor, 'Формированию приказано прекратить разорение',
                      target=action.target, unit=action.resource)
        return True

    def prune(self):
        sim = self.sim
        if not sim.wars.enabled:
            return
        for key, presence in sorted(self.active.items()):
            if not sim.wars.hostile(presence.actor, presence.target):
                war = sim.wars.between(presence.actor, presence.target)
                status = sim.wars.states[war].status if war is not None else 'peace'
                del self.active[key]
                sim.note('devastation', presence.actor, 'Разорение прекращено: нет состояния войны',
                         target=presence.target, unit=key, reason=status)

    def advance(self):
        sim = self.sim
        for key, presence in sorted(self.active.items()):
            if not self.present(key, presence):
                del self.active[key]
                sim.note('devastation', presence.actor, 'Враждебное присутствие прекратилось',
                         target=presence.target, unit=key)
            elif presence.started < sim.turn:
                food = self.food[presence.target]
                resource = food['resource']
                pool = sim.council.resources[presence.target]
                loss = min(food['loss_per_turn'], pool[resource])
                if loss:
                    pool[resource] -= loss
                    net = sim.council.net_production
                    net[resource] = net.get(resource, 0) - loss
                    sim.note('devastation', presence.actor, 'Из-за разорения потеряно продовольствие',
                             target=presence.target, unit=key, node=sim.units.forms[key].node,
                             resource=resource, amount=loss)

    def evidence(self, actor, entry, observed):
        if entry['kind'] != 'devastation' or entry['target'] != actor:
            return None
        details = {name: entry[name] for name in ('unit', 'node', 'resource', 'amount') if name in entry}
        return {'id': record_id('devastation', entry['unit'], observed),
                'turn': observed + 1, 'observed': observed, 'source': entry['subject'],
                'text': entry['text'], **details}

    def snapshot(self):
        return {key: asdict(presence) for key, presence in self.active.items()}

    def restore(self, state):
        require(isinstance(state, dict), 'Некорректное состояние разорения')
        for key, row in state.items():
            require(isinstance(row, dict) and row.keys() == HostilePresence.__dataclass_fields__.keys()
                    and isinstance(row['actor'], str) and isinstance(row['target'], str)
                    and row['actor'] in self.sim.council.resources
                    and row['actor'] != row['target'] and row['target'] in self.food
                    and self.sim.wars.hostile(row['actor'], row['target'])
                    and integer(row['started'], 1) and row['started'] <= self.sim.turn,
                    f'{key}: некорректная запись враждебного присутствия')
            self.active[key] = HostilePresence(**row)
