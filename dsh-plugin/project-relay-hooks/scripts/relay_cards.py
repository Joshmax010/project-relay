#!/usr/bin/env python3
"""Session cards, memory fact parsing, status/cost sections and cross-checks (S7 split from relay_flow)."""
from pathlib import Path
import json
import os
import re
import uuid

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
git = relay.git
require = relay.require
utc = relay.utc

_common = relay.load_sibling('relay_flow_common')
BODY_DELIM = _common.BODY_DELIM
STATE_BEGIN = _common.STATE_BEGIN
_record_stats_safe = _common._record_stats_safe
_stats_module = _common._stats_module
estimate_tokens = _common.estimate_tokens
load_config = _common.load_config
redact = _common.redact



def _parse_fact_line(line):
    """'- key：value' / '- key: value' -> (key, value) or None."""
    s = line.strip()
    if s.startswith('- '):
        s = s[2:].strip()
    for sep in ('：', ':'):
        if sep in s:
            key, value = s.split(sep, 1)
            key, value = key.strip(), value.strip()
            if key and value:
                return key, value
    return None


def parse_memory_facts(text):
    """{key: value} from a memory.md '## 事实' section."""
    facts = {}
    current = None
    for line in text.splitlines():
        if line.startswith('## '):
            current = line[3:].strip()
            continue
        if current == '事实':
            parsed = _parse_fact_line(line)
            if parsed is not None:
                facts[parsed[0]] = parsed[1]
    return facts


def _extract_facts(sections):
    """Facts from a semantic text's '事实' section: {key: value}."""
    facts = {}
    for line in sections.get('事实', []):
        parsed = _parse_fact_line(line)
        if parsed is not None:
            facts[parsed[0]] = parsed[1]
    return facts


def _merge_facts(memory_text, facts):
    """Upsert facts into memory.md's '## 事实' section (outside the managed block)."""
    lines = memory_text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.startswith('## ') and line[3:].strip() == '事实':
            start = i
            break
    if start is None:
        insert_at = len(lines)
        for i, line in enumerate(lines):
            if line.strip() == STATE_BEGIN:
                insert_at = i
                break
        new_section = ['## 事实', ''] + ['- %s：%s' % (k, v) for k, v in sorted(facts.items())] + ['']
        lines[insert_at:insert_at] = new_section
        return '\n'.join(lines) + '\n'
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith('## ') or lines[i].strip() == STATE_BEGIN:
            end = i
            break
    existing = {}
    order = []
    kept = []
    for line in lines[start + 1:end]:
        parsed = _parse_fact_line(line)
        if parsed is not None:
            if parsed[0] not in existing:
                order.append(parsed[0])
            existing[parsed[0]] = parsed[1]
        elif line.strip():
            kept.append(line)
    for k, v in facts.items():
        if k not in existing:
            order.append(k)
        existing[k] = v
    new_body = ['- %s：%s' % (k, existing[k]) for k in order] + kept
    new_lines = lines[:start + 1] + new_body + lines[end:]
    return '\n'.join(new_lines) + '\n'


def _memory_status_line(text, store_dir=None, agent=None):
    """One-line status for an agent's memory.md (for the computed state).

    A status recorded through `relay status set` wins over the summarize
    placeholder: it is the agent's own latest word on what it is doing. With
    no such record, fall back to the memory.md line (as before).
    """
    if store_dir is not None and agent is not None:
        try:
            rec = relay.read_status(store_dir, agent)
        except Exception:
            rec = None
        if rec and rec.get('doing'):
            line = rec.get('doing')
            if rec.get('next'):
                line += '（下一动作：%s）' % rec['next']
            return line
    for line in text.splitlines():
        if line.startswith('- 正在做什么：'):
            return line[2:].strip()
    current = None
    for line in text.splitlines():
        if line.startswith('## '):
            current = line[3:].strip()
            continue
        if current == '现状' and line.strip():
            return line.strip()
    return '（无近况）'


def _open_todos(path):
    """Count open (## T-NNN) todo blocks in a backlog file."""
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return 0
    return len(re.findall(r'^## T-\d+', text, re.MULTILINE))


