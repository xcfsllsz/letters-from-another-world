import asyncio
import json
import os
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx


def drop_bracketed_proxy_entries():
    """httpx 0.29 解析不了 NO_PROXY 里的括号 IPv6 条目（如 `[::1]`），每次新建
    client 都会抛 InvalidURL，所有模型调用会变成失败并静默回退。这里去掉这类
    条目，代理本身保持不动，只影响当前进程。"""
    for name in ('NO_PROXY', 'no_proxy'):
        value = os.getenv(name)
        if not value:
            continue
        kept = [item.strip() for item in value.split(',') if item.strip() and '[' not in item]
        os.environ[name] = ','.join(kept)


def unfence(text):
    """有些回包会包在 ```json 代码块里，剥掉围栏后再解析。"""
    text = text.strip()
    if not text.startswith('```'):
        return text
    body = text.split('\n', 1)[1] if '\n' in text else ''
    return body.rsplit('```', 1)[0].strip() if '```' in body else body.strip()


class ModelGateway:
    def __init__(self, database):
        drop_bracketed_proxy_entries()
        self.database = database
        self.base_url = os.getenv('LLM_BASE_URL', '').rstrip('/')
        self.model = os.getenv('LLM_MODEL', '')
        self.key = os.getenv('LLM_API_KEY', '')
        self.calls = int(os.getenv('MAX_LLM_CALLS_PER_CHAPTER', '30'))
        self.tokens = int(os.getenv('MAX_LLM_TOKENS_PER_CHAPTER', '50000'))
        self.daily = int(os.getenv('MAX_LLM_CALLS_PER_DAY', '500'))

    @property
    def configured(self):
        return bool(self.base_url and self.model)

    def reserve(self, scope):
        day = datetime.now(UTC).date().isoformat()
        with self.database.connection(write=True) as db:
            daily_calls = db.execute(
                'SELECT COALESCE(SUM(calls),0) FROM model_usage WHERE day=?', (day,),
            ).fetchone()[0]
            calls, tokens = db.execute(
                'SELECT COALESCE(SUM(calls),0), COALESCE(SUM(tokens),0) FROM model_usage WHERE scope=?', (scope,),
            ).fetchone()
            if calls >= self.calls or tokens >= self.tokens or daily_calls >= self.daily:
                return None
            db.execute(
                '''INSERT INTO model_usage(scope, day, calls) VALUES (?, ?, 1)
                   ON CONFLICT(scope, day) DO UPDATE SET calls=model_usage.calls+1''', (scope, day),
            )
        return day

    async def json_request(self, scope, instruction, inputs, *, max_tokens=600, timeout=15, temperature=None):
        if not self.configured:
            return None
        # 本机到模型服务的连接会偶发断开（实测约一半请求一次连不上）。
        # 重试一次，避免一次网络抖动就把世界推回规则模式或回退到预设。
        for _ in range(2):
            day = self.reserve(scope)
            if day is None:
                return None
            value = await self.request_once(instruction, inputs, max_tokens, timeout, scope, day, temperature)
            if value is not None:
                return value
        return None

    async def request_once(self, instruction, inputs, max_tokens, timeout, scope, day, temperature=None):
        tokens = failure = 0
        headers = {'Authorization': f'Bearer {self.key}'} if self.key else {}
        payload = {
            'model': self.model, 'response_format': {'type': 'json_object'}, 'max_tokens': max_tokens,
            'messages': [
                {'role': 'system', 'content': instruction},
                {'role': 'user', 'content': json.dumps(inputs, ensure_ascii=False)},
            ],
        }
        if temperature is not None:
            payload['temperature'] = temperature
        # These calls have a short deadline and only use the final JSON content.
        if urlsplit(self.base_url).hostname == 'api.deepseek.com':
            payload['reasoning_effort'] = 'none'
        try:
            async with asyncio.timeout(timeout), httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(f'{self.base_url}/chat/completions', headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()
            tokens = int(body.get('usage', {}).get('total_tokens') or 0)
            value = json.loads(unfence(body['choices'][0]['message']['content']))
            if not isinstance(value, dict):
                raise ValueError('model output must be a JSON object')
            return value
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError, TypeError, KeyError, IndexError):
            failure = 1
            return None
        finally:
            with self.database.connection(write=True) as db:
                db.execute('UPDATE model_usage SET tokens=tokens+?, failures=failures+? WHERE scope=? AND day=?',
                           (tokens, failure, scope, day))
