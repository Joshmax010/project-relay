#!/usr/bin/env python3
"""Injection budgeting, goal alignment, package drift and inject (S7 split from relay_flow)."""
from pathlib import Path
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
atomic = relay.atomic
read_json = relay.read_json
save = relay.save
utc = relay.utc

_capture = relay.load_sibling('relay_capture')
list_entries = _capture.list_entries
snapshot_v2 = _capture.snapshot_v2

_cards = relay.load_sibling('relay_cards')
latest_session_cards = _cards.latest_session_cards
render_session_cards_section = _cards.render_session_cards_section
session_card_cross_check = _cards.session_card_cross_check

_doctor = relay.load_sibling('relay_doctor')
render_cross_section = _doctor.render_cross_section

_common = relay.load_sibling('relay_flow_common')
ARCHIVE_BUDGETS = _common.ARCHIVE_BUDGETS
PACKAGE_DRIFT_MAX_LINES = _common.PACKAGE_DRIFT_MAX_LINES
STATE_BEGIN = _common.STATE_BEGIN
STATE_END = _common.STATE_END
estimate_tokens = _common.estimate_tokens
load_config = _common.load_config



def enforce_budget(adir):
    """Auto-split over-budget archive files (plan 1.13). The current file moves
    to archive/splits/ and a fresh file starts with a pointer; the split is
    recorded in state/split-index.json. Budgets follow old agent.md."""
    archive = adir
    splits = archive / 'splits'
    index_path = adir / 'state' / 'split-index.json'
    index = read_json(index_path) if index_path.exists() else {'splits': []}
    moved = []
    for name, (max_lines, max_chars) in ARCHIVE_BUDGETS.items():
        path = archive / name
        if not path.exists():
            continue
        text = path.read_text(encoding='utf-8')
        if len(text.splitlines()) <= max_lines and len(text) <= max_chars:
            continue
        splits.mkdir(parents=True, exist_ok=True)
        seq = len(index['splits']) + 1
        dest = splits / ('%s-%04d.md' % (name[:-3], seq))
        path.rename(dest)
        if name == 'memory.md':
            fresh = ('# 记忆\n\n' + STATE_BEGIN + '\n- 当前分支@基线：未知\n'
                     '- 正在做什么：未知\n- 下一动作：未知\n- 已完成且有证据：未知\n'
                     '- 已改动但尚未验证：未知\n- 阻塞待确认：未知\n- 最近会话：未知\n'
                     + STATE_END + '\n')
        else:
            fresh = ('# %s\n\n（本文件因超限自动分卷，历史内容见 %s）\n'
                     % (name, dest.name))
        atomic(path, fresh.encode('utf-8'))
        index['splits'].append({'file': name, 'split': dest.name, 'at': utc()})
        moved.append(name)
    if moved:
        save(index_path, index)
    return moved


def _goal_alignment_section(toplevel):
    """Advisory goal-vs-agent-goals alignment (v3, hash-based).

    Each agent's goal.md records the overall goal hash it was written
    against (first line: '总目标哈希：<64 hex>'). This check compares
    those recorded hashes with the current overall goal hash -- no
    keyword guessing. Returns (section_text_or_None, info). None when
    there is no confirmed overall goal yet.
    """
    try:
        gstate, _info = relay.goal_status(toplevel)
        if gstate not in ('confirmed', 'imported'):
            return None, {'goal_state': gstate, 'checked': False}
        store_dir = relay.resolve_store_dir(toplevel)
        current = relay.overall_goal_hash(store_dir)
        if current is None:
            return None, {'goal_state': gstate, 'checked': False,
                          'reason': '总目标无哈希（未确认收据）'}
    except Exception as exc:
        return None, {'error': repr(exc), 'checked': False}
    agents = list(relay.list_agents(store_dir))
    rows = []
    aligned = 0
    for a in agents:
        recorded = relay.agent_goal_recorded_hash(store_dir, a)
        goal_text = relay.read_agent_goal(store_dir, a)
        first = ''
        if goal_text:
            for line in goal_text.splitlines():
                s = line.strip()
                if not s or s.startswith('总目标哈希：'):
                    continue
                first = s
                break
        if goal_text is None:
            rows.append((a, '未写目标', first))
        elif recorded is None:
            rows.append((a, '未盖章', first))
        elif recorded == current:
            rows.append((a, '与总目标一致', first))
            aligned += 1
        else:
            rows.append((a, '过期', first))
    info = {'goal_state': gstate, 'checked': True,
            'agents': {a: status for a, status, _f in rows},
            'aligned': aligned, 'total': len(rows)}
    lines = ['目标对齐·各家目标与总目标']
    for a, status, first in rows:
        line = '  - %s：%s' % (a, status)
        if first:
            line += '（%s）' % first[:60]
        lines.append(line)
    if rows and aligned == len(rows):
        lines.append('各家目标都与总目标一致。')
    return '\n'.join(lines), info


