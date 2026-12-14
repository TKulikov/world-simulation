"""Сверка состояния поселений с выдачами, учётом морали и сменами контроля."""

from collections import Counter
from dataclasses import asdict, replace

from world_simulation.core.model import integer, require


def check_snapshot(states, snapshot):
    saved = snapshot.get('settlements')
    require(isinstance(saved, dict) and saved.keys() == states.keys(), 'Изменился список поселений')
    for node, state in states.items():
        expected = asdict(state)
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


def restore_settlements(settlements, saved, journal, planning):
    sim, sites = settlements.sim, settlements.sites
    states = {node: replace(state) for node, state in settlements.states.items()}
    issued = Counter()
    for turn, row in enumerate(journal, 1):
        fed, counted, changed, returns = set(), set(), set(), {}
        for event in row['entries']:
            kind, key = event['kind'], event['subject']
            if kind == 'issue' and key in settlements.by_store:
                node = settlements.by_store[key]
                site, state = sites[node], states[node]
                amount = event.get('issued')
                require(node not in fed and integer(amount) and amount <= site.demand
                        and event.get('missed') == site.demand - amount, 'Некорректная выдача жителям')
                state.feed(site, amount)
                require(event.get('civilians') == dict(node=node, population=site.population,
                        unserved=state.unserved, shortage_turns=state.shortage_turns),
                        'Выдача жителям расходится с журналом')
                issued[key] += amount
                fed.add(node)
            elif kind == 'garrison_morale':
                require(key in fed and key not in counted, 'Нарушен порядок расчёта морали гарнизона')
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
        snapshot = row['state']
        forces = snapshot['units']
        besieged = {s['target'] for s in forces.get('sieges', {}).values()}
        defended = {form['node'] for key, form in forces['formations'].items()
                    if form['node'] in states and form['owner'] == states[form['node']].holder and form['troops']
                    and key in forces['units'] and forces['units'][key].get('mobility', 'ground') == 'ground'
                    and forces['units'][key]['target'] is None}
        for node, site in sites.items():
            paused = snapshot.get('scales', {}).get(node) == 'pf2e'
            require(node in fed and (node in counted) == (not paused), 'Неполный журнал поселения')
            returned = states[node].finish(site, besieged=node in besieged, paused=paused,
                                           defended=node in defended, changed=node in changed)
            require(returns.get(node, 0) == returned, 'Возвращение жителей расходится с журналом')
        check_snapshot(states, snapshot)

    for event in planning:
        if event['kind'] == 'settlement_control':
            node = event['subject']
            require(node in sites, 'Неизвестное поселение при планировании')
            control(states[node], sites[node], sim.turn, event)
    check_snapshot(states, saved)
    for node, site in sites.items():
        state, store = states[node], sim.stores[site.store]
        require(state.holder == sim.units.node_holder(node)
                and (state.occupied_since is not None) == (state.holder != settlements.owner(node)),
                f'{node}: неверный контроль поселения')
        require(store.node == node and store.owner == sim.scenario['stores'][site.store]['owner']
                and integer(store.issue_per_turn) and store.issue_per_turn == site.demand
                and store.issued >= issued[site.store]
                and store.missed == site.demand * len(journal) - issued[site.store],
                f'{node}: склад расходится с выдачей жителям')
    return states
