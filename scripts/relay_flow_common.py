#!/usr/bin/env python3
"""Shared constants, config validation, redaction, token estimate and stats/fork loaders (S7 split)."""
from pathlib import Path
import re
import sys
import importlib.util
_HERE = Path(__file__).resolve().parent
_relay_mod = sys.modules.get('relay')
if _relay_mod is None:
    _spec = importlib.util.spec_from_file_location('relay', _HERE / 'relay.py')
    _relay_mod = importlib.util.module_from_spec(_spec)
    sys.modules['relay'] = _relay_mod
    _spec.loader.exec_module(_relay_mod)
relay = _relay_mod
read_json = relay.read_json
require = relay.require



def _changed_code(before, after):
    """Changed paths between two fingerprint code maps (was relayctl.changed)."""
    return sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))


BODY_DELIM = '\n---relay-body---\n'


SEMANTIC_PLACEHOLDER = '<!-- relay:semantic pending -->'


def _fork_module():
    """Lazy relay_fork load via relay.load_sibling (single sys.modules copy).

    Never breaks flow import, and fork logic is loaded on write paths
    (summarize) and read-only rendering (resume), never as part of an
    archive write itself."""
    return relay.load_sibling('relay_fork')


def _stats_module():
    """Lazy relay_stats load via relay.load_sibling (single sys.modules copy).

    Same discipline as _fork_module: a stats bug must never break flow
    import, and every stats write is additionally guarded so it can never
    fail the capture/summarize/resume operation it measures."""
    return relay.load_sibling('relay_stats')


def _record_stats_safe(fn, *args, **kwargs):
    """Best-effort stats write: measurement must never break the
    operation being measured."""
    try:
        return fn(*args, **kwargs)
    except Exception:
        return None


def _read_archive_bytes(archive, name):
    """Single re-read point for the summarize write guard (plan 3.3
    item 5): tests patch this one function to simulate a concurrent
    writer between the start read and the pre-write re-read."""
    path = archive / name
    return path.read_bytes() if path.exists() else b''


STATE_BEGIN = '<!-- relay:state-begin -->'


STATE_END = '<!-- relay:state-end -->'


ENFORCE_MAX = 3


ENFORCE_SESSION_CAP = 5


DEFAULT_CONFIG = {
    'pending_cap': 200,
    'raw_cap_mb': 50,
    'queue_timeout_seconds': 3600,
    'threshold_files': 10,
    'threshold_lines': 800,
    'time_days': 7,
    'inject_budget_tokens': 2000,
    # Session-end/milestone cards are deliberately short and bounded.
    'session_card_char_cap': 3000,
    # Batch 3.4: tuning knobs. None means uncapped (current behavior).
    # The monthly cap is a starting calibration point, alert-only by design;
    # projects can raise/lower it or set null to disable the alert.
    'precompress_sample_cap': None,
    'monthly_llm_token_cap': 200000,
    'smoke_command': None,
    'exclude_globs': [],
    'chain_compress_threshold': 200,
    'chain_compress_keep': 10,
    # Volume 3, 3.6.5: incremental fingerprint cache + cost guard.
    'fingerprint_excludes': [],
    'fingerprint_threshold_s': 30.0,
    # Volume 3, 3.6.6: archive coverage scope; None = whole repo.
    'scope': None,
}


ARCHIVE_BUDGETS = {
    'memory.md': (100, 8000),
    'goal.md': (300, 15000),
    'backlog.md': (800, 30000),
    'decisions.md': (800, 30000),
    'lessons.md': (800, 30000),
}


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_config(cfg, path):
    """Reject wrong types early; a string where a number belongs used to
    fail much later inside a comparison/division with a bare TypeError."""
    def bad(key, expected):
        raise relay.RelayError('项目配置项 %s 应为%s（%s）' % (key, expected, path))

    for key in ('pending_cap', 'raw_cap_mb', 'queue_timeout_seconds',
                'threshold_files', 'threshold_lines', 'time_days',
                'inject_budget_tokens', 'session_card_char_cap',
                'chain_compress_threshold', 'chain_compress_keep'):
        if not _is_int(cfg.get(key)) or cfg[key] < 0:
            bad(key, '非负整数')
    for key in ('precompress_sample_cap', 'monthly_llm_token_cap'):
        value = cfg.get(key)
        if value is not None and (not _is_int(value) or value < 0):
            bad(key, 'null 或非负整数')
    if not isinstance(cfg.get('fingerprint_threshold_s'), (int, float)) \
            or isinstance(cfg.get('fingerprint_threshold_s'), bool) \
            or cfg['fingerprint_threshold_s'] < 0:
        bad('fingerprint_threshold_s', '非负数字')
    for key in ('exclude_globs', 'fingerprint_excludes'):
        value = cfg.get(key)
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            bad(key, '字符串列表')
    smoke = cfg.get('smoke_command')
    if smoke is not None and not isinstance(smoke, str):
        bad('smoke_command', 'null 或字符串')
    scope = cfg.get('scope')
    if scope is not None and not isinstance(scope, str):
        bad('scope', 'null 或字符串')


