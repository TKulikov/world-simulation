from dataclasses import asdict
from typing import TYPE_CHECKING

from world_simulation.core.dispatcher import record_id

if TYPE_CHECKING:
    from world_simulation.politics.feudal import Feudal


class ServiceReports:
    def __init__(self, feudal: "Feudal"):
        self.feudal = feudal

    def visible(self, actor):
        feudal = self.feudal
        result = {}
        for key, term in feudal.terms.items():
            if actor not in (term.patron, term.vassal):
                continue
            result[key] = asdict(term)
            for extra_key, value in feudal.extra_of(key).items():
                result[key][extra_key] = value
            if term.counter_to is None:
                del result[key]['counter_to']
            if not term.demand:
                del result[key]['demand']
            decision = feudal.decisions.get(key)
            if decision is not None and (actor == term.proposer or decision.offered < feudal.sim.turn):
                result[key]['offered'] = decision.offered
                if decision.answer is not None and (actor != term.proposer or decision.answered < feudal.sim.turn):
                    result[key]['answer'] = decision.answer
                    if decision.answer == 'accepted':
                        result[key]['expires'] = feudal.expires(key, decision)
                        if decision.ended is not None and decision.ended < feudal.sim.turn:
                            result[key]['ended'] = decision.ended
        return result

    def known_nodes(self, actor):
        feudal = self.feudal
        if not feudal.controllers:
            return {}
        sim = feudal.sim
        previous = next((row for row in reversed(sim.journal[-2:]) if row['turn'] < sim.turn), None)
        controllers = previous['state']['allegiances']['feudal']['controllers'] if previous else feudal.initial_controllers
        return {node: feudal.controllers[node] if actor == feudal.controllers[node] else owner
                for node, owner in controllers.items()
                if actor in feudal.allegiances.participants(feudal.node_regions[node])}

    def visible_coalitions(self, actor):
        feudal = self.feudal
        sim = feudal.sim
        previous = next((row for row in reversed(sim.journal[-2:]) if row['turn'] < sim.turn), None)
        known = previous['state'].get('allegiances', {}).get('feudal', {}).get('memberships', {}) if previous else {}
        visible = {}
        for key, coalition in feudal.coalitions.items():
            if actor not in coalition['members']:
                continue
            members = dict(known.get(key, {}))
            members.pop(actor, None)
            if actor in feudal.memberships.get(key, {}):
                members[actor] = feudal.memberships[key][actor]
            visible[key] = {'founder': coalition['founder'], 'purpose': coalition['purpose'], 'joined': members}
        return visible

    def evidence(self, actor, entry, observed):
        feudal = self.feudal
        if entry['kind'] == 'political_service' and entry['target'] == actor:
            details = {'terms': entry['terms']}
        elif entry['kind'] == 'political_coalition' and actor != entry['subject'] and (
            actor in feudal.coalitions[entry['coalition']]['members']
        ):
            details = {'coalition': entry['coalition']}
        elif entry['kind'] == 'political_control' and actor != entry['subject'] and (
            actor in feudal.allegiances.participants(entry['region'])
        ):
            details = {'node': entry['node'], 'target': entry['target'], 'region': entry['region']}
        elif entry['kind'] in ('contact', 'contact_pending', 'contact_cancelled') and (
            (contest := feudal.contests.get(entry['subject'])) is not None
            and entry.get('objective') == contest[0] and actor in contest[1]
        ):
            details = {'node': entry['subject'], 'objective': contest[0]}
            if entry.get('winner') is not None:
                details['winner'] = entry['winner']
        else:
            return None
        return {'id': record_id(entry['kind'], entry['subject'], *details.values(), observed),
                'turn': observed + 1, 'observed': observed,
                'source': entry['subject'], 'text': entry['text'], **details}