def _sessions_dir(adir):
    return Path(adir) / 'sessions'


def _card_path(adir, seq):
    return _sessions_dir(adir) / ('card-%04d.md' % seq)


def _next_card_seq(adir):
    """Next sequence from every card filename, including unreadable ones.

    A corrupt highest-numbered card is skipped by list_session_cards(), but
    its filename must still reserve that number; otherwise the next write
    would overwrite the only damaged copy.
    """
    seqs = []
    directory = _sessions_dir(adir)
    if directory.exists():
        for path in directory.glob('card-*.md'):
            match = re.match(r'card-(\d+)\.md$', path.name)
            if match:
                seqs.append(int(match.group(1)))
    for card in list_session_cards(adir):
        try:
            seqs.append(int(card['header'].get('seq', 0)))
        except (TypeError, ValueError):
            pass
    return (max(seqs) if seqs else 0) + 1


def _parse_session_card(path):
    """Read one bounded session card without consulting raw captures."""
    text = Path(path).read_text(encoding='utf-8')
    require(BODY_DELIM in text, '会话卡格式错误：' + str(path))
    head, body = text.split(BODY_DELIM, 1)
    header = json.loads(head)
    require(isinstance(header, dict) and header.get('version') == 1,
            '会话卡头部格式错误：' + str(path))
    return {'header': header, 'body': body, 'path': Path(path)}


def list_session_cards(adir, errors=None):
    """All readable session cards for one agent, ordered by local sequence.

    Corrupt/truncated cards are skipped and collected in errors; one bad
    file must not take down the whole takeover.
    """
    out = []
    directory = _sessions_dir(adir)
    if directory.exists():
        for path in sorted(directory.glob('card-*.md')):
            try:
                out.append(_parse_session_card(path))
            except (OSError, ValueError, UnicodeDecodeError, RelayError) as exc:
                if errors is not None:
                    errors.append({'file': str(path), 'error': str(exc)})
    out.sort(key=lambda card: card['header'].get('seq', 0))
    return out


def latest_session_cards(store_dir, agents, errors=None):
    """The newest event per agent, plus all fork copies of that event.

    A legitimate later milestone in the same session is a different event
    and must not drag older milestones into resume/conflict checking. Only
    cards carrying the same event_id are treated as forked copies (import
    divergence), where both sides stay visible until the user confirms.
    """
    cards = []
    for agent in agents:
        owned = list_session_cards(relay.agent_dir(store_dir, agent), errors=errors)
        if not owned:
            continue
        # Latest means captured last, not highest storage seq: an import
        # renumbers cards into local seq order, which can make an older
        # card sort after a newer one.
        latest = max(owned, key=lambda card: (
            card['header'].get('captured_at', ''),
            card['header'].get('seq', 0)))
        event_id = latest['header'].get('event_id')
        if event_id:
            selected = [card for card in owned
                        if card['header'].get('event_id') == event_id]
        else:
            selected = [latest]
        cards.extend(selected)
    cards.sort(key=lambda card: (card['header'].get('captured_at', ''),
                                 card['header'].get('seq', 0)), reverse=True)
    return cards


def _session_card_facts(card):
    return parse_memory_facts(card['body'])


