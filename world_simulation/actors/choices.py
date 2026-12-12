"""Данные, которыми диспетчер решений делится с одним актором."""

from dataclasses import dataclass, field

from world_simulation.politics.allegiances import POLITICAL_ACTIONS


@dataclass(frozen=True)
class Goal:
    id: str
    resource: str
    minimum: int
    priority: int
    deadline: int
    review_every: int
    starts: int = 1
    allowed_actions: tuple[str, ...] | None = None
    risk_limit: int | None = None


@dataclass(frozen=True)
class Evidence:
    target: str
    resource: str
    minimum: int
    max_age: int


@dataclass(frozen=True)
class Station:
    unit: str
    node: str


@dataclass(frozen=True)
class Action:
    id: str
    kind: str
    resource: str
    amount: int
    cost: dict[str, int]
    target: str | None = None
    duration: int = 1
    risk: int = 0
    period: int = 0
    starts: int = 1
    deliveries: int = 1
    interval: int = 1
    evidence: Evidence | None = None
    transit_routes: list[str] = field(default_factory=list)
    transit_turns: int = 0
    incident: str | None = None
    mana: dict[str, int] = field(default_factory=dict)
    ability: str | None = None
    station: Station | None = None


@dataclass(frozen=True)
class Project:
    actor: str
    action: str
    resource: str
    amount: int
    due: int


@dataclass(frozen=True)
class Request:
    sender: str
    recipient: str
    resource: str
    amount: int
    turn: int
    deliveries: int = 1
    interval: int = 1
    transit_routes: list[str] = field(default_factory=list)
    transit_turns: int = 0
    ultimatum: bool = False


@dataclass
class Agreement:
    terms: Request
    due: int
    remaining: int
    status: str = 'active'
    starts: int = 0
    breached_at: int | None = None


@dataclass(frozen=True)
class Successor:
    id: str
    provenance: str
    source: str
    motive: str
    resources: dict[str, int]
    goals: list[dict] = field(default_factory=list)
    actions: list[dict] = field(default_factory=list)
    retain: dict[str, int] = field(default_factory=dict)
    dossier: dict[str, str] = field(default_factory=dict)
    public_resources: list[str] = field(default_factory=list)
    relations: dict | None = None
    units: list[str] = field(default_factory=list)
    posts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Split:
    turn: int
    actor: str
    person: str
    reason: str
    successors: list[Successor]


