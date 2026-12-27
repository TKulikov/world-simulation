"""Опыт, ветераны, средняя выслуга, ступени старения и демобилизация без когорт по людям."""

from world_simulation.core.model import integer, require
from world_simulation.forces.troops import rounded


EXP_MAX = 100_000


class Service:
    def __init__(self, sim, data):
        self.sim = sim
        units = sim.units
        require(units is not None, 'service: требуется раздел units')
        fields = {
            'initial', 'initial_values', 'recruit_experience', 'battle_gain', 'training_gain',
            'quality_bonus', 'tenure_step', 'demobilize_tenure', 'return_experience',
            'veteran_share', 'cadre_min_experience', 'cadre_exp_bonus', 'aging', 'preserve_experience',
        }
        require(isinstance(data, dict) and set(data) <= fields, 'service: неизвестные поля')
        num_defaults = {
            'initial': 0, 'recruit_experience': 0, 'battle_gain': 8, 'training_gain': 3,
            'quality_bonus': 0.5, 'return_experience': 0.5, 'veteran_share': 0.5,
            'cadre_min_experience': 30, 'cadre_exp_bonus': 15,
        }
        cfg = {**num_defaults, **{k: v for k, v in data.items() if k not in ('initial_values', 'aging')}}
        for name, value in cfg.items():
            upper = 2 if name == 'quality_bonus' else 100
            require(type(value) in (int, float) and 0 <= value <= upper and round(value, 3) == value,
                    f'service.{name}: число 0..{upper} с точностью до тысячных')
        require(integer(data.get('tenure_step', 1), 1) and integer(data.get('demobilize_tenure', 6), 1),
                'service: tenure_step и demobilize_tenure — целые >= 1')
        self.tenure_step = data.get('tenure_step', 1)
        self.demob_tenure_milli = data.get('demobilize_tenure', 6) * 1000
        self.initial_milli = int(round(cfg['initial'] * 1000))
        self.recruit_exp_milli = int(round(cfg['recruit_experience'] * 1000))
        self.battle_gain_milli = int(round(cfg['battle_gain'] * 1000))
        self.training_gain_milli = int(round(cfg['training_gain'] * 1000))
        self.quality_bonus_ppm = int(round(cfg['quality_bonus'] * 1_000_000))
        self.return_factor_milli = int(round(cfg['return_experience'] * 1000))
        self.vet_share_milli = int(round(cfg['veteran_share'] * 1000))
        self.cadre_min_milli = int(round(cfg['cadre_min_experience'] * 1000))
        self.cadre_bonus_milli = int(round(cfg['cadre_exp_bonus'] * 1000))
        preserve = data.get('preserve_experience')
        require(preserve is None or type(preserve) in (int, float) and 0 <= preserve <= 100,
                'service.preserve_experience: число 0..100 или null')
        self.preserve_milli = None if preserve is None else int(round(preserve * 1000))

        initial_values = data.get('initial_values', {})
        require(isinstance(initial_values, dict) and set(initial_values) <= set(units.units)
                and all(type(v) in (int, float) and 0 <= v <= 100 for v in initial_values.values()),
                'service.initial_values: известные отряды и значения 0..100')
        self.initial_values = {key: int(round(v * 1000)) for key, v in initial_values.items()}

        self.aging = []
        last_t = 0
        for row in data.get('aging', []):
            require(isinstance(row, dict) and {'tenure'} <= set(row)
                    <= {'tenure', 'march_factor', 'disease_factor'}
                    and integer(row['tenure'], 1) and row['tenure'] > last_t,
                    'service.aging: ступени с растущим целым tenure >= 1')
            last_t = row['tenure']
            mf = row.get('march_factor', 1.0)
            df = row.get('disease_factor', 1.0)
            require(type(mf) in (int, float) and 0 <= mf <= 1 and round(mf, 3) == mf
                    and type(df) in (int, float) and 1 <= df <= 3 and round(df, 3) == df,
                    'service.aging: march_factor 0..1 и disease_factor 1..3 с точностью до тысячных')
            self.aging.append({
                'tenure': row['tenure'], 'march_milli': int(round(mf * 1000)),
                'disease_milli': int(round(df * 1000)),
            })

        self.exp = {key: self.initial_values.get(key, self.initial_milli) for key in sorted(units.units)}
        self.tenure = {key: 0 for key in sorted(units.units)}
        self.applied = {}
        self.veterans = {}
        self.cadre = {}
        self.march_carry = {}

    def stage_for(self, key):
        tenure_turns = self.tenure.get(key, 0) // 1000
        active = None
        for stage in self.aging:
            if tenure_turns >= stage['tenure']:
                active = stage
        return active

    def describe(self, key):
        row = {
            'experience': round(self.exp.get(key, 0) / 1000, 3),
            'tenure': round(self.tenure.get(key, 0) / 1000, 3),
        }
        stage = self.stage_for(key)
        if stage is not None:
            row['aging'] = stage['tenure']
        if key in self.cadre:
            row['cadre'] = self.cadre[key]
        return row

    def service_orders(self, key, actor=None):
        if key not in self.sim.units.units:
            return []
        form = self.sim.units.forms[key]
        if actor is not None and self.sim.allegiances.commander(key, form.owner) != actor:
            return []
        result = []
        if self.can_demobilize(key):
            result.append('demobilize')
        if self.can_start_cadre(key):
            result.append('cadre')
        return result

    def summary(self, actor=None):
        pool = {}
        for owner, row in sorted(self.veterans.items()):
            if actor is not None and owner != actor:
                continue
            for kind, value in sorted(row.items()):
                if value['people']:
                    pool.setdefault(kind, {'people': 0, 'exp_weight': 0})
                    pool[kind]['people'] += value['people']
                    pool[kind]['exp_weight'] += value['people'] * value['exp']
        veterans = {kind: {'people': row['people'],
                           'experience': round(row['exp_weight'] / row['people'] / 1000, 3)}
                    for kind, row in pool.items() if row['people']}
        result = {'veterans': veterans, 'cadres': len(self.cadre)}
        if self.preserve_milli is not None:
            result['preserve_experience'] = round(self.preserve_milli / 1000, 3)
        if actor is None:
            result['veterans_pool_total'] = sum(row['people'] for r in self.veterans.values() for row in r.values())
        return result

    def quality_points(self, key, points):
        wf = getattr(self.sim, 'warfare', None)
        if wf is not None and not wf.unit_trait(key, 'aging'):
            return points
        exp_milli = self.exp.get(key, 0)
        if not exp_milli or points <= 0:
            return points
        mult_ppm = 1_000_000 + (exp_milli * self.quality_bonus_ppm) // 100_000
        return max(1, rounded(points * mult_ppm, 1_000_000))

    def march_step(self, key, step):
        stage = self.stage_for(key)
        if stage is None or stage['march_milli'] >= 1000 or step <= 0:
            return step
        milli = self.march_carry.get(key, 0) + step * stage['march_milli']
        out = milli // 1000
        self.march_carry[key] = milli % 1000
        return out

    def disease_multiplier(self, key):
        stage = self.stage_for(key)
        return 1_000_000 if stage is None else stage['disease_milli'] * 1000

    def field_ready(self, key):
        wf = getattr(self.sim, 'warfare', None)
        if wf is not None and not wf.unit_trait(key, 'aging'):
            return True
        return key not in self.cadre

    def can_demobilize(self, key):
        if key not in self.sim.units.units or key in self.cadre:
            return False
        form, unit = self.sim.units.forms[key], self.sim.units.units[key]
        return (bool(form.troops) and unit.target is None
                and self.tenure.get(key, 0) >= self.demob_tenure_milli)

    def can_start_cadre(self, key):
        if key not in self.sim.units.units or key in self.cadre:
            return False
        units = self.sim.units
        form, unit = units.forms[key], units.units[key]
        return (form.node in units.reinforcement_sites and unit.target is None
                and key not in units.retreats.active and self.exp.get(key, 0) >= self.cadre_min_milli)

    def _record_exp(self, key, new_exp, new_tenure, cause, note, *, gain_exp=0, gain_tenure=0, **extra):
        before_exp = self.exp.get(key, 0)
        before_tenure = self.tenure.get(key, 0)
        self.exp[key] = new_exp
        self.tenure[key] = new_tenure
        self.applied.setdefault(key, {})[cause] = self.sim.turn
        note('service_experience', key, 'Изменены опыт или выслуга формирования', cause=cause,
             before_exp=before_exp, experience=new_exp, before_tenure=before_tenure, tenure=new_tenure,
             gain_exp=gain_exp, gain_tenure=gain_tenure, **extra)

    def _pool_key(self, kind):
        return self.sim.units.troops.types[kind].recruit_from or kind

    def _vet_add(self, owner, kind, count, exp_milli, note, reason):
        pool = self._pool_key(kind)
        row = self.veterans.get(owner, {}).get(pool, {'people': 0, 'exp': 0})
        before, before_exp = row['people'], row['exp']
        people = before + count
        new_exp = rounded(before_exp * before + exp_milli * count, people) if people else 0
        self.veterans.setdefault(owner, {})[pool] = {'people': people, 'exp': new_exp}
        note('service_veterans', owner, 'Ветераны вернулись в пул опыта резерва', owner=owner, pool=pool,
             reason='add', source=reason, before=before, before_exp=before_exp, people=people, exp=new_exp,
             add=count, add_exp=exp_milli, take=0)

    def _vet_draw(self, owner, pool, take, note):
        row = self.veterans[owner][pool]
        before, before_exp = row['people'], row['exp']
        people = before - take
        new_exp = before_exp if people else 0
        if people:
            self.veterans[owner][pool] = {'people': people, 'exp': new_exp}
        else:
            self.veterans[owner].pop(pool, None)
            if not self.veterans[owner]:
                self.veterans.pop(owner, None)
        note('service_veterans', owner, 'Ветераны вызваны из пула опыта резерва', owner=owner, pool=pool,
             reason='draw', source='reinforce', before=before, before_exp=before_exp, people=people,
             exp=new_exp, add=0, add_exp=0, take=take)

    def on_reinforce(self, key, kind, people, node, note):
        """Вызывается до set_composition; form ещё содержит старый состав. Возвращает число ветеранов."""
        if people <= 0:
            return 0
        form = self.sim.units.forms[key]
        old_n = sum((form.troops or {}).values())
        owner = form.owner
        pool_key = self._pool_key(kind)
        pool_row = self.veterans.get(owner, {}).get(pool_key)
        available_vet = pool_row['people'] if pool_row else 0
        vet_take = min(available_vet, people * self.vet_share_milli // 1000)
        if vet_take > 0:
            saved_exp = pool_row['exp']
            self._vet_draw(owner, pool_key, vet_take, note)
            vet_exp = (saved_exp * self.return_factor_milli) // 1000
        else:
            vet_exp = 0
        new_count = people - vet_take
        cadre_active = any(cu != key and cnode == node and cu in self.sim.units.units
                           for cu, cnode in self.cadre.items())
        rookie_exp = min(EXP_MAX, self.recruit_exp_milli + (self.cadre_bonus_milli if cadre_active else 0))
        add_exp = rounded(vet_take * vet_exp + new_count * rookie_exp, people)
        old_exp = self.exp.get(key, 0)
        old_tenure = self.tenure.get(key, 0)
        total = old_n + people
        new_exp = rounded(old_exp * old_n + add_exp * people, total) if total else 0
        new_tenure = rounded(old_tenure * old_n, total) if total else 0
        self._record_exp(key, new_exp, new_tenure, 'reinforce', note,
                         old_n=old_n, add_n=people, add_exp=add_exp, veteran_people=vet_take)
        return vet_take

    def on_discharge(self, key, troops, note):
        if key not in self.sim.units.units:
            return
        form = self.sim.units.forms[key]
        exp_val = self.exp.get(key, 0)
        for kind, count in sorted(troops.items()):
            if count > 0:
                self._vet_add(form.owner, kind, count, exp_val, note, 'service_term')

    def demobilize(self, key, note):
        if not self.can_demobilize(key):
            return False
        units = self.sim.units
        form, unit = units.forms[key], units.units[key]
        owner = form.owner
        troops = dict(form.troops)
        exp_val, tenure_val = self.exp.get(key, 0), self.tenure.get(key, 0)
        reserves = {}
        for kind, count in sorted(troops.items()):
            self._vet_add(owner, kind, count, exp_val, note, 'demobilize')
            resource = units.troops.return_to_reserve(self.sim.council, owner, kind, count)
            if resource:
                reserves[resource] = reserves.get(resource, 0) + count
        self.stop_cadre(key, note, reason='demobilize')
        units.stop(unit)
        units.battles.cancel(key)
        units.marches.pop(key, None)
        units.set_composition(key, units.troops.with_counts(form, {}))
        self._record_exp(key, 0, 0, 'demobilize', note)
        note('service_demobilized', key, 'Ветераны демобилизованы с возвратом в ресурс набора',
             owner=owner, node=form.node, troops=dict(sorted(troops.items())), people=sum(troops.values()),
             reserves=reserves, experience=round(exp_val / 1000, 3), tenure=round(tenure_val / 1000, 3))
        return True

    def start_cadre(self, key, node, note):
        if not self.can_start_cadre(key) or node != self.sim.units.forms[key].node:
            return False
        self.cadre[key] = node
        note('service_cadre', key, 'Ветеранский отряд назначен кадром при сборном пункте',
             unit=key, node=node, active=True, experience=round(self.exp.get(key, 0) / 1000, 3))
        return True

    def stop_cadre(self, key, note, reason='order'):
        if key not in self.cadre:
            return False
        node = self.cadre.pop(key)
        note('service_cadre', key, 'Ветеранский кадр снят со сборного пункта',
             unit=key, node=node, active=False, reason=reason)
        return True

    def on_split(self, parent, child, note):
        self.applied[child] = dict(self.applied.get(parent, {}))
        self._record_exp(child, self.exp.get(parent, self.initial_milli), self.tenure.get(parent, 0),
                         'split', note, copy_from=parent)

    def on_merge(self, target, other, note, target_n, other_n):
        if other in self.cadre:
            self.stop_cadre(other, note, reason='merge')
        t_exp, o_exp = self.exp.get(target, 0), self.exp.get(other, 0)
        t_ten, o_ten = self.tenure.get(target, 0), self.tenure.get(other, 0)
        total = target_n + other_n
        new_exp = rounded(t_exp * target_n + o_exp * other_n, total) if total else 0
        new_ten = rounded(t_ten * target_n + o_ten * other_n, total) if total else 0
        self.exp.pop(other, None)
        self.tenure.pop(other, None)
        merged_applied = dict(self.applied.pop(target, {}))
        for cause, turn in self.applied.pop(other, {}).items():
            merged_applied[cause] = max(turn, merged_applied.get(cause, 0))
        self.applied[target] = merged_applied
        self._record_exp(target, new_exp, new_ten, 'merge', note, other=other, old_n=target_n,
                         other_n=other_n, other_exp=o_exp, other_tenure=o_ten)

    def advance(self, note):
        units = self.sim.units
        sim = self.sim
        battle_keys, train_keys = set(), set()
        for event in sim.current:
            if event['kind'] in ('battle', 'contact', 'battle_stage') and event.get('rolls'):
                for keys in event.get('sides', {}).values():
                    battle_keys.update(k for k in keys if k in units.units)
            if event['kind'] == 'unit_order' and event.get('action') == 'defend' and event.get('applied'):
                train_keys.add(event['subject'])

        for key in sorted(units.units):
            wf = getattr(self.sim, 'warfare', None)
            if wf is not None and (not wf.unit_trait(key, 'aging') or key not in self.exp):
                continue
            form = units.forms[key]
            headcount = sum((form.troops or {}).values())
            if headcount > 0:
                self._record_exp(key, self.exp.get(key, 0),
                                 self.tenure.get(key, 0) + self.tenure_step * 1000,
                                 'tenure', note, gain_tenure=self.tenure_step * 1000)
                if key in battle_keys and self.applied.get(key, {}).get('battle') != sim.turn:
                    gain = self.battle_gain_milli
                    self._record_exp(key, min(EXP_MAX, self.exp.get(key, 0) + gain), self.tenure.get(key, 0),
                                     'battle', note, gain_exp=gain)
                if key in train_keys and self.applied.get(key, {}).get('training') != sim.turn:
                    gain = self.training_gain_milli
                    self._record_exp(key, min(EXP_MAX, self.exp.get(key, 0) + gain), self.tenure.get(key, 0),
                                     'training', note, gain_exp=gain)

        for key in sorted(list(self.cadre)):
            form = units.forms.get(key)
            if form is None or not form.troops or form.node != self.cadre[key]:
                self.stop_cadre(key, note, reason='moved' if form is not None and form.node != self.cadre[key] else 'disbanded')

        for key in list(self.exp):
            if key not in units.units:
                self.exp.pop(key, None)
                self.tenure.pop(key, None)
                self.applied.pop(key, None)
                self.march_carry.pop(key, None)

        note('service_state', 'service', 'Состояние службы за ход', turn=sim.turn,
             march_carry={key: value for key, value in sorted(self.march_carry.items()) if value},
             exp={key: value for key, value in sorted(self.exp.items())},
             tenure={key: value for key, value in sorted(self.tenure.items())})

    def snapshot(self):
        return {
            'exp': {key: value for key, value in sorted(self.exp.items())},
            'tenure': {key: value for key, value in sorted(self.tenure.items())},
            'applied': {key: dict(sorted(row.items())) for key, row in sorted(self.applied.items()) if row},
            'veterans': {owner: {kind: dict(row) for kind, row in sorted(r.items()) if row['people']}
                         for owner, r in sorted(self.veterans.items())
                         if any(v['people'] for v in r.values())},
            'cadre': dict(sorted(self.cadre.items())),
            'march_carry': {key: value for key, value in sorted(self.march_carry.items()) if value},
        }

    def restore(self, state, journal):
        require(isinstance(state, dict) and set(state) == {
            'exp', 'tenure', 'applied', 'veterans', 'cadre', 'march_carry',
        }, 'Некорректное состояние службы в сохранении')
        initial_units = self.sim.scenario['units']
        exp = {key: self.initial_values.get(key, self.initial_milli) for key in initial_units}
        tenure = {key: 0 for key in initial_units}
        applied = {}
        veterans, cadre = {}, {}
        last_state = None
        for record in journal:
            rows = [e for e in record['entries'] if e['kind'] == 'service_state']
            require(len(rows) == 1 and rows[0].get('turn') == record['turn'],
                    'Запись service_state должна быть одна за ход')
            last_state = rows[0]
            turn = record['turn']
            for entry in record['entries']:
                kind = entry['kind']
                if kind == 'service_cadre':
                    key = entry['subject']
                    require(isinstance(entry.get('node'), str) and type(entry.get('active')) is bool,
                            'Некорректная запись service_cadre')
                    if entry['active']:
                        cadre[key] = entry['node']
                    else:
                        cadre.pop(key, None)
                elif kind == 'service_veterans':
                    owner, pool = entry.get('owner'), entry.get('pool')
                    require(owner == entry['subject'] and isinstance(pool, str),
                            'Некорректный владелец или ресурс в service_veterans')
                    row = veterans.get(owner, {}).get(pool, {'people': 0, 'exp': 0})
                    before, before_exp = row['people'], row['exp']
                    people, after_exp = entry.get('people'), entry.get('exp')
                    require(integer(before) and before == row['people'] and integer(people)
                            and integer(before_exp) and entry.get('before_exp') == before_exp
                            and integer(entry.get('add')) and integer(entry.get('take'))
                            and integer(entry.get('add_exp')) and integer(after_exp)
                            and after_exp <= EXP_MAX, 'Некорректное изменение ветеранского пула')
                    if entry.get('reason') == 'add':
                        add = entry['add']
                        require(add >= 1 and entry['take'] == 0 and people == before + add
                                and entry['add_exp'] <= EXP_MAX
                                and after_exp == rounded(before_exp * before + entry['add_exp'] * add, people),
                                'Ошибка взвешивания при добавлении в ветеранский пул')
                    elif entry.get('reason') == 'draw':
                        take = entry['take']
                        require(1 <= take <= before and entry['add'] == 0 and people == before - take
                                and after_exp == (before_exp if people else 0),
                                'Ошибка выбора из ветеранского пула')
                    else:
                        raise ValueError('Неизвестная операция ветеранского пула')
                    if people:
                        veterans.setdefault(owner, {})[pool] = {'people': people, 'exp': after_exp}
                    else:
                        veterans.get(owner, {}).pop(pool, None)
                        if owner in veterans and not veterans[owner]:
                            veterans.pop(owner, None)
                elif kind == 'service_experience':
                    key, cause = entry.get('subject'), entry.get('cause')
                    bexp, bt = entry.get('before_exp'), entry.get('before_tenure')
                    nexp, nt = entry.get('experience'), entry.get('tenure')
                    ge, gt = entry.get('gain_exp'), entry.get('gain_tenure')
                    require(isinstance(key, str) and cause in {
                        'battle', 'training', 'tenure', 'reinforce', 'merge', 'split', 'demobilize',
                    } and all(integer(v) for v in (bexp, bt, nexp, nt, ge, gt)) and 0 <= nexp <= EXP_MAX
                            and nexp >= 0 and nt >= 0, 'Некорректная запись service_experience')
                    if cause == 'split':
                        source = entry.get('copy_from')
                        require(source in exp and key not in exp and bexp == 0 and bt == 0
                                and nexp == exp[source] and nt == tenure[source]
                                and ge == 0 and gt == 0, 'Ошибка наследования опыта при split')
                        applied[key] = dict(applied.get(source, {}))
                    else:
                        require(key in exp and exp[key] == bexp and tenure[key] == bt,
                                'Цепочка значений опыта/выслуги расходится')
                    if cause in ('battle', 'training', 'tenure'):
                        require(applied.get(key, {}).get(cause) != turn and ge >= 0 and gt >= 0
                                and nexp == min(EXP_MAX, bexp + ge) and nt == bt + gt,
                                'Ошибка прироста опыта/выслуги или повтор причины')
                        applied.setdefault(key, {})[cause] = turn
                    elif cause == 'reinforce':
                        old_n, add_n, add_exp = entry.get('old_n'), entry.get('add_n'), entry.get('add_exp')
                        require(integer(old_n) and integer(add_n, 1) and integer(add_exp) and 0 <= add_exp <= EXP_MAX
                                and old_n + add_n > 0
                                and nexp == rounded(bexp * old_n + add_exp * add_n, old_n + add_n)
                                and nt == rounded(bt * old_n, old_n + add_n) and ge == 0 and gt == 0,
                                'Ошибка разбавления опыта при пополнении')
                    elif cause == 'merge':
                        other = entry.get('other')
                        old_n, other_n = entry.get('old_n'), entry.get('other_n')
                        other_exp, other_tenure = entry.get('other_exp'), entry.get('other_tenure')
                        total = old_n + other_n if integer(old_n) and integer(other_n) else 0
                        require(other in exp and other != key and integer(old_n) and integer(other_n)
                                and integer(other_exp) and integer(other_tenure) and total > 0
                                and other_exp == exp[other] and other_tenure == tenure[other]
                                and nexp == rounded(bexp * old_n + other_exp * other_n, total)
                                and nt == rounded(bt * old_n + other_tenure * other_n, total)
                                and bexp == exp[key] and ge == 0 and gt == 0,
                                'Ошибка взвешенного слияния опыта')
                        merged = dict(applied.get(key, {}))
                        for c, d in applied.pop(other, {}).items():
                            merged[c] = max(d, merged.get(c, 0))
                        applied[key] = merged
                        exp.pop(other, None)
                        tenure.pop(other, None)
                    elif cause == 'demobilize':
                        require(nexp == 0 and nt == 0 and ge == 0 and gt == 0,
                                'Демобилизация должна обнулять накопленные показатели отряда')
                    applied.setdefault(key, {})[cause] = turn
                    exp[key], tenure[key] = nexp, nt
        if last_state is not None:
            require(isinstance(last_state.get('march_carry'), dict)
                    and all(integer(v) for v in last_state['march_carry'].values()),
                    'Некорректный накопитель марша в service_state')
            require(last_state['exp'] == exp and last_state['tenure'] == tenure,
                    'Сводка опыта/выслуги за ход расходится с журналом')
        expected_carry = last_state['march_carry'] if last_state is not None else {}
        expected = {'exp': exp, 'tenure': tenure, 'applied': applied, 'veterans': veterans,
                    'cadre': cadre, 'march_carry': expected_carry}
        require(state == expected, 'Сохранённая служба расходится с журналом')
        self.exp = dict(exp)
        self.tenure = dict(tenure)
        self.applied = {key: dict(row) for key, row in applied.items()}
        self.veterans = {owner: {kind: dict(row) for kind, row in r.items()} for owner, r in veterans.items()}
        self.cadre = dict(cadre)
        self.march_carry = dict(expected_carry)
