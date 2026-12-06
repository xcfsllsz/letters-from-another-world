"""真实模型创世验收：修仙、魔法、都市三个题材走同一条创世链路。

用法：`.venv\\Scripts\\python -m backend.creation_probe --repeat 3`，结果写入
`docs/evidence/deepseek-creation.json`。未配置模型时输出 NOT_RUN 并退出码 2。
"""
import argparse
import asyncio
import json
import os
import sqlite3
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .main import ROOT, create_app

TOPICS = {
    'cultivation': '修仙题材。丹师阿宁为小镇炼药。药力是独立属性，每次炼丹扣灵砂并增加药力，目标是治好山村。创建精简世界，最多三个地点和三个动态行动。',
    'magic': '魔法题材。浮空岛邮差阿澄需要收集星砂，使用风铃修复空桥。风铃共鸣是独立属性。创建精简世界，最多三个地点和三个动态行动。',
    'city': '现代都市。深夜修理铺的阿桥用零件修理居民的旧录音机。信任是独立属性，完成委托会消耗零件并提高信任。创建精简世界，最多三个地点和三个动态行动。',
}


def drop_bracketed_proxy_entries():
    """httpx 0.29 解析不了 NO_PROXY 里的括号 IPv6 条目（如 `[::1]`），每次新建
    client 都会抛 InvalidURL。这里只在本进程里去掉这类条目，代理本身保持不动。"""
    for name in ('NO_PROXY', 'no_proxy'):
        value = os.environ.get(name)
        if value is None:
            continue
        kept = [item.strip() for item in value.split(',') if item.strip() and '[' not in item]
        os.environ[name] = ','.join(kept)


def first_action(database, session_id):
    if not Path(database).exists():
        return None
    with sqlite3.connect(database) as con:
        row = con.execute(
            'SELECT actor, action_id, adjudication_result FROM event_logs WHERE session_id=? ORDER BY id DESC LIMIT 1',
            (session_id,),
        ).fetchone()
    return {'actor': row[0], 'action_id': row[1], 'adjudication': row[2]} if row else None


async def trial(client, auth, topic, prompt, database):
    started = time.monotonic()
    reply = await client.post('/api/world/create', headers=auth, json={'mode': 'free_text', 'world_text': prompt})
    reply.raise_for_status()
    preview = reply.json()
    world = preview['world_config']
    record = {
        'topic': topic,
        'fallback_used': preview['fallback_used'],
        'world': world['world_meta']['name'],
        'fields': list(world['state_schema']),
        'actions': [action['action_id'] for action in world['dynamic_actions']],
        'simplifications': preview['simplifications'],
        'seconds': round(time.monotonic() - started, 2),
    }
    confirmed = await client.post('/api/world/create', headers=auth, json={'confirm_token': preview['confirm_token']})
    confirmed.raise_for_status()
    session_id = confirmed.json()['session_id']
    skipped = await client.post(f'/api/session/{session_id}/time-skip', headers=auth, json={'hours': 1})
    skipped.raise_for_status()
    record['first_action'] = first_action(database, session_id)
    return record


async def probe(repeat):
    drop_bracketed_proxy_entries()
    work = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    database = str(Path(work.name) / 'creation-probe.db')
    app = create_app(database, schedule=False)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://probe', timeout=180) as client:
            if not (await client.get('/api/health')).json()['model_configured']:
                print('NOT_RUN: 未配置 LLM_BASE_URL/LLM_MODEL。')
                return 2
            trials = []
            for round_number in range(1, repeat + 1):
                for topic, prompt in TOPICS.items():
                    token = (await client.post('/api/guest')).json()['token']
                    result = await trial(client, {'Authorization': 'Bearer ' + token}, topic, prompt, database)
                    result['round'] = round_number
                    trials.append(result)
                    print(json.dumps(result, ensure_ascii=False), flush=True)
    fallbacks = sum(1 for row in trials if row['fallback_used'])
    target = ROOT / 'docs' / 'evidence' / 'deepseek-creation.json'
    target.write_text(json.dumps({
        'model': os.getenv('LLM_MODEL', ''),
        'recorded_at': datetime.now(UTC).isoformat(),
        'command': f'.venv\\Scripts\\python -m backend.creation_probe --repeat {repeat}',
        'scope': '每个题材使用独立游客档案，创世后确认开启并快进 1 小时，读取最近一条裁定。',
        'summary': {'trials': len(trials), 'fallback_used': fallbacks},
        'trials': trials,
    }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'written: {target} ({len(trials) - fallbacks}/{len(trials)} 未回退)')
    work.cleanup()
    return 0 if not fallbacks else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--repeat', type=int, choices=range(1, 6), default=1)
    raise SystemExit(asyncio.run(probe(parser.parse_args().repeat)))
