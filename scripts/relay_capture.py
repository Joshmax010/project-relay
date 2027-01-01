#!/usr/bin/env python3
"""Raw entries, capture, queues, fingerprints, snapshot_v2 and enforce hooks (S7 split from relay_flow)."""
from pathlib import Path
import json
import os
import re
import subprocess
import tempfile
import time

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
RelayError = relay.RelayError
anchor = relay.anchor
atomic = relay.atomic
digest = relay.digest
git = relay.git
read_json = relay.read_json
require = relay.require
save = relay.save
utc = relay.utc

_common = relay.load_sibling('relay_flow_common')
BODY_DELIM = _common.BODY_DELIM
ENFORCE_MAX = _common.ENFORCE_MAX
ENFORCE_SESSION_CAP = _common.ENFORCE_SESSION_CAP
SEMANTIC_PLACEHOLDER = _common.SEMANTIC_PLACEHOLDER
_changed_code = _common._changed_code
_record_stats_safe = _common._record_stats_safe
_stats_module = _common._stats_module
load_config = _common.load_config
redact = _common.redact



def _raw_dir(store_dir):
    return store_dir / 'raw'


def _entry_path(store_dir, seq, filename_tag=None):
    # Folder carrier (plan 2.3.3): degraded-mode captures are named per
    # device (cap-NNNN-<device8>.md) so two devices' same-seq entries can
    # never collide by filename when the sync service merges raw/.
    name = 'cap-%04d.md' % seq
    if filename_tag:
        name = 'cap-%04d-%s.md' % (seq, filename_tag)
    return _raw_dir(store_dir) / name


def _parse_entry(path):
    """Parse a capture entry file into (header, body)."""
    text = path.read_text(encoding='utf-8')
    require(BODY_DELIM.strip() in text, '采集条目格式损坏：' + str(path))
    head, body = text.split(BODY_DELIM, 1)
    header = json.loads(head)
    require(header.get('version') == 1 and 'seq' in header, '采集条目头格式错误：' + str(path))
    return header, body


def _write_entry(store_dir, header, body, filename_tag=None, reserve=False):
    """Write one raw entry file. Returns (path, final_seq).

    Default is a single atomic replace. reserve=True (capture path
    only, Codex PR #5 rounds 7-12 item 2): two concurrent captures used
    to read the same max sequence and atomically replace the same
    cap-NNNN.md, silently losing one entry. With reserve, the entry is
    written whole to a temp file and published with os.link, which
    atomically creates the final path and fails if it already exists;
    on collision the sequence is bumped, the header and the body's
    first-line title are patched to the final sequence, and the write
    retried -- so the final path appears only complete or not at all.
    The header seq is the authority everywhere (list_entries, dedup,
    cursor, stats); the title patch only keeps the human-readable
    heading from lying. Other callers keep replace semantics: they
    rewrite an existing entry by design (queue repair, state
    transition, enforce) and must not bump the seq."""
    store_dir = Path(store_dir)
    _raw_dir(store_dir).mkdir(parents=True, exist_ok=True)
    seq = header['seq']
    if not reserve:
        text = json.dumps(header, ensure_ascii=False, sort_keys=True, indent=2) + BODY_DELIM + body
        path = _entry_path(store_dir, seq, filename_tag)
        atomic(path, text.encode('utf-8'))
        return path, seq
    mode = relay.DOC_MODE
    # Batch 9 (Codex PR #5 2026-11-06 review): the old reserve path
    # wrote straight to the final cap file (O_EXCL + os.write), so a
    # crash mid-write left a truncated entry that _parse_entry refuses
    # and list_entries then blocks all later capture/summarize. The
    # final path must appear only complete or not at all: write the
    # full bytes to a temp file in the same directory, then publish
    # with os.link, which atomically creates the final path and fails
    # if it already exists -- the link IS the sequence reservation
    # (same directory, so same filesystem; os.link works on NTFS too).
    # Bytes go through 'wb', so the batch-5 LF-only behaviour stays:
    # no CRLF translation on Windows. The temp name never matches the
    # cap-*.md glob and pack's payload filter, so a crashed temp is
    # invisible to list_entries and to bundles.
    while True:
        path = _entry_path(store_dir, seq, filename_tag)
        text = json.dumps(header, ensure_ascii=False, sort_keys=True, indent=2) + BODY_DELIM + body
        fd, tmp = tempfile.mkstemp(prefix='.relay-cap-', dir=str(_raw_dir(store_dir)))
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(text.encode('utf-8'))
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp, mode)
            try:
                os.link(tmp, path)
            except FileExistsError:
                seq += 1
                header['seq'] = seq
                body = re.sub(r'^# 采集条目 cap-\d+',
                              '# 采集条目 cap-%04d' % seq, body, count=1)
                continue
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return path, seq


