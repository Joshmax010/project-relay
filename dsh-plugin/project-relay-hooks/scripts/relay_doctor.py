#!/usr/bin/env python3
"""doctor checks, panel_data and cross-agent checks (S7 split from relay_flow)."""
from pathlib import Path
import os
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
git = relay.git
read_json = relay.read_json
utc = relay.utc

_cards = relay.load_sibling('relay_cards')
_session_card_facts = _cards._session_card_facts
latest_session_cards = _cards.latest_session_cards
list_session_cards = _cards.list_session_cards
parse_memory_facts = _cards.parse_memory_facts

_common = relay.load_sibling('relay_flow_common')
_stats_module = _common._stats_module
load_config = _common.load_config



def doctor(toplevel):
    """Read-only project health check; returns structured checks for CLI."""
    root = Path(relay.git_toplevel(toplevel)).resolve()
    store_dir = relay.store_dir_for(root)
    main_root = Path(relay.main_worktree(root)).resolve()
    checks = []

    def add(level, code, message):
        checks.append({'level': level, 'code': code, 'message': message})

    if not store_dir.is_dir():
        add('error', 'no_archive', '项目尚未建仓：%s；先 relay init 或 import-zip' % store_dir)
        return {'root': str(root), 'store_dir': str(store_dir),
                'checks': checks, 'errors': 1, 'warnings': 0, 'ok': False}
    if store_dir.is_symlink():
        add('error', 'store_symlink', '档案目录是符号链接：%s' % store_dir)
    else:
        add('ok', 'store', '档案目录存在：%s' % store_dir)

    project = None
    project_path = store_dir / relay.PROJECT_FILE
    if not project_path.is_file():
        add('error', 'project_missing', '缺少 project.json；跑 relay adopt 或重新 init')
    else:
        try:
            project = relay.read_json(project_path)
            project_id = project.get('project_id') if isinstance(project, dict) else None
            if not isinstance(project_id, str) or not re.fullmatch(r'[0-9a-f]{32}', project_id):
                add('error', 'project_invalid',
                    'project.json 的 project_id 必须是 32 位小写十六进制')
            else:
                add('ok', 'project', '项目身份证：%s' % project_id)
        except Exception as exc:
            add('error', 'project_invalid', 'project.json 无法读取：%s' % exc)

    if isinstance(project, dict) and project.get('project_id'):
        schema = project.get('schema_version')
        if schema is None:
            add('warning', 'archive_version_missing',
                '档案未标记 schema_version；跑 relay project upgrade')
        elif not isinstance(schema, int) or schema > relay.ARCHIVE_SCHEMA_VERSION:
            add('error', 'archive_version_newer',
                '档案版本 %r 高于当前工具版本 %d' % (schema, relay.ARCHIVE_SCHEMA_VERSION))
        elif schema < relay.ARCHIVE_SCHEMA_VERSION:
            add('warning', 'archive_version_old',
                '档案版本 %r 低于当前版本 %d；跑 relay project upgrade'
                % (schema, relay.ARCHIVE_SCHEMA_VERSION))
        else:
            add('ok', 'archive_version', '档案 schema：%d' % schema)

    try:
        registry = relay.read_registry()
        rows = registry.get('projects', {}) if isinstance(registry, dict) else {}
        pid = project.get('project_id') if isinstance(project, dict) else None
        row = rows.get(pid) if pid else None
        if row is None:
            add('warning', 'registry_missing', '本机定位缓存没有这个项目；可跑 relay project adopt')
        elif Path(str(row.get('path', ''))).expanduser().resolve() != main_root:
            add('warning', 'registry_stale', '定位缓存路径不是项目根：%s' % row.get('path'))
        else:
            add('ok', 'registry', '本机定位缓存指向项目根')
    except Exception as exc:
        add('warning', 'registry_unreadable', '本机定位缓存不可读：%s' % exc)

    def ignored(path):
        result = git(root, 'check-ignore', '-q', '--', path, check=False)
        return result.returncode == 0

    if not ignored(relay.STORE_DIRNAME + '/'):
        add('warning', 'gitignore_store', 'git 实际未忽略 .project-relay/')
    zip_pattern = getattr(relay, 'HANDOFF_ZIP_PATTERN', None)
    if zip_pattern and not ignored('probe-project-relay-20200101-000000.zip'):
        add('warning', 'gitignore_zip', 'git 实际未忽略默认交接 zip（%s）' % zip_pattern)

    try:
        cfg = load_config(store_dir)
        cap = cfg.get('monthly_llm_token_cap')
        if cap is not None and (not isinstance(cap, int) or cap < 0):
            add('error', 'cap_invalid', 'monthly_llm_token_cap 应为非负整数或 null：%r' % cap)
        else:
            add('ok', 'config', '配置可读；月度软上限 %s' % ('未设置' if cap is None else cap))
    except Exception as exc:
        add('error', 'config_invalid', 'state/config.json 无法读取：%s' % exc)

    try:
        present, mismatches = relay.verify_checksum_manifest(store_dir)
        if not present:
            add('warning', 'manifest_missing', '没有校验清单；完整性无法核对')
        elif mismatches:
            for mismatch in mismatches:
                add('error', 'manifest_mismatch',
                    '校验清单不符：%s（若是本机有意手工改过，确认内容无误后运行 relay project upgrade 重新登记）'
                    % mismatch.get('file'))
        else:
            add('ok', 'manifest', '校验清单匹配')
    except Exception as exc:
        add('error', 'manifest_unreadable', '校验清单无法读取：%s' % exc)

    agents = relay.list_agents(store_dir)
    if not agents:
        add('warning', 'no_agents', '没有 Agent 目录')
    for agent in agents:
        errors = []
        try:
            cards = list_session_cards(relay.agent_dir(store_dir, agent), errors=errors)
            for error in errors:
                add('warning', 'bad_card', '坏卡：%s（%s）' % (error['file'], error['error']))
            if cards:
                add('ok', 'cards:' + agent, '%s：%d 张可读会话卡' % (agent, len(cards)))
        except Exception as exc:
            add('warning', 'cards_unreadable:' + agent, '%s：会话卡目录读不到：%s' % (agent, exc))

    try:
        branch_result = git(root, 'rev-parse', '--abbrev-ref', 'HEAD', check=False)
        branch = os.fsdecode(branch_result.stdout).strip() if branch_result.returncode == 0 else ''
        main_root = Path(relay.main_worktree(root)).resolve()
        if root != main_root:
            add('info', 'worktree', '当前是工作树：%s（分支 %s）' % (root, branch or '未知'))
        if branch.startswith('agent/'):
            agent = branch[len('agent/'):].split('/', 1)[0]
            if agent and agent not in agents:
                add('warning', 'partition_missing', '分支 %s 的 Agent 目录不存在：agents/%s/' % (branch, agent))
    except Exception as exc:
        add('warning', 'worktree_unreadable', '工作树信息读不到：%s' % exc)

    errors = sum(1 for check in checks if check['level'] == 'error')
    warnings = sum(1 for check in checks if check['level'] == 'warning')
    return {'root': str(root), 'store_dir': str(store_dir), 'checks': checks,
            'errors': errors, 'warnings': warnings, 'ok': errors == 0}


