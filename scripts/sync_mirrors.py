#!/usr/bin/env python3
"""Maintainer tool: sync and verify in-repo mirror copies (not shipped in skill).

project-relay ships a self-contained DSH hook plugin under
dsh-plugin/project-relay-hooks/ and a skill index under skills/project-relay/.
Those directories carry byte-identical copies of canonical files from the
repo root. This script is the single source of truth for that mirror map:

  python scripts/sync_mirrors.py          # copy canonical -> mirrors
  python scripts/sync_mirrors.py --check  # verify only (exit 1 on drift)

Canonical sources are only ever read. Files with LF in canonical are written
with the exact canonical bytes so Python's byte-equality tests stay green on
both LF and CRLF checkouts.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'dsh-plugin' / 'project-relay-hooks'


def mirror_pairs(root=ROOT):
    """Return [(canonical_relpath, [mirror_relpaths...]), ...] as posix strings."""
    root = Path(root)
    plugin_rel = 'dsh-plugin/project-relay-hooks'
    py_scripts = sorted(
        p.relative_to(root / 'scripts').as_posix()
        for p in (root / 'scripts').glob('relay*.py'))
    refs = sorted(
        p.relative_to(root / 'references').as_posix()
        for p in (root / 'references').glob('*.md'))
    templates = sorted(
        p.relative_to(root / 'assets').as_posix()
        for p in (root / 'assets' / 'template-v2').glob('*.md'))

    pairs = []
    for rel in py_scripts:
        pairs.append(('scripts/' + rel, [f'{plugin_rel}/scripts/{rel}']))
    pairs.append(('scripts/install.sh', [f'{plugin_rel}/scripts/install.sh']))
    pairs.append(('SKILL.md', ['skills/project-relay/SKILL.md',
                               f'{plugin_rel}/SKILL.md']))
    pairs.append(('LICENSE', [f'{plugin_rel}/LICENSE']))
    for rel in refs:
        pairs.append(('references/' + rel, [f'{plugin_rel}/references/{rel}']))
    for rel in templates:
        pairs.append(('assets/' + rel, [f'{plugin_rel}/assets/{rel}']))
    return pairs


def find_drift(root=ROOT):
    """Return list of (source_rel, mirror_rel, reason) drift records."""
    root = Path(root)
    drift = []
    for source_rel, mirror_rels in mirror_pairs(root):
        source = root / source_rel
        if not source.is_file():
            drift.append((source_rel, '-', 'canonical source missing'))
            continue
        expected = source.read_bytes()
        for mirror_rel in mirror_rels:
            target = root / mirror_rel
            if not target.is_file():
                drift.append((source_rel, mirror_rel, 'mirror missing'))
            elif target.read_bytes() != expected:
                drift.append((source_rel, mirror_rel, 'bytes differ'))
    return drift


def sync_mirrors(root=ROOT):
    """Copy canonical bytes to every mirror; return list of written mirror rels."""
    root = Path(root)
    written = []
    for source_rel, mirror_rels in mirror_pairs(root):
        data = (root / source_rel).read_bytes()
        for mirror_rel in mirror_rels:
            target = root / mirror_rel
            if not target.is_file() or target.read_bytes() != data:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                written.append(mirror_rel)
    return written


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true',
                        help='只检查不写入；发现漂移返回退出码 1')
    args = parser.parse_args(argv)
    if args.check:
        drift = find_drift(ROOT)
        for source_rel, mirror_rel, reason in drift:
            print(f'DRIFT: {mirror_rel} != {source_rel} ({reason})')
        if drift:
            print(f'共 {len(drift)} 处镜像漂移；运行 python scripts/sync_mirrors.py 修复')
            return 1
        total = sum(len(m) for _, m in mirror_pairs(ROOT))
        print(f'镜像一致：{total} 个镜像文件与规范源逐字节相同')
        return 0

    written = sync_mirrors(ROOT)
    for rel in written:
        print('已同步: ' + rel)
    print(f'完成：更新 {len(written)} 个镜像文件')
    return 0


if __name__ == '__main__':
    sys.exit(main())
