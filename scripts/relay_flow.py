#!/usr/bin/env python3
"""project-relay v3 flow: capture / queue / hooks / precompress / fingerprint /
scales / summarize / archive / resume, per-agent layout.

The archive lives in <project>/.project-relay/: an outer layer (overall
goal, stack, outlook, shared backlog/decisions, computed state.md, routing
table index.md) plus one directory per agent under agents/<name>/ (memory,
decisions, lessons, backlog, changes, goal, log, raw/). Each agent only
writes its own directory, under that directory's small file lock; the outer
layer is written only on goal confirmation, new-agent join, or by resume
when it recomputes state.md. Handoff is ZIP-only (export-zip / import-zip).

Write discipline: every store write goes through relay.atomic(). Direct
open() writes of store files are defects.
"""
import difflib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import uuid
from pathlib import Path

_HERE = Path(__file__).resolve().parent
# Reuse the process-wide relay copy when one is already registered
# (relay.py claims the name at its own top; the CLI's __main__ copy
# and the test harness's copy both count). A fresh copy would carry a
# different RelayError class, which main()'s handler cannot catch.
_relay_mod = sys.modules.get('relay')
if _relay_mod is None:
    _spec = importlib.util.spec_from_file_location('relay', _HERE / 'relay.py')
    _relay_mod = importlib.util.module_from_spec(_spec)
    sys.modules['relay'] = _relay_mod
    _spec.loader.exec_module(_relay_mod)
relay = _relay_mod

RelayError = relay.RelayError
require = relay.require
utc = relay.utc
digest = relay.digest
atomic = relay.atomic
save = relay.save
read_json = relay.read_json
git = relay.git
anchor = relay.anchor

_common = relay.load_sibling('relay_flow_common')
BODY_DELIM = _common.BODY_DELIM
SEMANTIC_PLACEHOLDER = _common.SEMANTIC_PLACEHOLDER
STATE_BEGIN = _common.STATE_BEGIN
STATE_END = _common.STATE_END
ENFORCE_MAX = _common.ENFORCE_MAX
ENFORCE_SESSION_CAP = _common.ENFORCE_SESSION_CAP
DEFAULT_CONFIG = _common.DEFAULT_CONFIG
ARCHIVE_BUDGETS = _common.ARCHIVE_BUDGETS
REDACT_PATTERNS = _common.REDACT_PATTERNS
EVENT_TYPES = _common.EVENT_TYPES
DEVICE_NOTICE_FILE = _common.DEVICE_NOTICE_FILE
PACKAGE_DRIFT_MAX_LINES = _common.PACKAGE_DRIFT_MAX_LINES
_changed_code = _common._changed_code
_is_int = _common._is_int
_validate_config = _common._validate_config
load_config = _common.load_config
redact = _common.redact
estimate_tokens = _common.estimate_tokens
_fork_module = _common._fork_module
_stats_module = _common._stats_module
_record_stats_safe = _common._record_stats_safe
_read_archive_bytes = _common._read_archive_bytes

_cards = relay.load_sibling('relay_cards')
_parse_fact_line = _cards._parse_fact_line
parse_memory_facts = _cards.parse_memory_facts
_extract_facts = _cards._extract_facts
_merge_facts = _cards._merge_facts
_memory_status_line = _cards._memory_status_line
_open_todos = _cards._open_todos
_sessions_dir = _cards._sessions_dir
_card_path = _cards._card_path
_next_card_seq = _cards._next_card_seq
_parse_session_card = _cards._parse_session_card
list_session_cards = _cards.list_session_cards
latest_session_cards = _cards.latest_session_cards
_session_card_facts = _cards._session_card_facts
write_session_card = _cards.write_session_card
render_session_cards_section = _cards.render_session_cards_section
partition_section = _cards.partition_section
render_status_section = _cards.render_status_section
render_cost_section = _cards.render_cost_section
session_card_cross_check = _cards.session_card_cross_check

_capture = relay.load_sibling('relay_capture')
_raw_dir = _capture._raw_dir
_entry_path = _capture._entry_path
_parse_entry = _capture._parse_entry
_write_entry = _capture._write_entry
list_entries = _capture.list_entries
_next_seq = _capture._next_seq
_git_text = _capture._git_text
_recent_commits = _capture._recent_commits
_capture_inner = _capture._capture_inner
capture = _capture.capture
_check_limits = _capture._check_limits
_queue_status_dir = _capture._queue_status_dir
queue_status = _capture.queue_status
_age_seconds = _capture._age_seconds
_filename_tag_of = _capture._filename_tag_of
_set_queue = _capture._set_queue
archive_summarized = _capture.archive_summarized
_fingerprint_cache_path = _capture._fingerprint_cache_path
_load_fingerprint_cache = _capture._load_fingerprint_cache
snapshot_v2 = _capture.snapshot_v2
diff_counts = _capture.diff_counts
line_stats = _capture.line_stats
filtered_hash_equal = _capture.filtered_hash_equal
index_truth = _capture.index_truth
load_baseline = _capture.load_baseline
measure_change = _capture.measure_change
_enforce_inner = _capture._enforce_inner
enforce = _capture.enforce

