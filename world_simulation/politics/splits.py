from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from world_simulation.actors.choices import Split, Successor
from world_simulation.core.model import integer, require

if TYPE_CHECKING:
    from world_simulation.core.simulation import Simulation


def parse_split(**record) -> Split:
    return Split(**{**record, 'successors': [Successor(**item) for item in record['successors']]})


class ActorSplits:
    def __init__(self, sim: Simulation):
        self.sim = sim

    def validate_splits(self, records: list[Split], saved_formations=()) -> None:
        sim = self.sim
        require(not records or sim.council is not None, 'Раскол требует акторов версии 2')
        actors = sim.scenario.get('actors', {})
        seen_turns = set()
        successors = set()
        for split in records:
            require(integer(split.turn, 1) and isinstance(split.actor, str) and split.actor
                    and isinstance(split.person, str) and split.person
                    and isinstance(split.reason, str) and split.reason
                    and isinstance(split.successors, list) and bool(split.successors)
                    and (split.turn, split.actor) not in seen_turns,
                    'Некорректный раскол актора')
            seen_turns.add((split.turn, split.actor))
            for successor in split.successors:
                require(isinstance(successor.id, str) and successor.id
                        and successor.id not in actors and successor.id not in successors
                        and successor.id != split.actor
                        and successor.provenance in ('canon', 'hypothesis', 'example')
                        and all(isinstance(value, str) and value
                                for value in (successor.source, successor.motive))
                        and isinstance(successor.resources, dict)
                        and all(isinstance(key, str) and key and integer(amount)
                                for key, amount in successor.resources.items())
                        and isinstance(successor.goals, list) and isinstance(successor.actions, list)
                        and isinstance(successor.retain, dict) and isinstance(successor.dossier, dict)
                        and isinstance(successor.public_resources, list)
                        and (successor.relations is None or isinstance(successor.relations, dict))
                        and all(isinstance(key, str) for key in (*successor.units, *successor.posts)),
                        f'{successor.id}: некорректная запись преемника')
                successors.add(successor.id)
        parents = [split.actor for split in records]
        require(len(set(parents)) == len(parents) and not set(parents) & successors,
                'Раскол преемника другого раскола не поддерживается')
        units = {key for split in records for successor in split.successors for key in successor.units}
        posts = {key for split in records for successor in split.successors for key in successor.posts}
        formations = set(sim.contacts.formations) if sim.contacts is not None else set()
        require(units <= formations | set(saved_formations),
                'Раскол ссылается на неизвестное формирование')
        require(posts <= (set(sim.contacts.posts) if sim.contacts is not None else set()),
                'Раскол ссылается на неизвестный пост')

    def apply_split(self, split: Split, structural: bool = False) -> None:
        sim = self.sim
        council = sim.council
        require(split.actor in council.resources, f'{split.actor}: неизвестный актор раскола')
        formations = sim.contacts.formations if sim.contacts is not None else {}
        posts = sim.contacts.posts if sim.contacts is not None else {}
        if not structural:
            owned_units = [key for key, form in formations.items() if form.owner == split.actor]
            listed_units = [key for successor in split.successors for key in successor.units]
            require(sorted(listed_units) == sorted(owned_units),
                    f'{split.actor}: формирования распределены между преемниками не полностью')
            owned_posts = [key for key, post in posts.items() if post.owner == split.actor]
            listed_posts = [key for successor in split.successors for key in successor.posts]
            require(sorted(listed_posts) == sorted(owned_posts),
                    f'{split.actor}: посты распределены между преемниками не полностью')
        for successor in split.successors:
            require(all(key not in formations and structural and sim.units is not None
                        or key in formations and formations[key].owner == split.actor
                        for key in successor.units),
                    f'{successor.id}: формирование вне полномочий раскола')
            require(structural or all(set(posts[key].roster) <= set(successor.units)
                                      for key in successor.posts),
                    f'{successor.id}: пост передаётся вместе со всеми его сменами')
        council.split(split.actor, split.successors, structural=structural)
        for successor in split.successors:
            for key in successor.units:
                if key not in formations:
                    continue
                formations[key] = replace(formations[key], owner=successor.id)
                if sim.units is not None and key in sim.units.origin:
                    sim.units.origin[key] = successor.id
            for key in successor.posts:
                posts[key] = replace(posts[key], owner=successor.id)
        if sim.world is not None:
            sim.world.succeed(split.actor, [successor.id for successor in split.successors])
            if not structural:
                for successor in split.successors:
                    council.incidents[successor.id] = dict(council.incidents[split.actor])
        if structural:
            return
        council.cancel_projects(split.actor, sim.note)
        if sim.strategy.enabled:
            sim.strategy.split_actor(split.actor, [successor.id for successor in split.successors])
        sim.note('actor_split', split.actor, 'Актор разделён после утраты стратегической персоны',
                  person=split.person, reason=split.reason,
                  successors=[successor.id for successor in split.successors])
        for successor in split.successors:
            sim.note('actor_split', successor.id, 'Актор образован расколом',
                      parent=split.actor, person=split.person)