def write_session_card(toplevel, agent, session, stage, text, llm_usage=None):
    """Write one short semantic card at session end or a milestone.

    The caller supplies only the card text. This function reads no chat
    transcript, performs no model call, and adds only branch/HEAD/time.
    Cards are per-agent payload files, protected by both archive locks.
    A tripped weekly cost fuse rejects the semantic write; the monthly cap
    remains a visible soft alert and does not block by itself.
    """
    require(stage in ('session-end', 'milestone'),
            '会话卡阶段应为 session-end 或 milestone')
    require(isinstance(session, str) and session.strip(), '会话卡需要 --session')
    require(isinstance(text, str) and text.strip(), '会话卡正文不能为空')
    store_dir = relay.resolve_store_dir(toplevel)
    toplevel = relay.git_toplevel(toplevel)
    adir = relay.agent_dir(store_dir, agent)
    cfg = load_config(store_dir)
    cap = cfg['session_card_char_cap']
    require(len(text) <= cap,
            '会话卡超长：%d 字符，上限 %d；请压缩到结论、决定、待办和事实'
            % (len(text), cap))
    session = session.strip()
    session, session_hits = redact(session)
    text, hits = redact(text)
    hits += session_hits
    require(session.strip(), '会话卡 session 脱敏后为空')
    require(text.strip(), '会话卡正文脱敏后为空')
    require(len(text) <= cap, '会话卡脱敏后仍超过字符上限 %d' % cap)
    with relay.outer_lock(store_dir):
        if not adir.is_dir():
            relay.ensure_agent_dir(store_dir, agent)
        with relay.agent_lock(store_dir, agent):
            stats = _stats_module()
            stats.validate_llm_usage(llm_usage)
            fuse = stats.compute_fuse(store_dir)
            require(not fuse.get('tripped'),
                    '成本保险丝已触发，会话卡暂停写入：' + fuse.get('reason', ''))
            seq = _next_card_seq(adir)
            header = {
                'version': 1, 'seq': seq, 'event_id': uuid.uuid4().hex,
                'captured_at': utc(), 'agent': agent, 'session': session,
                'stage': stage, 'anchor': relay.anchor(toplevel),
                'semantic_chars': len(text), 'char_cap': cap,
                'redacted_count': hits,
            }
            body = '# 会话卡 card-%04d\n\n%s\n' % (seq, text.strip())
            path = _card_path(adir, seq)
            _sessions_dir(adir).mkdir(parents=True, exist_ok=True)
            atomic(path, (json.dumps(header, ensure_ascii=False, sort_keys=True,
                                     indent=2) + BODY_DELIM + body).encode('utf-8'))
            relay.append_agent_log(store_dir, agent, 'session-card',
                                   'card-%04d' % seq)
            relay.update_checksum_manifest(store_dir)
            _record_stats_safe(stats.record_session_card, store_dir,
                               agent, session, stage, len(text),
                               llm_usage=llm_usage)
            fuse = stats.compute_fuse(store_dir)
    return {'seq': seq, 'path': str(path), 'stage': stage,
            'session': session, 'semantic_chars': len(text),
            'char_cap': cap, 'redacted_count': hits,
            'monthly_cap': fuse.get('monthly_cap'),
            'month_llm_tokens': fuse.get('month_llm_tokens', 0)}


def render_session_cards_section(store_dir, agents, cfg, budget_tokens=None,
                                 cards=None):
    """Bounded resume section: latest card per agent, whole cards only.

    The caller's token budget is a hard cap for the rendered card text;
    cards that do not fit are counted, never truncated mid-sentence.
    A caller that already loaded the latest cards passes them in.
    """
    if cards is None:
        cards = latest_session_cards(store_dir, agents)
    lines = ['会话卡', '只读每家最新短卡；不读取原始聊天，不用它自动裁决冲突。']
    if not cards:
        lines.append('暂无会话卡。')
        return '\n'.join(lines)
    budget = cfg['inject_budget_tokens'] if budget_tokens is None else budget_tokens
    require(isinstance(budget, int) and budget > 0, '注入预算必须为正整数')
    used = 0
    omitted = 0
    for card in cards:
        h = card['header']
        anch = h.get('anchor') or {}
        rendered = ('### %s · %s · %s\n- 会话：%s\n- 时间：%s\n- 分支：%s\n- HEAD：%s\n\n%s'
                    % (h.get('agent'), h.get('stage'),
                       'card-%04d' % h.get('seq', 0), h.get('session'),
                       h.get('captured_at'), anch.get('branch') or '未知',
                       (anch.get('head') or '未知')[:12], card['body'].strip()))
        need = estimate_tokens(rendered)
        if used + need > budget:
            omitted += 1
            continue
        lines.append(rendered)
        used += need
    if omitted:
        lines.append('另有 %d 张最新会话卡未注入（预算 %d tokens）；请查阅对应 sessions/card 文件。'
                     % (omitted, budget))
    return '\n\n'.join(lines)