_doctor = relay.load_sibling('relay_doctor')
doctor = _doctor.doctor
_panel_todo_items = _doctor._panel_todo_items
_panel_card_row = _doctor._panel_card_row
panel_data = _doctor.panel_data
render_doctor = _doctor.render_doctor
cross_agent_check = _doctor.cross_agent_check
render_cross_section = _doctor.render_cross_section

_recipe = relay.load_sibling('relay_recipe')
_recipe_state_path = _recipe._recipe_state_path
_save_recipe_state = _recipe._save_recipe_state
_load_recipe_state = _recipe._load_recipe_state
install_deepseek_harness = _recipe.install_deepseek_harness
_skill_dir_for_uninstall = _recipe._skill_dir_for_uninstall
uninstall_deepseek_harness = _recipe.uninstall_deepseek_harness
_inject_agent_created = _recipe._inject_agent_created

_inject_mod = relay.load_sibling('relay_inject')
enforce_budget = _inject_mod.enforce_budget
_goal_alignment_section = _inject_mod._goal_alignment_section
_entry_code_fingerprint = _inject_mod._entry_code_fingerprint
_package_drift_section = _inject_mod._package_drift_section
_injection_parts = _inject_mod._injection_parts
_trim_to_token_budget = _inject_mod._trim_to_token_budget
inject = _inject_mod.inject
_inject_full = _inject_mod._inject_full

_summary = relay.load_sibling('relay_summary')
_semantic_sections = _summary._semantic_sections
precompress = _summary.precompress
scales = _summary.scales
_cursor = _summary._cursor
_semantic_parse = _summary._semantic_parse
_number_check = _summary._number_check
_backlog_has_item = _summary._backlog_has_item
_next_id = _summary._next_id
summarize = _summary.summarize
_summarize_locked = _summary._summarize_locked
_archive_text_lens = _summary._archive_text_lens
_stats_record_summarize = _summary._stats_record_summarize
_recover_incomplete_tx = _summary._recover_incomplete_tx
_summarize_impl = _summary._summarize_impl
_b64 = _summary._b64
_next_summary_seq = _summary._next_summary_seq
_latest_goal_receipt_seq = _summary._latest_goal_receipt_seq
recover = _summary.recover
_append_changes_record = _summary._append_changes_record



def resume_cards(toplevel):
    """Card takeover: latest cards, conflicts, cost, and one stats row.

    The card body is read-only. Like _resume_full's bounded state.md
    recompute, this path writes one handoff stats row; stats failures are
    best-effort and never block the takeover itself.
    """
    toplevel = relay.git_toplevel(toplevel)
    if not _store_exists(toplevel):
        return {'no_archive': True, 'mode': 'cards', 'sections': [],
                'message': '无档案：本项目尚未建仓。跑 relay init 从零建仓；'
                           '新设备请从旧设备 export-zip 后 import-zip。'}
    store_dir = relay.resolve_store_dir(toplevel)
    cfg = load_config(store_dir)
    agents = list(relay.list_agents(store_dir))
    card_errors = []
    cards = latest_session_cards(store_dir, agents, errors=card_errors)
    cross = session_card_cross_check(store_dir, agents, cards=cards)
    stats = _stats_module()
    fuse = _record_stats_safe(stats.compute_fuse, store_dir) or {}
    _present, manifest_mismatches = relay.verify_checksum_manifest(store_dir)
    integrity = [m['file'] for m in manifest_mismatches]
    integrity.extend('%s（%s）' % (e['file'], e['error']) for e in card_errors)
    banner = None
    if integrity:
        banner = ('【档案完整性】以下档案不可读或校验不符：%s；'
                  '先核对或从其他设备/最近导出包恢复，不要直接相信这份交接。'
                  % '、'.join(integrity))
    if fuse.get('cap_alert'):
        cap_banner = ('【月度软上限】本月 LLM 已记录 %d tokens，超过上限 %d；'
                      '请检查成本，但不会仅因此熔断。'
                      % (fuse.get('month_llm_tokens', 0), fuse.get('monthly_cap')))
        banner = cap_banner + ('\n' + banner if banner else '')
    cards_section = render_session_cards_section(store_dir, agents, cfg, cards=cards)
    status_section = render_status_section(store_dir, agents)
    cost_section = render_cost_section(fuse)
    cross_section = render_cross_section(cross)
    full_text = cards_section + '\n\n' + cost_section + '\n\n' + cross_section
    layers = {'index': estimate_tokens(cards_section),
              'timeline': estimate_tokens(cost_section),
              'full': estimate_tokens(cross_section),
              'total': estimate_tokens(full_text)}
    _prev = _record_stats_safe(stats.latest_summarize_row, store_dir)
    _record_stats_safe(stats.record_handoff, store_dir, layers,
                       {'changed_files': 0, 'missing_files': 0,
                        'branch_mismatch': 0, 'staged_mismatches': 0,
                        'manifest_mismatches': len(manifest_mismatches)},
                       prev_summarize_llm_tokens=(_prev or {}).get('llm_tokens', 0))
    return {'no_archive': False, 'mode': 'cards', 'sections': [],
            'partition_section': partition_section(toplevel),
            'cards_section': cards_section, 'status_section': status_section,
            'cross': cross, 'cross_section': cross_section,
            'cost_section': cost_section, 'fuse': fuse, 'banner': banner}


