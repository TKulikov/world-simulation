from dataclasses import asdict
import json
from typing import TYPE_CHECKING

from world_simulation.actors.choices import unavailable
from world_simulation.core.compat import legacy_source_view_key
from world_simulation.core.dispatcher import record_id
from world_simulation.core.persistence import fingerprint
from world_simulation.forces.records import FORT_ORDERS, SETTLEMENT_ORDERS
from world_simulation.politics.accords import ACCORD_ACTIONS
from world_simulation.politics.allegiances import POLITICAL_ACTIONS
from world_simulation.politics.devastation import DEVASTATION_ACTIONS
from world_simulation.strategy.plans import (
    CONFLICT_OPERATIONS, CRISIS_OPERATIONS, GROUP_OPERATIONS, MAX_CONTEXT_BYTES, OPERATIONS,
    SERVICE_OPERATIONS, Context,
)

if TYPE_CHECKING:
    from world_simulation.strategy.controller import Strategy


def compact_order(event):
    row = {key: value for key, value in event.items() if key not in ('choice', 'terms')}
    if 'choice' in event:
        choice = event['choice']
        row['choice'] = {'kind': choice['kind'], 'goal': choice.get('goal'),
                         'action': (choice.get('action') or {}).get('id')}
        if choice.get('request') is not None:
            row['choice']['request'] = {key: choice['request'][key]
                                        for key in ('sender', 'resource', 'amount')}
    if 'terms' in event:
        row['terms'] = {key: event['terms'][key] for key in ('sender', 'recipient', 'resource', 'amount')}
    return row


ACTION_ALWAYS = ('kind', 'resource', 'amount', 'target')
ACTION_DEFAULTS = {'duration': 1, 'risk': 0, 'period': 0, 'starts': 1, 'deliveries': 1,
                   'interval': 1, 'transit_turns': 0, 'cost': {}, legacy_source_view_key(): {}, 'transit_routes': [],
                   'evidence': None, 'incident': None, 'ability': None, 'station': None}


def formation_event(event, version, actor):
    if event['kind'] == 'unit_reinforced' and event.get('recruitment', {}).get('actor') != actor:
        return {key: value for key, value in event.items() if key != 'recruitment'}
    if version >= 3 or event['kind'] not in ('battle_report', 'contact_report', 'unit_desertion'):
        return event
    return {key: value for key, value in event.items()
            if key not in ('troop_losses', 'branch_losses', 'headcount')}


def sparse_fields(record, always, defaults):
    return {key: value for key, value in record.items()
            if key in always or key not in defaults or value != defaults[key]}


def compact_evidence(row):
    slim = dict(row)
    if 'request' in slim:
        request = slim['request']
        slim['request'] = sparse_fields(request, ('sender', 'recipient', 'resource', 'amount', 'turn'),
                                        {'deliveries': 1, 'interval': 1, 'transit_routes': [],
                                         'transit_turns': 0, 'ultimatum': False})
    return slim


