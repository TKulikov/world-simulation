"""Сверка состояния поселений с выдачами, учётом морали и сменами контроля."""

from collections import Counter
from dataclasses import asdict, replace

from world_simulation.core.model import integer, require


AFTERMATH_FIELDS = ('wounded', 'away', 'sheltered', 'ruins')


def check_snapshot(states, sites, snapshot):
    saved = snapshot.get('settlements')
    require(isinstance(saved, dict) and saved.keys() == states.keys(), 'Изменился список поселений')
    for node, state in states.items():
        expected = asdict(state)
        if sites[node].aftermath is None:
            for key in AFTERMATH_FIELDS:
                del expected[key]
        require(saved[node] == expected
                and all(type(saved[node][key]) is type(value) for key, value in expected.items()),
                f'{node}: состояние поселения расходится с журналом')


def control(state, site, turn, event):
    holder, owner = event.get('holder'), event.get('owner')
    require(event.get('previous') == state.holder and isinstance(holder, str) and holder
            and isinstance(owner, str) and owner
            and (holder != state.holder or (holder != owner) != (state.occupied_since is not None)),
            'Некорректная смена контроля поселения')
    state.change_control(site, turn, holder, owner)
    require(event.get('displaced') == state.displaced and event.get('morale') == state.morale,
            'Последствия смены контроля расходятся с журналом')


def morale(state, site, event):
    total, unsupplied = event.get('garrison'), event.get('unsupplied')
    siege, isolation = event.get('siege_turns'), event.get('isolation_turns')
    require(integer(total) and integer(unsupplied) and unsupplied <= total
            and integer(siege) and integer(isolation) and isolation <= siege
            and event.get('holder') == state.holder and event.get('before') == state.morale
            and event.get('unserved') == state.unserved, 'Неверное состояние гарнизона в журнале')
    losses = state.advance(site, bool(siege), bool(isolation), total, unsupplied)
    require(state.siege_turns == siege and state.isolation_turns == isolation
            and event.get('morale') == state.morale and event.get('losses') == losses,
            'Расчёт морали гарнизона расходится с журналом')


def aftermath_event(states, sites, key, event):
    require(key in sites and sites[key].aftermath is not None, 'Последствия боя без правил aftermath')
    state, rules = states[key], sites[key].aftermath
    require(integer(event.get('ruins')) and state.ruins + rules.ruin_per_battle == event['ruins']
            and isinstance(event.get('wounded'), dict),
            'Некорректные разрушения после боя')
    state.ruins = event['ruins']
    for kind, count in event['wounded'].items():
        require(integer(count, 1), 'Некорректное число раненых')
        pool = state.wounded.setdefault(event.get('defender'), {})
        pool[kind] = pool.get(kind, 0) + count


def restored_event(state, site, event):
    rules = site.aftermath
    require(rules is not None and integer(event.get('cost'), 1) and event['cost'] == rules.rebuild_cost
            and integer(event.get('ruins')) and state.ruins > 0
            and event['ruins'] == max(0, state.ruins - rules.rebuild_amount),
            'Некорректная смена восстановления поселения')
    state.ruins = event['ruins']


def refuge_event(states, sites, key, event):
    require(key in sites and sites[key].aftermath is not None, 'Перемещение жителей без правил aftermath')
    state = states[key]
    origin, destination = event.get('origin'), event.get('destination')
    require(origin == key and destination in sites[key].aftermath.refuge_nodes and destination in states,
            'Недопустимое направление перемещения жителей')
    target = states[destination]
    if 'fled' in event:
        fled = event['fled']
        require(integer(fled, 1) and target.sheltered + fled == event.get('sheltered'),
                'Некорректный уход беженцев')
        state.away[destination] = state.away.get(destination, 0) + fled
        target.sheltered += fled
    else:
        returned = event.get('returned')
        require(integer(returned, 1) and state.away.get(destination, 0) >= returned
                and target.sheltered - returned == event.get('sheltered'),
                'Некорректное возвращение беженцев')
        state.away[destination] -= returned
        if not state.away[destination]:
            del state.away[destination]
        target.sheltered -= returned


def healed_event(state, site, event):
    rules = site.aftermath
    owner, kind, healed = event.get('owner'), event.get('troop'), event.get('healed')
    pool = state.wounded.get(owner, {})
    require(rules is not None and isinstance(owner, str) and isinstance(kind, str)
            and integer(healed, 1) and pool.get(kind, 0) >= healed,
            'Некорректное выздоровление раненых')
    pool[kind] -= healed
    if not pool[kind]:
        del pool[kind]
    if not pool:
        del state.wounded[owner]


