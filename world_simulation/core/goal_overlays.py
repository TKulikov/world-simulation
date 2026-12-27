"""Совместный пересчёт целевых минимумов целей акторов из нескольких модулей без взаимного затирания."""

from dataclasses import replace


def ensure_base_goals(sim):
    if sim.council is None or hasattr(sim, '_base_goal_min'):
        return
    sim._base_goal_min = {a: {g.id: g.minimum for g in gs} for a, gs in sim.council.goals.items()}


def reapply_goal_minima(sim):
    if sim.council is None:
        return
    ensure_base_goals(sim)
    by_resource = {}
    dem = getattr(sim, 'demography', None)
    if dem is not None and hasattr(dem, 'goal_minima_by_actor'):
        for actor, mapping in dem.goal_minima_by_actor().items():
            dst = by_resource.setdefault(actor, {})
            for resource, value in mapping.items():
                dst[resource] = max(dst.get(resource, value), value)
    inst = getattr(sim, 'institutions', None)
    if inst is not None and hasattr(inst, 'goal_minima_by_actor'):
        for actor, mapping in inst.goal_minima_by_actor().items():
            dst = by_resource.setdefault(actor, {})
            for resource, value in mapping.items():
                dst[resource] = max(dst.get(resource, value), value)
    base = sim._base_goal_min
    for actor, goals in sim.council.goals.items():
        updated = []
        for g in goals:
            m = base.get(actor, {}).get(g.id, g.minimum)
            over = by_resource.get(actor, {}).get(g.resource)
            if over is not None:
                m = max(m, over)
            updated.append(replace(g, minimum=m) if m != g.minimum else g)
        sim.council.goals[actor] = tuple(updated)
