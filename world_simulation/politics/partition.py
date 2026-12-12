"""Распределение ресурсов и полномочий между преемниками."""

from dataclasses import asdict, replace

from world_simulation.actors.choices import Split, Successor


class PoliticalPartition:
    def __init__(self, politics):
        self.politics = politics
        self.sim = politics.sim

    def commit_split(self, split):
        self.sim.apply_split(split)
        self.transfer_depots(split)
        self.transfer_control(split)
        self.politics.splits.append(split)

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