def _entry_code_fingerprint(store_dir):
    """Code fingerprint from the newest capture entry across agents, or None.

    Batch 10: the handoff package's own raw entries carry the code
    fingerprint at capture time (header['fingerprint']['code']), and the
    export manifest hashes those same bytes. So the newest entry is the
    package's view of the code as of export -- the anchor a takeover
    compares against this device's worktree. v3: entries live per agent;
    the newest across all agents wins (by captured_at).
    """
    best = None
    best_at = ''
    for agent in relay.list_agents(store_dir):
        for entry in list_entries(relay.agent_dir(store_dir, agent)):
            fingerprint = entry['header'].get('fingerprint') or {}
            code = fingerprint.get('code') or {}
            if not code:
                continue
            at = entry['header'].get('captured_at') or ''
            if best is None or at > best_at:
                anchor = fingerprint.get('anchor') or entry['header'].get('anchor') or {}
                best = {'code': code, 'anchor': anchor,
                        'seq': entry['header'].get('seq'), 'agent': agent}
                best_at = at
    return best


def _package_drift_section(store_dir, toplevel, snap=None):
    """Render the handoff-package vs worktree drift list (batch 10).

    Returns (section_text_or_None, drift_dict). Never raises and never
    writes: a takeover must run this read-only. None means there is no
    package fingerprint to compare (an old package, or a project whose
    entries carry none), so the section is simply omitted."""
    try:
        pkg = _entry_code_fingerprint(store_dir)
        if pkg is None:
            return None, {'anchor_seq': None, 'has_fingerprint': False,
                          'changed': [], 'added': [], 'deleted': []}
        if snap is None:
            snap = snapshot_v2(toplevel, store_dir)
    except Exception as exc:
        return None, {'anchor_seq': None, 'has_fingerprint': False,
                      'error': repr(exc), 'changed': [], 'added': [],
                      'deleted': []}
    pkg_code = pkg['code']
    live_code = snap.get('code') or {}
    changed = sorted(p for p in pkg_code
                     if p in live_code
                     and pkg_code[p].get('sha256') != live_code[p].get('sha256'))
    added = sorted(p for p in live_code if p not in pkg_code)
    deleted = sorted(p for p in pkg_code if p not in live_code)
    drift = {'anchor_seq': pkg.get('seq'), 'has_fingerprint': True,
             'package_head': (pkg.get('anchor') or {}).get('head'),
             'live_head': (snap.get('anchor') or {}).get('head'),
             'changed': changed, 'added': added, 'deleted': deleted,
             'package_files': len(pkg_code), 'live_files': len(live_code)}
    if not (changed or added or deleted):
        text = ('接手对账·交接包指纹\n'
                '交接包指纹与当前工作区一致（%d 个文件，锚点条目 %s cap-%04d）。'
                % (len(pkg_code), pkg.get('agent') or '？', pkg.get('seq') or 0))
        return text, drift
    lines = ['接手对账·交接包指纹',
             '交接包之后代码已漂移（指纹锚点条目 %s cap-%04d，包内 %d 文件 / 当前 %d 文件）：'
             % (pkg.get('agent') or '？', pkg.get('seq') or 0, len(pkg_code), len(live_code))]
    for label, rows in (('修改', changed), ('新增', added), ('删除', deleted)):
        for rel in rows[:PACKAGE_DRIFT_MAX_LINES]:
            lines.append('  [%s] %s' % (label, rel))
        if len(rows) > PACKAGE_DRIFT_MAX_LINES:
            lines.append('  [%s] ……另有 %d 个未列出'
                         % (label, len(rows) - PACKAGE_DRIFT_MAX_LINES))
    lines.append('提醒：档案可能落后于代码，开工前先跑 relay resume 的兜底汇总或人工确认。')
    return '\n'.join(lines), drift


