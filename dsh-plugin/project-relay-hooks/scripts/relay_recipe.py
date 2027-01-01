#!/usr/bin/env python3
"""DeepSeek Harness recipe install/uninstall and recipe state (S7 split from relay_flow)."""
from pathlib import Path
import shutil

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
read_json = relay.read_json
require = relay.require
save = relay.save
utc = relay.utc



def _recipe_state_path(store_dir, tool):
    """Install record for one tool: agents/<tool>/recipe.json.

    The record lives in the tool's own agent directory, so uninstalling
    one tool can never touch another tool's install.
    """
    return relay.agent_dir(store_dir, tool) / 'recipe.json'


def _save_recipe_state(store_dir, tool, state):
    path = _recipe_state_path(store_dir, tool)
    path.parent.mkdir(parents=True, exist_ok=True)
    save(path, state)


def _load_recipe_state(store_dir, tool):
    path = _recipe_state_path(store_dir, tool)
    return read_json(path) if path.exists() else None


def install_deepseek_harness(toplevel, target_root=None, home_dir=None):
    """Install the DeepSeek Harness (DSH) recipe where DSH actually scans.

    DSH scans <repo>/.dsh/skills and <repo>/.agents/skills at project level,
    and ~/.dsh/skills and ~/.agents/skills at user level. The public recipe
    defaults to the project-level <repo>/.dsh/skills/project-relay; the
    --target-root and --home options select another project or a user-level
    install. The old .deepseek-harness/skills path was never scanned.
    """
    toplevel = relay.main_worktree(toplevel)
    store_dir = relay.resolve_store_dir(toplevel)
    if home_dir:
        base = Path(home_dir).expanduser().resolve()
        skill_dir = base / '.agents' / 'skills' / 'project-relay'
        location = '~/.agents/skills/project-relay'
    else:
        base = Path(target_root).expanduser().resolve() if target_root else toplevel
        skill_dir = base / '.dsh' / 'skills' / 'project-relay'
        location = '<repo>/.dsh/skills/project-relay'
    dest = skill_dir / 'SKILL.md'
    _copy_skill_payload(skill_dir)
    missing = _skill_payload_missing(skill_dir)
    require(not missing, '技能包自检失败，缺少：%s' % '、'.join(missing))
    _save_recipe_state(store_dir, 'deepseek-harness',
                       {'tool': 'deepseek-harness', 'installed_at': utc(),
                        'source': 'installed', 'skill_dir': str(skill_dir),
                        'skill_path': str(dest)})
    return {'tool': 'deepseek-harness', 'installed_at': utc(), 'source': 'installed',
            'skill_dir': str(skill_dir), 'skill_path': str(dest), 'installed': True,
            'self_check': {'ok': True, 'missing': []},
            'note': '已装到 DeepSeek Harness（%s）' % location,
            'message': '已装到 DeepSeek Harness（%s）' % location}


def _skill_dir_for_uninstall(raw, toplevel):
    """Validate an install record before deleting anything.

    recipe.json is device-local and never imported, but a corrupted record
    must not turn uninstall into an arbitrary-directory delete. Only the
    DSH skill layout (root/.dsh/skills/project-relay or
    home/.agents/skills/project-relay) is accepted.
    """
    skill_dir = Path(raw).expanduser()
    if not skill_dir.is_absolute():
        skill_dir = Path(toplevel) / skill_dir
    skill_dir = skill_dir.resolve()
    require(skill_dir.name == 'project-relay'
            and skill_dir.parent.name == 'skills'
            and skill_dir.parent.parent.name in ('.dsh', '.agents'),
            '拒绝卸载：安装记录中的 skill_dir 不是合法的 DSH 技能目录：%s' % raw)
    return skill_dir


def uninstall_deepseek_harness(toplevel):
    """Remove the DeepSeek Harness skill directory and its install record."""
    toplevel = relay.main_worktree(toplevel)
    store_dir = relay.resolve_store_dir(toplevel)
    state = _load_recipe_state(store_dir, 'deepseek-harness')
    require(state is not None, '未找到 DeepSeek Harness 配方安装记录')
    raw = (state or {}).get('skill_dir')
    if raw:
        skill_dir = _skill_dir_for_uninstall(raw, toplevel)
    else:
        skill_dir = toplevel / '.dsh' / 'skills' / 'project-relay'
    if skill_dir.is_dir():
        shutil.rmtree(skill_dir)
    _recipe_state_path(store_dir, 'deepseek-harness').unlink(missing_ok=True)
    return {'removed': str(skill_dir), 'skill_dir': str(skill_dir),
            'message': '已从 DeepSeek Harness 卸载'}


def _inject_agent_created(skill_md):
    """Inject `agent_created: true` into SKILL.md frontmatter (WorkBuddy).

    Only the packaged copy gets it, so WorkBuddy itself may edit the
    installed skill; the repo's own SKILL.md stays clean. Requires the
    frontmatter to carry `name: project-relay`.
    """
    lines = skill_md.splitlines(keepends=True)
    require(lines and lines[0].rstrip('\n') == '---',
            'SKILL.md 没有 frontmatter：无法注入 agent_created')
    for i, line in enumerate(lines[1:], start=1):
        if line.startswith('name:'):
            require(line.rstrip('\n') == 'name: project-relay',
                    '打包要求 name: project-relay，实际是：' + line.rstrip('\n'))
            lines.insert(i + 1, 'agent_created: true\n')
            return ''.join(lines)
        if line.rstrip('\n') == '---':
            break
    raise RelayError('SKILL.md frontmatter 里没有 name 行：无法注入 agent_created')


def _facade():
    return sys.modules.get('relay_flow') or relay.load_sibling('relay_flow')


def _copy_skill_payload(skill_dir):
    return _facade()._copy_skill_payload(skill_dir)


def _skill_payload_missing(skill_dir):
    return _facade()._skill_payload_missing(skill_dir)
