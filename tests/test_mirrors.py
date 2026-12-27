"""Byte-equality checks for every in-repo mirror copy (S2).

Canonical sources live at the repo root (scripts/, SKILL.md, references/,
assets/template-v2/, LICENSE) and are mirrored into the self-contained DSH
plugin and skills/project-relay/. tests/test_dsh_plugin.mjs checks a subset
for Node-based CI; this suite covers the complete map (install.sh,
assets/template-v2/, skills/project-relay/SKILL.md included) in unittest too.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))

import sync_mirrors  # noqa: E402


class TestMirrors(unittest.TestCase):
    def test_mirror_map_covers_expected_groups(self):
        pairs = sync_mirrors.mirror_pairs(ROOT)
        sources = {s for s, _ in pairs}
        self.assertIn('SKILL.md', sources)
        self.assertIn('scripts/install.sh', sources)
        self.assertIn('LICENSE', sources)
        for rel in ('references/v2-foundation.md', 'assets/template-v2/state.md',
                    'scripts/relay_sync.py'):
            self.assertIn(rel, sources)
        # At least: 6 py + install.sh + 1 SKILL + LICENSE + >=8 refs + 11 templates
        self.assertGreaterEqual(len(pairs), 28)

    def test_skills_skill_md_mirrors_root(self):
        mirrors = dict(sync_mirrors.mirror_pairs(ROOT))
        self.assertIn('skills/project-relay/SKILL.md',
                      mirrors['SKILL.md'])

    def test_all_repo_mirrors_match_canonical_bytes(self):
        drift = sync_mirrors.find_drift(ROOT)
        detail = '\n'.join(
            f'  {m} != {s} ({why})' for s, m, why in drift)
        self.assertEqual([], drift,
                         '镜像副本与源文件不一致（可运行 python scripts/sync_mirrors.py 修复）：\n'
                         + detail)

    def test_sync_and_check_roundtrip_in_temp_repo(self):
        import tempfile
        with tempfile.TemporaryDirectory(prefix='relay-mirror-test-') as tmp:
            root = Path(tmp)
            # Build a tiny mirror map by copying the real root files for one pair.
            (root / 'scripts').mkdir()
            src = ROOT / 'scripts' / 'relay.py'
            # Test sync_mirrors helpers on a patched map via monkey-style attribute swap
            orig_pairs = sync_mirrors.mirror_pairs
            try:
                sync_mirrors.mirror_pairs = lambda r=root: [
                    ('scripts/relay.py', ['scripts/relay_copy.py'])]
                (root / 'scripts' / 'relay.py').write_bytes(b'hello\n')
                written = sync_mirrors.sync_mirrors(root)
                self.assertEqual(['scripts/relay_copy.py'], written)
                self.assertEqual([], sync_mirrors.find_drift(root))
                # Drift is detected, then repaired
                (root / 'scripts' / 'relay_copy.py').write_bytes(b'changed\n')
                self.assertEqual(1, len(sync_mirrors.find_drift(root)))
                sync_mirrors.sync_mirrors(root)
                self.assertEqual([], sync_mirrors.find_drift(root))
            finally:
                sync_mirrors.mirror_pairs = orig_pairs


if __name__ == '__main__':
    unittest.main()
