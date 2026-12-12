"""Разрешение кризисов власти по институтам и состоянию региона."""

from collections import defaultdict
from dataclasses import asdict, dataclass, field, replace

from world_simulation.actors.choices import Split, Successor
from world_simulation.politics.council_mandate import CouncilMandate
from world_simulation.core.model import integer, named_records, require


CONTINUITY = {'appointment': 3, 'election': 3, 'dynasty': 2, 'personal': 1}
AUTONOMY = {'delegated': 1, 'resources': 2, 'forces': 3}
SHOCKS = {'leader_lost': 2, 'mandate_broken': 3, 'supply_failure': 2}


@dataclass(frozen=True)
class PoliticalEvent:
    turn: int
    actor: str
    kind: str
    cause: str
    person: str | None = None

    def record(self):
        record = asdict(self)
        if self.person is None:
            del record['person']
        return record


@dataclass(frozen=True)
class Government:
    source: str
    succession: str
    autonomy: str
    reserve: str
    center: str
    local: str
    offices: dict[str, str] = field(default_factory=dict)
    order_commands: dict[str, dict] = field(default_factory=dict)
    command_source: str = ''
    command_resource: str = 'work'


class Politics:
    state_fields = {'house_vote'}

    def __init__(self, simulation, data):
        self.sim = simulation
        self.automatic = data.get('politics', False)
        require(type(self.automatic) is bool, 'politics: ожидается логическое значение')
        self.profiles = (named_records(data, 'government_profiles', Government)
                         if 'government_profiles' in data else {})
        require(not self.automatic or bool(self.profiles), 'Нет профилей преемственности')
        for actor, profile in self.profiles.items():
            self.validate_profile(actor, profile)
        self.mandate = CouncilMandate(self, data['council_mandate']) if 'council_mandate' in data else None
        self.events = [PoliticalEvent(**record) for record in data.get('political_events', [])]
        self.validate(self.events)
        self.splits: list[Split] = []

    def validate_profile(self, actor, profile):
        council = self.sim.council
        require(council is not None and actor in council.resources
                and all(isinstance(value, str) and value.strip()
                        for value in (profile.source, profile.succession, profile.autonomy,
                                      profile.reserve, profile.center, profile.local))
                and profile.succession in CONTINUITY and profile.autonomy in AUTONOMY
                and profile.reserve in council.resources[actor]
                and isinstance(profile.offices, dict)
                and all(isinstance(key, str) and key and isinstance(name, str) and name.strip()
                        for key, name in profile.offices.items())
                and isinstance(profile.order_commands, dict)
                and isinstance(profile.command_source, str),
                f'{actor}: некорректный профиль преемственности')
        if not profile.order_commands:
            return
        forms = self.sim.contacts.formations if self.sim.contacts is not None else {}
        require(isinstance(profile.command_resource, str)
                and profile.command_resource in council.resources[actor] and profile.command_source.strip()
                and all(isinstance(key, str) and key and isinstance(command, dict)
                        and set(command) == {'leader', 'motive', 'goal', 'action', 'units'}
                        and all(isinstance(command[key], str) and command[key].strip()
                                for key in ('leader', 'motive', 'goal', 'action'))
                        and isinstance(command['units'], list)
                        and all(isinstance(unit, str) and unit in forms and forms[unit].owner == actor
                                for unit in command['units'])
                        for key, command in profile.order_commands.items()),
                f'{actor}: некорректные записи командования')

    def mandate_for(self, actor):
        return self.mandate if self.mandate is not None and self.mandate.actor == actor else None

    def report_facts(self, actor):
        mandate = self.mandate_for(actor)
        return mandate.facts if mandate is not None else ()

    def snapshot(self):
        if self.mandate is not None and self.mandate.vote is not None:
            return {'house_vote': self.mandate.vote}
        return {}

    def restore(self, state):
        if 'house_vote' in state:
            vote = state['house_vote']
            require(self.mandate is not None and isinstance(vote, dict)
                    and integer(vote.get('turn'), 1) and vote['turn'] <= self.sim.turn
                    and type(vote.get('authorized')) is bool, 'Некорректное сохранённое голосование')
            self.mandate.vote = vote

    def validate(self, events):
        keys = set()
        losses = set()
        for event in events:
            key = (event.turn, event.actor, event.kind, event.person)
            require(integer(event.turn, 1) and isinstance(event.actor, str)
                    and event.actor in self.profiles and isinstance(event.kind, str)
                    and event.kind in ('leader_lost', 'mandate_broken')
                    and isinstance(event.cause, str) and bool(event.cause.strip())
                    and (event.person is None or event.kind == 'leader_lost'
                         and isinstance(event.person, str) and event.person in self.profiles[event.actor].offices)
                    and key not in keys, 'Некорректное или повторное событие власти')
            if event.person is not None:
                loss = (event.actor, event.person)
                require(loss not in losses, 'Утрата этой стратегической персоны уже зарегистрирована')
                losses.add(loss)
            keys.add(key)
        require(not any(person is not None and (turn, actor, kind, None) in keys
                        for turn, actor, kind, person in keys),
                'Укажите каждую потерю на этом ходу по имени')

    def losses(self, actor):
        losses = {}
        for event in self.events:
            if event.actor == actor and event.kind == 'leader_lost' and event.turn <= self.sim.turn:
                person = event.person
                if person is None and (mandate := self.mandate_for(actor)) is not None:
                    person = mandate.houses[mandate.rules.chair].head
                if person is not None:
                    losses[person] = min(event.turn, losses.get(person, event.turn))
        return losses

    def offices(self, actor):
        profile = self.profiles.get(actor)
        if profile is None or not profile.offices:
            return {}
        lost = self.losses(actor)
        return {person: {'person': name, 'status': 'vacant' if person in lost else 'in_office'}
                for person, name in profile.offices.items()}

    def advance(self):
        sim = self.sim
        events = defaultdict(list)
        for event in self.events:
            if event.turn == sim.turn:
                events[event.actor].append(event)
                if event.kind == 'leader_lost' and event.person is None:
                    sim.allegiances.succession.leader_lost(event.actor, event.cause)
        scripted = {split.actor for split in sim.splits}
        for actor, profile in self.profiles.items():
            if actor in sim.council.split_parents or actor in scripted:
                continue
            shocks = events[actor]
            uses_commitments = actor in sim.allegiances.by_actor
            if self.automatic and not uses_commitments and self.supply_failure(actor, profile.reserve):
                shocks.append(PoliticalEvent(sim.turn, actor, 'supply_failure',
                                             'Запас общей службы исчерпан после потерь'))
            if (mandate := self.mandate_for(actor)) is not None:
                if mandate.advance(shocks):
                    split = self.make_command_split(
                        actor, profile, shocks, mandate.commands(), resource=mandate.rules.successor_resource)
                    self.commit_split(split)
            elif shocks and not uses_commitments:
                self.resolve(actor, profile, sorted(shocks, key=lambda event: (event.kind, event.person or '')))

    def allows_move(self, actor, target, unit=None):
        mandate = self.mandate_for(actor)
        if mandate is None or target != mandate.target:
            return True
        vote = mandate.vote or mandate.calculate()
        return vote['authorized'] and (unit is None or unit.readiness > 0)

    def supply_failure(self, actor, reserve):
        sim = self.sim
        if sim.turn < 3 or sim.council.resources[actor][reserve] != 0:
            return False
        previous = [row['state']['council']['resources'][actor][reserve]
                    for row in sim.journal[-3:]]
        if previous[-2:] != [0, 0] or len(previous) == 3 and previous[0] == 0:
            return False
        for row in sim.journal[-3:]:
            for entry in row['entries']:
                if (entry['kind'] == 'crisis_effect' and entry.get('actor') == actor
                        and entry.get('resource') == reserve and entry['delta'] < 0):
                    return True
                if entry['kind'] == 'actor_report' and entry['text'] == 'raid':
                    request = entry['request']
                    if request['recipient'] == actor and request['resource'] == reserve:
                        return True
        return False

    def resolve(self, actor, profile, shocks):
        sim = self.sim
        local_support = AUTONOMY[profile.autonomy]
        continuity = CONTINUITY[profile.succession]
        shortage = sim.council.resources[actor][profile.reserve] == 0
        shock = sum(SHOCKS[event.kind] for event in shocks)
        offices = self.offices(actor)
        joint_vacancy = (bool(offices) and all(office['status'] == 'vacant' for office in offices.values()))
        if joint_vacancy:
            current_losses = sum(event.person is not None for event in shocks)
            shock += (len(offices) - current_losses) * SHOCKS['leader_lost']
        pressure = shock + local_support + 2 * shortage
        threshold = continuity + 4
        divides = pressure >= threshold
        named_commands = divides and joint_vacancy and profile.order_commands
        sim.note('political_crisis', actor,
                 'Возникли самостоятельные власти' if divides else 'Общая власть сохранилась',
                 events=[event.record() for event in shocks], outcome='split' if divides else 'continuity',
                 shock=shock, local_support=local_support, shortage=shortage,
                 continuity=continuity, pressure=pressure, threshold=threshold,
                 **({'offices': offices} if any(event.person for event in shocks) else {}),
                 **({'commands': {f'{actor}__{key}': command['leader']
                                  for key, command in profile.order_commands.items()}}
                    if named_commands else {}))
        if divides:
            split = (self.make_command_split(actor, profile, shocks, profile.order_commands,
                                             resource=profile.command_resource) if named_commands
                     else self.make_split(actor, profile, local_support, continuity, shocks))
            self.commit_split(split)

    def commit_split(self, split):
        self.sim.apply_split(split)
        self.transfer_depots(split)
        self.transfer_control(split)
        self.splits.append(split)

    def make_split(self, actor, profile, local_support, continuity, shocks):
        sim = self.sim
        council = sim.council
        units = [[], []]
        posts = [[], []]
        roster = {}
        if sim.contacts is not None:
            for key, post in sorted(sim.contacts.posts.items()):
                if post.owner == actor:
                    side = self.side(actor, post.node)
                    posts[side].append(key)
                    roster.update(dict.fromkeys(post.roster, side))
            for key, form in sorted(sim.contacts.formations.items()):
                if form.owner == actor:
                    units[roster.get(key, self.side(actor, form.node))].append(key)

        successors = []
        for side, (suffix, motive) in enumerate((('center', profile.center), ('local', profile.local))):
            resources = {}
            for key, amount in council.resources[actor].items():
                local = amount * local_support // (local_support + continuity)
                resources[key] = local if side else amount - local
            actions = [
                action for action in council.actions[actor]
                if (not side or action.kind in ('produce', 'rotate', 'deploy', 'survey'))
                and (action.station is None or action.station.unit in units[side])
                and (action.kind != 'deploy' or action.resource in units[side])
                and (action.kind != 'rotate' or action.resource in posts[side])
                and action.ability is None
                and (not action.mana or not side)
            ]
            allowed = {action.id for action in actions}
            goals = [asdict(goal) for goal in council.goals[actor]]
            for goal in goals:
                if goal['allowed_actions'] is not None:
                    goal['allowed_actions'] = [key for key in goal['allowed_actions'] if key in allowed]
            successors.append(Successor(
                id=f'{actor}__{suffix}', provenance='hypothesis', source=profile.source, motive=motive,
                resources=resources, goals=goals, actions=[asdict(action) for action in actions],
                retain={key: min(amount, resources[key]) for key, amount in council.retained[actor].items()},
                public_resources=list(council.public_resources[actor]), units=units[side], posts=posts[side],
            ))
        return Split(sim.turn, actor, 'Общая власть', ' / '.join(event.cause for event in shocks), successors)

    def make_command_split(self, actor, profile, shocks, commands, resource):
        sim = self.sim
        formations = sim.contacts.formations if sim.contacts is not None else {}
        posts = sim.contacts.posts if sim.contacts is not None else {}
        owners = {unit: key for key, command in commands.items() for unit in command['units']}
        fallback = next(iter(commands))
        post_owners = {}
        for key, post in sorted(posts.items()):
            if post.owner == actor:
                owner = owners.get(sim.contacts.holders[key], fallback)
                post_owners[key] = owner
                owners.update(dict.fromkeys(post.roster, owner))

        successors = []
        for index, (key, command) in enumerate(commands.items()):
            resources = {}
            for resource, amount in sim.council.resources[actor].items():
                share, remainder = divmod(amount, len(commands))
                resources[resource] = share + int(index < remainder)
            action = command['action']
            successors.append(Successor(
                id=f'{actor}__{key}', provenance='hypothesis', source=profile.command_source,
                motive=f"{command['leader']} · {command['motive']}",
                resources=resources,
                dossier={'character': command['leader'], 'mandate': command['motive']},
                goals=[dict(id=command['goal'], resource=resource, minimum=resources[resource] + 2, priority=1,
                            starts=sim.turn, deadline=sim.turn + 8, review_every=1, allowed_actions=[action])],
                actions=[dict(id=action, kind='produce', resource=resource, amount=1, cost={}, starts=sim.turn)],
                units=sorted(unit for unit, form in formations.items()
                             if form.owner == actor and owners.get(unit, fallback) == key),
                posts=[post for post, owner in post_owners.items() if owner == key],
            ))
        return Split(sim.turn, actor, 'Высшее командование',
                     ' / '.join(event.cause for event in shocks) or 'Длительная потеря кворума', successors)

    def side(self, actor, node):
        places = self.sim.map['places'] if self.sim.map is not None else {}
        return int(node != actor and places.get(node, {}).get('owner') == actor)

    def transfer_depots(self, split):
        shared = len(split.successors) > 2
        for depot in self.sim.depots.values():
            if depot.owner == split.actor and depot.price == 0:
                if shared:
                    depot.authorized[:] = list(dict.fromkeys(
                        depot.authorized + [successor.id for successor in split.successors]))
                    continue
                if split.actor not in depot.authorized:
                    depot.authorized.append(split.actor)
                depot.owner = split.successors[self.side(split.actor, depot.node)].id

    def transfer_control(self, split):
        if len(split.successors) > 2:
            for key, route in self.sim.routes.items():
                if route.authority == split.actor and route.authorized == [split.actor]:
                    self.sim.routes[key] = replace(route, authorized=[split.actor] +
                                                   [successor.id for successor in split.successors])
            return
        if self.sim.map is None:
            return
        for node, place in self.sim.map['places'].items():
            if place.get('owner') == split.actor:
                place['owner'] = split.successors[self.side(split.actor, node)].id