def _store_exists(toplevel):
    """True when this project has a relay archive in its own directory."""
    try:
        return relay.store_dir_for(toplevel).is_dir()
    except Exception:
        return False


def _origin_remote(toplevel):
    """Remote origin URL of this checkout, or None."""
    r = git(toplevel, 'config', '--get', 'remote.origin.url', check=False)
    url = r.stdout.decode().strip() if r.returncode == 0 else ''
    return url or None


def _compute_overall_memory(store_dir, toplevel, agents, corrections):
    """Build the outer state.md text from the agents' files + cross-agent check.

    Returns (state_text, cross_check). Read-only except the caller's
    state.md write. The cross-agent check compares the fact registries
    in each agent's memory.md '## 事实' section; the goal part reuses
    _goal_alignment_section's hash comparison.
    """
    goal_path = store_dir / 'goal.md'
    goal_text = goal_path.read_text(encoding='utf-8') if goal_path.exists() else ''
    goal_first = ''
    for line in goal_text.splitlines():
        if line.strip():
            goal_first = line.strip()
            break
    if not goal_first:
        goal_first = '（未建目标）'
    stack_lines = relay.read_stack(store_dir).strip().splitlines()
    stack_first = stack_lines[0] if stack_lines else '（未填）'
    cross_check = cross_agent_check(store_dir, agents)
    try:
        goal_align_section, _goal_align = _goal_alignment_section(toplevel)
    except Exception as exc:
        goal_align_section, _goal_align = None, {'error': repr(exc), 'checked': False}
    lines = ['# 当前状态', '',
             '（本文件由 resume 从各家记忆现算，时间 %s；不要手改，手改会被下次 resume 覆盖。）' % utc(),
             STATE_BEGIN]
    lines.append('- 总目标：%s' % goal_first)
    lines.append('- 技术栈：%s' % stack_first)
    for a in agents:
        mem_path = relay.agent_dir(store_dir, a) / 'memory.md'
        text = mem_path.read_text(encoding='utf-8') if mem_path.exists() else ''
        lines.append('- %s：%s' % (a, _memory_status_line(text, store_dir, a)))
    outer_open = _open_todos(store_dir / 'backlog.md')
    per_agent_open = ['%s %d 条' % (a, _open_todos(relay.agent_dir(store_dir, a) / 'backlog.md'))
                      for a in agents]
    lines.append('- 待办：共用 %d 条；各家：%s' % (outer_open, '、'.join(per_agent_open)))
    if corrections:
        lines.append('- 对账纠正：')
        for c in corrections:
            lines.append('  - %s' % c)
    else:
        lines.append('- 对账纠正：无')
    if cross_check['conflicts']:
        lines.append('- 跨 Agent 核对：有矛盾（见下）')
        for c in cross_check['conflicts']:
            parts = ['%s 说 %s' % (a, v) for a, v in c['values'].items()]
            lines.append('  - [待用户确认] %s：%s' % (c['key'], '，'.join(parts)))
    else:
        lines.append('- 跨 Agent 核对：各家记忆无矛盾')
    if goal_align_section:
        lines.append('- 目标对齐：')
        for line in goal_align_section.splitlines()[1:]:
            lines.append('  ' + line if line.strip() else line)
    else:
        lines.append('- 目标对齐：总目标未确认，暂不检查')
    lines.append(STATE_END)
    lines.append('')
    return '\n'.join(lines), cross_check


def hook_cwd_allowed(cwd):
    """True when this cwd belongs to a relay project (v3 semantics).

    A project is a relay project when its git toplevel contains
    .project-relay/. No registry, no remote lookup: the archive sits in
    the project itself, so the check is one directory probe.
    """
    try:
        return _hook_active_toplevel(cwd) is not None
    except Exception:
        return False


def _hook_active_toplevel(cwd):
    """Git toplevel of cwd when it contains a relay archive, else None."""
    cwd = Path(cwd)
    try:
        toplevel = Path(git(cwd, 'rev-parse', '--show-toplevel')
                        .stdout.decode().strip())
    except Exception:
        return None
    if not toplevel.is_dir():
        return None
    if not (toplevel / relay.STORE_DIRNAME).is_dir():
        return None
    return toplevel


def hook_capture(cwd, agent='deepseek-harness', session=None):
    """SessionStart hook: one capture into this agent's own raw/.

    Takes effect only inside a relay project; outside one it does nothing
    (return code 0). Never skips on "no change" -- a session start is a
    session boundary, and the plan's capture loop needs a new entry.
    A capture failure raises RelayError (after writing a degraded entry),
    like the v2 hook did -- the caller prints it.
    """
    toplevel = _hook_active_toplevel(cwd)
    if toplevel is None:
        return {'action': 'skipped', 'skipped': True,
                'note': '当前目录不在 relay 项目里（没有 .project-relay/），钩子不捕获'}
    return capture(toplevel, agent, session=session)


def hook_enforce(cwd, agent='deepseek-harness', session=None):
    """Pre- and post-compact hook: archive old entries of this agent.

    If no archive exists yet there is nothing to archive; the hook is
    then a no-op (returns 0) and waits for the first capture.
    """
    toplevel = _hook_active_toplevel(cwd)
    if toplevel is None:
        return {'action': 'pass', 'skipped': True,
                'note': '当前目录不在 relay 项目里（没有 .project-relay/），执法不拦截'}
    try:
        return enforce(toplevel, agent, session=session)
    except FileNotFoundError:
        return {'action': 'pass', 'skipped': True,
                'note': '尚未建档（没有 .project-relay/）'}