def list_entries(store_dir, include_archived=False):
    """All capture entries sorted by seq (plan 1.7 queue scan)."""
    out = []
    for path in sorted(_raw_dir(store_dir).glob('cap-*.md')):
        header, body = _parse_entry(path)
        out.append({'header': header, 'body': body, 'path': path})
    if include_archived:
        arch = _raw_dir(store_dir) / 'archived'
        if arch.exists():
            for path in sorted(arch.glob('cap-*.md')):
                header, body = _parse_entry(path)
                out.append({'header': header, 'body': body, 'path': path})
    out.sort(key=lambda e: e['header']['seq'])
    return out


def _next_seq(store_dir):
    entries = list_entries(store_dir, include_archived=True)
    return (max(e['header']['seq'] for e in entries) + 1) if entries else 1


def _git_text(toplevel, *args):
    result = git(toplevel, *args, check=False)
    return result.stdout.decode('utf-8', 'replace') if result.returncode == 0 else ''


def _recent_commits(toplevel, base_head, limit=5):
    """Commits since the previous entry's anchor (plan 1.6 fact section)."""
    args = ['log', '--oneline', '-%d' % limit]
    if base_head:
        args = ['log', '--oneline', base_head + '..HEAD']
    text = _git_text(toplevel, *args)
    return [line for line in text.splitlines() if line.strip()]