def _injection_parts(toplevel, budget=None, agent=None):
    """Shared construction for inject() and the 3.4 handoff counter.
    Returns (text, layers). Layer map (plan S7): index = navigation +
    goal + state top block; timeline = backlog; full = decisions/lessons
    actually included after budget trimming (full text or headers-only).
    All layer figures are estimates (chars / 1.5), like the budget
    itself; the layer sum may differ from the total by separator
    tokens, so the row uses the total for cost math.
    v3: the outer layer carries the goal, the computed state.md, and the
    shared backlog/decisions; with agent=..., that agent's own
    backlog/decisions/lessons join the parts under the same budget.
    """
    store_dir = relay.resolve_store_dir(toplevel)
    cfg = load_config(store_dir)
    budget = budget if budget is not None else cfg['inject_budget_tokens']
    parts = ['# 接手导航：先读目标，再读状态三行，再读待办；决策与教训按需展开。\n']
    parts.append(relay.goal_inject(toplevel))
    state_text = (store_dir / 'state.md').read_text(encoding='utf-8')
    if STATE_BEGIN in state_text and STATE_END in state_text:
        parts.append(state_text[state_text.index(STATE_BEGIN):
                                state_text.index(STATE_END) + len(STATE_END)])
    else:
        parts.append(state_text[:1000])
    parts.append((store_dir / 'backlog.md').read_text(encoding='utf-8'))
    details = [(store_dir / 'decisions.md').read_text(encoding='utf-8')]
    if agent is not None:
        adir = relay.agent_dir(store_dir, agent)
        for name in ('backlog.md', 'decisions.md', 'lessons.md'):
            path = adir / name
            if path.exists():
                details.append(path.read_text(encoding='utf-8'))
    text = '\n\n'.join(parts)
    included = []
    for detail in details:
        candidate = text + '\n\n' + detail
        if estimate_tokens(candidate) <= budget:
            text = candidate
            included.append(detail)
        else:
            # Trim details to headers only, then stop adding.
            headers = '\n'.join(l for l in detail.splitlines() if l.startswith('## '))
            candidate = text + '\n\n' + headers
            if estimate_tokens(candidate) <= budget:
                text = candidate
                included.append(headers)
            break
    layers = {
        'index': estimate_tokens('\n\n'.join(parts[:3])),
        'timeline': estimate_tokens(parts[3]),
        'full': estimate_tokens('\n\n'.join(included)) if included else 0,
        'total': estimate_tokens(text),
        'budget': budget,
        'estimated': True,
    }
    return text, layers


def _trim_to_token_budget(text, budget):
    """Trim text at a line boundary so the hard token budget still holds."""
    if estimate_tokens(text) <= budget:
        return text
    marker = '\n\n[已按预算截断]\n'
    marker_tokens = estimate_tokens(marker)
    if marker_tokens > budget:
        return ''
    out = []
    for line in text.splitlines(True):
        candidate = ''.join(out) + line
        if estimate_tokens(candidate) + marker_tokens > budget:
            break
        out.append(line)
    return ''.join(out).rstrip() + marker


def inject(toplevel, budget=None, agent=None, full=False):
    """Inject cards by default; full=True retains the legacy archive injection."""
    if not full:
        store_dir = relay.resolve_store_dir(toplevel)
        cfg = load_config(store_dir)
        budget = cfg['inject_budget_tokens'] if budget is None else budget
        agents = [agent] if agent else list(relay.list_agents(store_dir))
        latest = latest_session_cards(store_dir, agents)
        cards = render_session_cards_section(store_dir, agents, cfg, budget,
                                             cards=latest)
        cross = session_card_cross_check(store_dir, agents, cards=latest)
        text = _trim_to_token_budget(
            cards + '\n\n' + render_cross_section(cross), budget)
        return {'text': text, 'tokens_estimate': estimate_tokens(text),
                'budget': budget, 'mode': 'cards',
                'layers': {'cards': estimate_tokens(text), 'total': estimate_tokens(text),
                           'budget': budget, 'estimated': True}}
    return _inject_full(toplevel, budget, agent)


def _inject_full(toplevel, budget=None, agent=None):
    """Fixed-order injection under a hard budget (plan 1.13): navigation ->
    goal -> state top block -> backlog -> decisions/lessons trimmed last.
    State top lines and backlog are never cut. Batch 3.4 adds the
    per-layer measurement in 'layers' (same text, same budget)."""
    text, layers = _injection_parts(toplevel, budget, agent)
    return {'text': text, 'tokens_estimate': layers['total'],
            'budget': layers['budget'], 'layers': layers}