def hook_resume(cwd):
    """SessionStart hook: a card-only, read-only takeover.

    The legacy five-section resume (with its catch-up summarize and
    state.md write) is explicitly `resume --full`; hooks stay on the
    bounded card path so a session start cannot trigger unbounded work.
    """
    toplevel = _hook_active_toplevel(cwd)
    if toplevel is None:
        return {'skipped': True, 'no_archive': False, 'sections': [],
                'note': '当前目录不在 relay 项目里（没有 .project-relay/），钩子不对账'}
    return resume(toplevel)


def hook_stop(cwd, agent='deepseek-harness', session=None, card_text=None,
              card_usage=None):
    """Stop hook: capture, enforce, then optionally write one session card.

    The hook runner may pass the agent-authored short card through card_text
    (for DSH Stop); a missing card never blocks the capture/enforce safety
    path. The card itself is still subject to the normal length cap and
    cost fuse, and any card failure is returned as a visible warning.
    """
    toplevel = _hook_active_toplevel(cwd)
    if toplevel is None:
        skipped = {'action': 'skipped', 'skipped': True,
                   'note': '当前目录不在 relay 项目里（没有 .project-relay/）'}
        return {'action': 'pass', 'note': skipped['note'],
                'instruction': skipped['note'],
                'capture': skipped, 'card': skipped,
                'enforce': {'action': 'pass', 'note': skipped['note']}}
    cap = hook_capture(cwd, agent, session=session)
    enf = hook_enforce(cwd, agent, session=session)
    card = None
    if card_text is not None:
        try:
            require(session, '会话卡需要 session；DSH Stop 钩子必须传入 session')
            card = write_session_card(cwd, agent, session, 'session-end',
                                      card_text, llm_usage=card_usage)
        except Exception as exc:
            card = {'error': repr(exc), 'stage': 'session-end'}
    return {'action': enf.get('action'), 'instruction': enf.get('instruction'),
            'note': enf.get('note'), 'capture': cap, 'enforce': enf,
            'card': card}


def hook_stage(cwd, agent, session, text, llm_usage=None):
    """DSH stage hook: write one short milestone card without capture."""
    toplevel = _hook_active_toplevel(cwd)
    if toplevel is None:
        return {'skipped': True, 'stage': 'milestone',
                'note': '当前目录不在 relay 项目里（没有 .project-relay/），不写卡'}
    return write_session_card(toplevel, agent, session, 'milestone', text,
                              llm_usage=llm_usage)


def _data_roots():
    """Prefix data dir plus pip --user scheme dirs, de-duplicated."""
    roots = [sysconfig.get_path('data')]
    for scheme in ('nt_user', 'posix_user', 'osx_framework_user'):
        try:
            roots.append(sysconfig.get_path('data', scheme=scheme))
        except (KeyError, AttributeError):
            continue
    out = []
    seen = set()
    for root in roots:
        if not root or root in seen:
            continue
        seen.add(root)
        out.append(Path(root))
    return out


def _skill_text_candidates():
    """Repo checkout, prefix data files, then pip --user data files."""
    candidates = [Path(__file__).resolve().parent.parent / 'SKILL.md']
    for data_root in _data_roots():
        candidates.append(data_root / 'share' / 'project-relay' / 'SKILL.md')
    return candidates


def _load_skill_text():
    """Load the shipped SKILL.md; fall back to a checked error text if incomplete."""
    errors = []
    for skill_md in _skill_text_candidates():
        try:
            return skill_md.read_text(encoding='utf-8')
        except OSError as exc:
            errors.append(str(exc))
    detail = errors[-1] if errors else 'not found'
    return ('---\nname: project-relay\ndescription: 项目接力技能安装包不完整。\n---\n\n'
            '# Relay\n\n安装包缺少 SKILL.md（%s）；请重新安装完整技能包。\n' % detail)


RELAY_SKILL_TEXT = _load_skill_text()


_SKILL_SCRIPT_FILES = ('relay.py', 'relay_flow.py', 'relay_flow_common.py',
                      'relay_cards.py', 'relay_capture.py', 'relay_doctor.py',
                      'relay_recipe.py', 'relay_summary.py', 'relay_inject.py',
                      'relay_fork.py', 'relay_stats.py', 'relay_sync.py',
                      'relay_work.py')


_SKILL_REQUIRED = (('SKILL.md',)
                  + tuple('scripts/' + name for name in _SKILL_SCRIPT_FILES)
                  + ('assets/template-v2/state.md',
                     'dsh-plugin/project-relay-hooks/package.json',
                     'dsh-plugin/project-relay-hooks/index.js',
                     'dsh-plugin/project-relay-hooks/cordis.patch.yml'))