def _panel_todo_items(store_dir, agents):
    """Unclosed ## T-NNN blocks from the shared and per-agent backlogs.

    Only relay parses backlog blocks; the DSH panel consumes this result.
    """
    sources = [('', store_dir / 'backlog.md')]
    sources += [(a, relay.agent_dir(store_dir, a) / 'backlog.md') for a in agents]
    items = []
    for owner, path in sources:
        try:
            text = path.read_text(encoding='utf-8')
        except OSError:
            continue
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            m = re.match(r'^## (T-[0-9]+)[ \t]*$', lines[i].strip())
            if not m:
                i += 1
                continue
            item = {'id': m.group(1), 'title': '', 'status': '', 'owner': owner}
            i += 1
            while i < len(lines) and not lines[i].startswith('## '):
                s = lines[i].strip()
                if s.startswith('- 事项：'):
                    item['title'] = s[len('- 事项：'):].strip()
                elif s.startswith('- 状态：'):
                    item['status'] = s[len('- 状态：'):].strip()
                i += 1
            items.append(item)
    return {'count': len(items), 'items': items[:20]}


def _panel_card_row(card):
    header = card.get('header') or {}
    body = (card.get('body') or '').strip()
    lines = body.splitlines()
    title = ''
    if lines and lines[0].startswith('#'):
        title = lines[0].lstrip('#').strip()
        body = '\n'.join(lines[1:]).strip()
    return {
        'seq': header.get('seq'),
        'agent': header.get('agent'),
        'stage': header.get('stage'),
        'captured_at': header.get('captured_at'),
        'session': header.get('session'),
        'semantic_chars': header.get('semantic_chars'),
        'title': title,
        'snippet': ' '.join(body.split())[:220],
    }


