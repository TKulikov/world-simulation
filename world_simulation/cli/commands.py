"""Командная строка общего движка симуляции."""

import argparse
import json
import signal
import sys
from copy import deepcopy
from datetime import date
from pathlib import Path

from world_simulation.cli.diagnostics import strategy_report, text_report
from world_simulation.core.model import integer, require
from world_simulation.core.persistence import read_json, save_json
from world_simulation.strategy.local import LocalAgent
from world_simulation.strategy.plans import Paused, decision_template
from world_simulation.strategy.providers import configure_strategy
from world_simulation.strategy.replay import ReplayAgent


def formation_detail(event):
    kind = event['kind']
    if kind == 'unit_move':
        return event['node']
    if kind == 'unit_march':
        path = ' → '.join([event['node'], *event['path']])
        return f"{path} · скорость {event['speed']} · ходов {event['turns']}"
    if kind == 'war_status':
        details = f"{event['previous']} → {event['status']}"
        if 'truce_until' in event:
            details += f" · до хода {event['truce_until']} включительно"
        if 'accords' in event:
            details += ' · ' + ', '.join(f'{name} до хода {end}' for name, end in event['accords'].items())
        return details + (f" · {event['cause']}" if 'cause' in event else '')
    if kind == 'war_declared':
        return f"{event['war']} · с хода {event['effective']}"
    if kind == 'unit_routed':
        return f"{event['node']} · готовность {event['before']} → {event['readiness']}"
    if kind == 'unit_retreat':
        return f"{event['node']} → {event['target']}"
    if kind == 'unit_encircled':
        return f"{event['node']} · ходов без выхода {event['blocked_turns']} из {event['capture_after']}"
    if kind in ('withdrawal_open', 'withdrawal_ended'):
        return event['node']
    if kind == 'unit_captured':
        return f"{event['node']} · пленных {event['people']} · у стороны {event['captor']}"
    if kind == 'prisoners_released':
        return f"{event['war']} · освобождено {event['people']} · в резерв {sum(event['reserves'].values())}"
    if kind == 'unit_progress':
        return f"{event['node']} → {event['target']} · {event['progress']}/{event['cost']}"
    if kind == 'unit_supply':
        source = event.get('depot', 'полевой запас')
        return (f"{source} · пайков {event['rations']} · расход {event['upkeep']} · "
                f"запас {event['reserve']} · полных ходов {event['reserve_turns']}")
    if kind == 'unit_resupplied':
        return (f"{event['depot']} · получено {event['amount']} · запас {event['reserve']} · "
                f"полных ходов {event['reserve_turns']}")
    if kind == 'unit_shortage' and 'upkeep' in event:
        return f"пайков {event['rations']} · требуется припасов {event['upkeep']}"
    if kind == 'issue' and 'civilians' in event:
        row = event['civilians']
        return f"{row['node']} · без припасов {row['unserved']} из {row['population']} жителей"
    if kind == 'garrison_morale':
        return (f"мораль {event['before']} → {event['morale']} · ходов осады {event['siege_turns']} · "
                f"полной изоляции {event['isolation_turns']} · без снабжения {event['unsupplied']} из {event['garrison']}")
    if kind == 'morale_crisis':
        return f"{event['node']} · мораль {event['morale']}"
    if kind == 'settlement_report':
        if 'unserved_by_node' in event:
            return f"поселений {len(event['unserved_by_node'])} · без припасов {sum(event['unserved_by_node'].values())}"
        return event['node']
    if kind == 'settlement_control':
        return f"{event['previous']} → {event['holder']} · вне дома {event['displaced']}"
    if kind == 'settlement_return':
        return f"вернулось {event['returned']} · вне дома {event['displaced']}"
    if kind == 'fortification_work':
        return (f"{event['name']} · смена {event['progress']}/{event['turns']} · "
                f"{event['unit']} · расход {event['spent']}")
    if kind == 'fortification_work_blocked':
        reasons = {'busy': 'смена уже прошла', 'workers': 'не хватает работников',
                   'stock': 'не хватает материалов', 'supply': 'нет снабжения', 'damaged': 'нужен ремонт'}
        return f"{event['unit']} · {reasons[event['reason']]}"
    if kind == 'fortification_upkeep':
        return f"{event['store']} · расход {event['spent']}"
    if kind == 'fortification_report':
        return f"{event['node']} · утрачено {event['lost']} · прочность {event['durability']}"
    if kind in ('fortification_built', 'fortification_wear', 'fortification_repaired',
                'fortification_damage') and 'durability' in event:
        level = f"{event['name']} · " if 'name' in event else ''
        return (f"{level}прочность {event['durability']} · гарнизон {event['garrison']} · "
                f"защита {event['defense']}")
    if kind in ('battle_report', 'contact_report', 'unit_desertion') and event.get('troop_losses'):
        losses = ', '.join(f"{name} −{count}" for name, count in event['troop_losses'].items())
        unit = f"{event['unit']} · " if 'unit' in event else ''
        return f"{unit}{losses} · в строю {event['headcount']} · сила {event['combat']}"
    if kind == 'unit_reinforced':
        return f"{event['troop']} +{event['people']} · в строю {event['headcount']} · сила {event['combat']}"
    if kind == 'unit_reinforcement_dispatched' and event.get('troop'):
        return f"{event['troop']} × {event['people']} · прибытие на ходу {event['due']}"
    if kind == 'unit_recruitment_blocked':
        return event['troop']
    return ''