def _plugin_hook_source():
    """Locate the bundled DSH plugin beside the repo or in pip data files.

    Two layouts reach here:
      * running from the repo: <repo>/scripts -> <repo>/dsh-plugin/project-relay-hooks
      * running from the plugin bundle itself: <plugin>/scripts -> <plugin>
        (the directory is already the plugin root, so nesting it again misses)
    """
    candidates = [_HERE.parent / 'dsh-plugin' / 'project-relay-hooks']
    if _HERE.parent.name == 'project-relay-hooks':
        candidates.append(_HERE.parent)
    for data_root in _data_roots():
        candidates.append(data_root / 'share' / 'project-relay'
                          / 'dsh-plugin' / 'project-relay-hooks')
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _references_source_dirs():
    dirs = [_HERE.parent / 'references']
    for data_root in _data_roots():
        dirs.append(data_root / 'share' / 'project-relay' / 'references')
    return dirs


def _skill_payload_missing(skill_dir):
    root = Path(skill_dir)
    return [rel for rel in _SKILL_REQUIRED if not (root / rel).is_file()]


def _copy_skill_payload(skill_dir):
    """Write the complete, self-contained DSH skill into skill_dir.

    A skill is more than SKILL.md: the agent needs the Python modules and
    the template skeletons too. Copy the active modules from the installed
    engine directory and the template-v2 tree from relay.TEMPLATES_DIR, so a
    fresh DSH user can use the downloaded skill without cloning this repo.
    """
    skill_dir = Path(skill_dir)
    skill_dir.mkdir(parents=True, exist_ok=True)
    atomic(skill_dir / 'SKILL.md', _inject_agent_created(RELAY_SKILL_TEXT).encode('utf-8'))
    scripts_dir = skill_dir / 'scripts'
    scripts_dir.mkdir(parents=True, exist_ok=True)
    for name in _SKILL_SCRIPT_FILES:
        source = _HERE / name
        if source.is_file():
            atomic(scripts_dir / name, source.read_bytes())
    assets_dir = skill_dir / 'assets' / 'template-v2'
    assets_dir.mkdir(parents=True, exist_ok=True)
    if Path(relay.TEMPLATES_DIR).is_dir():
        for source in sorted(Path(relay.TEMPLATES_DIR).iterdir()):
            if source.is_file():
                atomic(assets_dir / source.name, source.read_bytes())
    # Reference docs live beside the checkout/skill or under pip data-files.
    for refs_src in _references_source_dirs():
        if refs_src.is_dir():
            refs_dst = skill_dir / 'references'
            refs_dst.mkdir(parents=True, exist_ok=True)
            for source in sorted(refs_src.glob('*.md')):
                atomic(refs_dst / source.name, source.read_bytes())
            break
    for name in ('README.md', 'LICENSE'):
        source = _HERE.parent / name
        if source.is_file():
            atomic(skill_dir / name, source.read_bytes())
    # The DSH hook plugin is part of the skill distribution: unpacking the
    # skill must give the user a local plugin bundle for `dsh plugin add`.
    plugin_src = _plugin_hook_source()
    if plugin_src:
        plugin_dst = skill_dir / 'dsh-plugin' / 'project-relay-hooks'
        for source in sorted(plugin_src.rglob('*')):
            if not source.is_file():
                continue
            relative = source.relative_to(plugin_src)
            if any(part in ('node_modules', '.git') for part in relative.parts):
                continue
            target = plugin_dst / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic(target, source.read_bytes())


def resume(toplevel, full=False):
    """Take over from cards by default; full=True retains the legacy five sections."""
    if not full:
        return resume_cards(toplevel)
    return _resume_full(toplevel)


