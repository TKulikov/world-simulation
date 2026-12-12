"""Титул, притязания и признание при смене власти в регионе."""

from world_simulation.core.model import integer, require


TITLE_ACTIONS = ('claim_title', 'endorse_title', 'install_title', 'vacate_title')


class Succession:
    def __init__(self, allegiances):
        self.allegiances = allegiances
        self.sim = allegiances.sim
        self.electors = {}
        self.titles = {}
        self.claims = {}
        self.endorsements = {}
        for region, record in allegiances.regions.items():
            if 'electors' not in record:
                continue
            electors = record['electors']
            require(isinstance(electors, list)
                    and all(isinstance(actor, str) and actor in allegiances.participants(region)
                            for actor in electors)
                    and len(set(electors)) == len(electors) >= 2,
                    f'{region}: некорректный состав участников признания титула')
            self.electors[region] = tuple(electors)
            self.titles[region] = record['authority']
            self.claims[region] = {}
            self.endorsements[region] = {}

    def permitted(self, actor, action):
        region = action.resource
        if region not in self.electors:
            return False
        if action.kind == 'endorse_title':
            return (actor in self.electors[region] and actor != action.target
                    and self.allegiances.by_actor.get(action.target) == region)
        return action.target is None and self.allegiances.by_actor.get(actor) == region

    def unavailable(self, actor, action):
        if not self.permitted(actor, action):
            return 'нет полномочий на решение о титуле'
        region = action.resource
        holder = self.titles[region]
        claims = self.claims[region]
        endorsements = self.endorsements[region]
        turn = self.sim.turn
        if action.kind == 'claim_title':
            return 'актор уже держит титул или заявил права' if actor == holder or actor in claims else None
        if action.kind == 'vacate_title':
            return 'титул у другой стороны' if actor != holder else None
        if action.kind == 'endorse_title':
            if claims.get(action.target, turn) >= turn:
                return 'нет полученного притязания на титул'
            if endorsements.get(actor, {}).get('target') == action.target:
                return 'этот претендент уже признан актором'
            return None
        if holder is not None:
            return 'титул занят'
        if claims.get(actor, turn) >= turn:
            return 'требуется собственное ранее поданное притязание'
        if any(endorsements.get(elector, {}).get('target') != actor
               or endorsements[elector]['turn'] >= turn for elector in self.electors[region] if elector != actor):
            return 'нет полученного признания от всех требуемых участников'
        return None

    def vacate(self, region, actor, text):
        self.titles[region] = None
        self.sim.note('political_title', actor, text, region=region)

    def leader_lost(self, actor, cause):
        region = self.allegiances.by_actor.get(actor)
        if region in self.titles and self.titles[region] == actor:
            self.vacate(region, actor, f'Титул освободился. {cause}')

    def apply(self, actor, action):
        if self.unavailable(actor, action) is not None:
            return False
        region = action.resource
        kind = action.kind
        if kind == 'vacate_title':
            self.vacate(region, actor, 'Держатель отказался от титула')
            return True
        if kind == 'claim_title':
            self.claims[region][actor] = self.sim.turn
            text = 'Предъявлено притязание на титул'
        elif kind == 'endorse_title':
            self.endorsements[region][actor] = {'target': action.target, 'turn': self.sim.turn}
            text = 'Признан претендент на титул'
        else:
            self.titles[region] = actor
            self.claims[region].clear()
            self.endorsements[region].clear()
            text = 'Претендент вступил в титул'
        self.sim.note('political_title', actor, text, region=region, target=action.target)
        return True

    def visible(self, actor):
        result = {}
        for region in self.titles:
            if actor not in self.allegiances.participants(region):
                continue
            result[region] = {
                'holder': self.titles[region],
                'electors': self.electors[region],
                'claims': {claimant: turn for claimant, turn in self.claims[region].items()
                           if actor == claimant or turn < self.sim.turn},
                'endorsements': {elector: dict(row) for elector, row in self.endorsements[region].items()
                                 if elector == actor or row['turn'] < self.sim.turn},
            }
        return result

    def snapshot(self):
        return {region: {'holder': holder, 'claims': dict(self.claims[region]),
                         'endorsements': {actor: dict(row) for actor, row in self.endorsements[region].items()}}
                for region, holder in self.titles.items()}

    def restore(self, state):
        require(isinstance(state, dict) and state.keys() == self.titles.keys(),
                'Некорректный реестр титулов')
        for region, entry in state.items():
            locals_ = self.allegiances.regions[region]['locals']
            require(isinstance(entry, dict) and entry.keys() == {'holder', 'claims', 'endorsements'}
                    and (entry['holder'] is None or entry['holder'] in locals_)
                    and isinstance(entry['claims'], dict) and isinstance(entry['endorsements'], dict)
                    and all(actor in locals_ and actor != entry['holder']
                            and integer(turn, 1) and turn <= self.sim.turn for actor, turn in entry['claims'].items())
                    and all(actor in self.electors[region] and isinstance(row, dict)
                            and row.keys() == {'target', 'turn'} and isinstance(row['target'], str)
                            and row['target'] != actor and row['target'] in entry['claims']
                            and integer(row['turn'], entry['claims'][row['target']] + 1)
                            and row['turn'] <= self.sim.turn for actor, row in entry['endorsements'].items()),
                    f'{region}: некорректный титул, притязание или признание')
            self.titles[region] = entry['holder']
            self.claims[region] = dict(entry['claims'])
            self.endorsements[region] = {actor: dict(row) for actor, row in entry['endorsements'].items()}
