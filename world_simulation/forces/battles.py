"""Бои за узлы по приказам формирований."""

from dataclasses import asdict, dataclass, replace

from itertools import combinations

from world_simulation.core.model import (
    COMBAT_SCALE, combat_points, combat_value, integer, named_records, require,
)


OCCUPATION = 'военный контроль'
DISPUTE_OBJECTIVE = 'спор штурма'


def combat_loss(engaged, own, enemy, side, winner):
    if not engaged or not enemy:
        return 0
    rate = 30 if winner is None else 20 if winner == side else 40
    divisor = (own + enemy) * 100
    loss = (engaged * enemy * rate + divisor // 2) // divisor
    return max(1, loss) if winner is not None and winner != side else loss


@dataclass(frozen=True)
class Assault:
    authority: str
    target: str
    opponent: str
    committed: bool
    position_reduction: int = 0
    control: str | None = None


@dataclass(frozen=True)
class AssaultDispute:
    node: str
    sides: dict[str, list[str]]
    outcomes: list[str | None]
    since: int


class Battles:
    def __init__(self, units):
        self.units = units
        self.assaults: dict[str, Assault] = {}
        self.disputes: dict[str, AssaultDispute] = {}

    def cancel(self, key):
        self.assaults.pop(key, None)

    def interruption(self, key, assault):
        if not self.ready(key):
            return 'Приказ на захват прекращён из-за потери боеготовности'
        sim = self.units.simulation
        if sim.wars.enabled and sim.allegiances.commander(key, self.units.forms[key].owner) != assault.authority:
            return 'Сменился командир формирования'
        return self.units.conflict_limit(key, assault.target, assault.opponent)

    def prune(self, note):
        for key, assault in sorted(self.assaults.items()):
            if reason := self.interruption(key, assault):
                self.units.stop(self.units.units[key])
                self.cancel(key)
                note('unit_blocked', key, reason, target=assault.target, opponent=assault.opponent,
                     cancelled='attack')

    def ready(self, key):
        unit = self.units.units[key]
        service = self.units.simulation.service
        return (unit.readiness > 0 and self.units.mobility.can_assault(key) and key not in self.units.retreats.active
                and (service is None or service.field_ready(key)))

    def position_bonus(self, node, defender, military_holder, defenders):
        sim = self.units.simulation
        if sim.map is None or not defenders:
            return 0, {}
        position = sim.map['places'][node]
        holder = military_holder if military_holder is not None else position.get('owner')
        if holder not in (None, defender):
            return 0, {}
        forts = sim.fortifications
        if forts is None:
            return sim.settlements.defense(node, combat_points(position.get('defense_bonus', 0))), {}
        if node not in forts.sites:
            return forts.defense(node, 0), {}
        people = sum(forts.available_people(key) for key in defenders)
        bonus = forts.defense(node, people)
        return bonus, {'fortification': dict(level=forts.states[node].level,
                                             durability=combat_value(forts.remaining(node)),
                                             garrison=people, defense=combat_value(bonus))}

    def flank_bonus(self, node, attackers):
        regional_map = self.units.simulation.map
        if regional_map is None:
            return 0
        origins = {self.units.forms[key].node for key in attackers} - {node}
        if len(origins) < 2:
            return 0
        return combat_points(regional_map['places'][node].get('flank_bonus', 0))

    def live_claimants(self, node):
        morale = self.units.simulation.morale
        claimants = {}
        for key, assault in sorted(self.assaults.items()):
            if (assault.target == node and self.ready(key) and (morale is None or morale.can_assault(key))
                    and not self.interruption(key, assault)):
                owner = self.units.forms[key].owner
                claimants.setdefault(owner, []).append(key)
        return {owner: keys for owner, keys in sorted(claimants.items()) if keys}

    def apply_dispute(self, dispute, winner, note):
        units = self.units
        node = dispute.node
        if winner is not None:
            units.contacts.claims.setdefault(node, {})[OCCUPATION] = winner
        for side, keys in sorted(dispute.sides.items()):
            for key in keys:
                if key not in units.units:
                    continue
                unit, form = units.units[key], units.forms[key]
                had_assault = key in self.assaults
                self.cancel(key)
                if side == winner:
                    units.marches.pop(key, None)
                    if unit.target is None and form.node != node:
                        units.forms[key] = replace(form, node=node)
                        note('unit_move', key, 'Формирование заняло узел', node=node)
                    units.stop(unit)
                else:
                    was_moving = unit.target is not None
                    if was_moving:
                        units.stop(unit)
                    if had_assault or was_moving:
                        note('unit_blocked', key, 'Штурм прекращён по решению ведущего',
                             target=node, cancelled='attack')

    def maintain_disputes(self, turn, note):
        resolutions = {row.node: row for row in self.units.contacts.resolutions
                       if row.turn == turn and row.objective == DISPUTE_OBJECTIVE}
        skip = set()
        for node in sorted(set(self.disputes) | set(resolutions)):
            dispute = self.disputes.get(node)
            result = resolutions.get(node)
            if dispute is None:
                if result is not None:
                    note('scene_rejected', node, 'Нет открытой сцены для указанного исхода',
                         objective=result.objective)
                continue
            live = self.live_claimants(node)
            if self.units.simulation.scales.is_tactical(node):
                del self.disputes[node]
                note('assault_dispute_closed', node, 'Спор закрыт: узел в детальной сцене',
                     objective=DISPUTE_OBJECTIVE, reason='scale', sides=dispute.sides)
                continue
            if len(live) < 2:
                del self.disputes[node]
                wars = self.units.simulation.wars
                lost = set(dispute.sides) - set(live)
                reason = ('ceasefire' if wars.enabled and any(
                    wars.states[key].status != 'war' for owner in lost
                    for key, war in wars.rules.items() if owner in war.parties) else 'withdrawn')
                note('assault_dispute_closed', node, 'Спор закрыт: участников стало меньше двух',
                     objective=DISPUTE_OBJECTIVE, reason=reason, sides=dispute.sides)
                continue
            if live != dispute.sides:
                dispute = replace(dispute, sides=live, outcomes=[*sorted(live), None])
                self.disputes[node] = dispute
                note('assault_dispute_updated', node, 'Изменился состав участников спора',
                     objective=DISPUTE_OBJECTIVE, sides=dispute.sides, outcomes=list(dispute.outcomes))
            skip.add(node)
            if result is not None:
                if (result.turn <= dispute.since
                        or result.winner is not None and result.winner not in live):
                    note('scene_rejected', node, 'Недопустимый исход для открытого спора',
                         objective=result.objective, winner=result.winner)
                    continue
                del self.disputes[node]
                self.apply_dispute(dispute, result.winner, note)
                note('assault_decided', node, 'Ведущий решил спорный штурм',
                     objective=DISPUTE_OBJECTIVE, winner=result.winner, sides=dispute.sides,
                     decision_source='gm')
        return skip

    def step(self, turn, arrivals, occupied, note):
        by_node = {}
        for key in sorted(arrivals):
            if key not in self.assaults:
                continue
            assault = self.assaults[key]
            if not self.ready(key):
                self.cancel(key)
                note('unit_blocked', key, 'Приказ на захват прекращён: утрачена боеготовность', target=assault.target)
                continue
            form = self.units.forms[key]
            by_node.setdefault(assault.target, {}).setdefault((form.owner, assault.opponent), []).append(key)
        skip = self.maintain_disputes(turn, note)
        for node, groups in sorted(by_node.items()):
            if node in skip or node in self.disputes:
                continue
            wf = getattr(self.units.simulation, 'warfare', None)
            if wf is not None and wf.blocks_legacy_battle(node):
                for gkeys in groups.values():
                    occupied.update(gkeys)
                continue
            contacts = self.units.contacts
            holder = contacts.claims.get(node, {}).get(OCCUPATION)
            if self.units.simulation.wars.enabled or node in self.units.simulation.settlements.sites:
                holder = self.units.node_holder(node)
            if holder is None:
                holder = self.units.fort_holder(node)
            if len(groups) != 1:
                allied = self.allied_attack_groups(groups)
                if allied is not None:
                    attack_groups, recipient = allied
                    if self.coalition_step(turn, node, attack_groups, recipient, opponent=None,
                                           holder=holder, occupied=occupied, note=note):
                        continue
            else:
                (owner, opponent), attackers = next(iter(groups.items()))
                extra = self.allied_defender_groups(node, {owner}, opponent)
                if extra and self.coalition_step(turn, node, {owner: sorted(attackers)}, owner, opponent,
                                                holder=holder, occupied=occupied, note=note):
                    continue
            if len(groups) != 1:
                claimants = {}
                for (owner, _), attackers in sorted(groups.items()):
                    claimants.setdefault(owner, []).extend(attackers)
                participants = {key for keys in claimants.values() for key in keys}
                if (len(claimants) >= 2 and not self.units.simulation.scales.is_tactical(node)
                        and not participants & occupied):
                    sides = {owner: sorted(keys) for owner, keys in sorted(claimants.items())}
                    dispute = AssaultDispute(node, sides, [*sorted(sides), None], turn)
                    self.disputes[node] = dispute
                    note('assault_dispute', node, 'Спорные штурмы ожидают решения ведущего',
                         objective=DISPUTE_OBJECTIVE, sides=sides, outcomes=list(dispute.outcomes), since=turn)
                    continue
                note('battle_pending', node, 'Конкурирующие приказы о захвате узла',
                     attackers=sorted(key for group in groups.values() for key in group))
                continue
            (owner, opponent), attackers = next(iter(groups.items()))
            if holder is not None and holder not in (owner, opponent):
                note('battle_pending', node, 'Узел удерживает третья сторона', attackers=attackers)
                continue
            irregular = getattr(self.units.simulation, 'irregular', None)
            present = sorted(key for key, form in self.units.forms.items()
                             if form.owner == opponent and contacts.present(key, node)
                             and (irregular is None or not irregular.concealed(key)))
            if (self.units.simulation.scales.is_tactical(node)
                    or any(self.units.forms[key].scale != 'ordinary' or key not in self.units.units
                           for key in present)):
                note('battle_pending', node, 'Бой за узел требует разрешения ведущего', attackers=attackers)
                continue
            defenders = [key for key in present if self.units.units[key].target is None
                         and key not in self.units.retreats.active
                         and self.units.units[key].readiness > 0
                         and (self.units.simulation.morale is None or self.units.simulation.morale.can_stand(key))]
            participants = attackers + defenders
            if occupied.intersection(participants):
                note('battle_pending', node, 'Формирование уже участвовало в столкновении')
                continue
            occupied.update(participants)
            sides = {owner: attackers, opponent: defenders}
            engaged = {key: combat_points(self.units.units[key].readiness) for key in participants}
            if self.units.fatigue is not None:
                engaged = {key: self.units.fatigue.effective_points(key, value)
                           for key, value in engaged.items()}
            if sim_gear := self.units.simulation.gear:
                engaged = {key: sim_gear.effective_points(key, value) for key, value in engaged.items()}
            sim_care = self.units.simulation.care
            if sim_care is not None and sim_care.outcomes is not None:
                engaged = {key: sim_care.assault_points(key, value, key in attackers)
                           for key, value in engaged.items()}
            sim_service = self.units.simulation.service
            if sim_service is not None:
                engaged = {key: sim_service.quality_points(key, value) for key, value in engaged.items()}
            strength = {side: sum(engaged[key] for key in keys) for side, keys in sides.items()}
            position, fort_record = self.position_bonus(node, opponent, holder, defenders)
            reduction = min(position, max(self.assaults[key].position_reduction for key in attackers))
            defense = position - reduction
            flank = self.flank_bonus(node, attackers) if defenders else 0
            effective = {owner: strength[owner] + flank, opponent: strength[opponent] + defense}
            fb = self.units.field_battle
            fb_effects = None
            if fb is not None:
                fb_effects = {}
                for side, keys, role in ((owner, attackers, 'attack'), (opponent, defenders, 'defend')):
                    eff, detail = fb.side_effects(keys, engaged, role, node)
                    extra = {'position': defense} if role == 'defend' else {'flank': flank}
                    fb_effects[side] = (eff, detail, extra)
                effective = {
                    side: sum(engaged[k] for k in sides[side]) + sum(e.values()) + sum(extra.values())
                    for side, (e, _, extra) in fb_effects.items()
                }
            wf_eff = wf.legacy_battle_modifiers(sides, node) if wf is not None else {}
            for side in sides:
                effective[side] += sum(wf_eff.get(side, {}).values())
            effects_map = {}
            for side in sides:
                row_eff = {}
                if fb_effects is not None:
                    fe, _, ex = fb_effects[side]
                    for name, pts in {**fe, **ex}.items():
                        row_eff[name] = combat_value(pts)
                for name, pts in wf_eff.get(side, {}).items():
                    row_eff[name] = combat_value(pts)
                effects_map[side] = row_eff
            if fb is not None or wf_eff:
                bf_extra = ({'people': {side: data['people'] for side, (_, data, _) in fb_effects.items()},
                             'front_people': {side: data['front_people'] for side, (_, data, _) in fb_effects.items()},
                             'reserve_people': {side: data['reserve_people'] for side, (_, data, _) in fb_effects.items()},
                             'base': {side: combat_value(sum(engaged[k] for k in sides[side]))
                                      for side in (owner, opponent)}} if fb_effects else {})
                note('battle_factors', node, 'Вклад факторов перед боем', turn=turn, sides=sides,
                     **bf_extra, effects=effects_map,
                     totals={side: combat_value(points) for side, points in effective.items()})
            if defenders and self.units.simulation.gear is not None:
                self.units.simulation.gear.check_battle(participants, note)
            if defenders:
                rolls, scores, winner = contacts.roll(effective)
                if self.units.simulation.gear is not None:
                    self.units.simulation.gear.consume_battle(participants, note)
            else:
                rolls, scores, winner = {}, strength, owner
            bonuses = {}
            if position:
                bonuses[opponent] = combat_value(defense)
            if flank:
                bonuses[owner] = combat_value(flank)
            position_record = {'position_bonus': bonuses} if bonuses else {}
            if reduction:
                position_record['siege_reduction'] = combat_value(reduction)
            if winner is not None:
                contacts.claims.setdefault(node, {})[OCCUPATION] = winner
            losses = contacts.casualties(sides, engaged, effective, winner)
            war = self.units.simulation.wars.between(owner, opponent)
            retreat = war in self.units.retreats.rules
            approaches = ({self.units.forms[key].node for key in attackers} - {node}
                          if retreat and winner == owner else set())
            for side, keys in sides.items():
                for key in keys:
                    unit = self.units.units[key]
                    form = self.units.forms[key]
                    assault = self.assaults.get(key)
                    if side != owner and assault is not None and (not unit.readiness or retreat and winner == owner):
                        self.cancel(key)
                    if side == owner:
                        if winner == owner:
                            self.units.forms[key] = replace(form, node=node)
                            note('unit_move', key, 'Формирование заняло узел', node=node)
                        if (winner == owner or not assault.committed or not unit.readiness
                                or retreat and winner == opponent):
                            self.cancel(key)
                    contacts.report(key, winner, losses, note, kind='battle_report', text='Получен исход боя за узел',
                                    node=node, continuing=key in self.assaults, **position_record)
            note('battle', node, 'Бой за узел' if defenders else 'Узел занят без боя',
                 turn=turn, sides=sides, rolls=rolls, winner=winner, **losses,
                 **({'effects': effects_map} if (fb is not None or wf_eff) else {}),
                 **self.units.simulation.wars.reference(sides),
                 strength={side: combat_value(points) for side, points in strength.items()},
                 scores={side: combat_value(points) for side, points in scores.items()},
                 **({'approaches': sorted(approaches)} if approaches else {}),
                 **position_record, **fort_record)
            if retreat and defenders:
                self.units.retreats.defeat(war, winner, sides, node, note, approaches=approaches)

    def allied_attack_groups(self, groups):
        opponents = {opponent for _, opponent in groups}
        if len(opponents) != 1:
            return None
        by_owner = {}
        for (owner, _), attackers in sorted(groups.items()):
            by_owner.setdefault(owner, []).extend(attackers)
        owners = sorted(by_owner)
        if len(owners) < 2:
            return None
        sim = self.units.simulation
        wars, accords = sim.wars, sim.allegiances.accords
        for first, second in combinations(owners, 2):
            if wars.hostile(first, second) or 'battle' not in accords.cooperation_between(first, second):
                return None
        controls = {self.assaults[key].control for keys in by_owner.values() for key in keys
                    if self.assaults[key].control is not None}
        if len(controls) > 1 or controls and next(iter(controls)) not in by_owner:
            return None
        recipient = next(iter(controls)) if controls else owners[0]
        return ({owner: sorted(keys) for owner, keys in by_owner.items()}, recipient)

    def allied_defender_groups(self, node, attack_owners, opponent):
        units = self.units
        wars = units.simulation.wars
        accords = units.simulation.allegiances.accords
        result = {}
        for key, form in sorted(units.forms.items()):
            owner = form.owner
            if (key not in units.units or owner == opponent or owner in attack_owners
                    or units.units[key].target is not None or key in units.retreats.active
                    or units.units[key].readiness <= 0 or not units.contacts.present(key, node)
                    or units.simulation.morale is not None and not units.simulation.morale.can_stand(key)):
                continue
            if ('defense' in accords.cooperation_between(opponent, owner)
                    and not wars.hostile(owner, opponent)
                    and all(wars.hostile(owner, atk) for atk in attack_owners)):
                result.setdefault(owner, []).append(key)
        return {owner: keys for owner, keys in sorted(result.items()) if keys}

    def coalition_step(self, turn, node, attack_groups, recipient, opponent, holder, occupied, note):
        units = self.units
        sim = units.simulation
        wf = getattr(sim, 'warfare', None)
        if wf is not None and wf.blocks_legacy_battle(node):
            return True
        wars, contacts = sim.wars, units.contacts
        attack_owners = sorted(attack_groups)
        opponent = opponent if opponent is not None else next(iter(sorted(
            {self.assaults[key].opponent for keys in attack_groups.values() for key in keys})))
        if opponent in attack_owners:
            return False
        base_defenders = sorted(key for key, form in units.forms.items()
                                if form.owner == opponent and contacts.present(key, node)
                                and key in units.units and units.units[key].target is None
                                and key not in units.retreats.active and units.units[key].readiness > 0
                                and (units.simulation.morale is None or units.simulation.morale.can_stand(key)))
        extra = self.allied_defender_groups(node, set(attack_owners), opponent)
        def_groups = {opponent: base_defenders, **extra}
        def_owners = sorted(def_groups)
        if not all(wars.hostile(atk, dfn) for atk in attack_owners for dfn in def_owners):
            note('battle_pending', node, 'Участники союзного боя не воюют по своей паре wars',
                 attackers=sorted(key for keys in attack_groups.values() for key in keys))
            return True
        if holder is not None and holder not in (*attack_owners, opponent):
            note('battle_pending', node, 'Узел удерживает третья сторона',
                 attackers=sorted(key for keys in attack_groups.values() for key in keys))
            return True
        present_enemies = [key for key, form in units.forms.items()
                           if form.owner in (opponent, *extra.keys()) and contacts.present(key, node)]
        if (sim.scales.is_tactical(node)
                or any(units.forms[key].scale != 'ordinary' or key not in units.units
                       for key in (*present_enemies, *(k for keys in attack_groups.values() for k in keys)))):
            note('battle_pending', node, 'Бой за узел требует разрешения ведущего',
                 attackers=sorted(key for keys in attack_groups.values() for key in keys))
            return True
        sides = {owner: sorted(keys) for owner, keys in sorted({**attack_groups, **def_groups}.items())}
        participants = {key for keys in sides.values() for key in keys}
        if participants & occupied:
            note('battle_pending', node, 'Формирование уже участвовало в столкновении')
            return True
        occupied.update(participants)
        all_attack = [key for owner in attack_owners for key in sides[owner]]
        all_defend = [key for owner in def_owners for key in sides[owner]]
        engaged = {key: combat_points(units.units[key].readiness) for key in participants}
        if units.fatigue is not None:
            engaged = {key: units.fatigue.effective_points(key, value) for key, value in engaged.items()}
        if sim_gear := units.simulation.gear:
            engaged = {key: sim_gear.effective_points(key, value) for key, value in engaged.items()}
        sim_care = units.simulation.care
        if sim_care is not None and sim_care.outcomes is not None:
            engaged = {key: sim_care.assault_points(key, value, key in all_attack)
                       for key, value in engaged.items()}
        if units.simulation.service is not None:
            engaged = {key: units.simulation.service.quality_points(key, value)
                       for key, value in engaged.items()}
        owner_strength = {owner: sum(engaged[key] for key in keys) for owner, keys in sides.items()}
        atk_strength = sum(owner_strength[owner] for owner in attack_owners)
        def_strength = sum(owner_strength[owner] for owner in def_owners)
        position, fort_record = self.position_bonus(node, opponent, holder, all_defend)
        reduction = min(position, max(self.assaults[key].position_reduction for key in all_attack))
        defense = position - reduction
        flank = self.flank_bonus(node, all_attack) if all_defend else 0
        effective_atk, effective_def = atk_strength + flank, def_strength + defense
        atk_leader = attack_owners[0]
        sim_gear = units.simulation.gear
        if all_defend:
            labels = sorted([atk_leader, opponent])
            if sim_gear is not None:
                sim_gear.check_battle(participants, note)
            rolls = {label: contacts.rng.randint(1, 6) for label in labels}
            score_a = effective_atk + rolls[atk_leader] * COMBAT_SCALE
            score_d = effective_def + rolls[opponent] * COMBAT_SCALE
            scores = {atk_leader: combat_value(score_a), opponent: combat_value(score_d)}
            winner_idx = 0 if score_a > score_d else 1 if score_d > score_a else None
            if sim_gear is not None:
                sim_gear.consume_battle(participants, note)
        else:
            rolls, scores, winner_idx = {}, {atk_leader: combat_value(effective_atk)}, 0
        winner = recipient if winner_idx == 0 else opponent if winner_idx == 1 else None
        if winner_idx == 0:
            contacts.claims.setdefault(node, {})[OCCUPATION] = recipient
        losses = {'combat_losses': {}, 'troop_losses': {}, 'branch_losses': {}}
        for side, keys in sides.items():
            own = owner_strength[side]
            enemy = def_strength if side in attack_owners else atk_strength
            coalition_index = 0 if side in attack_owners else 1
            for key in keys:
                people = units.troops.engaged(units.forms[key], engaged[key])
                number = combat_loss(people, own, enemy, coalition_index, winner_idx)
                if number:
                    troops_lost, combat_lost = contacts.lose_people(key, number)
                    losses['troop_losses'][key] = troops_lost
                    losses['combat_losses'][key] = combat_lost
                if key in units.units and not units.forms[key].troops:
                    self.cancel(key)
                    units.marches.pop(key, None)
                    units.stop(units.units[key])
        bonuses = {}
        if position:
            bonuses[opponent] = combat_value(defense)
        if flank:
            bonuses[atk_leader] = combat_value(flank)
        position_record = {'position_bonus': bonuses} if bonuses else {}
        if reduction:
            position_record['siege_reduction'] = combat_value(reduction)
        for owner, keys in sides.items():
            for key in keys:
                unit = units.units[key]
                if owner in attack_owners:
                    assault = self.assaults.get(key)
                    if winner_idx == 0:
                        units.forms[key] = replace(units.forms[key], node=node)
                        note('unit_move', key, 'Формирование заняло узел', node=node)
                        self.cancel(key)
                    elif assault is not None and (not assault.committed or not unit.readiness):
                        self.cancel(key)
                contacts.report(key, winner, losses, note, kind='battle_report', text='Получен исход боя за узел',
                                node=node, continuing=key in self.assaults, **position_record)
        war_keys = sorted({wars.between(atk, dfn) for atk in attack_owners for dfn in def_owners
                           if wars.between(atk, dfn) is not None}) if wars.enabled else []
        war_fields = ({'wars': war_keys, 'war': war_keys[0]} if war_keys
                      else wars.reference([atk_leader, opponent]) if wars.enabled else {})
        note('battle', node, 'Бой за узел' if all_defend else 'Узел занят без боя',
             turn=turn, sides=sides, rolls=rolls, winner=winner, **losses, **war_fields,
             coalition=True, control_recipient=recipient,
             strength={owner: combat_value(value) for owner, value in owner_strength.items()},
             scores=scores, **position_record, **fort_record)
        return True

    def snapshot(self):
        return {key: {field: value for field, value in asdict(assault).items()
                      if (field != 'position_reduction' or value)
                      and (field != 'control' or value is not None)}
                for key, assault in self.assaults.items()}

    def disputes_snapshot(self):
        return {node: asdict(dispute) for node, dispute in sorted(self.disputes.items())}

    def restore_disputes(self, state):
        require(isinstance(state, dict), 'Некорректный реестр спорных штурмов')
        for node, row in state.items():
            require(isinstance(node, str) and node in self.units.simulation.nodes
                    and isinstance(row, dict) and row.keys() == AssaultDispute.__dataclass_fields__.keys()
                    and row['node'] == node and isinstance(row['sides'], dict) and len(row['sides']) >= 2
                    and isinstance(row['outcomes'], list) and len(row['outcomes']) >= 3
                    and row['outcomes'][-1] is None
                    and row['outcomes'][:-1] == sorted(row['sides'])
                    and all(isinstance(owner, str) and isinstance(keys, list) and keys
                            and len(keys) == len(set(keys))
                            and all(isinstance(key, str) and key in self.units.units
                                    and self.units.forms[key].owner == owner for key in keys)
                            for owner, keys in row['sides'].items())
                    and integer(row['since'], 1) and row['since'] <= self.units.simulation.turn,
                    f'{node}: некорректная запись спорного штурма')
            self.disputes[node] = AssaultDispute(**row)

    @staticmethod
    def disputes_from_journal(journal):
        def valid_sides(entry):
            sides = entry.get('sides')
            return (isinstance(sides, dict) and len(sides) >= 2
                    and all(isinstance(owner, str) and isinstance(keys, list) and keys
                            and all(isinstance(key, str) for key in keys) for owner, keys in sides.items())
                    and entry.get('outcomes') == [*sorted(sides), None])

        open_rows = {}
        for turn in journal:
            for entry in turn['entries']:
                kind, node = entry['kind'], entry['subject']
                if kind == 'assault_dispute':
                    require(node not in open_rows and entry.get('since') == turn['turn']
                            and valid_sides(entry), 'Некорректное открытие спора штурма в журнале')
                    open_rows[node] = AssaultDispute(node, entry['sides'], entry['outcomes'], entry['since'])
                elif kind == 'assault_dispute_updated':
                    require(node in open_rows and valid_sides(entry),
                            'Некорректное обновление спора штурма')
                    old = open_rows[node]
                    open_rows[node] = replace(old, sides=entry['sides'], outcomes=entry['outcomes'])
                elif kind in ('assault_dispute_closed', 'assault_decided'):
                    require(node in open_rows, 'Закрытие неизвестного спора штурма')
                    old = open_rows.pop(node)
                    if kind == 'assault_decided':
                        require(entry.get('winner') in old.outcomes, 'Недопустимый победитель спора')
        return open_rows

    def restore(self, state):
        assaults = named_records(state, 'assaults', Assault)
        for key, assault in assaults.items():
            require(key in self.units.units and self.ready(key)
                    and isinstance(assault.authority, str) and bool(assault.authority)
                    and assault.target in self.units.simulation.nodes
                    and isinstance(assault.opponent, str) and bool(assault.opponent)
                    and type(assault.committed) is bool and integer(assault.position_reduction)
                    and (assault.control is None or isinstance(assault.control, str)
                         and assault.control != assault.opponent)
                    and (not assault.position_reduction
                         or assault.position_reduction == self.units.sieges.works_value(assault.target))
                    and self.units.units[key].target in (None, assault.target),
                    'Некорректное состояние приказа на захват')
        self.assaults = assaults
