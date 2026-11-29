#!/usr/bin/env python3
"""Static checks for the addons and simulators, run by CI and before a PR.

Checks that every Python file compiles, every XML file is well formed, and
every addon manifest is a valid literal with the same version and license.
Needs only the Python standard library. Exits non-zero on the first report.
"""
import ast
import sys
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {'.git', 'node_modules', '__pycache__'}
LICENSE = 'LGPL-3'


def tracked_files(suffix):
    for path in sorted(ROOT.rglob(f'*{suffix}')):
        if not SKIP_DIRS.intersection(path.relative_to(ROOT).parts):
            yield path


def main():
    errors = []

    for path in tracked_files('.py'):
        try:
            compile(path.read_text(encoding='utf-8'), str(path), 'exec')
        except SyntaxError as e:
            errors.append(f'{path.relative_to(ROOT)}:{e.lineno}: {e.msg}')

    for path in tracked_files('.xml'):
        try:
            ElementTree.parse(path)
        except ElementTree.ParseError as e:
            errors.append(f'{path.relative_to(ROOT)}: {e}')

    versions = {}
    for path in sorted((ROOT / 'addons').glob('*/__manifest__.py')):
        name = path.parent.name
        try:
            manifest = ast.literal_eval(path.read_text(encoding='utf-8'))
        except (ValueError, SyntaxError) as e:
            errors.append(f'{name}: manifest is not a literal: {e}')
            continue
        versions[name] = manifest.get('version')
        if manifest.get('license') != LICENSE:
            errors.append(f"{name}: license is {manifest.get('license')!r}, expected {LICENSE!r}")
    if len(set(versions.values())) > 1:
        errors.append(f'addon versions differ: {versions}')

    for error in errors:
        print(error)
    print(f'{len(errors)} problem(s), {len(versions)} addon(s) checked')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