def run_cli(simulation_model) -> int:
    parser = argparse.ArgumentParser(description='Пошаговая симуляция по сценарию')
    commands = parser.add_subparsers(dest='command', required=True)
    for command, label in (('run', 'новый сценарий'), ('resume', 'продолжить сохранение')):
        sub = commands.add_parser(command, help=label)
        sub.add_argument('input', type=Path)
        time = sub.add_mutually_exclusive_group()
        time.add_argument('--turns', type=int, help='число новых ходов, по умолчанию 3')
        time.add_argument('--days', type=int, help='добавить игровые дни, остаток сохраняется')
        time.add_argument('--until', type=date.fromisoformat, help='продвинуть до игровой даты включительно')
        sub.add_argument('--save', type=Path, help='сохранить журнал и состояние в JSON')
        strategy = sub.add_mutually_exclusive_group()
        strategy.add_argument('--strategy', type=Path, help='профиль контроллеров')
        strategy.add_argument('--replay', type=Path, help='повторить выборы из сохранения')
        sub.add_argument('--allow-paid', action='store_true', help='разрешить платные запросы этого запуска')
        sub.add_argument('--fallback', choices=('rule', 'wait', 'pause', 'human', 'campaign'),
                         help='режим при недоступности')
        sub.add_argument('--review', action='append', default=[], metavar='ACTOR',
                         help='назначить пересмотр на следующий ход')
        sub.add_argument('--summary', action='store_true', help='вывести сводку вместо полного журнала')
        sub.add_argument('--events', type=Path, help='добавить будущие события и приказы из JSON')
        sub.add_argument('--progress', action='store_true', help='показывать прогресс на stderr')
        if command == 'run':
            sub.add_argument('--seed', type=int, help='переопределить RNG механики в новом сценарии')
        if command == 'resume':
            sub.add_argument('--retry-local', action='store_true', help='повторить записанный сбой local')
            sub.add_argument('--answer', type=Path, help='ручное решение для ожидающего актора')
    validator = commands.add_parser('validate', help='проверить сценарий без прогона')
    validator.add_argument('input', type=Path)
    inspector = commands.add_parser('inspect', help='просмотреть сохранение')
    inspector.add_argument('input', type=Path)
    inspector.add_argument('--actor', help='показать состояние и донесения стороны')
    inspector.add_argument('--journal', action='store_true', help='включить историю')
    summary = commands.add_parser('summary', help='сводка ведущего из сохранения')
    summary.add_argument('input', type=Path)
    context = commands.add_parser('context', help='экспорт снимка ожидающего актора')
    context.add_argument('input', type=Path)
    report = commands.add_parser('report', help='диагностика стратегического прогона')
    report.add_argument('input', type=Path)
    report.add_argument('--json', action='store_true', help='машиночитаемые результаты и ID решений')
    report.add_argument('--notes', type=Path, help='оценки ведущего по ID решений')
    args = parser.parse_args()
    try:
        data = read_json(args.input)
        if args.command == 'validate':
            simulation_model(data)
            print('Сценарий проверен')
            return 0
        if args.command == 'context':
            strategy = simulation_model.restore(data).strategy
            require(strategy.paused and strategy.waiting is not None, 'Нет ожидающего решения')
            actor, turn, digest, body = strategy.waiting
            template = decision_template(actor, turn, digest)
            print(json.dumps({'snapshot': digest, 'view': json.loads(body), 'template': template},
                             ensure_ascii=False, indent=2))
            return 0
        if args.command == 'report':
            sim = simulation_model.restore(data)
            result = strategy_report(sim, read_json(args.notes) if args.notes else {})
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else text_report(result))
            return 0
        if args.command == 'summary':
            print(json.dumps(simulation_model.restore(data).summary(), ensure_ascii=False, indent=2))
            return 0
        if args.command == 'inspect':
            simulation = simulation_model.restore(data)
            print(json.dumps(simulation.inspect(args.actor, args.journal), ensure_ascii=False, indent=2))
            return 0
        if args.command == 'resume':
            simulation = simulation_model.restore(data)
        else:
            if args.save:
                require(args.save.resolve() != args.input.resolve(), 'Укажите отдельный файл для сохранения')
            if args.seed is not None:
                require('seed' in data and integer(args.seed), 'У сценария должен быть seed, укажите целое >= 0')
                data['seed'] = args.seed
            simulation = simulation_model(data)
        if args.events:
            simulation.add_events(read_json(args.events))
        if args.allow_paid:
            require(args.strategy is not None and args.save is not None,
                    'Платный запуск требует --strategy и --save')
        if args.strategy:
            def notify(row):
                label = f"{row['actor']}, ход {row['turn']}"
                if 'upper_usd' in row:
                    print(f"{label} · резерв до USD {row['upper_usd']:.6f}", file=sys.stderr, flush=True)
                elif args.progress:
                    print(f"{label} · запрос local, вход {row['input_bytes']} байт", file=sys.stderr, flush=True)

            configure_strategy(simulation, read_json(args.strategy), args.allow_paid, notify)
            require(args.save is not None or not any(isinstance(agent, LocalAgent)
                        for agent in simulation.strategy.agents.values()), 'Запуск local требует --save')
        if args.replay:
            recorded = simulation_model.restore(read_json(args.replay)).strategy
            require(recorded.enabled, 'В сохранении отсутствуют стратегические решения')
            if simulation.contacts is not None and recorded.simulation.contacts is not None:
                simulation.contacts.legacy_through = recorded.simulation.contacts.legacy_through
            replay = ReplayAgent(recorded.records.values())
            actors = (simulation.strategy.actors if simulation.strategy.paused
                      else recorded.actors & simulation.council.resources.keys())
            simulation.strategy.configure(dict.fromkeys(actors, replay), recorded.fallback)
            if recorded.controls:
                simulation.strategy.replay_controls = (recorded.controls, replay, args.fallback)
            simulation.strategy.reviews = deepcopy(recorded.reviews)
            simulation.strategy.context_version = recorded.context_version
            simulation.strategy.context_v2_through = recorded.context_v2_through
        if args.command == 'resume' and args.retry_local:
            strategy = simulation.strategy
            require(args.save and args.strategy and not args.answer and strategy.waiting is not None,
                    '--retry-local требует паузу, профиль и --save')
            actor = strategy.waiting[0]
            require(isinstance(strategy.agents.get(actor), LocalAgent),
                    'Ожидающий актор должен использовать local')
            strategy.retry_local = True
        if args.command == 'resume' and args.answer:
            require(args.save is not None and args.replay is None,
                    'Ручной выбор требует --save и несовместим с replay')
            simulation.strategy.submit(read_json(args.answer))
        if args.fallback:
            require(simulation.strategy.enabled, 'Сначала включите стратегический режим')
            simulation.strategy.fallback = args.fallback

        played = len(simulation.journal)
        for actor in args.review:
            require(actor in simulation.strategy.actors, f'Неизвестный стратегический актор {actor}')
            scheduled = simulation.strategy.reviews.setdefault(actor, [])
            if simulation.turn + 1 not in scheduled:
                scheduled.append(simulation.turn + 1)
        turns = 3 if args.turns is None else args.turns
        if args.days is not None or args.until is not None:
            elapsed = played * simulation.days_per_turn + simulation.pending_days
            days = args.days if args.days is not None else (args.until - simulation.start).days + 1 - elapsed
            require(integer(days), 'Число дней должно быть неотрицательным, дата не может идти назад')
            turns, remainder = divmod(simulation.pending_days + days, simulation.days_per_turn)
            require(remainder == 0 or args.save is not None, 'Для остатка игровых дней требуется --save')
            simulation.pending_days = remainder
        require(integer(turns), 'Число ходов должно быть неотрицательным')
        if args.progress:
            print(f'Запланировано ходов {turns}, завершено в партии {played}, '
                  f'акторов {len(simulation.council.resources) if simulation.council is not None else 0}',
                  file=sys.stderr, flush=True)
        paused = False
        stopped = False

        def request_stop(signum, frame):
            nonlocal stopped
            stopped = True

        simulation.strategy.should_stop = lambda: stopped
        previous = signal.signal(signal.SIGINT, request_stop)
        try:
            for index in range(turns):
                if stopped:
                    break
                simulation.step()
                if args.progress:
                    print(f'Ход {simulation.turn} завершён · {index + 1}/{turns}', file=sys.stderr, flush=True)
        except Paused as error:
            paused = True
            remaining = turns - (len(simulation.journal) - played)
            print(f'{error}. Осталось ходов в запуске: {remaining}', file=sys.stderr)
        finally:
            signal.signal(signal.SIGINT, previous)
        if args.save:
            save_json(args.save, simulation.save())
        if args.summary or paused or stopped:
            print(json.dumps(simulation.summary(), ensure_ascii=False, indent=2))
            return 3 if paused else 130 if stopped else 0

    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError) as error:
        print(f'Ошибка исходных данных или сохранения. {error}', file=sys.stderr)
        return 2
    for entry in simulation.journal[played:]:
        print(f"Ход {entry['turn']} · {entry['start']} — {entry['end']}")
        for action in entry['entries']:
            line = [action['subject'], action['text'], formation_detail(action)]
            print('  ' + ' · '.join(part for part in line if part))
    return 0
