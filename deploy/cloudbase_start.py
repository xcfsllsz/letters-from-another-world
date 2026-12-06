import os
import signal
import subprocess
import sys
import time


def main():
    missing = [key for key in ('DATABASE_URL', 'SESSION_SIGNING_SECRET') if not os.getenv(key)]
    if missing:
        raise SystemExit('Missing CloudBase service variables: ' + ', '.join(missing))
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    children = []
    try:
        children.append(subprocess.Popen([
            sys.executable, '-m', 'uvicorn', 'backend.main:app',
            '--host', '127.0.0.1', '--port', '8000', '--workers', '1',
        ]))
        children.append(subprocess.Popen(
            ['node', 'server.js'], cwd='/app/web',
            env={
                'PATH': os.environ['PATH'], 'NODE_ENV': 'production',
                'NEXT_TELEMETRY_DISABLED': '1', 'HOSTNAME': '0.0.0.0', 'PORT': os.getenv('PORT', '8080'),
            },
        ))
        while not stopping:
            if any(child.poll() is not None for child in children):
                return 1
            time.sleep(0.25)
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
