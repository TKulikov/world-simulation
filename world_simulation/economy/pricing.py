"""Рыночное ценообразование от запасов, спроса, срока хранения и денежной эмиссии."""

from world_simulation.core.model import integer, require


class MarketPricing:
    def __init__(self, sim, data):
        self.sim = sim
        require(isinstance(data, dict) and set(data) <= {'defaults', 'offers'}, 'market_pricing: неизвестные поля')
        defaults = data.get('defaults', {})
        raw_offers = data.get('offers')
        require(isinstance(defaults, dict) and isinstance(raw_offers, dict) and raw_offers
                and set(raw_offers) <= set(sim.offers), 'market_pricing.offers: нужны ключи из offers')
        allowed = {'base_price', 'stock_ref', 'stock_elasticity', 'demand_elasticity',
                   'min_price', 'max_price', 'storage_discount', 'max_demand'}
        require(set(defaults) <= allowed, 'market_pricing.defaults: неизвестные параметры')
        self.cfg = {}
        for key, row in sorted(raw_offers.items()):
            require(isinstance(row, dict) and set(row) <= allowed, f'market_pricing.{key}: неизвестные параметры')
            merged = {**defaults, **row}
            offer = sim.offers[key]
            base = merged.get('base_price', offer.price if offer.price >= 1 else 1)
            stock_ref = merged.get('stock_ref', max(1, offer.amount * 3))
            se = merged.get('stock_elasticity', 0.5)
            de = merged.get('demand_elasticity', 0.15)
            min_p = merged.get('min_price', max(1, base // 2))
            max_p = merged.get('max_price', base * 3)
            sd = merged.get('storage_discount', 0.02)
            max_d = merged.get('max_demand', max(1, offer.amount) * 50)
            require(integer(base, 1) and integer(stock_ref, 1) and type(se) in (int, float) and se >= 0
                    and type(de) in (int, float) and de >= 0 and integer(min_p, 1) and integer(max_p, min_p)
                    and type(sd) in (int, float) and 0 <= sd < 1 and integer(max_d, 1),
                    f'market_pricing.{key}: неверные параметры цены')
            self.cfg[key] = {
                'base_price': base, 'stock_ref': stock_ref, 'stock_elasticity': float(se),
                'demand_elasticity': float(de), 'min_price': min_p, 'max_price': max_p,
                'storage_discount': float(sd), 'max_demand': max_d,
            }
        self.prices = {key: cfg['base_price'] for key, cfg in self.cfg.items()}
        self.pending = []
        self.demand = {key: 0 for key in self.cfg}
        self.unsold = {key: 0 for key in self.cfg}
        self.locked = {}

    def price_for(self, offer_key):
        return self.prices.get(offer_key, self.sim.offers[offer_key].price)

    def lock_price(self, booking_key, price):
        self.locked[booking_key] = price

    def unlock_price(self, booking_key):
        self.locked.pop(booking_key, None)

    def locked_price(self, booking_key):
        return self.locked.get(booking_key)

    def note_demand(self, offer_key, amount):
        if offer_key in self.cfg:
            cfg = self.cfg[offer_key]
            self.demand[offer_key] = min(cfg['max_demand'], self.demand.get(offer_key, 0) + amount)

    def note_sale(self, offer_key, amount):
        if offer_key in self.cfg:
            self.demand[offer_key] = max(0, self.demand.get(offer_key, 0) - amount)
            self.unsold[offer_key] = 0

    def _inflation(self):
        fin = getattr(self.sim, 'finance', None)
        return fin.inflation_factor() if fin is not None else 1.0

    def target_price(self, offer_key):
        cfg = self.cfg[offer_key]
        offer = self.sim.offers[offer_key]
        store = self.sim.stores[offer.source]
        stock = max(0, store.grain - store.minimum - self.sim.trade.reserved_stock(offer.source))
        stock_factor = (cfg['stock_ref'] / max(1, stock)) ** cfg['stock_elasticity']
        demand_ratio = self.demand.get(offer_key, 0) / max(1, offer.amount)
        demand_factor = (1.0 + demand_ratio) ** cfg['demand_elasticity']
        storage_factor = (1.0 - cfg['storage_discount']) ** min(self.unsold.get(offer_key, 0), 50)
        raw = cfg['base_price'] * stock_factor * demand_factor * storage_factor * self._inflation()
        value = int(round(raw))
        return max(cfg['min_price'], min(cfg['max_price'], value))

    def advance_turn(self, turn, note):
        remaining = []
        for row in sorted(self.pending, key=lambda r: (r[0], r[1])):
            eff, offer_key, price = row
            if eff <= turn:
                self.prices[offer_key] = price
                note('price_published', offer_key, 'Опубликована отложенная котировка рынка',
                     offer=offer_key, price=price, effective=eff)
            else:
                remaining.append(list(row))
        self.pending = remaining

        delay = self.sim.market_delay
        for offer_key in sorted(self.cfg):
            self.unsold[offer_key] = self.unsold.get(offer_key, 0) + 1
            target = self.target_price(offer_key)
            if delay == 0:
                if target != self.prices[offer_key]:
                    self.prices[offer_key] = target
                    note('price_published', offer_key, 'Опубликована рыночная цена предложения',
                         offer=offer_key, price=target, effective=turn)
            else:
                self.pending.append([turn + delay, offer_key, target])
                note('price_scheduled', offer_key, 'Котировка поставлена в очередь публикации',
                     offer=offer_key, price=target, effective=turn + delay)

    def end_turn(self, note):
        note('pricing_state', 'market_pricing', 'Снимок рыночных котировок',
             turn=self.sim.turn, snapshot=self._state_dict())

    # --- Снимок и восстановление ---

    def _state_dict(self):
        return {
            'prices': {k: self.prices[k] for k in sorted(self.prices)},
            'pending': sorted([list(r) for r in self.pending]),
            'demand': {k: self.demand[k] for k in sorted(self.demand)},
            'unsold': {k: self.unsold[k] for k in sorted(self.unsold)},
            'locked': {k: self.locked[k] for k in sorted(self.locked)},
        }

    def _set_state(self, state):
        self.prices = dict(state['prices'])
        self.pending = [list(r) for r in state['pending']]
        self.demand = dict(state['demand'])
        self.unsold = dict(state['unsold'])
        self.locked = dict(state['locked'])

    def snapshot(self):
        return self._state_dict()

    def restore(self, state, journal, planning, reservations=None):
        require(isinstance(state, dict) and set(state) == {'prices', 'pending', 'demand', 'unsold', 'locked'},
                'Некорректный снимок market_pricing')
        prices_replay = {k: cfg['base_price'] for k, cfg in self.cfg.items()}
        for record in journal:
            rows = [e['snapshot'] for e in record['entries'] if e['kind'] == 'pricing_state']
            require(len(rows) == 1, 'Должен быть один pricing_state за завершённый ход')
            self._check_state(rows[0])
            last = rows[-1]
            require(record['state'].get('market_pricing') == last
                    and set(last['locked']) <= set(record['state'].get('reservations', {})),
                    'Снимок market_pricing в итоге хода расходится с pricing_state')
            for e in record['entries']:
                if e['kind'] == 'price_published':
                    prices_replay[e['offer']] = e['price']
        for e in planning:
            if e['kind'] == 'price_published':
                prices_replay[e['offer']] = e['price']
        self._check_state(state)
        res_keys = set(reservations) if reservations is not None else set(state['locked'])
        require(state['prices'] == prices_replay and set(state['locked']) <= res_keys,
                'Корневой снимок market_pricing расходится с журналом и бронями')
        self._set_state(state)

    def _check_state(self, snap):
        keys = set(self.cfg)
        require(isinstance(snap, dict) and all(isinstance(snap[k], dict) for k in ('prices', 'demand', 'unsold'))
                and set(snap['prices']) == keys and set(snap['demand']) == keys and set(snap['unsold']) == keys,
                'Неверный набор предложений в pricing_state')
        require(all(integer(v, 1) for v in snap['prices'].values())
                and all(integer(v) for v in snap['demand'].values())
                and all(integer(v) for v in snap['unsold'].values())
                and isinstance(snap['locked'], dict) and isinstance(snap['pending'], list),
                'Неверные значения в pricing_state')

    def visible(self, actor):
        return {key: {'price': self.prices[key], 'quoted_for': self.sim.turn} for key in sorted(self.cfg)}