def _capture_inner(toplevel, agent, store_dir, adir, session=None,
                   message=None, filename_tag=None):
    """Create one deterministic capture entry (plan 1.6) in this
    agent's own raw/ directory.

    Zero LLM, zero conversation reads: only git facts are collected. On
    internal failure a degraded entry is written and RelayError is raised
    (exit 1, plan 1.6). filename_tag names the entry file (a suffix for
    same-seq files); the agent lock already serializes same-agent writers,
    so it is only a filename marker now.
    Batch 3.4: every capture appends one stats row (time, agent, entries,
    fingerprint changed files, duration). The stats write is best-effort
    and can never fail the capture itself."""
    _cap_t0 = time.monotonic()
    toplevel = relay.git_toplevel(toplevel)
    seq = _next_seq(adir)
    try:
        snap = snapshot_v2(toplevel, store_dir)
        entries = list_entries(adir)
        prev = entries[-1] if entries else None
        prev_code = prev['header']['fingerprint']['code'] if prev else {}
        changed_paths = _changed_code(prev_code, snap['code'])
        commits = _recent_commits(toplevel, prev['header']['anchor']['head'] if prev else None)
        fact_lines = ['## 确定性事实', '',
                      '- 分支：' + str(snap['anchor']['branch']),
                      '- HEAD：' + str(snap['anchor']['head']),
                      '- 工作区状态：']
        status = _git_text(toplevel, 'status', '--porcelain')
        fact_lines += ['  ' + line for line in status.splitlines()] or ['  （干净）']
        fact_lines += ['', '- 最近提交：']
        fact_lines += ['  ' + line for line in commits] or ['  （无）']
        fact_lines += ['', '- 相对上条目的改动文件：']
        fact_lines += ['  ' + p for p in changed_paths] or ['  （无）']
        if snap['gaps']:
            fact_lines += ['', '- 缺口：']
            fact_lines += ['  子模块 %s 未深入（指针 %s），其内部变化不可见'
                           % (g['path'], g['pointer']) for g in snap['gaps']]
        if snap.get('excluded'):
            fact_lines += ['', '- 已排除（指纹排除配置，不计入指纹）：']
            fact_lines += ['  ' + e for e in snap['excluded']]
        fact = '\n'.join(fact_lines) + '\n'
        # Dedup key: the repo state itself (anchor + code + gaps), NOT the
        # rendered fact text — the "changed vs previous entry" line is
        # relative by construction, so hashing the text would never dedup
        # a second identical capture.
        fact_hash = digest(json.dumps(
            {'anchor': snap['anchor'], 'code': snap['code'], 'gaps': snap['gaps']},
            sort_keys=True, ensure_ascii=False).encode('utf-8'))
        # Dedup: same session + same facts returns the existing entry (plan 1.6).
        if prev and prev['header'].get('session') == session \
                and prev['header'].get('fact_hash') == fact_hash \
                and not prev['header'].get('degraded'):
            _record_stats_safe(_stats_module().record_capture, store_dir,
                               tool=agent, session=session, entries=0,
                               changed_files=len(changed_paths),
                               duration_s=time.monotonic() - _cap_t0,
                               deduped=True)
            return {'seq': prev['header']['seq'], 'deduped': True,
                    'path': str(prev['path'])}
        body = ('# 采集条目 cap-%04d\n\n' % seq + fact + '\n## 语义（待填）\n'
                + SEMANTIC_PLACEHOLDER + '\n### 做了什么\n\n### 为什么\n\n'
                + '### 决定了什么\n\n### 留下什么尾巴\n')
        body, hits = redact(body)
        if message is not None:
            message, m_hits = redact(message)
            hits += m_hits
        header = {'version': 1, 'seq': seq, 'captured_at': utc(),
                  'agent': agent, 'session': session, 'anchor': snap['anchor'],
                  'fingerprint': snap, 'prev_seq': prev['header']['seq'] if prev else None,
                  'fact_hash': fact_hash, 'queue': 'pending', 'redacted_count': hits,
                  'retries': 0, 'semantic': 'pending', 'degraded': False,
                  'user_message': message}
        _, seq = _write_entry(adir, header, body,
                              filename_tag=filename_tag, reserve=True)
        _check_limits(store_dir, agent)
        info = {'seq': seq, 'deduped': False,
                'path': str(_entry_path(adir, seq, filename_tag))}
        _record_stats_safe(_stats_module().record_capture, store_dir,
                           tool=agent, session=session, entries=1,
                           changed_files=len(changed_paths),
                           duration_s=time.monotonic() - _cap_t0)
        return info
    except RelayError:
        raise
    except Exception as exc:  # degraded entry, then fail loudly (plan 1.6)
        try:
            try:
                snap = snapshot_v2(toplevel, store_dir)
                anch = snap['anchor']
            except Exception:
                anch = {'head': None, 'branch': None}
            header = {'version': 1, 'seq': seq, 'captured_at': utc(),
                      'agent': agent, 'session': session, 'anchor': anch,
                      'fingerprint': {'anchor': anch, 'code': {}, 'gaps': []},
                      'prev_seq': None, 'fact_hash': None, 'queue': 'pending',
                      'redacted_count': 0, 'retries': 0, 'semantic': 'pending',
                      'degraded': True, 'error': repr(exc), 'user_message': None}
            body = ('# 采集条目 cap-%04d（降级）\n\n采集过程出错，本条仅记录失败原因与尽力快照：\n\n'
                    % seq + repr(exc) + '\n')
            _, seq = _write_entry(adir, header, body, reserve=True)
        except Exception:
            pass
        _record_stats_safe(_stats_module().record_capture, store_dir,
                           tool=agent, session=session, entries=1,
                           changed_files=None,
                           duration_s=time.monotonic() - _cap_t0,
                           degraded=True)
        raise RelayError('采集降级：本次采集失败，已写降级条目 cap-%04d：%r' % (seq, exc))


