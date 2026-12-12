"""Мандаты независимых местных служб снабжения."""

from world_simulation.core.model import require


LOCAL_SERVICE_ACTIONS = ('align_service', 'withdraw_local_service')


class LocalServices:
    def __init__(self, allegiances, data):
        self.allegiances = allegiances
        self.sim = allegiances.sim
        records = data.get('political_services', [])
        require(isinstance(records, list) and all(
            isinstance(key, str) and key in self.sim.depots for key in records
        ) and len(set(records)) == len(records), 'Некорректный список местных служб')
        transferred = {key for depots in allegiances.feudal.depots.values() for key in depots}
        self.owners = {}
        self.initial_access = {}
        for key in records:
            depot = self.sim.depots[key]
            region = allegiances.by_actor.get(depot.owner)
            require(region is not None and depot.node in allegiances.regions[region]['nodes']
                    and key not in transferred,
                    f'{key}: службе нужен самостоятельный держатель склада в политическом регионе')
            self.owners[key] = depot.owner
            self.initial_access[key] = tuple(depot.authorized)
        self.validate_access()

    def permitted(self, actor, action):
        key = action.resource
        return (self.owners.get(key) == actor and action.target in self.sim.wallets
                and action.target != actor and action.target not in self.initial_access[key]
                and action.target in self.allegiances.participants(self.allegiances.by_actor[actor]))

    def unavailable(self, actor, action):
        if not self.permitted(actor, action):
            return 'нет полномочий распоряжаться этой службой'
        depot = self.sim.depots[action.resource]
        has_access = action.target in depot.authorized
        if action.kind == 'align_service':
            return 'допуск на снабжение уже предоставлен' if has_access else None
        return None if has_access else 'допуск на снабжение не предоставлялся'

    def apply(self, actor, action):
        if self.unavailable(actor, action) is not None:
            return False
        depot = self.sim.depots[action.resource]
        if action.kind == 'align_service':
            depot.authorized.append(action.target)
            message = 'Местная служба открыла снабжение'
        else:
            depot.authorized.remove(action.target)
            message = 'Местная служба прекратила снабжение'
        self.sim.note('political_local_service', actor, message, target=action.target, depot=action.resource)
        return True

    def visible(self, actor):
        sim = self.sim
        previous = next((row for row in reversed(sim.journal[-2:]) if row['turn'] < sim.turn), None)
        result = {}
        for key, owner in self.owners.items():
            depot = sim.depots[key]
            if actor == owner:
                result[key] = {'node': depot.node, 'access': list(depot.authorized)}
            else:
                known = previous['state']['depots'][key]['authorized'] if previous else self.initial_access[key]
                if actor in known:
                    result[key] = {'node': depot.node, 'owner': owner, 'access': [actor]}
        return result

    def validate_access(self):
        for key, owner in self.owners.items():
            depot = self.sim.depots[key]
            base = self.initial_access[key]
            allowed = self.allegiances.participants(self.allegiances.by_actor[owner])
            require(depot.owner == owner and isinstance(depot.authorized, list)
                    and all(isinstance(actor, str) and actor in self.sim.wallets
                            and (actor in base or actor != owner and actor in allowed)
                            for actor in depot.authorized)
                    and depot.authorized[:len(base)] == list(base)
                    and len(depot.authorized) == len(set(depot.authorized)),
                    f'{key}: некорректный сохранённый допуск к службе')
