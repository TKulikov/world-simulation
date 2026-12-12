"""Запросы разведки и полученные сведения."""

from dataclasses import dataclass

from world_simulation.core.model import integer, require


@dataclass(frozen=True)
class SurveyRequest:
    actor: str
    unit: str
    link: str
    turn: int


@dataclass(frozen=True)
class SurveyResult:
    turn: int
    actor: str
    link: str
    finding: str


class Surveys:
    """A request records an information gap without changing the route graph."""

    def __init__(self, map_data, actors, records):
        self.actors = set(actors)
        self.links = {
            key: tuple(link['nodes']) for key, link in map_data['links'].items()
            if link.get('edge') is None and link['provenance'] == 'unknown'
        }
        self.requests: dict[tuple[str, str], SurveyRequest] = {}
        self.findings: dict[tuple[str, str], SurveyResult] = {}
        self.results = [SurveyResult(**record) for record in records]
        self.validate(self.results)

    def validate(self, records):
        seen = set()
        for row in records:
            key = (row.turn, row.actor, row.link)
            require(integer(row.turn, 1) and row.actor in self.actors and row.link in self.links
                    and isinstance(row.finding, str) and row.finding and key not in seen,
                    'Некорректный результат разведки')
            seen.add(key)

    def step(self, turn, note):
        for result in self.results:
            if result.turn != turn:
                continue
            key = (result.actor, result.link)
            if key not in self.requests:
                note('survey_rejected', result.actor, 'Нет открытого запроса разведки', link=result.link)
                continue
            del self.requests[key]
            self.findings[key] = result
            note('actor_survey', result.actor, 'Получен результат разведки',
                 link=result.link, finding=result.finding)

    def available(self, actor):
        return frozenset(link for link in self.links if (actor, link) not in self.requests and (actor, link) not in self.findings)

    def request(self, actor, link, unit, turn, note):
        if link not in self.available(actor):
            return False
        self.requests[(actor, link)] = SurveyRequest(actor, unit, link, turn)
        note('actor_survey', actor, 'Открыт запрос разведки неизвестной связи', link=link, unit=unit)
        return True

    def open_requests(self):
        return [vars(row).copy() for _, row in sorted(self.requests.items())]

    def snapshot(self):
        return {'requests': self.open_requests(),
                'findings': [vars(row).copy() for _, row in sorted(self.findings.items())]}

    def restore(self, state, turn, owners):
        requests = [SurveyRequest(**row) for row in state['requests']]
        self.requests = {(row.actor, row.link): row for row in requests}
        require(len(self.requests) == len(requests) and all(
            row.link in self.links and owners.get(row.unit) == row.actor and integer(row.turn, 1)
            and row.turn <= turn for row in requests), 'Некорректный запрос разведки')

        findings = [SurveyResult(**row) for row in state['findings']]
        self.validate(findings)
        self.findings = {(row.actor, row.link): row for row in findings}
        require(len(self.findings) == len(findings) and not self.findings.keys() & self.requests.keys()
                and all(row.turn <= turn and row in self.results for row in findings),
                'Некорректный сохранённый результат разведки')