def capture(toplevel, agent, session=None, message=None, filename_tag=None):
    """Public capture: new-agent join + archive lock + agent lock + log.

    A first capture for an unknown agent IS the join event: the agent
    dir is created and the routing table updated. The archive-wide lock
    is taken for the whole capture so a concurrent import/export cannot
    interleave with the raw entry and its later manifest refresh. The
    per-agent lock still serializes two sessions of the same agent.
    """
    store_dir = relay.resolve_store_dir(toplevel)
    toplevel = relay.git_toplevel(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    with relay.outer_lock(store_dir):
        if not adir.is_dir():
            relay.ensure_agent_dir(store_dir, agent)
        with relay.agent_lock(store_dir, agent):
            info = _capture_inner(toplevel, agent, store_dir, adir, session,
                                  message, filename_tag)
            if not info.get('deduped'):
                relay.append_agent_log(store_dir, agent, 'capture',
                                       'cap-%04d' % info['seq'])
                # 采集新条目后必须刷新完整性清单：raw 条目与 log 都是
                # 正式档案，否则下一次 resume 会把它们报成缺失/篡改。
                relay.update_checksum_manifest(store_dir)
    return info


def _check_limits(store_dir, agent):
    """Backlog notice on overflow (plan 1.7). Never drops a new entry.

    The caps come from the outer config; the queue and the notice are
    this agent's own."""
    cfg = load_config(store_dir)
    status = queue_status(store_dir, agent=agent, repair=False)
    notice_path = relay.agent_dir(store_dir, agent) / 'state' / 'backlog-notice.json'
    if status['pending'] > cfg['pending_cap'] or status['raw_mb'] > cfg['raw_cap_mb']:
        save(notice_path, {'pending': status['pending'], 'raw_mb': status['raw_mb'],
                           'noticed_at': utc(),
                           'message': '原料积压：请运行 relay summarize 汇总，或 relay resume 触发兜底汇总'})
    elif notice_path.exists():
        notice_path.unlink()


def _queue_status_dir(store_dir, adir, cfg, repair=False):
    """Read-only queue observation (plan 1.7). repair=True rolls back stale
    summarizing entries (write commands only; resume must not call it with
    repair=True, plan 1.14 zero-write rule)."""
    entries = list_entries(adir)
    counts = {'pending': 0, 'summarizing': 0, 'summarized': 0}
    redacted_total = 0
    oldest_pending = None
    stale = []
    rolled = []
    now = utc()
    for entry in entries:
        header = entry['header']
        counts[header.get('queue', 'pending')] = counts.get(header.get('queue', 'pending'), 0) + 1
        redacted_total += header.get('redacted_count', 0)
        if header.get('queue') == 'pending':
            if oldest_pending is None or header['captured_at'] < oldest_pending:
                oldest_pending = header['captured_at']
        if header.get('queue') == 'summarizing':
            claimed_at = header.get('claimed_at', header['captured_at'])
            age = _age_seconds(claimed_at, now)
            if age > cfg['queue_timeout_seconds']:
                stale.append(entry)
    if repair:
        for entry in stale:
            header = dict(entry['header'])
            header['queue'] = 'pending'
            header['retries'] = header.get('retries', 0) + 1
            header.pop('claimed_at', None)
            _write_entry(adir, header, entry['body'])
            rolled.append(header['seq'])
        entries = list_entries(adir)
        counts = {'pending': 0, 'summarizing': 0, 'summarized': 0}
        for entry in entries:
            counts[entry['header'].get('queue', 'pending')] = \
                counts.get(entry['header'].get('queue', 'pending'), 0) + 1
    raw_bytes = sum(p.stat().st_size for p in _raw_dir(adir).rglob('*') if p.is_file())
    over_retries = [e['header']['seq'] for e in entries if e['header'].get('retries', 0) > 3]
    return {'pending': counts.get('pending', 0),
            'summarizing': counts.get('summarizing', 0),
            'summarized': counts.get('summarized', 0),
            'raw_mb': round(raw_bytes / 1024 / 1024, 3),
            'oldest_pending': oldest_pending,
            'redacted_total': redacted_total,
            'stale_summarizing': [e['header']['seq'] for e in stale],
            'rolled_back': rolled,
            'over_retries': over_retries}


def queue_status(store_dir, agent=None, repair=False):
    """Queue status for one agent (agent=...) or all agents (agent=None).

    Counts and repair are per agent directory; the all-agents form
    aggregates the per-agent counts and never repairs (repair touches
    entry files, which belong to one agent at a time).
    """
    cfg = load_config(store_dir)
    if agent is not None:
        return _queue_status_dir(store_dir, relay.agent_dir(store_dir, agent),
                                 cfg, repair)
    total = {'pending': 0, 'summarizing': 0, 'summarized': 0, 'redacted_total': 0,
             'raw_mb': 0, 'stale_summarizing': [], 'over_retries': [],
             'rolled_back': [], 'oldest_pending': None}
    for a in relay.list_agents(store_dir):
        one = _queue_status_dir(store_dir, relay.agent_dir(store_dir, a), cfg, False)
        for key in ('pending', 'summarizing', 'summarized', 'redacted_total', 'raw_mb'):
            total[key] += one[key]
        total['rolled_back'] += one['rolled_back']
        total['stale_summarizing'] += one['stale_summarizing']
        total['over_retries'] += one['over_retries']
        if one['oldest_pending'] and (total['oldest_pending'] is None
                                      or one['oldest_pending'] < total['oldest_pending']):
            total['oldest_pending'] = one['oldest_pending']
    return total


def _age_seconds(earlier_iso, later_iso):
    import datetime as _dt
    def parse(s):
        try:
            return _dt.datetime.fromisoformat(s)
        except ValueError:
            return _dt.datetime.now(_dt.timezone.utc)
    return (parse(later_iso) - parse(earlier_iso)).total_seconds()


def _filename_tag_of(path):
    """Device tag embedded in an entry filename, or None for a plain name.

    A filename tag (e.g. cap-NNNN-<tag>.md) lets same-seq entries
    coexist in one raw/ after a merge. A queue transition must write
    each entry back to its own file.
    """
    name = Path(path).name
    if not name.startswith('cap-') or not name.endswith('.md'):
        return None
    stem = name[len('cap-'):-len('.md')]
    parts = stem.split('-', 1)
    return parts[1] if len(parts) == 2 else None


def _set_queue(store_dir, seq, state, extra=None):
    entries = [e for e in list_entries(store_dir)
               if e['header']['seq'] == seq]
    require(entries, '找不到采集条目：cap-%04d' % seq)
    updated = None
    for entry in entries:
        header = dict(entry['header'])
        header['queue'] = state
        if extra:
            header.update(extra)
        # Batch 6 (Codex PR #5 2026-11-06 review): the old code collapsed
        # same-seq entries into one dict entry ({seq: entry}) and rewrote
        # it without a filename tag, so a folder-merged duplicate lost
        # its device suffix -- and the other copy stayed pending forever
        # once the cursor passed their shared seq. Update every entry
        # sharing the seq, each back to its own file. The write still
        # goes through _write_entry (reserve=False) -> atomic() binary
        # rewrite, so the step-4 CRLF normalization side effect stays.
        _write_entry(store_dir, header, entry['body'],
                     filename_tag=_filename_tag_of(entry['path']))
        updated = header
    return updated


def archive_summarized(store_dir, keep_latest=True):
    """Move older summarized entries to raw/archived/, leaving an index
    (plan 1.7: summarized text is kept until the next successful summary)."""
    entries = [e for e in list_entries(store_dir) if e['header'].get('queue') == 'summarized']
    if keep_latest and entries:
        entries = entries[:-1]
    if not entries:
        return []
    arch = _raw_dir(store_dir) / 'archived'
    arch.mkdir(parents=True, exist_ok=True)
    index_path = store_dir / 'state' / 'raw-index.json'
    index = read_json(index_path) if index_path.exists() else {'archived': []}
    moved = []
    for entry in entries:
        dest = arch / entry['path'].name
        entry['path'].rename(dest)
        index['archived'].append({'seq': entry['header']['seq'],
                                  'archived_at': utc(),
                                  'captured_at': entry['header']['captured_at']})
        moved.append(entry['header']['seq'])
    save(index_path, index)
    return moved


def _fingerprint_cache_path(store_dir):
    return store_dir / 'state' / 'fingerprint-cache.json'


def _load_fingerprint_cache(store_dir):
    path = _fingerprint_cache_path(store_dir)
    if not path.exists():
        return {}, False
    try:
        value = read_json(path)
    except Exception:
        return {}, False
    if not isinstance(value, dict) or not isinstance(value.get('entries'), dict):
        return {}, False
    return value['entries'], True


def snapshot_v2(toplevel, store_dir=None, threshold_s=None):
    """Whole-repo fingerprint, mirroring old snapshot()'s algorithm with two
    plan-mandated adaptations (deviation D1): no .agent coupling, and gitlink
    entries are skipped with a gap declaration instead of raising.

    Volume 3, 3.6.5 (incremental cache): when store_dir is given, per-file
    hashes are cached in state/fingerprint-cache.json keyed by lstat
    (mtime_ns, ctime_ns, ino, size) plus the symlink target; only files
    whose stat changed are re-hashed. The executable bit is always read
    fresh from stat (cheap) and never cached. A same-size overwrite that
    also preserves all stat fields is missed until stat changes -- the
    same tradeoff git's own racy-clean logic makes, documented in
    references/v2-boundaries.md. Config key 'fingerprint_excludes' (list
    of posix path prefixes, state/config.json) skips paths from hashing;
    skipped paths are reported in 'excluded', never silently dropped.

    Returns {'anchor', 'code': {rel: entry|None}, 'gaps': [{path, pointer}],
    'excluded': [rel], 'timing': {elapsed_s, files, cache_hits,
    cache_misses, threshold_s, exceeded, first_snapshot}}.
    Code entries mirror the old shape: {sha256, kind, executable?}."""
    import stat as _stat
    import time as _time
    _t0 = _time.monotonic()
    toplevel = relay.git_toplevel(toplevel)
    cfg = {}
    if store_dir is not None:
        try:
            cfg = load_config(store_dir)
        except Exception:
            cfg = {}
    if threshold_s is None:
        threshold_s = cfg.get('fingerprint_threshold_s', 30.0)
    excludes = [e for e in (cfg.get('fingerprint_excludes') or [])
                if isinstance(e, str) and e]
    cache, cache_existed = ({}, False)
    if store_dir is not None:
        cache, cache_existed = _load_fingerprint_cache(store_dir)
    stages = git(toplevel, 'ls-files', '--stage', '-z', check=False).stdout.split(b'\0')
    cached_modes = {}
    gaps = []
    for entry in filter(None, stages):
        metadata, name = entry.split(b'\t', 1)
        mode, _obj, stage = metadata.split()
        require(stage == b'0', '存在尚未解决的 Git 合并冲突')
        name = os.fsdecode(name)
        if mode == b'160000':
            gaps.append({'path': name, 'pointer': os.fsdecode(metadata.split()[1])})
            continue
        cached_modes[name] = mode
    paths = set(os.fsdecode(p) for p in git(toplevel, 'ls-files', '--cached', '--others',
                '--exclude-standard', '-z', check=False).stdout.split(b'\0') if p)
    if anchor(toplevel)['head']:
        paths.update(os.fsdecode(p) for p in git(toplevel, 'ls-tree', '-r', '--name-only',
                     '-z', 'HEAD', check=False).stdout.split(b'\0') if p)
    # Repo-side .relay-* files are NEVER exempt (plan 1.7: exemption is scoped
    # to the store directory only; the old three-direction tests still apply).
    filemode = git(toplevel, 'config', '--get', 'core.filemode', check=False).stdout.strip() != b'false'
    code = {}
    excluded = []
    gap_paths = {g['path'] for g in gaps}
    hits = misses = 0
    new_cache = {}
    for rel in sorted(paths):
        # The gitlink entry itself (and anything under it) is a gap, not code.
        if any(rel == g or rel.startswith(g + '/') for g in gap_paths):
            continue
        if any(rel == e or rel.startswith(e.rstrip('/') + '/') for e in excludes):
            excluded.append(rel)
            continue
        p = toplevel / rel
        for parent in p.parents:
            if parent == toplevel:
                break
            require(not parent.is_symlink(), '代码路径经过符号链接目录: ' + rel)
        if p.is_symlink():
            target = os.readlink(p)
            value = {'sha256': digest(os.fsencode(target)), 'kind': 'symlink'}
            code[rel] = value
            continue
        if not p.exists():
            code[rel] = None
            continue
        require(p.is_file(), '快照中出现非普通文件: ' + rel)
        st = os.lstat(p)
        cached = cache.get(rel) if store_dir is not None else None
        if (cached is not None and cached.get('kind') == 'file'
                and cached.get('mtime_ns') == st.st_mtime_ns
                and cached.get('ctime_ns') == st.st_ctime_ns
                and cached.get('ino') == st.st_ino
                and cached.get('size') == st.st_size):
            sha = cached['sha256']
            hits += 1
        else:
            sha = digest(p.read_bytes())
            misses += 1
        if store_dir is not None:
            new_cache[rel] = {'mtime_ns': st.st_mtime_ns, 'ctime_ns': st.st_ctime_ns,
                              'ino': st.st_ino, 'size': st.st_size,
                              'sha256': sha, 'kind': 'file'}
        code[rel] = {'sha256': sha, 'kind': 'file',
                     'executable': bool(st.st_mode & _stat.S_IXUSR) if filemode
                                   else cached_modes.get(rel, b'100644') == b'100755'}
    if store_dir is not None:
        # Prune entries for paths no longer listed; excluded paths are
        # dropped too (they re-hash if un-excluded later -- correct).
        save(_fingerprint_cache_path(store_dir),
             {'version': 1, 'entries': new_cache})
    elapsed = _time.monotonic() - _t0
    return {'anchor': anchor(toplevel), 'code': code, 'gaps': gaps,
            'excluded': excluded,
            'timing': {'elapsed_s': elapsed, 'files': len(code),
                       'cache_hits': hits, 'cache_misses': misses,
                       'threshold_s': threshold_s, 'exceeded': elapsed > threshold_s,
                       'first_snapshot': not cache_existed}}


def diff_counts(before, after):
    """Change counts by category (plan 1.10). Rename = delete+add with the
    same sha256; unmatched pairs stay delete+add (never guessed)."""
    b, a = before['code'], after['code']
    changed_paths = _changed_code(b, a)
    added = [p for p in changed_paths if p not in b]
    deleted = [p for p in changed_paths if p not in a]
    modified = [p for p in changed_paths if p in b and p in a]
    renamed = []
    used_add, used_del = set(), set()
    for d in deleted:
        dv = b[d]
        if dv is None:
            continue
        for ad in added:
            if ad in used_add:
                continue
            if a[ad] is not None and a[ad].get('sha256') == dv.get('sha256'):
                renamed.append((d, ad))
                used_add.add(ad)
                used_del.add(d)
                break
    added = [p for p in added if p not in used_add]
    deleted = [p for p in deleted if p not in used_del]
    return {'added': added, 'modified': modified, 'deleted': deleted,
            'renamed': renamed, 'changed': changed_paths}


def line_stats(toplevel, base_head):
    """Added/deleted lines vs the baseline head (plan 1.10 secondary metric)."""
    if not base_head:
        return {'added': 0, 'deleted': 0, 'note': '无基线 HEAD，行数口径为 0'}
    out = _git_text(toplevel, 'diff', '--numstat', base_head)
    added = deleted = 0
    for line in out.splitlines():
        parts = line.split('\t')
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            added += int(parts[0])
            deleted += int(parts[1])
    return {'added': added, 'deleted': deleted, 'note': ''}


def filtered_hash_equal(toplevel, rel):
    """Filtered-hash no-op test (old P0 fix, plan 1.10): worktree bytes through
    `git hash-object --path` vs the HEAD blob. Returns True when identical."""
    p = toplevel / rel
    if not p.is_file():
        return False
    head = git(toplevel, 'rev-parse', 'HEAD:%s' % rel, check=False)
    if head.returncode != 0:
        return False
    proc = subprocess.run(['git', '-C', str(toplevel), 'hash-object', '--path', rel, '--stdin'],
                          input=p.read_bytes(), stdout=subprocess.PIPE, timeout=60)
    return proc.returncode == 0 and proc.stdout.decode().strip() == head.stdout.decode().strip()


def index_truth(toplevel, rel):
    """Staged (mode, blob) vs worktree filtered hash (old commit-check technique,
    plan 1.10). Returns (staged_blob, worktree_blob, match)."""
    stages = git(toplevel, 'ls-files', '--stage', '--', rel, check=False).stdout.decode()
    staged = None
    for line in stages.splitlines():
        meta, _name = line.split('\t', 1)
        mode, blob, _stage = meta.split()
        staged = (meta.split()[0], blob)
    proc = subprocess.run(['git', '-C', str(toplevel), 'hash-object', '--path', rel, '--stdin'],
                          input=(toplevel / rel).read_bytes() if (toplevel / rel).is_file() else b'',
                          stdout=subprocess.PIPE, timeout=60)
    work = proc.stdout.decode().strip() if proc.returncode == 0 else None
    return staged[1] if staged else None, work, (staged is not None and staged[1] == work)


def load_baseline(store_dir):
    path = store_dir / 'state' / 'baseline.json'
    return read_json(path) if path.exists() else None


def measure_change(toplevel, agent):
    """Current snapshot vs the last successful summary baseline (plan 1.10)."""
    store_dir = relay.resolve_store_dir(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    toplevel = relay.git_toplevel(toplevel)
    snap = snapshot_v2(toplevel, store_dir)
    base = load_baseline(adir)
    if base is None:
        return {'snapshot': snap, 'counts': diff_counts({'code': {}}, snap),
                'lines': {'added': 0, 'deleted': 0, 'note': '尚无汇总基线'},
                'baseline': None}
    counts = diff_counts(base['snapshot'], snap)
    lines = line_stats(toplevel, base['snapshot']['anchor']['head'])
    return {'snapshot': snap, 'counts': counts, 'lines': lines, 'baseline': base}


def _enforce_inner(toplevel, agent, store_dir, adir, session=None):
    """Stop-hook enforcement (plan 1.8, thepushkarp #2): block while the
    latest entry's semantic section is still the placeholder. Returns a dict
    with action 'block'|'pass' and, on block, an instruction naming only the
    entry seq and the missing sections (no full text, cost control)."""
    state_path = adir / 'state' / 'enforce.json'
    state = read_json(state_path) if state_path.exists() else {
        'attempts': {}, 'session_counts': {}, 'disabled_sessions': []}
    entries = list_entries(adir)
    if not entries:
        return {'action': 'pass', 'note': '无采集条目，无需执法'}
    latest = entries[-1]
    header, body = latest['header'], latest['body']
    if header.get('semantic') == 'missing':
        return {'action': 'pass', 'note': '最新条目已标记语义缺失，执法不再拦截'}
    if SEMANTIC_PLACEHOLDER not in body:
        return {'action': 'pass', 'note': '最新条目语义段已填'}
    session_key = session or 'default'
    if session_key in state['disabled_sessions']:
        return {'action': 'pass', 'note': '本会话执法已达硬顶停用'}
    count = state['session_counts'].get(session_key, 0) + 1
    state['session_counts'][session_key] = count
    if count > ENFORCE_SESSION_CAP:
        state['disabled_sessions'].append(session_key)
        save(state_path, state)
        return {'action': 'pass',
                'note': '本会话执法触发已达硬顶（%d 次），执法停用并已记录原因' % ENFORCE_SESSION_CAP}
    seq = header['seq']
    attempts = state['attempts'].get(str(seq), 0) + 1
    state['attempts'][str(seq)] = attempts
    save(state_path, state)
    if attempts > ENFORCE_MAX:
        header = dict(header)
        header['semantic'] = 'missing'
        body = body + '\n<!-- relay:enforce 自白：语义段经 %d 次拦截仍未填，标记为语义缺失、待汇总补写 -->\n' % ENFORCE_MAX
        _write_entry(adir, header, body)
        return {'action': 'pass',
                'note': '语义段经 %d 次拦截仍未填，已放行并标记语义缺失' % ENFORCE_MAX}
    return {'action': 'block', 'entry_seq': seq, 'attempt': attempts,
            'instruction': ('请补填采集条目 cap-%04d 的语义段（做了什么 / 为什么 / 决定了什么 / '
                            '留下什么尾巴），只补本条语义段，不做其他汇总或重构。' % seq)}


def enforce(toplevel, agent, session=None):
    """Public enforce: runs under this agent's own directory lock."""
    store_dir = relay.resolve_store_dir(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    with relay.agent_lock(store_dir, agent):
        return _enforce_inner(toplevel, agent, store_dir, adir, session)
