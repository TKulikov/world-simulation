"""Поддержка, притязания на независимость и признание в регионе."""

from dataclasses import asdict, dataclass

from world_simulation.core.dispatcher import record_id
from world_simulation.core.model import combat_points, combat_value, integer, require
from world_simulation.politics.accords import ACCORD_ACTIONS, Accords
from world_simulation.politics.devastation import DEVASTATION_ACTIONS, Devastation
from world_simulation.politics.feudal import Feudal
from world_simulation.politics.local_services import LOCAL_SERVICE_ACTIONS, LocalServices
from world_simulation.politics.succession import TITLE_ACTIONS, Succession
from world_simulation.politics.terms import FEUDAL_ACTIONS


SUPPORT_ACTIONS = ('pledge_support', 'withdraw_support')
CLAIM_ACTIONS = ('declare_independence', 'recognize_independence')
POLITICAL_ACTIONS = (('declare_war',) + SUPPORT_ACTIONS + CLAIM_ACTIONS + FEUDAL_ACTIONS + TITLE_ACTIONS
                     + LOCAL_SERVICE_ACTIONS + ACCORD_ACTIONS + DEVASTATION_ACTIONS)


@dataclass(frozen=True)
class Pledge:
    owner: str
    target: str
    turn: int


class Allegiances:
    def __init__(self, simulation, data):
        self.sim = simulation
        self.regions = data.get('political_regions', {})
        self.by_actor = {}
        self.pledges = {}
        self.declarations = {}
        self.recognitions = {}
        require(isinstance(self.regions, dict) and (
            not self.regions or simulation.units is not None and simulation.council is not None
        ), 'political_regions: нужны акторы и формирования')
        for region, record in self.regions.items():
            require(isinstance(region, str) and region and isinstance(record, dict)
                    and {'nodes', 'locals', 'partners', 'authority'} <= record.keys()
                    <= {'nodes', 'locals', 'partners', 'authority', 'electors'},
                    'Некорректное описание политического региона')
            for name, allowed in (
                ('nodes', simulation.nodes), ('locals', simulation.council.resources),
                ('partners', simulation.council.resources),
            ):
                values = record[name]
                require(isinstance(values, list) and all(isinstance(key, str) and key in allowed
                        for key in values) and len(values) == len(set(values)),
                        f'{region}: некорректный список {name}')
            require(record['nodes'] and record['locals']
                    and record['authority'] in record['locals']
                    and not set(record['locals']) & (self.by_actor.keys() | set(record['partners'])),
                    f'{region}: местный актор должен принадлежать одному региону')
            self.by_actor.update(dict.fromkeys(record['locals'], region))
        self.feudal = Feudal(self, data)
        self.succession = Succession(self)
        self.services = LocalServices(self, data)
        self.accords = Accords(simulation, data)
        self.devastation = Devastation(simulation, data)
        garrisons = data.get('political_garrisons', [])
        require(isinstance(garrisons, list) and all(
            isinstance(key, str) and simulation.units is not None and key in simulation.units.units
            and any(simulation.units.forms[key].owner in self.participants(region) for region in self.regions)
            for key in garrisons
        ) and len(set(garrisons)) == len(garrisons), 'Некорректный список подчиняемых гарнизонов')
        self.garrisons = frozenset(garrisons)
        if simulation.council is not None:
            for actor, actions in simulation.council.actions.items():
                for action in actions:
                    if action.kind == 'declare_war':
                        war = simulation.wars.rules.get(action.resource)
                        require(war is not None and actor in war.parties and action.target is None,
                                f'{action.id}: объявить войну может только сторона из wars')
                    if action.kind in SUPPORT_ACTIONS:
                        require(self.permitted(actor, action.resource, action.target),
                                f'{action.id}: нет права распоряжаться формированием в этом регионе')
                    if action.kind in CLAIM_ACTIONS:
                        require(self.claim_permitted(actor, action),
                                f'{action.id}: нет полномочий для этого заявления')
                    if action.kind in FEUDAL_ACTIONS:
                        require(not action.cost and self.feudal.permitted(actor, action),
                                f'{action.id}: неверные полномочия или условия службы либо передачи узла')
                    if action.kind in TITLE_ACTIONS:
                        require(not action.cost and self.succession.permitted(actor, action),
                                f'{action.id}: неверные полномочия на решение о титуле')
                    if action.kind in LOCAL_SERVICE_ACTIONS:
                        require(not action.cost and self.services.permitted(actor, action),
                                f'{action.id}: неверные полномочия над местной службой')
                    if action.kind in ACCORD_ACTIONS:
                        require(not action.cost and self.accords.permitted(actor, action),
                                f'{action.id}: неверный мандат на дипломатическое соглашение')
                    if action.kind in DEVASTATION_ACTIONS:
                        require(not action.cost and self.devastation.permitted(actor, action),
                                f'{action.id}: нет полномочий прекратить разорение')

    @property
    def enabled(self):
        return bool(self.regions or self.accords.terms or self.devastation.food or self.feudal.enabled)

    def participants(self, region):
        record = self.regions[region]
        return record['locals'] + record['partners']

    def permitted(self, owner, unit, target):
        region = self.by_actor.get(target)
        if region is None or owner == target:
            return False
        forms = self.sim.units.forms
        return (owner in self.participants(region) and unit in self.sim.units.units
                and forms[unit].owner == owner)

    def commander(self, unit, owner):
        pledge = self.pledges.get(unit) if unit in self.garrisons else None
        if (pledge is not None and pledge.owner == owner and pledge.turn < self.sim.turn
                and pledge.target not in self.sim.council.split_parents):
            return pledge.target
        if self.accords.terms:
            for key in sorted(self.accords.terms):
                term = self.accords.terms[key]
                if (self.accords.active(key, self.accords.talks.get(key))
                        and any(pair[0] == owner for pair in term.command)):
                    return next(pair[1] for pair in term.command if pair[0] == owner)
        return owner

    def can_declare(self, actor, region):
        return self.by_actor.get(actor) == region and self.regions[region]['authority'] != actor

    def claim_permitted(self, actor, action):
        region = action.resource
        if region not in self.regions:
            return False
        if action.kind == 'declare_independence':
            return action.target is None and self.can_declare(actor, region)
        return (actor in self.participants(region) and actor != action.target
                and self.can_declare(action.target, region))

    def unavailable(self, actor, action):
        if action.kind == 'declare_war':
            return self.sim.wars.unavailable(actor, action.resource)
        if action.kind == 'raid':
            if not self.sim.wars.hostile(actor, action.target):
                return 'налёт возможен только в состоянии войны'
            return None
        if action.kind in DEVASTATION_ACTIONS:
            return self.devastation.unavailable(actor, action)
        if action.kind in ACCORD_ACTIONS:
            return self.accords.unavailable(actor, action)
        if action.kind in LOCAL_SERVICE_ACTIONS:
            return self.services.unavailable(actor, action)
        if action.kind in TITLE_ACTIONS:
            return self.succession.unavailable(actor, action)
        if action.kind in FEUDAL_ACTIONS:
            return self.feudal.unavailable(actor, action)
        if action.kind in CLAIM_ACTIONS:
            if not self.claim_permitted(actor, action):
                return 'нет полномочий для этого заявления'
            if action.kind == 'declare_independence':
                return 'независимость уже объявлена' if actor in self.declarations else None
            declared = self.declarations.get(action.target)
            if declared is None or declared >= self.sim.turn:
                return 'нет полученного заявления о независимости'
            if actor in self.recognitions.get(action.target, {}):
                return 'независимость уже признана этим актором'
            return None
        if not self.permitted(actor, action.resource, action.target):
            return 'нет полномочий на это формирование'
        pledge = self.pledges.get(action.resource)
        same = pledge is not None and pledge.owner == actor and pledge.target == action.target
        if action.kind == 'withdraw_support' and not same:
            return 'такое обязательство не действует'
        if action.kind == 'pledge_support' and same:
            return 'формирование уже обещано этой стороне'
        if action.kind == 'pledge_support' and pledge is not None and pledge.owner == actor:
            return 'сначала отзовите прежнее обязательство формирования'
        if action.kind == 'pledge_support' and self.feudal.active_service(action.resource):
            return 'формирование уже связано договором службы'
        return None

    def apply(self, actor, action):
        if action.kind == 'declare_war':
            return self.sim.wars.declare(actor, action.resource, self.sim.turn, self.sim.note)
        if action.kind in DEVASTATION_ACTIONS:
            return self.devastation.apply(actor, action)
        if action.kind in ACCORD_ACTIONS:
            return self.accords.apply(actor, action)
        if action.kind in LOCAL_SERVICE_ACTIONS:
            return self.services.apply(actor, action)
        if action.kind in TITLE_ACTIONS:
            return self.succession.apply(actor, action)
        if action.kind in FEUDAL_ACTIONS:
            return self.feudal.apply(actor, action)
        if action.kind == 'declare_independence':
            self.declarations[actor] = self.sim.turn
            self.sim.note('political_independence', actor, 'Объявлена независимость', region=action.resource)
            return
        if action.kind == 'recognize_independence':
            self.recognitions.setdefault(action.target, {})[actor] = self.sim.turn
            self.sim.note('political_recognition', actor, 'Признана независимость',
                          target=action.target, region=action.resource)
            return
        unit = action.resource
        active = action.kind == 'pledge_support'
        if active:
            self.pledges[unit] = Pledge(actor, action.target, self.sim.turn)
        else:
            del self.pledges[unit]
        self.sim.note('political_support', actor, 'Поддержка обещана' if active else 'Поддержка отозвана',
                      target=action.target, unit=unit, active=active, region=self.by_actor[action.target])

    def visible(self, actor):
        previous = next((row for row in reversed(self.sim.journal[-2:]) if row['turn'] < self.sim.turn), None)
        received = previous['state']['allegiances']['pledges'] if previous and self.regions else {}
        visible = {key: dict(row) for key, row in received.items() if row['target'] == actor}
        visible.update({unit: asdict(pledge) for unit, pledge in self.pledges.items() if pledge.owner == actor})
        return dict(sorted(visible.items()))

    def visible_claims(self, actor):
        claims = {}
        for claimant, turn in sorted(self.declarations.items()):
            region = self.by_actor[claimant]
            if actor != claimant and (turn >= self.sim.turn or actor not in self.participants(region)):
                continue
            claims[claimant] = {'region': region, 'declared': turn, 'recognized_by': {
                owner: date for owner, date in sorted(self.recognitions.get(claimant, {}).items())
                if owner == actor or actor == claimant and date < self.sim.turn
            }}
        return claims

    def evidence(self, actor):
        if not self.enabled:
            return
        from world_simulation.core.journal_index import get_journal_index
        kinds = ('political_independence', 'political_title', 'political_support', 'political_recognition',
                 'political_local_service', 'political_service', 'political_coalition', 'political_control',
                 'contact', 'contact_pending', 'contact_cancelled', 'diplomatic_accord',
                 'diplomatic_guarantee', 'devastation')
        for observed, _, entry in get_journal_index(self.sim).for_kinds(kinds, ordered=True):
            if observed >= self.sim.turn:
                break
            kind = entry['kind']
            source = entry['subject']
            if kind in ('political_independence', 'political_title'):
                if actor == source or actor not in self.participants(entry['region']):
                    continue
            elif kind in ('political_support', 'political_recognition', 'political_local_service'):
                if entry['target'] != actor:
                    continue
            else:
                if report := self.feudal.evidence(actor, entry, observed):
                    yield report
                elif report := self.accords.evidence(actor, entry, observed):
                    yield report
                elif report := self.devastation.evidence(actor, entry, observed):
                    yield report
                continue
            details = {key: entry[key] for key in ('unit', 'region', 'depot') if key in entry}
            if kind == 'political_title' and entry.get('target') is not None:
                details['target'] = entry['target']
            yield {'id': record_id(kind, source, details.get('unit', details.get('depot', '')), observed),
                   'turn': observed + 1, 'observed': observed,
                   'source': source, 'text': entry['text'], **details}

    def weight(self):
        result = {region: {actor: {'readiness': 0, 'control': 0, 'formations': []} for actor in record['locals']}
                  for region, record in self.regions.items()}
        if not result:
            return result
        for key, unit in sorted(self.sim.units.units.items()):
            form = self.sim.units.forms[key]
            pledge = self.pledges.get(key)
            service = self.feudal.active_service(key)
            actor = (pledge.target if pledge is not None and pledge.owner == form.owner
                     and pledge.target not in self.sim.council.split_parents else form.owner)
            if service is not None and service.vassal == form.owner and service.patron not in self.sim.council.split_parents:
                actor = service.patron
            region = self.by_actor.get(actor)
            if (region is not None and unit.target is None and unit.readiness > 0
                    and form.node in self.regions[region]['nodes']):
                weight = result[region][actor]
                weight['readiness'] = combat_value(combat_points(weight['readiness'])
                                                   + combat_points(unit.readiness))
                result[region][actor]['control'] += form.control
                result[region][actor]['formations'].append(key)
        for node, owner in self.feudal.controllers.items():
            result[self.by_actor[owner]][owner].setdefault('nodes', []).append(node)
        return result

    def snapshot(self):
        return {
            'pledges': {key: asdict(pledge) for key, pledge in sorted(self.pledges.items())},
            'declarations': dict(self.declarations),
            'recognitions': {key: dict(owners) for key, owners in self.recognitions.items()},
            **({'feudal': self.feudal.snapshot()} if self.feudal.enabled else {}),
            **({'succession': self.succession.snapshot()} if self.succession.titles else {}),
            **({'accords': self.accords.snapshot()} if self.accords.terms else {}),
            **({'devastation': self.devastation.snapshot()} if self.devastation.food else {}),
        }

    def restore(self, state, journal=None):
        expected = {'pledges', 'declarations', 'recognitions'}
        if self.feudal.enabled:
            expected.add('feudal')
        if self.succession.titles:
            expected.add('succession')
        if self.accords.terms:
            expected.add('accords')
        if self.devastation.food:
            expected.add('devastation')
        require(isinstance(state, dict) and state.keys() == expected
                and all(isinstance(rows, dict) for rows in state.values()),
                'Некорректный реестр политических решений')
        for key, row in state['pledges'].items():
            require(isinstance(key, str) and key and isinstance(row, dict) and row.keys() == {'owner', 'target', 'turn'}
                    and isinstance(row['owner'], str) and isinstance(row['target'], str)
                    and row['owner'] in self.sim.council.resources
                    and row['target'] in self.by_actor and row['owner'] != row['target']
                    and row['owner'] in self.participants(self.by_actor[row['target']])
                    and integer(row['turn'], 1) and row['turn'] <= self.sim.turn,
                    'Некорректное обязательство военной поддержки')
            # Отряд мог быть объединён с другим уже после заявления.
            self.pledges[key] = Pledge(**row)
        for actor, turn in state['declarations'].items():
            require(actor in self.by_actor and self.can_declare(actor, self.by_actor[actor])
                    and integer(turn, 1) and turn <= self.sim.turn, 'Некорректное объявление независимости')
        self.declarations = dict(state['declarations'])
        for actor, owners in state['recognitions'].items():
            require(actor in self.declarations and isinstance(owners, dict) and all(
                owner != actor and owner in self.participants(self.by_actor[actor])
                and integer(turn, self.declarations[actor] + 1) and turn <= self.sim.turn
                for owner, turn in owners.items()
            ), 'Некорректное признание независимости')
        self.recognitions = {key: dict(owners) for key, owners in state['recognitions'].items()}
        if self.feudal.enabled:
            self.feudal.restore(state['feudal'], journal)
        if self.succession.titles:
            self.succession.restore(state['succession'])
        if self.accords.terms:
            self.accords.restore(state['accords'])
        if self.devastation.food:
            self.devastation.restore(state['devastation'])
        self.services.validate_access()
