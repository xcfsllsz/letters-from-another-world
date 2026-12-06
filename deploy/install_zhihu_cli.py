import hashlib
import io
import json
import platform
import tarfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import urlopen


HOST = 'developer-cdn.zhihu.com'
MANIFEST = f'https://{HOST}/zhihu-cli/releases/stable/manifest.json'
ARCH = {'x86_64': 'amd64', 'aarch64': 'arm64'}


def fetch(url, limit):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != HOST:
        raise ValueError('unrecognized Zhihu release host')
    with urlopen(url, timeout=30) as response:
        final = urlsplit(response.geturl())
        if final.scheme != 'https' or final.netloc != HOST:
            raise ValueError('release download redirected outside the official host')
        content = response.read(limit + 1)
    if len(content) > limit:
        raise ValueError('release exceeds the size limit')
    return content


def download(url, limit):
    for delay in (1, 3, 0):
        try:
            return fetch(url, limit)
        except HTTPError as error:
            if not delay or error.code not in {429, 500, 502, 503, 504}:
                raise
        except (URLError, OSError):
            if not delay:
                raise
        time.sleep(delay)


manifest = json.loads(download(MANIFEST, 1_000_000))
artifact = manifest['cli']['artifacts']['linux-' + ARCH[platform.machine()]]
archive = download(artifact['url'], 16_000_000)
if len(archive) != artifact['size'] or hashlib.sha256(archive).hexdigest() != artifact['sha256']:
    raise ValueError('Zhihu release failed integrity verification')
with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as package:
    members = [member for member in package.getmembers() if member.isfile() and Path(member.name).name == 'zhihu-cli']
    if len(members) != 1 or members[0].size > 32_000_000:
        raise ValueError('Zhihu CLI binary is absent or invalid')
    executable = Path('/usr/local/bin/zhihu-cli')
    with package.extractfile(members[0]) as source:
        executable.write_bytes(source.read())
    executable.chmod(0o755)