class ContextBuilder:
    def __init__(self, strategy: "Strategy"):
        self.strategy = strategy

    @property
    def version(self):
        strategy = self.strategy
        if strategy.context_v2_through and strategy.simulation.turn <= strategy.context_v2_through:
            return 2
        return strategy.context_version

    def evidence(self, actor):
        strategy = self.strategy
        sim = strategy.simulation
        council = sim.council
        rows = []
        for index, row in enumerate(council.reports[actor]):
            rows.append({'id': record_id('message', index), 'source': (
                row['request']['sender'] if row['kind'] == 'request' else row['request']['recipient']),
                'observed': row['request']['turn'], **row})
        if sim.world is not None:
            rows.extend({'id': record_id('front', index), 'source': 'донесение о фронте', **row}
                        for index, row in enumerate(sim.world.reports[actor]))
        if sim.surveys is not None:
            rows.extend({'id': record_id('survey', row.link, row.turn), 'source': 'результат разведки',
                         'observed': row.turn, **asdict(row)}
                        for row in sim.surveys.findings.values() if row.actor == actor)
        for event in sim.politics.events:
            if event.actor == actor and event.person is not None and event.turn <= sim.turn:
                rows.append({'id': record_id('office_loss', actor, event.person), 'turn': event.turn,
                             'observed': event.turn, 'source': 'донесение об утрате командования',
                             'person': sim.politics.profiles[actor].offices[event.person],
                             'text': event.cause})
        if (mandate := sim.politics.mandate_for(actor)) is not None:
            from world_simulation.core.journal_index import get_journal_index
            vote_iter = [(t, e) for t, _, e in get_journal_index(sim).for_kinds('political_vote') if t <= sim.turn]
            vote_iter.extend((sim.turn, e) for e in sim.current if e['kind'] == 'political_vote')
            for turn, entry in vote_iter:
                if entry['subject'] == actor and entry['authorization_changed']:
                    vote = entry['vote']
                    rows.append({'id': record_id('war_vote', turn), 'turn': turn, 'observed': turn,
                                 'source': mandate.rules.evidence_source, 'target': vote['target'],
                                 'authorized': vote['authorized'], 'yes': vote['yes']})
        for row in sim.actor_reports:
            if row.actor == actor and row.turn <= sim.turn:
                rows.append({**row.record(), 'id': record_id('report', row.id)})
        reports = {'battle_report': 'battle', 'contact_report': 'contact',
                   'field_report': 'field', 'prisoners_released': 'release',
                   'fortification_report': 'fortification',
                   'morale_crisis': 'morale_crisis', 'settlement_report': 'settlement',
                   'siege_report': 'siege', 'unit_supply_crisis': 'supply_crisis'}
        from world_simulation.core.journal_index import get_journal_index
        for rec_turn, index, entry in get_journal_index(sim).for_kinds(tuple(reports), ordered=True):
            delivered = rec_turn + 1
            if delivered <= sim.turn and entry['subject'] == actor:
                report = reports[entry['kind']]
                rows.append({**formation_event(entry, self.version, actor),
                             'id': record_id(report, rec_turn, index),
                             'source': 'донесение формирования', 'turn': delivered,
                             'observed': rec_turn})
        rows.extend(sim.allegiances.evidence(actor))
        rows.extend(sim.wars.evidence(actor, sim))
        if sim.war_goals is not None:
            rows.extend(sim.war_goals.evidence(actor))
        if sim.war_dynamics is not None:
            rows.extend(sim.war_dynamics.evidence(actor))
        return sorted(rows, key=lambda row: (row['turn'], row['id']))

    def commanded_units(self, actor):
        strategy = self.strategy
        sim = strategy.simulation
        if sim.units is None:
            return {}
        result = {key: unit for key, unit in sim.units.units.items()
                  if sim.allegiances.commander(key, sim.units.forms[key].owner) == actor}
        cmd = getattr(sim, 'command', None)
        if cmd is not None:
            delegated = cmd.delegated_units_for(actor)
            for key in delegated:
                if key in sim.units.units:
                    result[key] = sim.units.units[key]
            for key in list(result):
                if cmd.is_exclusive(key) and key not in delegated:
                    del result[key]
        return result

    def _units(self, actor):
        sim = self.strategy.simulation
        units = {}
        known_nodes = set()
        for key, unit in sorted(self.commanded_units(actor).items()):
            form = sim.units.forms[key]
            edges = sorted({edge for route in unit.routes
                            if sim.units.route_allowed(route, form.owner, known=True)
                            for edge in sim.routes[route].edges
                            if all(sim.politics.allows_move(form.owner, node, unit)
                                   for node in sim.edges[edge].nodes if node != form.node)})
            units[key] = {name: getattr(unit, name) for name in
                          ('role', 'speed', 'reserve', 'capacity', 'readiness', 'upkeep',
                           'target', 'progress', 'missed_streak')}
            units[key].update(node=form.node, edges=[sim.edges[edge].nodes for edge in edges],
                              posted=key in sim.contacts.holders.values())
            if self.version >= 3:
                units[key].update(sim.units.troops.describe(form))
                units[key].update(sim.units.retreats.describe(key))
                if sim.units.fatigue is not None:
                    units[key].update(sim.units.fatigue.describe(key))
                if sim.morale is not None:
                    units[key].update(sim.morale.describe(key))
                if sim.care is not None:
                    units[key].update(sim.care.describe_unit(key))
                if sim.disease is not None:
                    units[key].update(sim.disease.describe_unit(key))
                if sim.service is not None:
                    units[key].update(sim.service.describe(key))
                    s_orders = sim.service.service_orders(key, actor)
                    if s_orders:
                        units[key]['service_orders'] = s_orders
                if sim.gear is not None:
                    units[key].update(sim.gear.describe(key))
                if sim.convoys is not None and key in sim.convoys.escorts:
                    units[key]['escort'] = sim.convoys.escorts[key]
                if sim.irregular is not None and key in sim.irregular.states:
                    units[key]['irregular'] = sim.irregular.describe(key)
                units[key].update(sim.units.supply.describe(key))
                if sim.fortifications is not None and (options := sim.fortifications.options(key, actor)):
                    units[key]['fort_orders'] = options
                if options := sim.settlements.restore_options(key, actor):
                    units[key]['settlement_orders'] = options
                units[key]['speed'] = sim.units.movement.speed(key)
                if sim.mobility.can_assault(key) or sim.mobility.ground_capable(key):
                    if sim.wars.enabled:
                        nearby = {node for edge in edges if form.node in sim.edges[edge].nodes
                                  for node in sim.edges[edge].nodes if node != form.node}
                        restricted = sorted(node for node in nearby if sim.units.entry_restricted(node, form.owner))
                        if restricted:
                            units[key]['restricted_entry'] = restricted
                    targets, prepare = sim.units.conflict_options(key, actor)
                    if targets:
                        units[key]['conflict_targets'] = targets
                    if prepare is not None:
                        units[key]['siege_orders'] = ['prepare_siege']
                        units[key]['siege_target'] = prepare
                parks = sim.siege_parks
                if parks is not None and sim.fortifications is not None:
                    park_orders, park_targets = [], {}
                    targets = sorted({siege.target for siege in sim.units.sieges.established.values()
                                      if next(parks.approaches(key, siege.target, established=True), None)
                                      and sim.fortifications.remaining(siege.target)})
                    if targets:
                        park_orders.append('deploy_park')
                        park_targets['deploy_park'] = targets
                    deployment = parks.active.get(key)
                    if (deployment is not None and sim.turn >= deployment.ready_turn
                            and parks.valid(key, deployment)):
                        park_orders.append('use_park')
                        park_targets['use_park'] = [deployment.target]
                    if park_orders:
                        units[key]['park_orders'] = park_orders
                        units[key]['park_targets'] = park_targets
                transfer = sim.units.reinforcement_transfers.get(key)
                if transfer:
                    units[key]['reinforcement'] = asdict(transfer)
                elif options := sim.units.reinforcements.options(key, actor):
                    units[key]['recruitment'] = options
            if unit.recovery_remaining:
                units[key]['recovery_remaining'] = unit.recovery_remaining
            if sim.units.supply_crises.active(unit):
                neighbors = {node for edge in edges for node in sim.edges[edge].nodes}
                units[key].update(supply_crisis=True, combat=form.combat,
                                  emergency_retreat=sorted(
                                      neighbors.intersection(sim.units.supply_crises.withdrawal_targets(key))))
            if sim.settlements.crisis_for(key):
                units[key]['morale_crisis'] = True
            if units[key].get('supply_crisis') or units[key].get('morale_crisis'):
                units[key]['besiegers'] = sorted({siege.owner for siege in sim.units.sieges.active.values()
                                                 if siege.target == form.node and siege.opponent == form.owner})
            if key in sim.units.marches:
                units[key]['march'] = sim.units.marches[key].path
            if key in sim.units.battles.assaults:
                assault = sim.units.battles.assaults[key]
                units[key]['assault'] = {'node': assault.target, 'committed': assault.committed,
                                         **({'disputed': True}
                                            if assault.target in sim.units.battles.disputes else {})}
            if form.owner != actor:
                units[key]['owner'] = form.owner
            if unit.mobility == 'flight':
                speed = units[key]['speed']
                units[key]['edges'] = []
                units[key]['flight_destinations'] = {
                    target: -(-cost // speed)
                    for target, cost in sim.units.air_distances(form.node).items()
                    if cost and speed and sim.politics.allows_move(form.owner, target, unit)
                    and (sim.map is None or sim.map['places'][target]['provenance'] != 'unknown')
                }
                known_nodes.update(units[key]['flight_destinations'])
            known_nodes.add(form.node)
            known_nodes.update(node for edge in edges for node in sim.edges[edge].nodes)
        return units, known_nodes

    @staticmethod
    def _visible_evidence(evidence, previous, turn):
        cited = set()
        if previous is not None and 'proposal' in previous:
            old = previous['proposal']
            cited.update(old['evidence'])
            for hypothesis in old['hypotheses']:
                cited.update(hypothesis['evidence'])
        recent_ids = {row['id'] for row in evidence[-40:]}
        visible = [compact_evidence(row) for row in evidence
                   if row['id'] in recent_ids or row['id'] in cited or row['turn'] == turn]
        keep = {row['id'] for row in visible if row['id'] in cited or row['turn'] == turn}
        return visible, keep

    def _add_politics(self, body, actor, actions, accords):
        sim = self.strategy.simulation
        if (mandate := sim.politics.mandate_for(actor)) is not None:
            body['war_vote'] = mandate.vote
        if any(action['kind'] in POLITICAL_ACTIONS for action in actions.values()):
            body['political_orders'] = (
                'Выбирай политический приказ через action. Для поддержки resource — своё формирование, '
                'target — получатель. Для независимости resource — регион, target признания — заявитель.'
            )
        if terms := sim.allegiances.feudal.visible(actor):
            body['service_terms'] = terms
        if coalitions := sim.allegiances.feudal.visible_coalitions(actor):
            body['coalitions'] = coalitions
        if titles := sim.allegiances.succession.visible(actor):
            body['titles'] = titles
        if services := sim.allegiances.services.visible(actor):
            body['local_services'] = services
        if accords:
            body['diplomatic_accords'] = accords
        if wars := sim.wars.visible(actor):
            body['wars'] = wars
        if sim.units is not None and (prisoners := sim.units.retreats.prisoners.visible(actor)):
            body['prisoners'] = prisoners
        if control := sim.allegiances.feudal.known_nodes(actor):
            body['local_control'] = control
        if support := sim.allegiances.visible(actor):
            body['political_support'] = support
        if claims := sim.allegiances.visible_claims(actor):
            body['independence_claims'] = claims

    def _add_profile(self, body, actor, view, known_nodes):
        strategy = self.strategy
        sim = strategy.simulation
        council = sim.council
        if domain := council.domains.get(actor):
            body['domain'] = domain.snapshot()
            if domain.detailed_journeys:
                lengths = {site: duration for (start, site), duration in domain.journeys.items()
                           if start == domain.position}
            else:
                lengths = {site: domain.journey(site) for site in sorted(domain.destinations())}
            body['domain']['journey_turns'] = lengths
            body['domain']['containment_turns'] = dict(domain.containment)
            body['domain']['sites'] = {k: v['label'] for k, v in domain.sites.items()}
        if sim.world is not None and actor in sim.world.personalities:
            body['personality'] = asdict(sim.world.personalities[actor])
        if self.version >= 2:
            dossier = council.dossiers[actor]
            if dossier:
                body['dossier'] = dossier
            if 'personality' in body:
                body['personality'].pop('source')
            if sim.map is not None:
                body['known_places'] = {key: sim.map['places'][key]['label'] for key in known_nodes}
            body['observations'] = [asdict(row) for _, row in sorted(view.observations.items())]
            body['goal_status'] = {goal.id: (
                'fulfilled' if view.resources[goal.resource] >= goal.minimum else
                'expired' if sim.turn > goal.deadline else 'open')
                for goal in view.goals if goal.starts <= sim.turn}
            body['decision_history'] = [
                {'turn': row['turn'], 'cause': row['cause'], **{
                    key: row['proposal'][key] for key in ('objective', 'reason', 'forecast', 'hypotheses')}}
                for row in sorted(strategy.records.values(), key=lambda row: row['turn'])
                if row['actor'] == actor and row['turn'] < sim.turn and row.get('proposal') is not None
                and 'invalid' not in row and 'error' not in row
            ][-4:]
            visible_kinds = {'actor_action', 'actor_blocked', 'actor_stage', 'actor_stage_result',
                             'actor_project_finished', 'actor_treaty', 'actor_deploy', 'actor_post',
                             'actor_raid', 'actor_split'}
            body['order_history'] = [
                {'turn': turn, 'entries': entries}
                for turn, events in [(row['turn'], row['entries']) for row in sim.journal[-6:]]
                + [(sim.turn, sim.current)]
                if (entries := [compact_order(event) for event in events
                               if event['subject'] == actor and event['kind'] in visible_kinds])
            ]
            body['history_window'] = {'reports_recent': 40, 'own_decisions': 4, 'own_order_turns': 6}

    def _add_campaign_context(self, body, actor, units):
        from copy import deepcopy
        from world_simulation.strategy.campaign import CAMPAIGN_DEFAULTS
        from collections import Counter

        sim = self.strategy.simulation
        roster = sim.units
        goal_nodes = []
        for w in sim.wars.rules.values():
            for g in (w.goals or {}).values():
                if g.get('side') == actor:
                    if g.get('node'):
                        goal_nodes.append(g['node'])
                    elif g.get('settlement'):
                        goal_nodes.append(g['settlement'])
                    else:
                        goal_nodes.extend(g.get('nodes', []))
        relevant_nodes = {row['node'] for row in units.values()} | set(goal_nodes)
        for row in units.values():
            relevant_nodes.update(row.get('conflict_targets', {}).keys())

        intel = {}
        if sim.recon is not None:
            for (own, node), report in sorted(sim.recon.known.items()):
                if own != actor or node not in relevant_nodes:
                    continue
                by_side = {}
                for uinfo in report.get('units', {}).values():
                    s = uinfo['owner']
                    row = by_side.setdefault(s, {'mid': 0, 'low': 0, 'high': 0, 'units': 0})
                    hc = uinfo.get('headcount', 0)
                    row['mid'] += hc
                    row['low'] += uinfo.get('low', hc)
                    row['high'] += uinfo.get('high', hc)
                    row['units'] += 1
                intel[node] = {
                    'holder': report.get('holder'), 'observed': report.get('observed'),
                    'reliability': report.get('reliability'), 'sides': by_side,
                    'width': (sim.units.field_battle.width(node) if sim.units.field_battle is not None else None),
                    'defense_bonus': (sim.map['places'][node].get('defense_bonus', 0) if sim.map is not None else 0),
                    'siege_reduction': (sim.map['places'][node].get('siege_reduction', 0) if sim.map is not None else 0),
                }

        for key, urow in units.items():
            if key not in roster.units:
                continue
            form, unit = roster.forms[key], roster.units[key]
            purs = {}
            fat = sim.units.fatigue
            if fat is not None and unit.target is None and key not in roster.battles.assaults:
                for fk, fform in sorted(roster.forms.items()):
                    if fk not in roster.units or fform.owner == form.owner:
                        continue
                    if sim.wars.enabled and not sim.wars.hostile(form.owner, fform.owner):
                        continue
                    if fk not in roster.retreats.active and fk not in fat.retreat_turns:
                        continue
                    pt = fat.pursuit_node(key, fform.owner, fform.node)
                    if pt is not None:
                        purs.setdefault(pt, [])
                        if fform.owner not in purs[pt]:
                            purs[pt].append(fform.owner)
            if purs:
                urow['pursuit_targets'] = {k: sorted(v) for k, v in sorted(purs.items())}
            siege = sim.units.sieges.active.get(key)
            if siege is not None:
                urow['siege_blockading'] = True
                urow['siege_target'] = siege.target
                if siege.prepared_turn is not None:
                    urow['siege_prepared'] = True
            if (sim.convoys is not None and key not in sim.convoys.escorts and unit.target is None
                    and roster.mobility.ground_capable(key) and form.troops):
                esc = sorted(ck for ck, c in sim.caravans.items()
                              if (c.owner == actor or c.node == form.node)
                              and ck not in sim.convoys.escorts.values())
                if esc:
                    urow['escort_targets'] = esc

            share = self._campaign_split_share(sim, key)
            if share is not None:
                urow['split_share'] = share

            merges = []
            for other in sorted(units):
                if other == key or other not in roster.units or other in sim.contacts.holders.values():
                    continue
                if sim.siege_parks is not None and other in sim.siege_parks.definitions:
                    continue
                aform, u2 = roster.forms[other], roster.units[other]
                if (u2.target is not None or other in roster.marches or other in roster.battles.assaults
                        or other in roster.sieges.active or other in roster.retreats.active
                        or (form.node, form.owner) != (aform.node, aform.owner)
                        or sim.allegiances.commander(other, aform.owner) != aform.owner
                        or (unit.role, unit.profile, unit.speed, unit.routes, unit.review_after, unit.mobility)
                        != (u2.role, u2.profile, u2.speed, u2.routes, u2.review_after, u2.mobility)):
                    continue
                merges.append(other)
            if (merges and unit.target is None and key not in roster.battles.assaults
                    and key not in roster.sieges.active and key not in roster.retreats.active
                    and key not in roster.marches):
                urow['merge_targets'] = merges

        if any('pursuit_targets' in r for r in units.values()):
            body['operations']['pursue'] = ('unit', 'node', 'opponent')
        if any('escort_targets' in r for r in units.values()):
            body['operations']['escort'] = ('unit', 'node')

        prof_set = {u.get('profile') or sim.units.units[k].profile for k, u in units.items() if k in sim.units.units}
        supply_nodes = sorted({d.node for d in sim.depots.values()
                               if d.field_issue_per_turn and d.profile in prof_set
                               and (d.owner == actor or actor in d.authorized)}) if sim.depots else []
        body['_campaign_cfg'] = sim.campaign_rules
        self._compact_campaign_core(body, actor, units, intel, goal_nodes, supply_nodes)
        body.pop('_campaign_cfg', None)
        intel_sub = body.pop('_campaign_intel_sub', intel)
        own_other = body.pop('_campaign_own_other', None)
        body['campaign'] = {
            'config': {k: deepcopy(v) for k, v in sim.campaign_rules.items()
                       if k not in CAMPAIGN_DEFAULTS or CAMPAIGN_DEFAULTS[k] != v},
            'node_owners': ({n: sim.map['places'][n].get('owner') for n in sorted(sim.nodes)}
                            if sim.map is not None else {}),
            'intel': intel_sub,
            'command_budget': deepcopy(sim.command.budget) if sim.command is not None else None,
            'command_parallel': bool(sim.command.parallel) if sim.command is not None else False,
            **({'supply_nodes': supply_nodes} if supply_nodes else {}),
            **({'own_other': own_other} if own_other else {}),
        }

    @staticmethod
    def _compact_campaign_core(body, actor, units, intel, goal_nodes, supply_nodes=()):
        from collections import Counter, deque
        from world_simulation.strategy.campaign import make_graph

        cfg = body.get('_campaign_cfg') or {}
        max_u = cfg.get('context_units', 12)
        max_intel = cfg.get('context_intel', 12)
        max_edges = cfg.get('context_edges', 36)
        turn = body.get('turn', 0)

        def priority(key):
            u = units[key]
            pinned = bool(u.get('supply_crisis') or u.get('morale_crisis') or u.get('withdrawal')
                          or 'assault' in u or u.get('siege_orders'))
            relevant = bool(u.get('conflict_targets') or u['node'] in goal_nodes
                            or u.get('pursuit_targets') or u.get('fort_orders') or u.get('settlement_orders'))
            return (0 if pinned else 1, 0 if relevant else 2)

        ordered = sorted(units, key=lambda k: (priority(k), k))
        if len(ordered) <= max_u:
            core_keys = ordered
        else:
            pinned = [k for k in ordered if priority(k)[0] == 0]
            rest = [k for k in ordered if priority(k)[0] != 0]
            keep_pinned = len(pinned) < max_u
            if keep_pinned:
                take = max_u - len(pinned)
                offset = (turn * max(1, take)) % len(rest) if rest else 0
                rotated = rest[offset:] + rest[:offset]
                core_keys = sorted(pinned + rotated[:take])
            else:
                offset = (turn * max_u) % len(pinned)
                rotated = pinned[offset:] + pinned[:offset]
                core_keys = sorted(rotated[:max_u])

        omitted = [k for k in units if k not in set(core_keys)]
        core_conflict_nodes = {n for k in core_keys for n in (units[k].get('conflict_targets') or {})}
        body['units'] = {k: units[k] for k in core_keys}

        own_other = None
        if omitted:
            cnt = Counter(units[k]['node'] for k in omitted)
            top_nodes = sorted(cnt, key=lambda n: (-cnt[n], n))[:6]
            own_other = {
                'count': len(omitted),
                'headcount': sum(units[k].get('headcount', 0) or 0 for k in omitted),
                'by_node': {n: cnt[n] for n in top_nodes},
            }

        if len(intel) > max_intel:
            def intel_rank(n):
                row = intel[n]
                mid = max((sr.get('mid', 0) for sr in (row.get('sides') or {}).values()), default=0)
                return (0 if n in goal_nodes else 1, 0 if n in core_conflict_nodes else 1, -mid, n)
            kept_intel = sorted(intel, key=intel_rank)[:max_intel]
            intel_sub = {n: intel[n] for n in sorted(kept_intel)}
        else:
            intel_sub = dict(intel)

        # Сохраняем отфильтрованный intel в словаре, который положим в body['campaign']
        body['_campaign_intel_sub'] = intel_sub

        if 'map_edges' in body and len(body['map_edges']) > max_edges:
            full_edges = body['map_edges']
            graph = make_graph(full_edges.values())
            closed_pairs = {frozenset(full_edges[n]) for n in body.get('closed_edges', []) if n in full_edges}
            targets = sorted(set(goal_nodes) | core_conflict_nodes)
            if not targets:
                targets = sorted({u['node'] for u in body['units'].values()})
            core_nodes = sorted({u['node'] for u in body['units'].values()})
            needed = []
            edge_by_pair = {}
            for ek, pair in full_edges.items():
                edge_by_pair.setdefault(frozenset(pair), []).append(ek)
            if targets:
                dist_all = {}
                next_to = {}
                q = deque()
                for t in sorted(set(targets)):
                    dist_all[t] = 0
                    next_to[t] = None
                    q.append(t)
                while q:
                    cur = q.popleft()
                    for nb in sorted(graph.get(cur, ())):
                        if nb in dist_all or frozenset((cur, nb)) in closed_pairs:
                            continue
                        dist_all[nb] = dist_all[cur] + 1
                        next_to[nb] = cur
                        q.append(nb)
                for src in core_nodes:
                    if src not in next_to:
                        continue
                    cur = src
                    seen_guard = 0
                    while next_to[cur] is not None and seen_guard <= len(full_edges):
                        prev = next_to[cur]
                        pair_key = frozenset((cur, prev))
                        ekeys = sorted(edge_by_pair.get(pair_key, ()))
                        if ekeys:
                            needed.append(ekeys[0])
                        cur = prev
                        seen_guard += 1
            if supply_nodes:
                sdist = {}
                snext = {}
                q2 = deque()
                for sn in sorted(set(supply_nodes)):
                    sdist[sn] = 0
                    snext[sn] = None
                    q2.append(sn)
                while q2:
                    cur = q2.popleft()
                    for nb in sorted(graph.get(cur, ())):
                        if nb in sdist or frozenset((cur, nb)) in closed_pairs:
                            continue
                        sdist[nb] = sdist[cur] + 1
                        snext[nb] = cur
                        q2.append(nb)
                for src in core_nodes:
                    cur = src
                    guard = 0
                    while snext.get(cur) is not None and guard <= len(full_edges):
                        prev = snext[cur]
                        ekeys = sorted(edge_by_pair.get(frozenset((cur, prev)), ()))
                        if ekeys:
                            needed.append(ekeys[0])
                        cur = prev
                        guard += 1
            core_node_set = set(core_nodes)
            incident = sorted(ek for ek, pair in full_edges.items()
                              if pair[0] in core_node_set or pair[1] in core_node_set)
            path_set = set(needed)
            path_sorted = sorted(path_set)
            room = max(0, max_edges - len(path_sorted))
            keep_edges = path_sorted + [ek for ek in incident if ek not in path_set][:room]
            body['map_edges'] = {k: full_edges[k] for k in sorted(keep_edges)}

        body['_campaign_own_other'] = own_other

    @staticmethod
    def _campaign_split_share(sim, key):
        from collections import Counter
        from world_simulation.core.model import combat_points, combat_value
        roster = sim.units
        form, unit = roster.forms[key], roster.units[key]
        if not form.troops or sum(form.troops.values()) < 4:
            return None
        if unit.target is not None or key in roster.retreats.active or unit.readiness < 0.5:
            return None
        min_head = max(40, int(getattr(roster.simulation, 'campaign_rules', None)
                                      and roster.simulation.campaign_rules.get('split_min_head', 40) or 40))
        if unit.reserve < 3 * max(1, unit.upkeep) or sum(form.troops.values()) < min_head:
            return None
        moved = {k: v // 2 for k, v in form.troops.items() if v // 2 > 0}
        if not moved or any(v <= 0 for v in moved.values()):
            return None
        parent_counts = Counter(form.troops) - Counter(moved)
        if not parent_counts or sum(parent_counts.values()) <= 0:
            return None
        by_people = unit.profile in roster.supply.rations_per_supply
        if not by_people and unit.upkeep < 2:
            return None
        c_cap = unit.capacity // 2
        c_res = min(unit.reserve // 2, c_cap)
        det = roster.troops.with_counts(form, moved)
        par = roster.troops.with_counts(form, parent_counts)
        read_pts = combat_points(unit.readiness)
        det_pts = combat_points(det.combat)
        par_pts = combat_points(par.combat)
        child_r = min(read_pts // 2, det_pts, max(0, read_pts - par_pts))
        r_val = combat_value(child_r)
        upkeep = roster.supply.upkeep(unit.profile, moved) if by_people else max(1, unit.upkeep // 2)
        share = {
            'control': 0, 'reserve': c_res, 'capacity': c_cap, 'readiness': r_val, 'upkeep': upkeep,
            'combat': det.combat, 'troops': moved,
        }
        available = {'control': form.control, 'combat': form.combat, 'capacity': unit.capacity,
                     'reserve': unit.reserve, 'readiness': unit.readiness}
        if any(share.get(n, 0) > value for n, value in available.items()):
            return None
        if share['reserve'] > share['capacity']:
            return None
        if unit.reserve - share['reserve'] > unit.capacity - share['capacity']:
            return None
        if by_people and share['upkeep'] != roster.supply.upkeep(unit.profile, moved):
            return None
        if share['readiness'] > det.combat or (read_pts - child_r) > par_pts:
            return None
        return share

    @staticmethod
    def _trim_history(body, keep):
        for section in ('fortifications', 'settlements', 'demography'):
            if section not in body:
                continue
            # Сохраняем узлы у своих отрядов. Полный список доступен в inspect.
            local = {unit['node'] for unit in body['units'].values()}
            remote = body[section].keys() - local
            if remote and len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()) > MAX_CONTEXT_BYTES:
                body[f'other_{section}'] = len(remote)
                body[section] = {key: row for key, row in body[section].items() if key in local}
        while len(json.dumps(body, ensure_ascii=False, sort_keys=True,
                             separators=(',', ':')).encode()) > MAX_CONTEXT_BYTES:
            if len(body['evidence']) > len(keep):
                drop = next(row['id'] for row in body['evidence'] if row['id'] not in keep)
                body['evidence'] = [row for row in body['evidence'] if row['id'] != drop]
                body['older_evidence'] += 1
            elif len(body.get('order_history', [])) > 1:
                body['order_history'] = body['order_history'][1:]
            elif len(body.get('decision_history', [])) > 1:
                body['decision_history'] = body['decision_history'][1:]
            elif body.get('unit_history'):
                body['unit_history'] = body['unit_history'][1:]
            elif body.get('reconnaissance'):
                compact = {node: {'observed': row.get('observed'), 'holder': row.get('holder'),
                                  'sides': row.get('sides', {})}
                           for node, row in body['reconnaissance'].items()}
                body['reconnaissance'] = compact if compact != body['reconnaissance'] else {}
            elif not body.get('_trim_prev_slim') and isinstance(body.get('previous'), dict) and body['previous']:
                prev = body['previous']
                slim_prev = {k: prev.get(k) for k in ('turn', 'status') if k in prev}
                if prev.get('proposal'):
                    slim_prev['proposal'] = {
                        'steps': [{'id': st['id'], 'op': st['op'],
                                   'args': {k: v for k, v in st.get('args', {}).items() if k != 'share'}}
                                 for st in prev['proposal'].get('steps', [])]
                    }
                body['previous'] = slim_prev
                body['_trim_prev_slim'] = True
            elif not body.get('_trim_units_slim') and any(
                    any(k in u for k in ('troops', 'branches', 'branch_limits', 'quality', 'rations',
                                         'rations_per_supply', 'effective_readiness', 'reserve_turns', 'progress', 'role'))
                    for u in body['units'].values()):
                for u in body['units'].values():
                    for k in ('troops', 'branches', 'branch_limits', 'quality', 'rations',
                              'rations_per_supply', 'effective_readiness', 'reserve_turns', 'progress', 'role'):
                        u.pop(k, None)
                body['_trim_units_slim'] = True
            elif body.get('order_history'):
                body['order_history'] = []
            elif body.get('decision_history'):
                body['decision_history'] = []
            elif body.get('campaign') and 'node_owners' in body['campaign'] and not body.get('_trim_camp_nodes'):
                camp = body['campaign']
                keep_nodes = ({u['node'] for u in body['units'].values()} | set(camp.get('intel', {}))
                              | set(body.get('fortifications', {})) | set(body.get('settlements', {})))
                for w in body.get('wars', {}).values():
                    for g in w.get('goals', {}).values():
                        keep_nodes.update(n for n in (g.get('node'), g.get('settlement')) if n)
                        keep_nodes.update(g.get('nodes', ()))
                for t in body.get('diplomacy', {}).get('talks', []):
                    for field in ('transfer_nodes', 'control_nodes', 'zone_nodes'):
                        keep_nodes.update((t.get('params') or {}).get(field) or [])
                camp['node_owners'] = {n: v for n, v in camp.get('node_owners', {}).items() if n in keep_nodes}
                body['_trim_camp_nodes'] = True
            elif (body.get('units') and not body.get('_trim_shares')
                  and any('split_share' in u or 'merge_targets' in u for u in body['units'].values())):
                for u in body['units'].values():
                    u.pop('split_share', None)
                    u.pop('merge_targets', None)
                body['_trim_shares'] = True
            elif (body.get('campaign') and not body.get('_trim_places')
                  and body.get('known_places')):
                keep_pl = ({u['node'] for u in body['units'].values()} | set(body['campaign'].get('intel', {})))
                body['known_places'] = {n: v for n, v in body['known_places'].items() if n in keep_pl}
                body['_trim_places'] = True
            elif (body.get('campaign', {}).get('intel') and len(body['campaign']['intel']) > 6
                  and not body.get('_trim_intel_top')):
                camp = body['campaign']
                prio_nodes = []
                for u in body['units'].values():
                    for n in u.get('conflict_targets', {}):
                        if n in camp['intel'] and n not in prio_nodes:
                            prio_nodes.append(n)
                    if u['node'] in camp['intel'] and u['node'] not in prio_nodes:
                        prio_nodes.append(u['node'])
                keep_i = set(prio_nodes[:6])
                if len(keep_i) < 6:
                    for n in sorted(camp['intel']):
                        if len(keep_i) >= 6:
                            break
                        keep_i.add(n)
                camp['intel'] = {n: camp['intel'][n] for n in sorted(keep_i)}
                body['_trim_intel_top'] = True
            elif (body.get('units') and not body.get('_trim_edges_local')
                  and any(len(u.get('edges', ())) > sum(1 for e in u.get('edges', ()) if u['node'] in e)
                          for u in body['units'].values())):
                for u in body['units'].values():
                    u['edges'] = [e for e in u.get('edges', ()) if u['node'] in e]
                body['_trim_edges_local'] = True
            elif body.get('campaign', {}).get('intel') and not body.get('_trim_intel_rows'):
                for row in body['campaign']['intel'].values():
                    row.pop('holder', None)
                    row.pop('observed', None)
                    row.pop('reliability', None)
                    for sr in row.get('sides', {}).values():
                        sr.pop('units', None)
                body['_trim_intel_rows'] = True
            elif len(body.get('evidence', [])) > 4:
                body['evidence'] = body['evidence'][-4:]
            elif body.get('evidence'):
                body['evidence'] = []
            elif body.get('unit_history'):
                body['unit_history'] = []
            elif ((body.get('fortifications') and any(v for v in body['fortifications'].values()))
                  or (body.get('settlements') and any(v for v in body['settlements'].values()))):
                body['fortifications'] = {n: {} for n in body.get('fortifications', {})}
                body['settlements'] = {n: {} for n in body.get('settlements', {})}
            elif body.get('campaign') and body.get('wars') and not body.get('_trim_wars_slim'):
                slim_w = {}
                for wk, w in body['wars'].items():
                    slim_w[wk] = {
                        'status': w.get('status'), 'parties': w.get('parties', []),
                        'goals': {gid: {k: g[k] for k in ('side', 'node', 'settlement', 'nodes', 'status') if k in g}
                                  for gid, g in (w.get('goals') or {}).items()},
                    }
                body['wars'] = slim_w
                body['_trim_wars_slim'] = True
            elif body.get('campaign') and not body.get('_trim_min_units'):
                keep_k = ('besiegers', 'capacity', 'combat', 'conflict_targets', 'edges', 'effective_readiness', 'emergency_retreat', 'escort_targets', 'fatigue', 'field_issue_per_turn', 'flight_destinations', 'fort_orders', 'headcount', 'morale', 'morale_crisis', 'node', 'park_orders', 'park_targets', 'posted', 'pursuit_targets', 'readiness', 'recruitment', 'reserve', 'restricted_entry', 'service_orders', 'settlement_orders', 'siege_blockading', 'siege_orders', 'siege_prepared', 'siege_target', 'speed', 'supply_crisis', 'surrender_to', 'target', 'upkeep', 'withdrawal')
                for u in body['units'].values():
                    for k in list(u):
                        if k not in keep_k:
                            del u[k]
                body['_trim_min_units'] = True
            elif body.get('campaign') and body.get('previous'):
                body['previous'] = None
            elif body.get('campaign') and body.get('units') and any('field_issue_per_turn' in u for u in body['units'].values()):
                for u in body['units'].values():
                    u.pop('field_issue_per_turn', None)
            elif body.get('campaign') and body['campaign'].get('intel'):
                body['campaign']['intel'] = {}
            elif body.get('campaign') and not body.get('_trim_info_secs'):
                for sec in ('road_knowledge', 'institutions', 'demography', 'service_terms', 'political_orders',
                            'troop_types', 'troop_scale', 'known_places', 'disease', 'wounded_care',
                            'infrastructure', 'labor', 'recipes', 'fiscal', 'finance', 'society', 'knowledge',
                            'market_pricing', 'hospitals', 'unions', 'weather'):
                    body.pop(sec, None)
                body['_trim_info_secs'] = True
            elif (body.get('campaign') and not body.get('_trim_core8')
                  and len(body['units']) > 8):
                body['units'] = dict(sorted(body['units'].items())[:8])
                body['_trim_core8'] = True
            elif (body.get('campaign') and not body.get('_trim_edges_more')
                  and body.get('map_edges') and len(body['map_edges']) > 16):
                body['map_edges'] = dict(sorted(body['map_edges'].items())[:16])
                body.pop('links', None)
                body['_trim_edges_more'] = True
            elif body.get('campaign') and not body.get('_trim_core5') and len(body['units']) > 5:
                body['units'] = dict(sorted(body['units'].items())[:5])
                body['_trim_core5'] = True
            else:
                break
        for flag in ('_trim_units_slim', '_trim_prev_slim', '_trim_camp_nodes', '_trim_shares',
                     '_trim_edges_local', '_trim_intel_rows', '_trim_places', '_trim_intel_top',
                     '_trim_wars_slim', '_trim_min_units', '_trim_info_secs', '_trim_core8',
                     '_trim_edges_more', '_trim_core5'):
            body.pop(flag, None)
            body.pop(flag, None)

    def context(self, actor, evidence, previous, cause):
        strategy = self.strategy
        sim = strategy.simulation
        council = sim.council
        view = council.actor_view(actor)
        units, known_nodes = self._units(actor)
        links = ({key: list(nodes) for key, nodes in sorted(sim.surveys.links.items())
                  if key in view.surveys and set(nodes) & known_nodes}
                 if sim.surveys is not None else {})
        accords = sim.allegiances.accords.visible(actor)
        actions = {action.id: sparse_fields(asdict(action), ACTION_ALWAYS, ACTION_DEFAULTS)
                   for action in view.actions if view.turn >= action.starts
                   and (action.kind not in ACCORD_ACTIONS or action.resource in accords)
                   and (action.kind not in DEVASTATION_ACTIONS or view.political_limits.get(action.id) is None)
                   and (action.incident is None or action.incident in view.incidents)}
        requests = {str(index): asdict(request) for index, request in enumerate(view.requests)}
        availability = {action.id: unavailable(view, action) for action in view.actions if action.id in actions}
        visible, keep = self._visible_evidence(evidence, previous, sim.turn)
        operations = dict(OPERATIONS)
        if any(unit.get('supply_crisis') or unit.get('morale_crisis') for unit in units.values()):
            operations.update(CRISIS_OPERATIONS)
        history = {'unit_move', 'unit_blocked', 'unit_shortage', 'unit_readiness', 'unit_desertion',
                   'unit_supply_hold', 'unit_morale_hold', 'unit_emergency_retreat', 'unit_recovery', 'unit_rest_blocked'}
        if self.version >= 3:
            if any('surrender_to' in unit for unit in units.values()):
                operations['surrender_unit'] = ('unit', 'opponent')
            if any('pocket' in unit for unit in units.values()):
                operations['hold'] = CRISIS_OPERATIONS['hold']
            for op in FORT_ORDERS:
                if any(op in unit.get('fort_orders', ()) for unit in units.values()):
                    operations[op] = ('unit', 'node')
            if any('flight_destinations' not in unit for unit in units.values()):
                operations['march'] = ('unit', 'node')
            if any('service_orders' in unit for unit in units.values()):
                for op in SERVICE_OPERATIONS:
                    if any(op in unit.get('service_orders', ()) for unit in units.values()):
                        operations[op] = SERVICE_OPERATIONS[op]
            if any('recruitment' in unit for unit in units.values()):
                operations['reinforce'] = ('unit', 'troop')
            if any('reinforcement' in unit for unit in units.values()):
                operations['cancel_reinforcement'] = ('unit',)
            if any('field_issue_per_turn' in unit for unit in units.values()):
                operations['resupply'] = ('unit', 'depot')
            if any('conflict_targets' in unit for unit in units.values()):
                operations.update({op: args for op, args in CONFLICT_OPERATIONS.items() if op != 'prepare_siege'})
            if any('siege_orders' in unit for unit in units.values()):
                operations['prepare_siege'] = CONFLICT_OPERATIONS['prepare_siege']
            for op in SETTLEMENT_ORDERS:
                if any(op in unit.get('settlement_orders', ()) for unit in units.values()):
                    operations[op] = ('unit', 'node')
                    history.add('settlement_restored')
            if any(unit.get('target') is None and unit.get('readiness') for unit in units.values()):
                operations['defend'] = GROUP_OPERATIONS['defend']
            if any(unit.get('target') is None and 'march' not in unit and unit.get('headcount')
                   for unit in units.values()):
                operations['split'] = GROUP_OPERATIONS['split']
            if len(units) >= 2:
                operations['merge'] = GROUP_OPERATIONS['merge']
            for op in ('deploy_park', 'use_park'):
                if any(op in unit.get('park_orders', ()) for unit in units.values()):
                    operations[op] = GROUP_OPERATIONS[op]
            history.update(('unit_march', 'unit_progress', 'unit_reinforced', 'unit_recruitment_blocked',
                            'unit_resupplied', 'unit_resupply_blocked',
                            'unit_reinforcement_dispatched', 'unit_reinforcement_delayed',
                            'unit_reinforcement_cancelled',
                            'siege_started', 'siege_prepared', 'siege_ended', 'assault_delayed',
                            'unit_retreat', 'withdrawal_ended', 'unit_pocket_hold'))
        body = {
            'version': self.version, 'actor': actor, 'turn': sim.turn,
            'profile': {key: value for key, value in council.profiles[actor].items() if key != 'source'},
            'cause': cause, 'resources': view.resources, 'retain': view.retained,
            'goals': [asdict(goal) for goal in view.goals if goal.starts <= sim.turn],
            'actions': actions, 'action_limits_now': availability, 'requests': requests,
            'relations': view.relations,
            'projects': [asdict(row) for row in view.projects], 'pending': sorted(view.pending),
            'declined': sorted(view.declined), 'incidents': view.incidents, legacy_source_view_key(): view.mana,
            'transit': council.transit_until(actor, known=True),
            'commitments': [asdict(row) for row in council.commitments(actor)],
            'units': units, 'links': links, 'evidence': visible,
            'older_evidence': len(evidence) - len(visible),
            'previous': (dict(previous) if previous is not None else None),
            'unit_history': [
                {'turn': row['turn'], 'entries': entries}
                for row in sim.journal[-6:]
                if (entries := [formation_event(event, self.version, actor) for event in row['entries']
                               if event['subject'] in units and event['kind'] in history])
            ],
            'operations': operations,
        }
        if self.version >= 3 and sim.fortifications is not None and (forts := sim.fortifications.summary(actor)):
            body['fortifications'] = forts
        if self.version >= 3 and (sites := sim.settlements.summary(actor)):
            body['settlements'] = sites
        if sim.recon is not None:
            body['reconnaissance'] = sim.recon.visible(actor)
        if sim.care is not None:
            body['wounded_care'] = sim.care.totals(actor)
        if sim.disease is not None:
            body['disease'] = sim.disease.summary(actor)
            body['hospitals'] = dict(sorted(sim.disease.hospitals.items()))
        if sim.service is not None:
            body['service'] = sim.service.summary(actor)
        if sim.war_cost is not None:
            body['war_cost'] = sim.war_cost.visible(actor)
        if sim.war_support is not None:
            body['war_support'] = sim.war_support.visible(actor)
        if sim.effects is not None:
            body['effects'] = sim.effects.visible(actor)
        if sim.covert is not None:
            body['covert'] = sim.covert.visible(actor)
        if sim.infrastructure is not None:
            body['infrastructure'] = sim.infrastructure.visible(actor)
        if sim.demography is not None:
            body['demography'] = sim.demography.visible(actor)
        if sim.labor is not None:
            body['labor'] = sim.labor.visible(actor)
        if sim.recipes is not None:
            body['recipes'] = sim.recipes.visible(actor)
        if sim.market_pricing is not None:
            body['market_pricing'] = sim.market_pricing.visible(actor)
        if sim.fiscal is not None:
            body['fiscal'] = sim.fiscal.visible(actor)
        if sim.finance is not None:
            body['finance'] = sim.finance.visible(actor)
        if sim.institutions is not None:
            body['institutions'] = sim.institutions.visible(actor)
        if sim.society is not None:
            body['society'] = sim.society.visible(actor)
        if sim.knowledge is not None:
            body['knowledge'] = sim.knowledge.visible(actor)
        if sim.diplomacy is not None:
            body['diplomacy'] = sim.diplomacy.visible(actor)
        if sim.unions is not None:
            body['unions'] = sim.unions.visible(actor)
        if sim.war_dynamics is not None:
            body['war_dynamics'] = sim.war_dynamics.visible(actor)
        if sim.warfare is not None:
            body['warfare'] = sim.warfare.visible(actor)
        if sim.obligations is not None:
            body['obligations'] = sim.obligations.summary(actor)
        if sim.occupation_policy is not None:
            body['occupation_policy'] = sim.occupation_policy.context_rows(actor)
        if sim.seasons is not None and sim.seasons.current() is not None:
            current = sim.seasons.current()
            body['weather'] = {'name': current['name'], 'cost_bonus': current['cost_bonus'],
                               'upkeep_factor': current['upkeep_factor'],
                               'visibility': current['visibility']}
        if sim.recon is not None or sim.war_goals is not None or sim.disease is not None:
            body['map_edges'] = {key: list(edge.nodes) for key, edge in sorted(sim.edges.items())}
            if sim.recon is not None and sim.recon.fog_roads:
                body['closed_edges'] = sim.recon.known_closed_edges(actor)
                body['road_knowledge'] = sim.recon.roads_for(actor)
            else:
                body['closed_edges'] = sorted(sim.closed)
        self._add_politics(body, actor, actions, accords)
        if units and self.version >= 3:
            types = sim.units.troops.types
            visible_types = {kind for unit in units.values() for kind in unit['troops']}
            visible_types.update(kind for unit in units.values() for kind in unit.get('recruitment', {}))
            visible_types.update(unit['reinforcement']['troop'] for unit in units.values()
                                 if unit.get('reinforcement', {}).get('troop'))
            body['troop_scale'] = sim.units.troops.scale
            body['troop_types'] = {
                key: dict(branch=types[key].branch, quality=round(types[key].quality),
                          speed=types[key].speed, exposure=types[key].exposure)
                for key in sorted(visible_types)
            }
            if any('rations_per_supply' in unit for unit in units.values()):
                for key, details in body['troop_types'].items():
                    details['rations'] = types[key].rations
        self._add_profile(body, actor, view, known_nodes)
        if getattr(sim, 'campaign_rules', None) is not None:
            self._add_campaign_context(body, actor, units)
        self._trim_history(body, keep)
        return Context(actor, sim.turn, fingerprint(body),
                       json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