def restore_settlements(settlements, saved, journal, planning):
    sim, sites = settlements.sim, settlements.sites
    states = {node: replace(state, wounded={o: dict(p) for o, p in state.wounded.items()},
                            away=dict(state.away))
              for node, state in settlements.states.items()}
    issued = Counter()
    demanded = Counter()
    for turn, row in enumerate(journal, 1):
        fed, counted, changed, returns = set(), set(), set(), {}
        fled_today = Counter()
        turn_demands = {node: site.demand_for(states[node].population(site)) for node, site in sites.items()}
        for node, site in sites.items():
            demanded[site.store] += turn_demands[node]
            if not turn_demands[node]:
                states[node].feed(site, 0)
        for event in row['entries']:
            kind, key = event['kind'], event['subject']
            if kind == 'issue' and key in settlements.by_store:
                node = settlements.by_store[key]
                site, state = sites[node], states[node]
                amount, population = event.get('issued'), state.population(site)
                demand = site.demand_for(population)
                require(node not in fed and integer(amount) and amount <= demand
                        and event.get('missed') == demand - amount, 'Некорректная выдача жителям')
                state.feed(site, amount)
                require(event.get('civilians') == dict(node=node, population=population,
                        unserved=state.unserved, shortage_turns=state.shortage_turns),
                        'Выдача жителям расходится с журналом')
                issued[key] += amount
                fed.add(node)
            elif kind == 'garrison_morale':
                require(key in sites and (key in fed or not turn_demands[key]) and key not in counted,
                        'Нарушен порядок расчёта морали гарнизона')
                morale(states[key], sites[key], event)
                counted.add(key)
            elif kind == 'settlement_control':
                require(key in sites, 'Неизвестное поселение в журнале')
                control(states[key], sites[key], turn, event)
                changed.add(key)
            elif kind == 'settlement_return':
                require(key in sites and key not in returns and integer(event.get('returned'), 1),
                        'Некорректное возвращение жителей')
                returns[key] = event['returned']
            elif kind == 'settlement_aftermath':
                aftermath_event(states, sites, key, event)
            elif kind == 'settlement_restored':
                require(key in sites, 'Неизвестное поселение в восстановлении')
                restored_event(states[key], sites[key], event)
            elif kind == 'settlement_refuge':
                refuge_event(states, sites, key, event)
                if 'fled' in event:
                    fled_today[key] += event['fled']
            elif kind == 'settlement_healed':
                require(key in sites, 'Неизвестное поселение в выздоровлении')
                healed_event(states[key], sites[key], event)
        snapshot = row['state']
        forces = snapshot['units']
        besieged = {s['target'] for s in forces.get('sieges', {}).values()}
        defended = {form['node'] for key, form in forces['formations'].items()
                    if form['node'] in states and form['owner'] == states[form['node']].holder and form['troops']
                    and key in forces['units'] and forces['units'][key].get('mobility', 'ground') == 'ground'
                    and forces['units'][key]['target'] is None}
        for node, site in sites.items():
            paused = snapshot.get('scales', {}).get(node) == 'pf2e'
            require((node in fed) == (turn_demands[node] > 0) and (node in counted) == (not paused),
                    'Неполный журнал поселения')
            returned = states[node].finish(site, besieged=node in besieged, paused=paused,
                                           defended=node in defended, changed=node in changed)
            require(returns.get(node, 0) == returned, 'Возвращение жителей расходится с журналом')
            if fled_today[node]:
                states[node].displaced = max(0, states[node].displaced - fled_today[node])
        check_snapshot(states, sites, snapshot)

    for event in planning:
        if event['kind'] == 'settlement_control':
            node = event['subject']
            require(node in sites, 'Неизвестное поселение при планировании')
            control(states[node], sites[node], sim.turn, event)
    check_snapshot(states, sites, saved)
    for node, site in sites.items():
        state, store = states[node], sim.stores[site.store]
        require(state.holder == sim.units.node_holder(node)
                and (state.occupied_since is not None) == (state.holder != settlements.owner(node)),
                f'{node}: неверный контроль поселения')
        require(store.node == node and store.owner == sim.scenario['stores'][site.store]['owner']
                and integer(store.issue_per_turn) and store.issue_per_turn == site.demand_for(state.population(site))
                and store.issued >= issued[site.store]
                and store.missed == demanded[site.store] - issued[site.store],
                f'{node}: склад расходится с выдачей жителям')
    return states
