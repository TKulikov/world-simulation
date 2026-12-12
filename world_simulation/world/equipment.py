from typing import TYPE_CHECKING

from world_simulation.core.model import integer, require

if TYPE_CHECKING:
    from world_simulation.world.crises import World


class Equipment:
    def __init__(self, world: "World"):
        self.world = world

    def validate_kits(self, records):
        world = self.world
        seen = set()
        for order in records:
            kit = world.kits.get(order.kit)
            person = world.personalities.get(order.carrier)
            warehouse = world.kit_warehouses.get(order.warehouse)
            key = (order.turn, order.kit)
            require(integer(order.turn, 1) and key not in seen and kit is not None
                    and order.authority == kit.owner and person is not None
                    and (kit.carrier is None or order.carrier == kit.carrier)
                    and warehouse == (kit.owner, person.node, kit.resource)
                    and order.crisis in world.crises and kit.scene == order.crisis
                    and order.action in ('issue', 'return'), 'Некорректный приказ о комплекте или сингулярности')
            seen.add(key)

    def issue_kits(self, turn, stores, reserved_stock, note):
        world = self.world
        for order in world.kit_orders:
            if order.turn != turn:
                continue
            store = stores[order.warehouse]
            current = world.allocations.get(order.kit)
            if order.action == 'issue' and current is None and world.fronts[order.crisis].status == 'active':
                if (store.grain > reserved_stock(order.warehouse)
                        and not any(item.carrier == order.carrier for item in world.allocations.values())):
                    store.grain -= 1
                    world.allocations[order.kit] = order
                    note('kit_ready', order.kit, 'Комплект выдан носителю по мандату',
                         carrier=order.carrier, crisis=order.crisis)
                    continue
            if (order.action == 'return' and current is not None and current.carrier == order.carrier
                    and current.crisis == order.crisis):
                store.grain += 1
                del world.allocations[order.kit]
                note('kit_return', order.kit, 'Сингулярность возвращена на склад', warehouse=order.warehouse)
                continue
            note('kit_blocked', order.kit, 'Выдача или возврат комплекта невозможны')
