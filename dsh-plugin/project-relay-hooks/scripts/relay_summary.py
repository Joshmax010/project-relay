#!/usr/bin/env python3
"""precompress, scales, summarize and recover transactions (S7 split from relay_flow)."""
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
RelayError = relay.RelayError
atomic = relay.atomic
digest = relay.digest
read_json = relay.read_json
require = relay.require
save = relay.save
utc = relay.utc

_capture = relay.load_sibling('relay_capture')
_age_seconds = _capture._age_seconds
_set_queue = _capture._set_queue
archive_summarized = _capture.archive_summarized
diff_counts = _capture.diff_counts
list_entries = _capture.list_entries
load_baseline = _capture.load_baseline
measure_change = _capture.measure_change
queue_status = _capture.queue_status
snapshot_v2 = _capture.snapshot_v2

_cards = relay.load_sibling('relay_cards')
_extract_facts = _cards._extract_facts
_merge_facts = _cards._merge_facts

_common = relay.load_sibling('relay_flow_common')
DEVICE_NOTICE_FILE = _common.DEVICE_NOTICE_FILE
EVENT_TYPES = _common.EVENT_TYPES
STATE_BEGIN = _common.STATE_BEGIN
STATE_END = _common.STATE_END
_fork_module = _common._fork_module
_read_archive_bytes = _common._read_archive_bytes
_record_stats_safe = _common._record_stats_safe
_stats_module = _common._stats_module
estimate_tokens = _common.estimate_tokens
load_config = _common.load_config
redact = _common.redact

_inject_mod = relay.load_sibling('relay_inject')
enforce_budget = _inject_mod.enforce_budget



def _append_changes_record(store_dir, agent, record):
    """Append one per-summary section to the agent's changes.md (改动记录)."""
    path = relay.agent_dir(store_dir, agent) / 'changes.md'
    existing = path.read_text(encoding='utf-8') if path.exists() else ''
    section = ('\n## 汇总 %d（%s）\n- 覆盖条目：%s\n- 新增决定：%s\n- 新增教训：%s\n- 新增待办：%s\n- 触发源：%s\n'
               % (record['seq'], record.get('at', ''), record.get('entry_range'),
                  '、'.join(record.get('appended_decisions') or []) or '无',
                  '、'.join(record.get('appended_lessons') or []) or '无',
                  '、'.join(record.get('appended_backlog') or []) or '无',
                  record.get('source', '')))
    atomic(path, (existing.rstrip('\n') + '\n' + section).encode('utf-8'))


def _semantic_sections(body):
    """Split an entry body into named sections (semantic part only)."""
    sections = {}
    current = None
    for line in body.splitlines():
        if line.startswith('### '):
            current = line[4:].strip()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {k: '\n'.join(v) for k, v in sections.items()}