def load_config(store_dir):
    """Project config: defaults merged over state/config.json (plan 1.7/1.11)."""
    cfg = dict(DEFAULT_CONFIG)
    path = store_dir / 'state' / 'config.json'
    if path.exists():
        try:
            value = read_json(path)
        except ValueError as exc:
            raise relay.RelayError('项目配置不是有效 JSON：%s（%s）' % (path, exc))
        require(isinstance(value, dict), '项目配置格式错误：' + str(path))
        cfg.update(value)
    _validate_config(cfg, path)
    return cfg


REDACT_PATTERNS = [
    ('aws_access', re.compile(r'AKIA[0-9A-Z]{16}')),
    ('github_token', re.compile(r'(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}')),
    ('gitlab_token', re.compile(r'glpat-[A-Za-z0-9_\-]{15,}')),
    ('jwt', re.compile(r'eyJ[A-Za-z0-9_\-]+\.eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+')),
    ('private_key', re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----', re.DOTALL)),
    ('db_conn', re.compile(r'(?:postgres|postgresql|mysql|mongodb(?:\+srv)?|redis)://[^\s:@/]+:[^\s@/]+@[^\s]+')),
    # P0 (2026-10-29): the old boundaries (?<!\d)/(?!\d) let a digit run
    # inside a longer alphanumeric token match -- a 64-hex file hash with
    # a hex letter on either side lost 11 digits to this pattern, which
    # then broke entry fingerprint verification on import. A real phone
    # number in prose is delimited by whitespace, punctuation, or CJK
    # text (all non-ASCII-alphanumeric), so requiring non-alphanumeric
    # neighbours keeps real numbers redacted while leaving hex hashes
    # and other long tokens untouched. A number glued to ASCII letters
    # (e.g. user13812345678) is deliberately NOT matched: it reads as
    # part of an identifier, not a standalone number.
    ('mobile_cn', re.compile(r'(?<![0-9A-Za-z])1[3-9]\d{9}(?![0-9A-Za-z])')),
    ('id_cn', re.compile(r'(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)')),
    ('slack_token', re.compile(r'xox[baprs]-[A-Za-z0-9\-]{10,}')),
    ('openai_key', re.compile(r'sk-(?:proj-)?[A-Za-z0-9_\-]{20,}')),
    ('anthropic_key', re.compile(r'sk-ant-[A-Za-z0-9_\-]{10,}')),
    ('google_api', re.compile(r'AIza[0-9A-Za-z_\-]{35}')),
    ('password_assign', re.compile(r'(?i)(?:password|passwd|pwd)\s*[:=]\s*\S+')),
    ('bearer', re.compile(r'(?i)Bearer\s+[A-Za-z0-9_\-\.]{20,}')),
]


def redact(text):
    """Replace secret-shaped spans with ``. Returns (new_text, hit_count)."""
    hits = 0
    for _name, pattern in REDACT_PATTERNS:
        text, n = pattern.subn('', text)
        hits += n
    return text, hits


EVENT_TYPES = ('file_edit', 'file_new', 'file_delete', 'command', 'test',
               'search', 'fetch', 'subagent', 'user_message', 'other')


DEVICE_NOTICE_FILE = 'state/device-notice.json'


PACKAGE_DRIFT_MAX_LINES = 20


def estimate_tokens(text):
    """Rough token estimate for the inject budget (plan 1.13). Documented as
    an estimate, never presented as a metered count."""
    return -(-len(text) * 2 // 3)
