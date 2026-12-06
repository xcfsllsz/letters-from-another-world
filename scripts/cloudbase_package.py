import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ('app', 'public', 'next.config.ts', 'postcss.config.mjs', 'tsconfig.json', 'package.json', 'package-lock.json')
BACKEND = {'.py', '.sql', '.json', '.jpg', '.png', '.webp', '.txt'}


def included_files(target='cloudbase'):
    for path in (ROOT / 'backend').rglob('*'):
        relative = path.relative_to(ROOT / 'backend')
        if path.is_file() and path.suffix in BACKEND and not {'tests', '__pycache__'}.intersection(relative.parts):
            if all(not piece.startswith('.') for piece in relative.parts):
                yield path, path.relative_to(ROOT).as_posix()
    for entry in FRONTEND:
        path = ROOT / 'frontend' / entry
        candidates = [path] if path.is_file() else path.rglob('*')
        for file in candidates:
            if file.is_file() and all(not part.startswith('.') for part in file.relative_to(ROOT).parts):
                yield file, file.relative_to(ROOT).as_posix()
    yield ROOT / 'deploy' / 'install_zhihu_cli.py', 'deploy/install_zhihu_cli.py'
    if target == 'cloudbase':
        yield ROOT / 'deploy' / 'cloudbase_start.py', 'deploy/cloudbase_start.py'
        yield ROOT / 'deploy' / 'cloudbase.Dockerfile', 'Dockerfile'
    else:
        for name in ('compose.yaml', '.dockerignore', '.env.example', 'deploy/backend.Dockerfile',
                     'deploy/frontend.Dockerfile', 'deploy/letters.nginx.conf', 'docs/lighthouse.md'):
            yield ROOT / name, name


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('--target', choices=('cloudbase', 'lighthouse'), default='cloudbase')
    args = parser.parse_args()
    with ZipFile(args.output, 'x', compression=ZIP_DEFLATED) as archive:
        for path, name in sorted(included_files(args.target)):
            archive.write(path, name)
    print(args.output)
