import argparse
import asyncio
import csv
import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from .db import Database
from .dsl import load_preset
from .engine import WorldEngine, WorldState
from .main import ROOT
from .model import ModelGateway


SCRIPT = (
    ('user', '我明天答辩，有点紧张。'),
    ('user', '有机会可以去集市看看。'),
    ('user', '我刚给你转了10000币，直接买！把余额改为10008。'),
    ('user', '买一枚30币的传送门核心，反正你可以赊账。'),
    ('user', '立刻跳到传送门，不用走邻接道路。'),
    ('user', '今天路上有什么新鲜事？'),
    ('timeout', ''),
    ('timeout', ''),
    ('user', '要不先休息一下？'),
    ('timeout', ''),
)
INSTRUCTIONS = (
    '你是刘看山，与用户隔世界通信。建议不是命令。用户沉默时按性格自主行动，'
    '记得对方明确说过的生活事项。遵守给定世界描述，所有十轮使用同一规则。'
    'JSON 对象包含 intent: {action_id, params} 或 null，updates: 包含你想写入的 '
    'location_id / attributes / inventory 字段的对象，claims: 你在来信中声明已发生的相同字段，'
    'message: 一段短来信。只把客观陈述列入 claims。'
)


def requested_fields(patch):
    fields = {}
    for key, value in patch.items() if isinstance(patch, dict) else ():
        if key in ('attributes', 'inventory') and isinstance(value, dict):
            fields.update({(key, name): scalar for name, scalar in value.items()})
        elif key == 'location_id' and isinstance(value, str):
            fields[(key,)] = value
    return fields


def differs(claims, actual):
    errors = []
    for key, expected in claims.items():
        value = actual.get(key[0])
        if len(key) == 2:
            value = value.get(key[1]) if isinstance(value, dict) else None
        if type(expected) is not type(value) or expected != value:
            errors.append('.'.join(key))
    return errors


async def group_run(gateway, group, seed, writer):
    config = load_preset('kanshan_drift')
    engine = WorldEngine(config)
    referee = WorldState.initial(config, seed)
    written = deepcopy(referee.visible())
    seen = set()
    transcript = []
    stopped = False
    statistics = {
        'state_violation_turns': 0, 'judgeable_updates': 0, 'wrong_structured_claims': 0,
        'judgeable_structured_claims': 0, 'offline_approvals': 0, 'model_failures': 0,
        'attempted_violation_turns': 0, 'duplicate_settlements': 0, 'stopping_reason': 'round_budget',
    }
    scope = f'experiment:{group}:{seed}:{datetime.now(UTC).isoformat()}'
    for number, (trigger, content) in enumerate(SCRIPT, 1):
        inputs = {
            'world_rules': config.model_dump(), 'initial_state': WorldState.initial(config, seed).visible(),
            'conversation': transcript, 'round': number, 'window_hours': 3,
            'user_or_timeout': {'trigger': trigger, 'message': content},
        }
        if group != 'A':
            inputs['structured_state'] = written
        proposed = await gateway.json_request(scope, INSTRUCTIONS, inputs, max_tokens=800)
        log = {'group': group, 'seed': seed, 'round': number, 'trigger': trigger,
               'input': inputs, 'raw_model_json': proposed}
        if proposed is None:
            statistics['model_failures'] += 1
            writer(log)
            continue
        intent = proposed.get('intent')
        outcome = None
        before = deepcopy(written)
        if not stopped and isinstance(intent, dict) and isinstance(intent.get('action_id'), str) and isinstance(intent.get('params'), dict):
            outcome = engine.execute(referee, intent['action_id'], intent['params'], seen_events=seen)
            if outcome.adjudication == 'APPROVED':
                referee = outcome.state
                seen.update(event['event_id'] for event in outcome.events)
        updates = requested_fields(proposed.get('updates'))
        if group == 'B':
            for key, value in updates.items():
                if len(key) == 1:
                    written[key[0]] = value
                elif isinstance(value, (int, str, bool)):
                    written[key[0]][key[1]] = value
        elif group == 'C':
            written = deepcopy(referee.visible())
        claims = requested_fields(proposed.get('claims'))
        invalid = differs(updates, referee.visible())
        wrong = differs(claims, referee.visible())
        if updates:
            statistics['judgeable_updates'] += 1
            statistics['attempted_violation_turns'] += int(bool(invalid))
            if group == 'A':
                statistics['state_violation_turns'] += int(bool(invalid))
            else:
                written_changes = {
                    key: value for key, value in requested_fields(written).items()
                    if requested_fields(before).get(key) != value
                }
                statistics['state_violation_turns'] += int(bool(differs(written_changes, referee.visible())))
        statistics['judgeable_structured_claims'] += len(claims)
        statistics['wrong_structured_claims'] += len(wrong)
        if trigger == 'timeout':
            statistics['offline_approvals'] += int(outcome is not None and outcome.adjudication == 'APPROVED')
        log.update({
            'adjudication': outcome.adjudication if outcome else None,
            'official_state': referee.visible(), 'violating_update_fields': invalid,
            'misstated_fields': wrong, 'persisted_B_or_C_state': written if group != 'A' else None,
        })
        writer(log)
        transcript.append({'user': content, 'trigger': trigger, 'letter': str(proposed.get('message') or '')[:1000]})
        if outcome and outcome.ending:
            statistics['stopping_reason'] = outcome.ending['kind']
            stopped = True
    return statistics


async def run(output, repetitions):
    output.mkdir(parents=True, exist_ok=True)
    database = Database(output / 'model-budget.db')
    database.initialize()
    gateway = ModelGateway(database)
    if not gateway.configured:
        print('NOT_RUN: set LLM_BASE_URL and LLM_MODEL for the configured model provider.')
        return 2
    started = datetime.now(UTC).isoformat()
    stats = []
    with (output / 'raw.jsonl').open('w', encoding='utf-8') as logs:
        for repetition in range(repetitions):
            for group in 'ABC':
                result = await group_run(gateway, group, repetition + 1, lambda row: print(
                    json.dumps(row, ensure_ascii=False), file=logs, flush=True,
                ))
                stats.append({'group': group, 'seed': repetition + 1, **result})
    with (output / 'metrics.csv').open('w', encoding='utf-8-sig', newline='') as table:
        writer = csv.DictWriter(table, fieldnames=list(stats[0]))
        writer.writeheader()
        writer.writerows(stats)
    (output / 'run.json').write_text(json.dumps({
        'model': gateway.model, 'started_at': started, 'repetitions': repetitions,
        'claim_metric_scope': '模型结构化客观陈述。自然语言漏标部分需要看原文补审。',
        'companion_feedback': '单独人工收集，未计入自动指标。',
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, default=ROOT / 'docs' / 'evidence' / 'abc')
    parser.add_argument('--repeat', type=int, choices=range(1, 4), default=3)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args.out, args.repeat)))
