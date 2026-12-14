"""Перенос сохранений, где у обычного формирования была лишь боевая сила."""

from copy import deepcopy

from world_simulation.core.model import combat_points, combat_rating, require
from world_simulation.forces.troops import STANDARD


def _counts(combat):
    number = combat_points(combat)
    return {STANDARD: number} if number else {}


def _upgrade_event(event):
    """В старой истории десятая доля силы соответствует одному условному бойцу."""
    kind = event['kind']
    if kind == 'battle':
        losses = {key: _counts(value) for key, value in event['combat_losses'].items()}
        event.update(troop_losses=losses, branch_losses=deepcopy(losses))
    elif kind in ('battle_report', 'unit_desertion'):
        losses = _counts(event['combat_lost' if kind == 'battle_report' else 'lost'])
        event.update(troop_losses=losses, branch_losses=dict(losses), headcount=combat_points(event['combat']))
    elif kind == 'unit_reinforced':
        event.update(troop=STANDARD, people=combat_points(event['gained']), headcount=combat_points(event['combat']))


def upgrade_formations(simulation, data):
    """Дополняем снимки и записи журнала, сохраняя прежние решения и броски."""
    contacts = simulation.contacts
    require(not {'troop_types', 'troop_scale', 'rations_per_supply'} & simulation.scenario.keys()
            and all('troops' not in record for record in simulation.scenario['formations'].values()),
            'В старом сохранении нет сведений о типах бойцов')
    limits = {key: form.branch_limits.get(STANDARD, 0)
              for key, form in contacts.formations.items() if form.scale == 'ordinary'}
    splits = {(order.turn, order.unit): order.share['combat'] for order in simulation.units.orders
              if order.action == 'split'} if simulation.units is not None else {}
    for turn in [*data['journal'], {'state': data['state'], 'entries': []}]:
        snapshot = turn['state']
        if simulation.units is None:
            snapshot['contacts']['formations'] = contacts.snapshot()['formations']
            continue
        for event in turn['entries']:
            _upgrade_event(event)
            if event['kind'] != 'unit_order' or not event['applied']:
                continue
            key, target = event['subject'], event['target']
            if event['action'] == 'split':
                number = combat_points(splits[turn['turn'], key])
                limits[key] -= number
                limits[target] = number
            elif event['action'] == 'merge':
                limits[key] += limits.pop(target)
        for key, form in snapshot['units']['formations'].items():
            require('troops' not in form and 'branch_limits' not in form
                    and combat_rating(form['combat']), 'Некорректный старый состав формирования')
            if form['scale'] != 'ordinary':
                form.update(troops=None, branch_limits=None)
                continue
            limits[key] = max(combat_points(form['combat']), limits.get(key, 0))
            form.update(troops=_counts(form['combat']), branch_limits={STANDARD: limits[key]} if limits[key] else {})