def panel_data(toplevel):
    """The one canonical JSON snapshot for the DSH Project Relay panel.

    This is the only place that knows .project-relay file formats for the
    panel. The DSH plugin runs relay panel-data and renders the JSON.
    Read-only: no writes, no locks.
    """
    root = Path(relay.git_toplevel(toplevel)).resolve()
    store_dir = relay.store_dir_for(root)
    if not store_dir.is_dir():
        raise relay.RelayError('项目尚未建仓：%s' % store_dir)
    agents = relay.list_agents(store_dir)
    project = {}
    try:
        project = read_json(store_dir / relay.PROJECT_FILE) or {}
    except ValueError:
        project = {}
    goal_text = ''
    try:
        goal_text = (store_dir / 'goal.md').read_text(encoding='utf-8')
    except OSError:
        pass
    goal_summary = ''
    for line in goal_text.splitlines():
        s = line.strip()
        if s.startswith('一句话'):
            goal_summary = s.split('：', 1)[-1].strip()
            break
    if not goal_summary:
        for line in goal_text.splitlines():
            s = line.strip()
            if s and not s.startswith('#'):
                goal_summary = s
                break

    agent_rows = []
    for agent in agents:
        rec = relay.read_status(store_dir, agent) or {}
        agent_rows.append({
            'agent': agent,
            'doing': rec.get('doing'),
            'next': rec.get('next'),
            'blocked': rec.get('blocked'),
            'updated_at': rec.get('updated_at'),
            'session': rec.get('session'),
        })

    cards = []
    card_errors = []
    for agent in agents:
        try:
            owned = list_session_cards(relay.agent_dir(store_dir, agent), errors=card_errors)
        except Exception:
            owned = []
        for card in owned:
            row = _panel_card_row(card)
            if row.get('agent') is None:
                row['agent'] = agent
            cards.append(row)
    cards.sort(key=lambda c: (str(c.get('captured_at') or ''), c.get('seq') or 0), reverse=True)

    doc = doctor(root)
    health = {
        'ok': doc.get('ok', False),
        'errors': doc.get('errors', 0),
        'warnings': doc.get('warnings', 0),
        'issues': [c for c in doc.get('checks', []) if c.get('level') in ('warning', 'error')],
    }

    try:
        stats = _stats_module()
        fuse = stats.compute_fuse(store_dir)
        rows = [r for r in stats.summarize_rows(store_dir) if not r.get('noop')]
        rows += stats.session_card_rows(store_dir)
        cost = dict(fuse)
        cost['has_data'] = bool(rows)
        cost['row_count'] = len(rows)
    except Exception as exc:
        cost = {'has_data': False, 'row_count': 0, 'month_llm_tokens': None,
                'monthly_cap': None, 'error': str(exc)}

    return {
        'kind': 'project-relay-panel-data',
        'version': 1,
        'generated_at': utc(),
        'root': str(root),
        'store_dir': str(store_dir),
        'project': {'name': project.get('name') or root.name,
                    'project_id': project.get('project_id'),
                    'schema_version': project.get('schema_version')},
        'goal_summary': goal_summary,
        'agents': agent_rows,
        'todos': _panel_todo_items(store_dir, agents),
        'cards': cards[:20],
        'card_errors': card_errors,
        'health': health,
        'cost': cost,
    }


def render_doctor(result):
    """Human-readable relay doctor output."""
    labels = {'ok': '[OK]', 'info': '[..]', 'warning': '[WARN]', 'error': '[ERR]'}
    lines = ['项目体检：' + result['root']]
    for check in result.get('checks', []):
        lines.append('%s %s' % (labels.get(check.get('level'), '[?]'), check.get('message')))
    lines.append('结果：%d 个错误，%d 个警告' % (result.get('errors', 0),
                                                result.get('warnings', 0)))
    return '\n'.join(lines)


def cross_agent_check(store_dir, agents=None):
    """Compare per-agent memory facts; return {'conflicts': [...], 'facts': {agent: {...}}}.

    A conflict is one fact key with different values across agents.
    Read-only.
    """
    if agents is None:
        agents = list(relay.list_agents(store_dir))
    facts = {}
    for agent in agents:
        path = relay.agent_dir(store_dir, agent) / 'memory.md'
        text = path.read_text(encoding='utf-8') if path.exists() else ''
        facts[agent] = parse_memory_facts(text)
    # Latest cards participate as separate claims, not as silent updates to
    # long-term memory. A memory/card disagreement therefore stays visible
    # for user adjudication instead of letting the newer file win.
    for card in latest_session_cards(store_dir, agents):
        agent = card['header'].get('agent')
        card_facts = _session_card_facts(card)
        if agent and card_facts:
            facts[str(agent) + '（会话卡）'] = card_facts
    by_key = {}
    for agent, f in facts.items():
        for key, value in f.items():
            by_key.setdefault(key, {})[agent] = value
    conflicts = []
    for key in sorted(by_key):
        values = by_key[key]
        distinct = sorted(set(values.values()))
        if len(distinct) > 1:
            conflicts.append({'key': key,
                              'values': {a: values[a] for a in sorted(values)}})
    return {'conflicts': conflicts, 'facts': facts}


def render_cross_section(check):
    """One section for the resume: where the agents' memories contradict."""
    if not check['conflicts']:
        return '跨 Agent 核对\n各来源无矛盾。'
    lines = ['跨 Agent 核对', '各来源互相矛盾的地方（不自动选择任何一方）：']
    for c in check['conflicts']:
        parts = ['%s 说 %s' % (a, v) for a, v in c['values'].items()]
        lines.append('  - [待用户确认] %s：%s' % (c['key'], '，'.join(parts)))
    return '\n'.join(lines)