def precompress(toplevel, agent):
    """Zero-LLM rule整理层 (plan 1.9). Reads pending entries, regenerates
    state/digest.json (regenerable, never versioned) and state/numbers.json
    (the number whitelist for 1.12). Failed (degraded) samples are all kept."""
    store_dir = relay.resolve_store_dir(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    entries = [e for e in list_entries(adir) if e['header'].get('queue') == 'pending']
    # Batch 3.4 tuning knob: when set, only the most recent N pending
    # entries feed the digest/numbers. None (the default) preserves the
    # old behavior exactly; capping is an explicit user action and the
    # digest then describes the sample, not the full queue.
    _cap = load_config(store_dir).get('precompress_sample_cap')
    if _cap is not None and len(entries) > _cap:
        entries = entries[-_cap:]
    counts = {t: 0 for t in EVENT_TYPES}
    files_changed = set()
    claimed = []
    degraded = []
    prev_code = {}
    for entry in entries:
        header = entry['header']
        snap = header['fingerprint']
        dc = diff_counts({'code': prev_code}, snap)
        for p in dc['added']:
            counts['file_new'] += 1
            files_changed.add(p)
        for p in dc['modified']:
            counts['file_edit'] += 1
            files_changed.add(p)
        for p in dc['deleted']:
            counts['file_delete'] += 1
            files_changed.add(p)
        for _old, _new in dc['renamed']:
            counts['file_edit'] += 1
        if header.get('degraded'):
            degraded.append({'seq': header['seq'], 'error': header.get('error')})
        sections = _semantic_sections(entry['body'])
        for text in sections.values():
            for m in re.finditer(r'[\w./\-]+\.(?:py|md|js|ts|go|rs|java|json|toml|yaml|yml|txt|html|css)', text):
                token = m.group(0)
                if token not in files_changed:
                    claimed.append({'file': token, 'entry': header['seq'],
                                    'status': 'unconfirmed'})
        prev_code = snap['code']
    digest_doc = {'generated_at': utc(),
                  'entry_range': [entries[0]['header']['seq'], entries[-1]['header']['seq']] if entries else None,
                  'counts': counts, 'files_changed': sorted(files_changed),
                  'claimed_changes': claimed, 'degraded_samples': degraded}
    save(adir / 'state' / 'digest.json', digest_doc)
    numbers = {'values': {'changed_files': len(files_changed),
                          'entries': len(entries),
                          'degraded': len(degraded)},
               'sources': {'changed_files': 'digest files_changed',
                           'entries': 'digest entry_range'}}
    save(adir / 'state' / 'numbers.json', numbers)
    return digest_doc


def scales(toplevel, agent, session=None, persist=True):
    """Three-scale trigger check (plan 1.11). Pure rules, zero model calls.
    Runs at session start/end checkpoints; the time scale is annotated as
    checkpoint-evaluated, never pretending to be on-time."""
    store_dir = relay.resolve_store_dir(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    toplevel = relay.git_toplevel(toplevel)
    cfg = load_config(store_dir)
    measure = measure_change(toplevel, agent)
    counts = measure['counts']
    files_n = len(counts['added']) + len(counts['modified']) + len(counts['deleted']) + len(counts['renamed'])
    lines_n = measure['lines']['added'] + measure['lines']['deleted']
    last_path = adir / 'state' / 'last-summary.json'
    last = read_json(last_path) if last_path.exists() else None
    # Milestone: a newly confirmed goal receipt since the last summary.
    _gstate, ginfo = relay.goal_status(toplevel)
    receipt_seq = ginfo['receipt']['seq'] if ginfo.get('receipt') else None
    last_receipt_seq = last.get('receipt_seq') if last else None
    if _gstate in ('none',):
        milestone = {'scale': 'milestone', 'value': None, 'threshold': None,
                     'reached': False, 'reason': '无锚点、未启用（无目标档案）'}
    elif receipt_seq is not None and (last_receipt_seq is None or receipt_seq > last_receipt_seq):
        milestone = {'scale': 'milestone', 'value': receipt_seq, 'threshold': last_receipt_seq,
                     'reached': True, 'reason': '目标档案发生已确认变更（新收据）', 'receipt_based': True}
    else:
        milestone = {'scale': 'milestone', 'value': receipt_seq, 'threshold': last_receipt_seq,
                     'reached': False, 'reason': '目标档案自上次汇总以来无已确认变更'}
    change = {'scale': 'change', 'value': {'files': files_n, 'lines': lines_n},
              'threshold': {'files': cfg['threshold_files'], 'lines': cfg['threshold_lines']},
              'reached': files_n >= cfg['threshold_files'] or lines_n >= cfg['threshold_lines'],
              'reason': '改动文件 %d 个 / 净改动 %d 行' % (files_n, lines_n)}
    pending_n = queue_status(adir, agent=agent, repair=False)['pending']
    if last:
        base_time = last['at']
    else:
        base_time = utc()
    age_days = _age_seconds(base_time, utc()) / 86400.0
    time_row = {'scale': 'time', 'value': round(age_days, 2), 'threshold': cfg['time_days'],
                'reached': age_days >= cfg['time_days'] and pending_n > 0,
                'reason': '距上次汇总 %.2f 天，pending 原料 %d 条（本刻度在检查点顺带评估，非准点触发）'
                          % (age_days, pending_n)}
    # Debounce: <1h since last summary AND change < 3x threshold defers time
    # and non-receipt milestones (plan 1.11).
    if last:
        age_h = _age_seconds(last['at'], utc()) / 3600.0
        ratio = max(files_n / max(cfg['threshold_files'], 1),
                    lines_n / max(cfg['threshold_lines'], 1))
        if age_h < 1 and ratio < 3:
            time_row['reached'] = False
            time_row['reason'] += '；防抖：距上次汇总不足 1 小时且改动量未达阈值三倍，暂缓'
            if not milestone.get('receipt_based'):
                milestone['reached'] = False
                milestone['reason'] += '；防抖暂缓'
    rows = [milestone, change, time_row]
    triggered = None
    for r in rows:
        if r['reached']:
            triggered = r['scale']
            break
    if session is not None:
        sess_path = adir / 'state' / 'scales-session.json'
        sess = read_json(sess_path) if sess_path.exists() else {}
        if sess.get('session') == session and sess.get('triggered'):
            triggered = None
            for r in rows:
                r['reason'] += '；本会话已触发过一次汇总，不再重复触发'
        elif triggered is not None:
            if persist:
                save(sess_path, {'session': session, 'triggered': triggered, 'at': utc()})
    record = {'evaluated_at': utc(), 'rows': rows, 'triggered': triggered,
              'pending': pending_n}
    if persist:
        save(adir / 'state' / 'last-scales.json', record)
    return record


def _cursor(store_dir):
    path = store_dir / 'state' / 'cursor.json'
    return read_json(path) if path.exists() else {'entry_seq': 0, 'anchor_message': None}


def _semantic_parse(text):
    """Parse caller-supplied semantic text into sections. Headers are
    Chinese section names; bullets are lines starting with '- '."""
    sections = {}
    current = None
    for line in text.splitlines():
        if line.startswith('## '):
            current = line[3:].strip()
            sections.setdefault(current, [])
        elif current is not None and line.strip().startswith('- '):
            sections[current].append(line.strip()[2:].strip())
        elif current is not None and line.strip():
            sections[current].append(line.strip())
    return sections


def _number_check(text, whitelist_values):
    """Mark sentences whose numbers are all outside the whitelist
    (plan 1.12, claude-auto-handoff #31). Returns (new_text, events)."""
    events = []
    out_lines = []
    for line in text.splitlines():
        numbers = re.findall(r'\d+(?:\.\d+)?', line)
        if numbers and not any(float(n) in [float(v) for v in whitelist_values]
                               for n in numbers):
            out_lines.append(line + '（未核实）')
            events.append({'line': line, 'numbers': numbers})
        else:
            out_lines.append(line)
    return '\n'.join(out_lines), events


def _backlog_has_item(backlog_text, item_text):
    """True when a backlog block already carries this 事项 (batch 10).

    Re-summarizing the same todo used to append a duplicate T-N each
    run. Match on the normalized 事项 line, ignoring whitespace and a
    trailing period, so cosmetic differences do not duplicate."""
    def norm(s):
        return re.sub(r'\s+', '', s).rstrip('。')
    target = norm(item_text)
    if not target:
        return True
    for m in re.finditer(r'^- 事项：(.+)$', backlog_text, re.MULTILINE):
        if norm(m.group(1)) == target:
            return True
    return False


def _next_id(archive_text, prefix):
    ids = re.findall(re.escape(prefix) + r'-(\d+)', archive_text)
    return '%s-%03d' % (prefix, (max(int(i) for i in ids) + 1) if ids else 1)


def summarize(toplevel, agent, source='manual', semantic_text=None, session=None,
              semantic_auto=False, trigger=None, llm_usage=None):
    """Public summarize: one agent's queue into that agent's own memory.

    Archive lock + that agent's directory lock + changes.md section +
    agent log (both inside the same lock). The archive-wide lock matches
    import/export so a zip landing cannot interleave with a summarize's
    memory/changes writes and manifest refresh. Batch 3.4: trigger names
    the scale class for the stats row (None derives it from source);
    llm_usage is an optional caller-reported {calls, input_tokens,
    output_tokens} object that turns the LLM figures from estimates into
    measured values. When the cost fuse is tripped, caller-supplied
    (non-auto) semantic text is dropped and the run degrades to
    assembled-only; tool-generated auto text (zero model calls by
    construction) passes through.
    """
    store_dir = relay.resolve_store_dir(toplevel)
    toplevel = relay.git_toplevel(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    with relay.outer_lock(store_dir):
        if not adir.is_dir():
            relay.ensure_agent_dir(store_dir, agent)
        with relay.agent_lock(store_dir, agent):
            record = _summarize_locked(toplevel, agent, store_dir, adir, source,
                                       semantic_text, session, semantic_auto,
                                       trigger, llm_usage)
            if record.get('noop'):
                return record
            if record.get('degraded'):
                relay.append_agent_log(store_dir, agent, 'summarize-degraded',
                                       's%04d' % record.get('seq', 0))
                relay.update_checksum_manifest(store_dir)
                return record
            if record.get('branched'):
                # A branched product wrote no archive file (its seq is not a
                # summary seq), but the branch log line is still a formal
                # file; refresh so resume doesn't flag the log as tampered.
                relay.append_agent_log(store_dir, agent, 'summarize-branched',
                                       record['branch'])
                relay.update_checksum_manifest(store_dir)
                return record
            _append_changes_record(store_dir, agent, record)
            relay.append_agent_log(store_dir, agent, 'summarize',
                                   's%04d' % record['seq'])
            # The manifest invariant: once a manifest exists, EVERY archive
            # writer must refresh it, or the next resume correctly reports a
            # stale manifest as corruption. This runs last, after the
            # changes.md section and the log line above.
            relay.update_checksum_manifest(store_dir)
            (store_dir / DEVICE_NOTICE_FILE).unlink(missing_ok=True)
            return record


def _summarize_locked(toplevel, agent, store_dir, adir, source='manual',
                      semantic_text=None, session=None, semantic_auto=False,
                      trigger=None, llm_usage=None):
    """Locked body of summarize (see summarize's docstring)."""
    stats = _stats_module()
    fused = False
    if _record_stats_safe(stats.fuse_tripped, store_dir):
        if semantic_text is not None and not semantic_auto:
            semantic_text = None
            fused = True
    _arch_before = _archive_text_lens(adir)
    record = _summarize_impl(toplevel, agent, store_dir, adir, source,
                             semantic_text, session, semantic_auto, trigger)
    # The manifest refresh lives in summarize() (the wrapper), AFTER the
    # changes.md section and the agent log line -- those two writes are
    # part of a real summarize, so refreshing here would leave the
    # manifest stale for exactly those files.
    _record_stats_safe(_stats_record_summarize, store_dir, adir, record,
                       source, trigger, llm_usage, _arch_before, fused)
    return record


def _archive_text_lens(adir):
    """Character lengths of the four formal archive files (stats input
    for the archive increment; missing files read as zero)."""
    out = {}
    for name in ('memory.md', 'decisions.md', 'lessons.md', 'backlog.md'):
        path = Path(adir) / name
        try:
            out[name] = len(path.read_text(encoding='utf-8')) if path.exists() else 0
        except (OSError, UnicodeDecodeError):
            out[name] = 0
    return out


def _stats_record_summarize(store_dir, adir, record, source, trigger, llm_usage,
                            arch_before, fused):
    """Translate a summarize outcome into one stats row. LLM figures:
    a caller-reported usage object is measured; caller-supplied semantic
    text without usage is one estimated call (input = new raw + old
    summary, output = semantic text); assembled/auto runs provably made
    zero calls and are measured zero."""
    stats = _stats_module()
    if record.get('noop'):
        stats.record_summarize(store_dir, source, trigger, noop=True, fused=fused)
        return
    if record.get('branched'):
        stats.record_summarize(store_dir, source, trigger,
                               entry_range=record.get('entry_range'),
                               branched=True, fused=fused)
        return
    if llm_usage:
        calls = int(llm_usage.get('calls', 0))
        in_tok = int(llm_usage.get('input_tokens', 0))
        out_tok = int(llm_usage.get('output_tokens', 0))
        measured = True
    elif record.get('model_calls'):
        calls = 1
        in_tok = int(record.get('new_raw_tokens_est', 0)) \
            + int(record.get('old_summary_tokens_est', 0))
        out_tok = stats.tokens_for_chars(int(record.get('semantic_chars', 0)))
        measured = False
    else:
        calls = 0
        in_tok = 0
        out_tok = 0
        measured = True
    arch_after = _archive_text_lens(adir)
    delta_chars = sum(max(0, arch_after.get(k, 0) - arch_before.get(k, 0))
                      for k in arch_before)
    stats.record_summarize(
        store_dir, source, trigger,
        entry_count=int(record.get('entry_count', 0)),
        entry_range=record.get('entry_range'),
        new_raw_tokens_est=int(record.get('new_raw_tokens_est', 0)),
        old_summary_tokens_est=int(record.get('old_summary_tokens_est', 0)),
        llm_calls=calls, llm_in_tokens=in_tok, llm_out_tokens=out_tok,
        llm_measured=measured,
        assembled_chars=int(record.get('assembled_chars', 0)),
        semantic_chars=int(record.get('semantic_chars', 0)),
        archive_delta_tokens=stats.tokens_for_chars(delta_chars),
        fused=fused)


def _recover_incomplete_tx(toplevel, agent):
    """Batch 3, C3: roll back an incomplete summarize transaction before
    the next summarize selects pending entries (called from
    _summarize_impl; pack's automatic summarize funnels through it).

    Detection uses the LATEST tx log only (mirroring health_check):
    - all files at after-bytes + summary record for this seq present
      => the transaction completed; nothing to do.
    - all files at after-bytes + record missing => crashed mid-flight
      (the record is written last) => recover() rolls archive, cursor,
      baseline, last-summary and entry queues back to before-state.
    - mixed before/after (no 'other') => partial application => recover()
      (its preflight fails closed on externally-evolved files, aborting
      this summarize with an actionable error instead of duplicating).
    - any file at 'other' bytes in a RECORD-LESS (truly incomplete)
      transaction => this summarize aborts fail-closed with an
      actionable error; entries stay pending and nothing is
      re-appended. (Rounds 7-12 item 1.) If the summary record for
      this seq exists, the transaction completed and the file merely
      evolved afterwards (a legitimate between-summarizes edit), so
      the retry proceeds normally.
    - all files at before-bytes => the log was written but the files
      never applied; the retry recomputes from current bytes and its
      own newer log supersedes this stale one, so leave it.
    A malformed latest log is left alone: health_check already reports
    it, and guessing here could destroy evidence. Returns a note when
    a recovery ran, else None."""
    import base64
    store_dir = relay.resolve_store_dir(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    tx_dir = adir / 'tx'
    if not tx_dir.is_dir():
        return None
    logs = sorted(p for p in tx_dir.glob('*.json')
                  if not p.name.endswith('.recovered.json'))
    if not logs:
        return None
    try:
        tx = read_json(logs[-1])
        files = tx['files']
        seq = tx['seq']
    except (ValueError, KeyError, OSError):
        return None
    if not isinstance(files, dict) or not files:
        return None
    archive = adir
    states = []
    for name, rec in files.items():
        try:
            before = base64.b64decode(rec['before_b64'])
            after_sha = rec['after_sha']
        except (KeyError, ValueError):
            return None
        current = (archive / name).read_bytes() if (archive / name).exists() else b''
        # Batch 3, C3 (ordering matters): check after FIRST. A file the
        # transaction did not change has before == after bytes, and
        # classifying it as 'before' would fake a partial application
        # and roll back every completed summarize whose semantic added
        # nothing to that file.
        if digest(current) == after_sha:
            states.append('after')
        elif current == before:
            states.append('before')
        else:
            states.append('other')
    if all(s == 'after' for s in states):
        record = adir / 'state' / 'summaries' / ('%04d.json' % seq) \
            if isinstance(seq, int) else None
        if record is not None and record.exists():
            return None
        info = recover(toplevel, agent)
        return '已回滚未完成汇总事务 %s（档案已写但游标/记录未落盘），本次汇总从事务前重新计算' % info.get('recovered')
    if any(s == 'before' for s in states) and any(s != 'before' for s in states):
        info = recover(toplevel, agent)
        return '已回滚部分应用的汇总事务 %s，本次汇总从事务前重新计算' % info.get('recovered')
    # Codex PR #5 rounds 7-12, item 1: an 'other' state (file edited so
    # it matches neither before nor after bytes) in a TRULY INCOMPLETE
    # transaction is fail-closed. The old code fell through to None
    # here for after-plus-other and other-only mixtures, so the retry
    # reselected the still-pending entries and appended the same
    # decisions/todos a second time. An 'other' file cannot be restored
    # to either side without destroying the edit (the tx log keeps
    # before bytes + after hash only, not after bytes), so the only
    # safe action is to abort this summarize: entries stay pending and
    # the log is kept for a manual recover once the edit is dealt with.
    # This mirrors recover()'s own preflight, which aborts on 'other'
    # files for before-mixtures.
    # The gate is the summary record (written last): if it exists, the
    # transaction COMPLETED and the file simply evolved afterwards --
    # a legitimate between-summarizes edit (sync-accept Act 2 appends
    # to backlog.md exactly this way) -- so the retry proceeds as
    # before. Only a record-less transaction is incomplete.
    if any(s == 'other' for s in states):
        record = adir / 'state' / 'summaries' / ('%04d.json' % seq) \
            if isinstance(seq, int) else None
        if record is None or not record.exists():
            evolved = [name for name, s in zip(files, states) if s == 'other']
            raise RelayError(
                '汇总事务未完成且含外部改动文件（%s）：本次汇总已中止，条目保持 '
                'pending，不会重复追加；请先处理外部改动（恢复为事务前或事务后'
                '内容），再运行 relay recover' % '、'.join(evolved))
    return None


def _summarize_impl(toplevel, agent, store_dir, adir, source, semantic_text=None,
                    session=None, semantic_auto=False, trigger=None):
    """Incremental merge of pending raw entries into the archive (plan 1.12).

    Order: roll back stale claims -> refresh digest -> deterministic assembly
    -> semantic increment (caller-supplied, or a deterministic minimal one
    labelled as assembled, zero model calls) -> patch with old-text checks ->
    transaction log + atomic writes -> backup -> cursor + baseline advance ->
    entry transitions + summary record. Any failure before the cursor advance
    leaves the tx log for `relay recover` and changes nothing else."""
    toplevel = relay.git_toplevel(toplevel)
    queue_status(adir, agent=agent, repair=True)
    # Batch 3, C3: recover an incomplete transaction BEFORE selecting
    # pending entries. A summarize that crashed after writing archive
    # files but before cursor/record/transitions leaves its effects in
    # the archive with its entries still pending; reselecting them
    # would append the same decisions/todos a second time.
    _recover_incomplete_tx(toplevel, agent)
    # Plan part 03, step 3.3 item 2: detection runs before every summary
    # write; the result refreshes the local meta (state/forks.json).
    # The chain base for this product is the latest summary at start.
    fork = _fork_module()
    detection = fork.detect_forks(adir, persist=True)
    base_entry = fork.latest_summary(adir)
    base_id = base_entry['id'] if base_entry else None
    digest_doc = precompress(toplevel, agent)
    cursor = _cursor(adir)
    entries = [e for e in list_entries(adir)
               if e['header'].get('queue') == 'pending'
               and e['header']['seq'] > cursor['entry_seq']]
    # Anchor guard FIRST (plan 1.12): even with no new pending entries, a
    # broken cursor must abort instead of silently no-op'ing, so a deleted
    # consumed entry is always reported.
    if cursor['entry_seq']:
        consumed = [e for e in list_entries(adir, include_archived=True)
                    if e['header']['seq'] == cursor['entry_seq']]
        if not consumed:
            raise RelayError('锚点缺失：游标指向的条目 cap-%04d 已不存在，汇总中止' % cursor['entry_seq'])
        if cursor.get('anchor_message') is not None and \
                not any(e['header'].get('user_message') == cursor['anchor_message']
                        for e in consumed):
            # Batch 6: the anchor came from the LAST entry summarized at
            # this seq, but same-seq entries can share the cursor seq
            # (folder-merged duplicates with different messages). Match
            # any of them; consumed[0] alone would false-abort.
            raise RelayError('锚点不匹配：游标锚点消息与条目 cap-%04d 不一致，汇总中止'
                             % cursor['entry_seq'])
    if not entries:
        return {'noop': True, 'note': '游标之后无 pending 原料，无需汇总',
                'trigger': trigger}
    seq = _next_summary_seq(adir)
    snap = snapshot_v2(toplevel, store_dir)
    numbers_path = adir / 'state' / 'numbers.json'
    whitelist_values = []
    if numbers_path.exists():
        whitelist_values = list(read_json(numbers_path)['values'].values())
    whitelist_values += [entries[0]['header']['seq'], entries[-1]['header']['seq'],
                         len(entries)]
    # Semantic increment.
    redacted_semantic = 0
    if semantic_text is None:
        semantic_text = ('## 已验证\n- 本次汇总覆盖原料条目 %d 条，改动文件 %d 个（来源：确定性拼装）。\n'
                         % (len(entries), len(digest_doc['files_changed'])))
        model_calls = 0
    else:
        model_calls = 0 if semantic_auto else 1
        # Batch 9 (Codex PR #5 2026-11-06 review): caller-supplied
        # semantic text bypasses capture-time redaction, so redact it
        # here -- the single choke point before it is parsed into the
        # formal archives. The auto-generated default above carries
        # only counts and needs no redaction. Backfill's _build_semantic
        # already redacts; re-running redact here is idempotent.
        semantic_text, redacted_semantic = redact(semantic_text)
    sections = _semantic_parse(semantic_text)
    # Three-column demotion: verified lines without evidence markers drop a
    # column, with an event recorded (plan 1.12).
    demotions = []
    verified = []
    for line in sections.get('已验证', []):
        if '验证：' in line or '证据：' in line:
            verified.append(line)
        else:
            demotions.append({'line': line, 'from': '已验证', 'to': '已做未验证'})
    unverified = sections.get('已做未验证', []) + [d['line'] for d in demotions]
    discussed = sections.get('只讨论过', [])
    checked_semantic, number_events = _number_check(semantic_text, whitelist_values)
    # Decisions / lessons / backlog increments.
    archive = adir
    decisions_text = (archive / 'decisions.md').read_text(encoding='utf-8')
    lessons_text = (archive / 'lessons.md').read_text(encoding='utf-8')
    backlog_text = (archive / 'backlog.md').read_text(encoding='utf-8')
    appended_decisions, appended_lessons, appended_backlog = [], [], []
    rejected_lessons = []
    for line in sections.get('决定', []):
        did = _next_id(decisions_text, 'D')
        src = 'agent 推断'
        m = re.search(r'来源：(\S+)', line)
        if m:
            src = m.group(1)
        decisions_text += ('\n## %s\n- 选择：%s\n- 来源：%s\n- 采集方式：汇总\n- 汇总序号：%d\n'
                           % (did, line, src, seq))
        appended_decisions.append(did)
    for line in sections.get('教训', []):
        # Iron gate (plan 1.13): a lesson enters the formal set only with a
        # failure-evidence reference; otherwise it stays in raw material.
        if not re.search(r'证据|原料|cap-|汇总', line):
            rejected_lessons.append(line)
            continue
        lid = _next_id(lessons_text, 'L')
        lessons_text += ('\n## %s\n- 内容：%s\n- 原因可信程度：假设（待验证）\n- 汇总序号：%d\n'
                         % (lid, line, seq))
        appended_lessons.append(lid)
    for line in sections.get('待办', []):
        # Batch 10: the old regexes (\S+ for Owner, (.+)$ for 验证) cut
        # the fields at the first space / counted the tail of the literal
        # '验证：' inside an item line, which is how real handoff packages
        # ended up with '- Owner：用户，验证：在' truncated blocks. Parse
        # the item line properly: Owner up to the next separator, 验证
        # from the LAST '验证：' (the item may itself contain one).
        matter = line.strip()
        if matter.startswith('- '):
            matter = matter[2:].strip()
        owner = 'Agent'
        m = re.search(r'Owner：([^，,；;。\s]+)', matter)
        if m:
            owner = m.group(1)
        verify = '未指定'
        idx = matter.rfind('验证：')
        if idx >= 0:
            verify = matter[idx + len('验证：'):].strip().rstrip('。')
        item_text = re.split(r'。?Owner：', matter, maxsplit=1)[0].strip()
        # Same-item dedup: re-summarizing the same todo must not mint T-N+1.
        if _backlog_has_item(backlog_text, item_text):
            continue
        tid = _next_id(backlog_text, 'T')
        backlog_text += ('\n## %s\n- 事项：%s\n- Owner：%s\n- 验证方式：%s\n- 来源：汇总 %d\n- 状态：待启动\n'
                         % (tid, item_text, owner, verify, seq))
        appended_backlog.append(tid)
    # State patch: replace the managed block, verifying markers exist.
    memory_text = (archive / 'memory.md').read_text(encoding='utf-8')
    # v3: facts from the semantic '事实' section upsert into this
    # agent's memory.md '## 事实' section (keyed by fact name);
    # resume reads them back for the cross-agent check. The section
    # lives outside the managed block, so the state patch below
    # cannot wipe it.
    facts = _extract_facts(sections)
    if facts:
        memory_text = _merge_facts(memory_text, facts)
    # Batch 3.4: the old summary carried into this run is the previous
    # managed state block (the whole file when unmarked).
    if STATE_BEGIN in memory_text and STATE_END in memory_text:
        _old_block = memory_text[memory_text.index(STATE_BEGIN):
                                memory_text.index(STATE_END) + len(STATE_END)]
    else:
        _old_block = memory_text
    # Plan part 03, step 3.3 items 4-5: disk hashes at start are the
    # write guard's baseline, and open branches merge into the working
    # texts BEFORE assembly (append-type items deduped by content hash,
    # state-field conflicts to the pending section outside the managed
    # block, so the block replacement below can never wipe them).
    start_hashes = {name: digest(_read_archive_bytes(archive, name))
                    for name in fork.ARCHIVE_FILES}
    merged_texts, merged_ids, merge_notes = fork.merge_branches(
        adir, {'memory.md': memory_text, 'decisions.md': decisions_text,
                    'lessons.md': lessons_text, 'backlog.md': backlog_text}, seq)
    memory_text = merged_texts['memory.md']
    decisions_text = merged_texts['decisions.md']
    lessons_text = merged_texts['lessons.md']
    backlog_text = merged_texts['backlog.md']
    block = (STATE_BEGIN + '\n- 当前分支@基线：%s@%s\n- 正在做什么：汇总 %d（触发源 %s）\n'
             '- 下一动作：见待办清单\n- 已完成且有证据：%s\n- 已改动但尚未验证：%s\n'
             '- 阻塞待确认：%s\n- 最近会话：汇总 %d，覆盖条目 %d-%d\n' + STATE_END)
    block = block % (snap['anchor']['branch'], snap['anchor']['head'], seq, source,
                     '；'.join(verified) or '无', '；'.join(unverified) or '无',
                     '；'.join(discussed) or '无', seq,
                     entries[0]['header']['seq'], entries[-1]['header']['seq'])
    if STATE_BEGIN in memory_text and STATE_END in memory_text:
        start = memory_text.index(STATE_BEGIN)
        stop = memory_text.index(STATE_END) + len(STATE_END)
        memory_text = memory_text[:start] + block + memory_text[stop:]
    else:
        memory_text = memory_text.rstrip('\n') + '\n\n' + block + '\n'
    new_contents = {'memory.md': memory_text, 'decisions.md': decisions_text,
                    'lessons.md': lessons_text, 'backlog.md': backlog_text}
    # Plan part 03, step 3.3 item 5: prevention beats merge. Re-read the
    # targets before writing; if anything moved since this summarize
    # started, the product becomes a new branch instead of overwriting
    # -- better one more branch than one lost branch. Entries stay
    # pending (the main chain re-consumes them; branch merge dedups by
    # content hash, so nothing is duplicated), and no tx log, cursor,
    # or entry transition is written on this path.
    current_hashes = {name: digest(_read_archive_bytes(archive, name))
                      for name in fork.ARCHIVE_FILES}
    mismatches = [name for name in fork.ARCHIVE_FILES
                  if current_hashes[name] != start_hashes[name]]
    if mismatches:
        branch = fork.write_branch(
            adir, new_contents, base_id, source,
            [entries[0]['header']['seq'], entries[-1]['header']['seq']],
            {'decisions': appended_decisions, 'lessons': appended_lessons,
             'backlog': appended_backlog}, mismatches)
        return {'branched': True, 'branch': branch['id'], 'based_on': base_id,
                'mismatches': mismatches,
                'entry_range': [entries[0]['header']['seq'], entries[-1]['header']['seq']],
                'trigger': trigger,
                'redacted_semantic': redacted_semantic,
                'note': '汇总基线在写入前被改动，产物已作为新支 %s 写入，未覆盖主支'
                        % branch['id']}
    # Transaction log first, then atomic writes (old substrate pattern).
    # Codex PR #5 batch 2, A2: the tx log doubles as the undo record, so
    # it must also carry the pre-transaction cursor / baseline /
    # last-summary -- recover() used to restore only the archive files,
    # leaving a new cursor, an advanced baseline and a summary record
    # pointing at entries whose archive effects had just been undone
    # (cursor-new / archive-old mismatch). The before-state is captured
    # here, before any write, so recover can roll the whole transaction
    # back atomically instead of only its archive half.
    tx = {'version': 1, 'seq': seq, 'source': source, 'files': {}}
    last_summary_path = adir / 'state' / 'last-summary.json'
    tx['before_state'] = {
        'cursor': cursor,
        'baseline': load_baseline(adir),
        'last_summary': read_json(last_summary_path) if last_summary_path.exists() else None,
    }
    for name, content in new_contents.items():
        path = archive / name
        before = path.read_bytes() if path.exists() else b''
        tx['files'][name] = {'before_b64': _b64(before),
                             'after_sha': digest(content.encode('utf-8'))}
    save(adir / 'tx' / ('%04d.json' % seq), tx)
    for name, content in new_contents.items():
        atomic(archive / name, content.encode('utf-8'))
    backup = {'version': 1, 'seq': seq,
              'files': {name: tx['files'][name]['before_b64'] for name in new_contents}}
    save(adir / 'backups' / ('%04d.json' % seq), backup)
    # Cursor + baseline advance only after successful writes.
    last_entry = entries[-1]
    save(adir / 'state' / 'cursor.json',
         {'entry_seq': last_entry['header']['seq'],
          'anchor_message': last_entry['header'].get('user_message')})
    save(adir / 'state' / 'baseline.json',
         {'snapshot': snap, 'saved_at': utc(), 'summary_seq': seq})
    save(adir / 'state' / 'last-summary.json',
         {'seq': seq, 'at': utc(), 'source': source,
          'receipt_seq': _latest_goal_receipt_seq(store_dir)})
    # Entry transitions: previous summarized -> archived, current -> summarized.
    archive_summarized(adir, keep_latest=True)
    for entry in entries:
        _set_queue(adir, entry['header']['seq'], 'summarized')
    record = {'seq': seq, 'source': source, 'at': utc(),
              'entry_range': [entries[0]['header']['seq'], entries[-1]['header']['seq']],
              'anchor_message': last_entry['header'].get('user_message'),
              'number_events': number_events, 'demotions': demotions,
              'appended_decisions': appended_decisions,
              'appended_lessons': appended_lessons,
              'appended_backlog': appended_backlog,
              'rejected_lessons': rejected_lessons,
              'redacted_semantic': redacted_semantic,
              'model_calls': model_calls,
              # Batch 3.4 stats inputs (additive keys; old readers ignore
              # them). Assembled vs LLM split: when the tool made no
              # model call, the whole semantic text is assembled output;
              # otherwise the state block is the assembled share and the
              # caller-supplied text is the LLM share.
              'entry_count': len(entries),
              'new_raw_tokens_est': sum(estimate_tokens(e.get('body', ''))
                                        for e in entries),
              'old_summary_tokens_est': estimate_tokens(_old_block),
              'assembled_chars': len(block) + (len(semantic_text)
                                               if model_calls == 0 else 0),
              'semantic_chars': len(semantic_text) if model_calls == 1 else 0,
              'trigger': trigger,
              'checked_semantic_tail': checked_semantic[-500:],
              # Plan part 03, step 3.3 item 1: every summary product
              # carries its chain pointer. The chain head (first summary
              # ever) has based_on None and an origin annotation;
              # ever) has based_on None and an origin annotation; every
              # product here is 过程式.
              'based_on': base_id,
              'origin': '过程式',
              'branch': None,
              'forks_before': len(detection['forks']),
              'merged_branches': merged_ids,
              'merge_notes': merge_notes}
    save(adir / 'state' / 'summaries' / ('%04d.json' % seq), record)
    enforce_budget(adir)
    # Plan part 03, step 3.3 item 6: long-chain governance runs on a
    # normal summarize once the live chain passes the threshold.
    cfg = load_config(store_dir)
    fork.maybe_compress_chain(adir,
                              threshold=cfg.get('chain_compress_threshold', 200),
                              keep=cfg.get('chain_compress_keep', 10))
    return record


def _b64(data):
    import base64
    return base64.b64encode(data).decode('ascii')


def _next_summary_seq(store_dir):
    d = store_dir / 'state' / 'summaries'
    seqs = [int(p.stem) for p in d.glob('*.json')] if d.exists() else []
    # Plan part 03, step 3.3 item 6: folded seqs still count, or a new
    # summary would reuse a packaged seq and collide with history.
    try:
        seqs += _fork_module().packaged_seqs(store_dir)
    except Exception:
        pass
    return (max(seqs) + 1) if seqs else 1


def _latest_goal_receipt_seq(store_dir):
    receipts = store_dir / 'receipts'
    found = sorted(receipts.glob('goal-*.json')) if receipts.exists() else []
    if not found:
        return None
    return read_json(found[-1]).get('seq')


def recover(toplevel, agent):
    """Two-phase preflight recovery (plan 1.12, old recover() pattern): every
    file in the latest tx log must currently equal its before or after bytes;
    anything else aborts the whole recovery and keeps the log.

    Codex PR #5 batch 2, A2: a tx log is NOT deleted by a successful
    summarize -- it doubles as the undo record (see health_check's
    D-sync-8 note) -- so an unconditional recover after a successful
    summarize used to restore only the archive files while the cursor,
    baseline, last-summary and summary record stayed advanced: the
    cursor pointed at entries whose archive effects had just been undone.
    Recover now rolls the whole transaction back, in this order:
    archive files to before-bytes (preflighted above), the summary
    record for this seq is annotated as a rolled-back tombstone (kept in
    place so sequence numbers stay monotonic), entries consumed by this transaction
    go back to pending, and cursor / baseline / last-summary revert to
    their pre-transaction values. New logs carry that before-state in
    tx['before_state'] (written by _summarize_impl); legacy logs without
    it are derived from the summary record and the entry list, except
    the baseline snapshot, which cannot be reconstructed from legacy
    data -- it is dropped (a missing baseline is truthful and is rebuilt
    by the next summarize, while a stale advanced baseline would lie).
    Entries the transaction archived (archive_summarized's lifecycle
    move of older summarized entries) are deliberately NOT un-archived:
    archiving does not change queue counts or cursor semantics, so
    leaving them archived keeps the store self-consistent. The checksum
    manifest refreshes last, so the next resume verifies post-recovery
    bytes. Returns the recovered log name plus the rolled-back state
    for callers/tests to assert on."""
    store_dir = relay.resolve_store_dir(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    tx_dir = adir / 'tx'
    # A previous recover leaves '<seq>.recovered.json' receipts in the
    # same directory; they are not transaction logs and must never be
    # picked up as the "latest" log (they carry no 'files' key).
    logs = sorted(p for p in tx_dir.glob('*.json')
                  if tx_dir.exists() and not p.name.endswith('.recovered.json')) \
        if tx_dir.exists() else []
    require(logs, '无事务日志，无需恢复')
    path = logs[-1]
    tx = read_json(path)
    archive = adir
    import base64
    for name, rec in tx['files'].items():
        current = (archive / name).read_bytes() if (archive / name).exists() else b''
        before = base64.b64decode(rec['before_b64'])
        if current != before and digest(current) != rec['after_sha']:
            raise RelayError('恢复中止：%s 当前内容既非事务前也非事务后，外部改动在场，日志保留' % name)
    seq = tx.get('seq')
    # Resolve the rollback targets BEFORE writing anything, so a missing
    # derivation fails closed with the log (and the archive) untouched.
    before_state = tx.get('before_state') or {}
    summaries_dir = adir / 'state' / 'summaries'
    summary_path = (summaries_dir / ('%04d.json' % seq)) if isinstance(seq, int) else None
    summary_record = None
    if summary_path is not None and summary_path.exists():
        try:
            summary_record = read_json(summary_path)
        except ValueError:
            summary_record = None
    if 'cursor' in before_state and 'baseline' in before_state \
            and 'last_summary' in before_state:
        new_cursor = before_state['cursor']
        new_baseline = before_state['baseline']
        new_last_summary = before_state['last_summary']
    else:
        # Legacy log: derive the cursor from the entries this summary
        # consumed (its entry_range) -- the previous cursor is the last
        # entry before that range, or zero when this was the first
        # summary. Without a summary record the range is unknowable,
        # so fail closed rather than guess a cursor.
        require(summary_record is not None
                and isinstance(summary_record.get('entry_range'), list)
                and len(summary_record['entry_range']) == 2,
                '恢复中止：旧事务日志无事务前快照且汇总记录缺失，无法一致回滚游标，日志保留')
        first_seq = summary_record['entry_range'][0]
        earlier = [e for e in list_entries(adir, include_archived=True)
                   if e['header']['seq'] < first_seq]
        if earlier:
            prev_entry = earlier[-1]
            new_cursor = {'entry_seq': prev_entry['header']['seq'],
                          'anchor_message': prev_entry['header'].get('user_message')}
        else:
            new_cursor = {'entry_seq': 0, 'anchor_message': None}
        new_baseline = None  # unrecoverable from legacy data; see docstring
        prev_summaries = []
        if summaries_dir.is_dir():
            for p in summaries_dir.glob('*.json'):
                try:
                    n = int(p.stem)
                except ValueError:
                    continue
                if n < seq:
                    try:
                        prev_summaries.append((n, read_json(p)))
                    except ValueError:
                        continue
        if prev_summaries:
            _n, prev = max(prev_summaries, key=lambda t: t[0])
            new_last_summary = {'seq': prev.get('seq'),
                                'at': prev.get('at'),
                                'source': prev.get('source'),
                                'receipt_seq': prev.get('receipt_seq')}
        else:
            new_last_summary = None
    # Entry range to un-summarize: prefer the summary record, fall back
    # to the cursor window (pre-transaction cursor .. current cursor):
    # in every recoverable state the current cursor still points at this
    # transaction's last entry -- a later summarize would have moved the
    # archive files and tripped the preflight above, and merges never
    # touch the cursor (D-sync-2) -- so the window is exactly the batch
    # this transaction consumed, even when its summary record is gone.
    entry_range = None
    if summary_record is not None and isinstance(summary_record.get('entry_range'), list):
        entry_range = summary_record['entry_range']
    if entry_range is None:
        current_cursor = _cursor(adir)
        if current_cursor.get('entry_seq'):
            entry_range = [new_cursor.get('entry_seq', 0) + 1,
                           current_cursor['entry_seq']]
    # Apply: archive first, then the transaction's bookkeeping, then the
    # manifest. Entry queue transitions go through _set_queue (which
    # rewrites the entry file atomically with the rest of its header).
    for name, rec in tx['files'].items():
        atomic(archive / name, base64.b64decode(rec['before_b64']))
    reverted_entries = []
    if entry_range is not None:
        lo, hi = entry_range
        for entry in list_entries(adir, include_archived=True):
            hdr = entry['header']
            # Archived copies are lifecycle state, not this transaction's
            # live entries (a later summarize archiving them would have
            # moved the archive and tripped the preflight); reverting
            # one through _set_queue would duplicate it into raw/.
            if entry['path'].parent.name == 'archived':
                continue
            if lo <= hdr['seq'] <= hi and hdr.get('queue') == 'summarized':
                _set_queue(adir, hdr['seq'], 'pending')
                reverted_entries.append(hdr['seq'])
    # A2 (batch 2): the summary record is NOT deleted. It is annotated as
    # a rolled-back tombstone and kept in place: deleting it would let
    # the next summarize reuse the sequence number (an existing test
    # pins monotonic sequence numbers across recover), and a tombstone
    # keeps the record honest -- it says a summary happened and was
    # undone, while last-summary.json (restored above) stays the
    # authority for the latest LIVE summary. Counters that glob
    # summaries/*.json keep counting the tombstone, which keeps pack
    # drift math stable across a recover.
    if summary_path is not None and summary_path.exists():
        try:
            record = read_json(summary_path)
        except (ValueError, UnicodeError):
            record = {}
        if isinstance(record, dict):
            record['rolled_back'] = True
            record['recovered_at'] = utc()
            save(summary_path, record)
    cursor_path = adir / 'state' / 'cursor.json'
    save(cursor_path, new_cursor)
    baseline_path = adir / 'state' / 'baseline.json'
    if new_baseline is None:
        baseline_path.unlink(missing_ok=True)
    else:
        save(baseline_path, new_baseline)
    last_summary_path = adir / 'state' / 'last-summary.json'
    if new_last_summary is None:
        last_summary_path.unlink(missing_ok=True)
    else:
        save(last_summary_path, new_last_summary)
    # Archive writer invariant (plan 2.3.5): recovery rewrites archive
    # files, so the manifest must follow or the next resume will
    # (correctly) flag the restored bytes as corruption.
    relay.update_checksum_manifest(store_dir)
    save(adir / 'tx' / (path.stem + '.recovered.json'),
         {'recovered_from': path.name, 'at': utc(),
          'rolled_back': {'cursor': new_cursor,
                          'baseline_summary_seq': (new_baseline or {}).get('summary_seq')
                          if isinstance(new_baseline, dict) else None,
                          'last_summary_seq': (new_last_summary or {}).get('seq')
                          if isinstance(new_last_summary, dict) else None,
                          'entries_reverted_to_pending': reverted_entries}})
    path.unlink()
    return {'recovered': path.name, 'cursor': new_cursor,
            'baseline_summary_seq': (new_baseline or {}).get('summary_seq')
            if isinstance(new_baseline, dict) else None,
            'last_summary_seq': (new_last_summary or {}).get('seq')
            if isinstance(new_last_summary, dict) else None,
            'entries_reverted_to_pending': reverted_entries}
