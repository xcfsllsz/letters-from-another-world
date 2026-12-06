import asyncio
import json
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def zhihu_source_url(value):
    if not isinstance(value, str) or len(value) > 800:
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ''
    except ValueError:
        return None
    if url.scheme != 'https' or not (host == 'zhihu.com' or host.endswith('.zhihu.com')) or url.username:
        return None
    query = [(key, item) for key, item in parse_qsl(url.query, keep_blank_values=True) if not key.startswith('utm_')]
    return urlunsplit(url._replace(query=urlencode(query)))


class ZhihuData:
    def __init__(self):
        cli = os.getenv('ZHIHU_CLI_PATH') or shutil.which('zhihu-cli')
        if not cli and os.getenv('LOCALAPPDATA'):
            local = Path(os.environ['LOCALAPPDATA']) / 'ZhihuCLI' / 'current' / 'zhihu-cli.exe'
            cli = str(local) if local.is_file() else None
        self.cli = cli
        self.enabled = bool(cli and os.getenv('ZHIHU_ACCESS_SECRET'))
        self.max_daily = max(0, int(os.getenv('ZHIHU_MAX_CALLS_PER_DAY', '60')))
        self.daily = ('', 0)
        self.hot_cache = (0.0, None)
        self.hot_lock = asyncio.Lock()

    async def call(self, *args):
        if not self.enabled:
            return None
        today = datetime.now(UTC).date().isoformat()
        count = self.daily[1] if self.daily[0] == today else 0
        if count >= self.max_daily:
            return None
        self.daily = (today, count + 1)
        try:
            result = await asyncio.to_thread(
                subprocess.run, [self.cli, *args, '--timeout', '8s'],
                capture_output=True, timeout=10, check=False,
            )
            if result.returncode or len(result.stdout) > 1_000_000:
                return None
            payload = json.loads(result.stdout)
            if isinstance(payload, dict) and payload.get('Code', 0) == 0 and not payload.get('error'):
                return payload
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
        return None

    async def creation_context(self, keyword):
        result, answer = await asyncio.gather(
            self.call('search', 'zhihu', '--query', keyword, '--count', '3'),
            self.call('answer', '--query', f'围绕这个关键词提炼可引用的背景观点。只给简短摘要：{keyword}'),
        )
        items = (result or {}).get('Data', {}).get('Items', [])
        fragments = []
        sources = []
        for item in items[:3]:
            title = str(item.get('Title') or '')[:160]
            url = zhihu_source_url(item.get('Url'))
            excerpt = str(item.get('ContentText') or item.get('Summary') or '')[:450]
            if title or excerpt:
                fragments.append(f'{title}\n{excerpt}')
            if title and url and not any(link['url'] == url for link in sources):
                sources.append({'title': title, 'url': url})
        choices = (answer or {}).get('choices', [])
        summary = choices[0].get('message', {}).get('content') if choices else None
        if isinstance(summary, str) and summary.strip():
            fragments.append(summary[:1600])
        return '\n\n'.join(fragments), sources

    async def hot_story(self):
        if not self.enabled:
            return None
        async with self.hot_lock:
            now = time.monotonic()
            if self.hot_cache[0] > now:
                return self.hot_cache[1]
            payload = await self.call('hot', '--limit', '1')
            items = (payload or {}).get('Data', {}).get('Items', [])
            story = None
            if items:
                item = items[0]
                title = str(item.get('Title') or item.get('title') or '')[:140]
                url = zhihu_source_url(item.get('Url') or item.get('url'))
                if title and url:
                    story = (title, url)
            self.hot_cache = (now + (900 if story else 90), story)
            return story