def partition_section(toplevel):
    """First-screen ownership: show the current Agent's branch/worktree."""
    current = Path(relay.git_toplevel(toplevel)).resolve()
    main_root = Path(relay.main_worktree(toplevel)).resolve()
    branch = ''
    result = git(toplevel, 'rev-parse', '--abbrev-ref', 'HEAD', check=False)
    if result.returncode == 0:
        branch = os.fsdecode(result.stdout).strip()
    agent = None
    if branch.startswith('agent/'):
        agent = branch[len('agent/'):].split('/', 1)[0] or None
    lines = ['你的分区']
    if branch in ('', 'HEAD'):
        lines.extend([
            '- 游离状态，分支未知',
            '- 工作树：%s' % current,
            '- 不在 agent/<name> 分区；提交前请确认不会写进别人的 agents/。',
        ])
    elif agent:
        lines.extend([
            '- Agent：%s' % agent,
            '- 分支：%s' % branch,
            '- 工作树：%s' % current,
            '- 只写 agents/%s/ 下的分区；合并需要用户批准。' % agent,
        ])
    else:
        try:
            agents = relay.list_agents(relay.store_dir_for(toplevel))
        except OSError:
            agents = []
        mode = '多 Agent 主工作树（验收树）' if len(agents) > 1 else '单 Agent 模式'
        lines.extend([
            '- 当前在项目根（%s）' % mode,
            '- 分支：%s' % branch,
            '- 项目根：%s' % main_root,
        ])
    return '\n'.join(lines)


def render_status_section(store_dir, agents):
    """The agent-maintained 「正在做什么」 block: local status.json first,
    then any peer status kept from import (labelled 来自旧设备 … @ 时间,
    never overwriting the local record)."""
    rows = []

    def fmt(rec):
        text = rec['doing']
        if rec.get('next'):
            text += '（下一动作：%s）' % rec['next']
        if rec.get('blocked'):
            text += '（阻塞：%s）' % rec['blocked']
        return text

    for a in agents:
        try:
            rec = relay.read_status(store_dir, a)
        except Exception:
            rec = None
        if rec and rec.get('doing'):
            rows.append('- %s：%s' % (a, fmt(rec)))
        try:
            imp = relay.read_imported_status(store_dir, a)
        except Exception:
            imp = None
        if imp and imp.get('doing'):
            device = imp.get('source_device') or '未知设备'
            when = imp.get('updated_at') or imp.get('imported_at') or '未知时间'
            rows.append('- %s（来自旧设备 %s @ %s）：%s'
                        % (a, device, when, fmt(imp)))
    if not rows:
        return ''
    return '正在做什么\n' + '\n'.join(rows)


def render_cost_section(fuse):
    """Make the monthly soft cap visible at every takeover."""
    cap = fuse.get('monthly_cap')
    month = fuse.get('month_llm_tokens', 0)
    if cap is None:
        status = '未设置数值上限（只统计，不告警）'
    elif fuse.get('cap_alert'):
        status = '已超过软上限，请检查成本；不会仅因此熔断'
    else:
        status = '软上限内'
    return ('成本保险丝\n本月 LLM：%d tokens；月度上限：%s；状态：%s\n'
            '本周 / 上周：%d / %d tokens；周熔断：%s'
            % (month, '未设置' if cap is None else str(cap), status,
               fuse.get('week_llm_tokens', 0), fuse.get('prev_week_llm_tokens', 0),
               '已触发' if fuse.get('tripped') else '未触发'))


def session_card_cross_check(store_dir, agents, cards=None):
    """Compare only the latest cards; never read memory or raw entries."""
    if cards is None:
        cards = latest_session_cards(store_dir, agents)
    facts = {}
    for card in cards:
        h = card['header']
        source = '%s（card-%04d）' % (h.get('agent'), h.get('seq', 0))
        facts[source] = _session_card_facts(card)
    keys = sorted({key for owned in facts.values() for key in owned})
    conflicts = []
    for key in keys:
        claims = {agent: owned[key] for agent, owned in facts.items() if key in owned}
        if len(set(claims.values())) > 1:
            conflicts.append({'key': key, 'values': claims})
    return {'facts': facts, 'conflicts': conflicts}