@dataclass(frozen=True)
class View:
    actor: str
    turn: int
    resources: dict[str, int]
    goals: tuple[Goal, ...]
    actions: tuple[Action, ...]
    requests: tuple[Request, ...]
    pending: frozenset[tuple[str, str]]
    declined: frozenset[tuple[str, str]]
    retained: dict[str, int]
    projects: tuple[Project, ...]
    relations: dict[str, dict[str, int | None]]
    observations: dict[tuple[str, str], Request]
    rotatable: frozenset[str]
    incidents: dict[str, str]
    mana: dict[str, int]
    deployable: frozenset[tuple[str, str]]
    stationed: frozenset[Station]
    surveys: frozenset[str]
    agreements: frozenset[tuple[str, str]] = frozenset()
    ultimatum_refused: frozenset[tuple[str, str]] = frozenset()
    political_limits: dict[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Choice:
    kind: str
    reason: str
    goal: str | None = None
    action: Action | None = None
    request: Request | None = None


def unavailable(view: View, action: Action) -> str | None:
    relation = (action.target, action.resource)
    if view.turn < action.starts:
        return 'дело ещё не открыто календарём'
    if problem := view.political_limits.get(action.id):
        return problem
    if any(project.action == action.id for project in view.projects):
        return 'приказ уже исполняется'
    if any(view.resources[key] - view.retained.get(key, 0) < cost for key, cost in action.cost.items()):
        return 'не хватает свободных ресурсов с учётом обязательств'
    if relation in view.pending:
        return 'запрос уже ожидает ответа'
    if relation in view.declined and action.kind in ('request', 'treaty', 'ultimatum'):
        return 'получен отказ'
    if action.kind == 'terminate' and relation not in view.agreements:
        return 'нет действующего договора с этой стороной'
    if action.kind == 'rotate' and action.resource not in view.rotatable:
        return 'нет свободной смены для поста'
    if action.incident is not None and view.incidents.get(action.incident) != 'active':
        return 'нет действующего сигнала о кризисе'
    if any(view.mana.get(source, 0) < amount for source, amount in action.mana.items()):
        return 'недостаточно доступной маны источника'
    if action.kind == 'deploy' and (action.resource, action.target) not in view.deployable:
        return 'нет доступного формирования или известного перехода'
    if action.station is not None and action.station not in view.stationed:
        return 'формирование ещё не прибыло'
    if action.kind == 'survey' and action.resource not in view.surveys:
        return 'разведка уже запрошена'
    if action.evidence is not None:
        required = action.evidence
        claim = view.observations.get((required.target, required.resource))
        if (claim is None or claim.amount < required.minimum
                or view.turn - claim.turn > required.max_age):
            return 'нет подходящего свежего наблюдения'
    return None


def affinity(view: View, action: Action) -> tuple[bool, int]:
    coercion = action.kind in ('raid', 'ultimatum')
    channel = 'diplomacy' if action.kind == 'treaty' or coercion else 'economy'
    attitude = view.relations.get(action.target, {}).get(channel)
    if attitude is None:
        return True, 0
    return False, attitude if coercion else -attitude


def alternatives(view: View) -> list[Choice]:
    urgent = []
    routine = []
    for action in sorted(view.actions, key=lambda item: (
        item.risk, affinity(view, item) if item.kind in ('raid', 'ultimatum') else (False, 0), item.id
    )):
        if not action.period or view.turn < action.starts or (view.turn - action.starts) % action.period:
            continue
        reason = unavailable(view, action)
        choice = Choice('reject' if reason else action.kind, reason or 'открыто плановое дело', action=action)
        agenda = urgent if action.kind in ('deploy', 'survey') and action.incident is not None else routine
        agenda.append(choice)
    choices = urgent
    incoming = dict(view.resources)
    for project in view.projects:
        incoming[project.resource] += project.amount
    goals = [goal for goal in view.goals if goal.starts <= view.turn <= goal.deadline
             and incoming[goal.resource] < goal.minimum]
    for goal in sorted(goals, key=lambda g: (-g.priority, g.deadline, g.id)):
        deficit = goal.minimum - incoming[goal.resource]
        actions = sorted(view.actions, key=lambda action: (
            action.kind != 'produce', action.duration, action.risk, affinity(view, action),
            -min(deficit, action.amount), sum(action.cost.values()), action.id,
        ))
        for action in actions:
            if (action.resource != goal.resource or action.kind in POLITICAL_ACTIONS
                    or action.kind in ('observe', 'rotate', 'deploy', 'survey', 'terminate')):
                continue
            reason = unavailable(view, action)
            if goal.allowed_actions is not None and action.id not in goal.allowed_actions:
                reason = 'действие вне мандата цели'
            elif goal.risk_limit is not None and action.risk > goal.risk_limit:
                reason = 'превышен допустимый риск'
            elif view.turn + action.duration - 1 > goal.deadline:
                reason = 'срок цели истечёт до окончания действия'
            if reason:
                choices.append(Choice('reject', reason, goal.id, action))
            else:
                choices.append(Choice(action.kind, 'продвижение к цели', goal.id, action))
    choices.extend(routine)
    for action in sorted(view.actions, key=lambda item: item.id):
        if action.kind != 'terminate' or (action.target, action.resource) not in view.ultimatum_refused:
            continue
        reason = unavailable(view, action)
        choices.append(Choice('reject' if reason else 'terminate',
                              reason or 'отказ по ультиматуму: поддержка прекращается', action=action))
    for request in view.requests:
        surplus = view.resources[request.resource] - view.retained.get(request.resource, 0)
        choices.append(Choice('grant' if surplus >= request.amount else 'decline',
                              'доступен излишек' if surplus >= request.amount
                              else 'объём нужен для собственных обязательств', request=request))
    choices.append(Choice('wait', 'нет доступного дела по текущим целям и запросам'))
    return choices


class RuleBasedAgent:
    def decide(self, view):
        choices = alternatives(view)
        return next(choice for choice in choices if choice.kind != 'reject'), choices