def _resume_full(toplevel):
    """Five-section takeover report (plan 1.14), per-agent layout.

    Sections 1-3 and 5 are read-only except one bounded write: after the
    section-4 catch-up, resume recomputes the overall memory from the
    agents' files and refreshes outer state.md (under the outer lock),
    because the overall memory is defined as "computed at takeover".
    Section 4 (catch-up summarize, per agent) is the other writing
    section. Output is buffered so a failure can be bannered BEFORE
    section 1, as the plan requires ("sick first, progress second").
    """
    toplevel = relay.git_toplevel(toplevel)
    if not _store_exists(toplevel):
        # v3: no registry, no backfill, no pack. A cloned project with no
        # local archive most likely left its archive on the old device
        # (it has a remote); a purely local project is just new.
        try:
            has_remote = _origin_remote(toplevel) is not None
        except Exception:
            has_remote = False
        try:
            _cnt = git(toplevel, 'rev-list', '--count', 'HEAD', check=False)
            commits = int(_cnt.stdout.decode().strip()) if _cnt.returncode == 0 else 0
        except Exception:
            commits = 0
        legacy = (toplevel / '.agent').is_dir()
        if legacy or commits > 0:
            advice = '评估建议：先 relay init 建仓，再 capture/summarize 把现状记下来（git 历史与旧 .agent 目录还在，需要时可人工翻）。'
        else:
            advice = '评估建议：空仓且无旧材料，从零 init 更合适。'
        assessment = {'has_remote': has_remote, 'commits': commits,
                      'legacy_agent': legacy, 'advice': advice}
        message = '无档案：本项目尚未建仓。跑 relay init 从零建仓。'
        if has_remote:
            message += '若这是新设备上 clone 下来的项目：此项目的档案可能还在旧设备上，请回旧设备执行 export-zip，再拿到本机 import-zip。'
        message += ('缺料评估：提交 %d 个，旧 .agent 目录：%s。%s'
                    % (commits, '有' if legacy else '无', advice))
        return {'no_archive': True, 'message': message, 'sections': [],
                'assessment': assessment}
    store_dir = relay.resolve_store_dir(toplevel)
    cfg = load_config(store_dir)
    agents = list(relay.list_agents(store_dir))
    adirs = {a: relay.agent_dir(store_dir, a) for a in agents}
    _stats = _stats_module()
    _prev_sum = _record_stats_safe(_stats.latest_summarize_row, store_dir)
    _fuse = _record_stats_safe(_stats.compute_fuse, store_dir) or {}
    # Section 2: reconcile against the live repo (status quo wins).
    # Baselines are per agent; the headline uses the newest one.
    snap = snapshot_v2(toplevel, store_dir)
    bases = {}
    for a in agents:
        b = load_baseline(adirs[a])
        if b is not None:
            bases[a] = b
    base = None
    base_agent = None
    for a, b in bases.items():
        if base is None or (b.get('summary_seq') or 0) > (base.get('summary_seq') or 0):
            base, base_agent = b, a
    lines2 = ['二段·对账结果']
    changed_n = 0
    missing = []
    mismatches = []
    if base is not None:
        counts = diff_counts(base['snapshot'], snap)
        changed_n = len(counts['added']) + len(counts['modified']) + len(counts['deleted']) + len(counts['renamed'])
        lines2.append('自汇总基线以来改动：%d 个文件（新增 %d / 修改 %d / 删除 %d / 改名 %d）'
                      % (changed_n, len(counts['added']), len(counts['modified']),
                         len(counts['deleted']), len(counts['renamed'])))
        base_head = base['snapshot']['anchor']['head']
        if base_head:
            log = _git_text(toplevel, 'log', '--oneline', base_head + '..HEAD')
            new_commits = [l for l in log.splitlines() if l.strip()]
            lines2.append('基线后新增提交：%d 个' % len(new_commits))
        else:
            lines2.append('基线无 HEAD（零提交仓）')
        missing = [p for p in base['snapshot']['code'] if p not in snap['code']]
        if missing:
            lines2.append('档案过期：基线文件已不存在 %d 个：%s' % (len(missing), '、'.join(missing[:10])))
        if snap['anchor']['branch'] != base['snapshot']['anchor']['branch']:
            lines2.append('分支不一致：档案基线分支 %s，当前分支 %s（以现状为准）'
                          % (base['snapshot']['anchor']['branch'], snap['anchor']['branch']))
        staged = _git_text(toplevel, 'diff', '--cached', '--name-only').splitlines()
        for rel in staged:
            _staged_blob, _work_blob, match = index_truth(toplevel, rel)
            if not match:
                mismatches.append(rel)
        if mismatches:
            lines2.append('暂存区真相核验不符：%s（git diff 表面不可信，已直比 blob）' % '、'.join(mismatches))
        lines2.append('基线来自 %s 的汇总 %s' % (base_agent, base.get('summary_seq')))
    else:
        lines2.append('尚无汇总基线：对账以当前工作区为准')
    if snap['gaps']:
        lines2.append('缺口：%s' % '；'.join('子模块 %s 未深入' % g['path'] for g in snap['gaps']))
    _manifest_present, manifest_mismatches = relay.verify_checksum_manifest(store_dir)
    if manifest_mismatches:
        lines2.append('校验清单不符（可能被截断或冲突副本污染，先从其他设备或最近导出包恢复，不带着坏档案继续写；'
                      '若是本机有意手工改过这些文件，确认内容无误后运行 relay project upgrade 重新登记）：%s'
                      % '、'.join(m['file'] for m in manifest_mismatches))
    cursor_lines = []
    cursors = {}
    for a in agents:
        c = _cursor(adirs[a])
        cursors[a] = c
        cursor_lines.append('%s cap-%04d' % (a, c.get('entry_seq', 0)))
    lines2.append('各家游标：%s' % '，'.join(cursor_lines))
    corrections = []
    if base is not None:
        for p in base['snapshot']['code']:
            if p not in snap['code']:
                corrections.append('对账纠正：基线文件 %s 已不存在（验证：对账）' % p)
        if snap['anchor']['branch'] != base['snapshot']['anchor']['branch']:
            corrections.append('对账纠正：分支已从 %s 变为 %s（验证：对账）'
                               % (base['snapshot']['anchor']['branch'],
                                  snap['anchor']['branch']))
    sec2 = '\n'.join(lines2)
    # Section 3: backlog (read-only observation; no rollback here).
    q_total = {'pending': 0, 'summarizing': 0, 'summarized': 0, 'redacted_total': 0}
    q_per_agent = {}
    oldest_pending = None
    stale_all = []
    over_all = []
    for a in agents:
        q = queue_status(store_dir, agent=a, repair=False)
        q_per_agent[a] = q
        q_total['pending'] += q['pending']
        q_total['summarizing'] += q['summarizing']
        q_total['summarized'] += q['summarized']
        q_total['redacted_total'] += q['redacted_total']
        if q['oldest_pending'] and (oldest_pending is None or q['oldest_pending'] < oldest_pending):
            oldest_pending = q['oldest_pending']
        stale_all += q['stale_summarizing']
        over_all += q['over_retries']
    diffs = []
    for a in agents:
        scales_rec = scales(toplevel, a, persist=False)
        for r in scales_rec['rows']:
            if r['scale'] == 'change':
                diffs.append('%s 改动量差值：文件 %d/%d，行数 %d/%d'
                             % (a, r['value']['files'], r['threshold']['files'],
                                r['value']['lines'], r['threshold']['lines']))
    sec3 = ('三段·积压报告\npending 原料：%d 条（最老 %s）\n'
            'summarizing：%d 条（超时 %s；回退超 3 次 %s）\n%s\n各家：%s'
            % (q_total['pending'], oldest_pending, q_total['summarizing'],
               stale_all, over_all, '；'.join(diffs),
               '、'.join('%s pending %d' % (a, q_per_agent[a]['pending']) for a in agents)))
    notice_path = store_dir / DEVICE_NOTICE_FILE
    if notice_path.exists():
        try:
            notice = read_json(notice_path)
            sec3 += '\n另一台设备近期在写此项目（设备 %s，时间 %s）' % (
                notice.get('device_name') or notice.get('device_id'), notice.get('at'))
        except ValueError:
            sec3 += '\n另一台设备近期在写此项目'
    # Section 4: per-agent catch-up summarize (the writing section).
    banner = None
    _catchup = 0
    catchup_lines = []
    if manifest_mismatches:
        banner = ('【带病接手】校验清单不符：%s。先从其他设备或最近导出包恢复，'
                  '恢复前不汇总、不写档案；若是本机有意手工改过这些文件，确认内容无误后运行 '
                  'relay project upgrade 重新登记。' % '、'.join(m['file'] for m in manifest_mismatches))
        sec4 = '四段·补汇总结果\n校验清单不符，暂不汇总（见上）。'
    else:
        for a in agents:
            q = q_per_agent[a]
            uncovered = [e for e in list_entries(adirs[a])
                         if e['header'].get('queue') == 'pending'
                         and e['header']['seq'] > cursors[a]['entry_seq']]
            if not uncovered:
                catchup_lines.append('%s：无需补汇总' % a)
                continue
            try:
                record = summarize(toplevel, a, source='resume-catchup',
                                   semantic_text=None, semantic_auto=True)
                if record.get('degraded'):
                    catchup_lines.append('%s：补汇总降级（只采集不汇总）' % a)
                elif record.get('noop'):
                    raise RelayError('兜底汇总无原料可消费，纠正未能入档')
                else:
                    _catchup += 1
                    catchup_lines.append('%s：兜底汇总完成：序号 %d，覆盖条目 %s'
                                         % (a, record['seq'], record['entry_range']))
            except Exception as exc:
                banner = ('【带病接手】兜底汇总失败（%s）：%r。先说清带什么病：积压原料未能并入档案，'
                          '接手后请先处理缺口再开工。' % (a, exc))
                catchup_lines.append('%s：兜底汇总失败：%r' % (a, exc))
        sec4 = '四段·补汇总结果\n' + '\n'.join(catchup_lines)
        if corrections:
            sec4 += '\n对账纠正 %d 条已记入总记忆（见一段现算结果）' % len(corrections)
    # Overall memory: computed from the agents' files, then persisted to
    # outer state.md (the one bounded write outside section 4). When the
    # checksum manifest is already mismatched, do NOT persist a recomputed
    # state.md or refresh the manifest: that would launder a corrupted
    # archive into a fresh baseline and hide the damage from the next
    # resume. Keep the last good state for the report and leave the
    # archive byte-for-byte as found.
    if manifest_mismatches:
        state_path = store_dir / 'state.md'
        state_text = state_path.read_text(encoding='utf-8') \
            if state_path.exists() else ''
        cross_check = {'conflicts': [], 'facts': {}, 'error': 'checksum-mismatch'}
    else:
        try:
            state_text, cross_check = _compute_overall_memory(
                store_dir, toplevel, agents, corrections)
            with relay.outer_lock(store_dir):
                atomic(store_dir / 'state.md', state_text.encode('utf-8'))
            relay.update_checksum_manifest(store_dir)
        except Exception as exc:
            state_text = (store_dir / 'state.md').read_text(encoding='utf-8') \
                if (store_dir / 'state.md').exists() else ''
            cross_check = {'conflicts': [], 'facts': {}, 'error': repr(exc)}
            banner = ('【带病接手】总记忆现算失败：%r，已用上次落盘的 state.md 继续。' % exc) \
                + ('\n' + banner if banner else '')
    # Section 1: archive summary, from the computed state.
    gstate, ginfo = relay.goal_status(toplevel)
    gstate_display = '待本机确认' if gstate == 'imported' else gstate
    if STATE_BEGIN in state_text and STATE_END in state_text:
        top = state_text[state_text.index(STATE_BEGIN):state_text.index(STATE_END) + len(STATE_END)]
    else:
        top = state_text[:500]
    open_count = 0
    for path in [store_dir / 'backlog.md'] + [adirs[a] / 'backlog.md' for a in agents]:
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            continue
        open_count += len(re.findall(r'^## T-\d+', text, re.MULTILINE))
    sec1 = ('一段·档案摘要\n目标状态：%s\n%s\n未闭环待办：%d 条'
            % (gstate_display, top, open_count))
    if _fork_module().goal_fork_active(store_dir):
        sec1 += '\n目标已冻结（分叉待重新确认，见分叉清单）'
    # Section 5: cold-start triple, part 3 (smoke test).
    smoke = cfg.get('smoke_command')
    if smoke:
        try:
            proc = subprocess.run(smoke, shell=True, cwd=str(toplevel),
                                  capture_output=True, timeout=60)
            sec5 = ('五段·基线确认\n冒烟命令：%s\n结果：%s（退出码 %d）'
                    % (smoke, '通过' if proc.returncode == 0 else '失败', proc.returncode))
        except Exception as exc:
            sec5 = '五段·基线确认\n冒烟命令执行异常：%r' % exc
    else:
        sec5 = '五段·基线确认\n未配置冒烟命令（.project-relay/state/config.json 的 smoke_command），跳过；建议配置。'
    # Fork lists, per agent (computed live, not persisted).
    fork_parts = []
    try:
        for a in agents:
            detection = _fork_module().detect_forks(adirs[a], persist=False)
            if detection.get('forks'):
                fork_parts.append(_fork_module().render_fork_section(adirs[a], detection))
        fork_section = '\n\n'.join(fork_parts) if fork_parts else '分叉清单\n\n无分叉。'
    except Exception as exc:
        fork_section = ('分叉清单\n\n（分叉检测读取失败：%r）' % (exc,))
    sections = [sec1, sec2, sec3, sec4, sec5]
    try:
        drift_section, drift = _package_drift_section(store_dir, toplevel, snap)
    except Exception as exc:
        drift_section, drift = None, {'error': repr(exc), 'has_fingerprint': False,
                                      'changed': [], 'added': [], 'deleted': []}
    try:
        goal_align_section, goal_align = _goal_alignment_section(toplevel)
    except Exception as exc:
        goal_align_section, goal_align = None, {'error': repr(exc), 'checked': False}
    cross_section = render_cross_section(cross_check)
    try:
        cards_section = render_session_cards_section(store_dir, agents, cfg)
    except Exception as exc:
        cards_section = '会话卡\n读取失败：%r；不读取 raw 条目代替。' % exc
    _fuse = _record_stats_safe(_stats.compute_fuse, store_dir) or _fuse
    cost_section = render_cost_section(_fuse)
    try:
        _text, _layers = _injection_parts(toplevel)
    except Exception:
        _layers = {'index': 0, 'timeline': 0, 'full': 0, 'total': 0}
    _reconcile = {
        'changed_files': changed_n,
        'missing_files': len(missing),
        'branch_mismatch': 1 if (base is not None and snap['anchor']['branch']
                                 != base['snapshot']['anchor']['branch']) else 0,
        'staged_mismatches': len(mismatches),
        'manifest_mismatches': len(manifest_mismatches),
    }
    _record_stats_safe(_stats.record_handoff, store_dir, _layers, _reconcile,
                       catchup_summaries=_catchup,
                       prev_summarize_llm_tokens=(_prev_sum or {}).get('llm_tokens', 0))
    if _fuse.get('tripped'):
        _fuse_alert = ('【保险丝】周内 LLM 成本异常飙升（%s），汇总已降级为'
                       '只拼装，会话卡暂停写入；先查触发逻辑是否出 bug，再清保险丝。'
                       % _fuse.get('reason', ''))
        banner = _fuse_alert + ('\n' + banner if banner else '')
    if _fuse.get('cap_alert'):
        _cap_alert = ('【月度软上限】本月 LLM 用量 %d tokens，已超过上限 %s；'
                      '请检查成本配置，月度上限本身不自动熔断。'
                      % (_fuse.get('month_llm_tokens', 0), _fuse.get('monthly_cap')))
        banner = _cap_alert + ('\n' + banner if banner else '')
    return {'no_archive': False, 'banner': banner, 'sections': sections,
            'partition_section': partition_section(toplevel),
            'cards_section': cards_section, 'cost_section': cost_section,
            'status_section': render_status_section(store_dir, agents),
            'sick': banner is not None,
            'fork_section': fork_section, 'drift_section': drift_section,
            'drift': drift, 'goal_align_section': goal_align_section,
            'goal_align': goal_align, 'cross_section': cross_section,
            'cross': cross_check}


def render_resume(result):
    """CLI rendering: the sick banner prints BEFORE section 1 (plan 1.14).
    The optional drift section (batch 10) rides between the five sections
    and the fork list: it compares the handoff package's fingerprint with
    the live worktree, so a takeover can see what moved after export.
    The cross-agent check (v3) rides after the goal alignment: it lists
    where the agents' memories contradict each other."""
    out = []
    if result.get('banner'):
        out.append(result['banner'])
        out.append('')
    if result.get('partition_section'):
        out.append(result['partition_section'])
        out.append('')
    if result.get('status_section'):
        out.append(result['status_section'])
        out.append('')
    out.extend(result['sections'])
    if result.get('cards_section'):
        out.append(result['cards_section'])
    if result.get('cost_section'):
        out.append(result['cost_section'])
    if result.get('drift_section'):
        out.append(result['drift_section'])
    if result.get('goal_align_section'):
        out.append(result['goal_align_section'])
    if result.get('fork_section'):
        out.append(result['fork_section'])
    if result.get('cross_section'):
        out.append(result['cross_section'])
    return '\n\n'.join(out)
