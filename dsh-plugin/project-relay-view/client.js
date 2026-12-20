window.__ModuleLoader__.load({
  id: '@local/project-relay-view',
  factory(require) {
    const React = require('react')
    const h = React.createElement

    const S = {
      page: { maxWidth: 920, margin: '0 auto', padding: '20px 24px 48px', height: '100%', overflowY: 'auto', boxSizing: 'border-box', color: 'var(--dsw-alias-label-primary)' },
      h1: { fontSize: 20, fontWeight: 600, margin: '0 0 4px' },
      sub: { color: 'var(--dsw-alias-label-secondary)', fontSize: 12 },
      card: { border: '1px solid var(--dsw-alias-border-l1)', borderRadius: 8, padding: '12px 14px', marginTop: 12, background: 'var(--dsw-alias-bg-layer-1)' },
      sectionTitle: { fontSize: 13, fontWeight: 600, color: 'var(--dsw-alias-label-secondary)', margin: '0 0 8px' },
      heroName: { fontSize: 16, fontWeight: 600 },
      goal: { fontSize: 14, lineHeight: 1.6, marginTop: 4 },
      row: { display: 'flex', alignItems: 'baseline', gap: 8, margin: '4px 0' },
      agentRow: { display: 'grid', gridTemplateColumns: '110px minmax(160px, 2fr) minmax(110px, 1.2fr) minmax(90px, 1fr) 140px', gap: 8, alignItems: 'baseline', padding: '6px 0', borderTop: '1px solid var(--dsw-alias-border-l1)' },
      colHead: { fontSize: 11, color: 'var(--dsw-alias-label-secondary)' },
      name: { fontWeight: 600 },
      dim: { color: 'var(--dsw-alias-label-secondary)', fontSize: 12 },
      ok: { color: 'var(--dsw-alias-state-success-primary)' },
      warn: { color: 'var(--dsw-alias-state-warn-primary)' },
      err: { color: 'var(--dsw-alias-state-error-primary)' },
      button: { border: '1px solid var(--dsw-alias-border-l2)', background: 'var(--dsw-alias-bg-layer-2)', color: 'var(--dsw-alias-label-primary)', borderRadius: 6, padding: '4px 12px', cursor: 'pointer' },
      banner: { border: '1px solid var(--dsw-alias-state-warn-primary)', background: 'var(--dsw-alias-bg-layer-2)', borderRadius: 8, padding: '8px 12px', marginTop: 12, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' },
      pre: { whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: 12, margin: 0 },
      details: { marginTop: 16, color: 'var(--dsw-alias-label-secondary)', fontSize: 12 },
    }

    function fmtTime(s) {
      if (!s) return '—'
      try { return new Date(s).toLocaleString() } catch (e) { return String(s) }
    }

    function errorText(code) {
      if (code === 'no_session') return '没有拿到当前会话 ID，无法读取档案。'
      if (code === 'panel_data_unavailable') return '找不到 relay 脚本，无法读取档案。'
      return '读取档案失败，请重试。'
    }

    function useProjectRelay(sessionId, projectPath) {
      const [tick, setTick] = React.useState(0)
      const [state, setState] = React.useState({ data: null, busy: true, error: null, at: null })
      React.useEffect(function () {
        let alive = true
        setState(function (s) { return Object.assign({}, s, { busy: true, error: null }) })
        let url = '/api/project-relay/view?sessionId=' + encodeURIComponent(sessionId || '')
        if (projectPath) url += '&project=' + encodeURIComponent(projectPath)
        fetch(url, { credentials: 'same-origin' })
          .then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json() })
          .then(function (j) { if (alive) setState({ data: j, busy: false, error: null, at: Date.now() }) })
          .catch(function (e) { if (alive) setState(function (s) { return Object.assign({}, s, { busy: false, error: String(e && e.message || e) }) }) })
        return function () { alive = false }
      }, [sessionId, tick, projectPath])
      return [state, function () { setTick(function (t) { return t + 1 }) }]
    }

    function ErrorBox(props) {
      return h('div', { style: S.card, role: 'alert' },
        h('div', { style: S.err }, props.title || '读取失败，请重试。'),
        h('div', { style: Object.assign({}, S.row, { marginTop: 8 }) },
          h('button', { type: 'button', style: S.button, onClick: props.retry }, '重试')),
        props.detail ? h('details', null, h('summary', { style: S.dim }, '详情'), h('pre', { style: S.pre }, String(props.detail))) : null)
    }

    function AgentLine(props) {
      const a = props.agent
      return h('div', { style: S.agentRow },
        h('span', { style: S.name }, a.agent),
        h('span', null, a.doing || '未登记'),
        h('span', { style: S.dim }, a.next || '—'),
        h('span', { style: a.blocked ? S.err : S.dim }, a.blocked || '—'),
        h('span', { style: S.dim }, fmtTime(a.updated_at)))
    }

    function detailBlocks(d) {
      const proj = d.project || {}
      const agents = d.agents || []
      const todos = d.todos || { count: 0, items: [] }
      const cards = d.cards || []
      const health = d.health || {}
      const cost = d.cost || {}
      const blocks = []

      blocks.push(h('div', { style: S.card, key: 'goal' },
        h('div', { style: S.heroName }, proj.name || d.root),
        d.goal_summary ? h('div', { style: S.goal }, d.goal_summary) : h('div', { style: S.dim }, '（还没有总目标）')))

      blocks.push(h('div', { style: S.card, key: 'agents' },
        h('h2', { style: S.sectionTitle }, '正在做什么'),
        agents.length === 0
          ? h('div', { style: S.dim }, '还没有 Agent 目录。')
          : [h('div', { style: Object.assign({}, S.agentRow, { borderTop: 'none', paddingTop: 0 }) },
              h('span', { style: S.colHead }, 'Agent'), h('span', { style: S.colHead }, '正在做什么'),
              h('span', { style: S.colHead }, '下一动作'), h('span', { style: S.colHead }, '阻塞'), h('span', { style: S.colHead }, '登记时间'))]
            .concat(agents.map(function (a) { return h(AgentLine, { agent: a, key: a.agent }) }))))

      blocks.push(h('div', { style: S.card, key: 'todos' },
        h('h2', { style: S.sectionTitle }, '待办 ' + todos.count + ' 条'),
        todos.items.length === 0 ? h('div', { style: S.dim }, '暂无未闭环待办') : todos.items.map(function (t) {
          return h('div', { style: S.row, key: t.id }, h('span', { style: S.name }, t.id), h('span', null, t.title || '（无标题）'))
        })))

      blocks.push(h('div', { style: S.card, key: 'cards' },
        h('h2', { style: S.sectionTitle }, '最近会话卡 ' + cards.length + ' 张'),
        cards.length === 0 ? h('div', { style: S.dim }, '暂无会话卡') : cards.map(function (c) {
          return h('div', { key: String(c.agent || '') + '-' + c.seq, style: { padding: '6px 0', borderTop: '1px solid var(--dsw-alias-border-l1)' } },
            h('div', { style: S.row }, h('span', { style: S.name }, 'card-' + String(c.seq).padStart(4, '0')), h('span', { style: S.dim }, (c.agent || '') + ' · ' + (c.stage || '') + ' · ' + fmtTime(c.captured_at) + ' · ' + (c.semantic_chars || 0) + ' 字')),
            h('div', { style: S.dim }, c.snippet))
        })))

      blocks.push(h('div', { style: S.card, key: 'health' },
        h('h2', { style: S.sectionTitle }, '健康'),
        health.ok === true ? h('div', { style: S.ok }, '✓ 体检通过：' + health.errors + ' 个错误，' + health.warnings + ' 个警告')
          : h('div', { style: S.err }, '✗ 体检不通过：' + health.errors + ' 个错误，' + health.warnings + ' 个警告'),
        (health.issues || []).map(function (it, i) {
          return h('div', { style: it.level === 'error' ? S.err : S.warn, key: i }, it.message)
        })))

      blocks.push(h('div', { style: S.card, key: 'cost' },
        h('h2', { style: S.sectionTitle }, '成本'),
        cost.has_data
          ? h('div', null, '本月 LLM：' + (cost.month_llm_tokens || 0) + ' tokens' + (cost.monthly_cap != null ? ' / 上限 ' + cost.monthly_cap : '') + (cost.cap_alert ? ' · 已超软上限' : '') + '（统计 ' + (cost.row_count || 0) + ' 行）')
          : h('div', { style: S.dim }, '本月 LLM：未采集（还没有 summarize / 会话卡成本记录）')))

      blocks.push(h('details', { style: S.details, key: 'machine' },
        h('summary', null, '档案信息'),
        h('div', null, '项目 ID：' + (proj.project_id || '—')),
        h('div', null, '档案：' + (d.store_dir || '')),
        h('div', null, '生成：' + fmtTime(d.generated_at))))

      return blocks
    }

    function ProjectRelayView(props) {
      const [picked, setPicked] = React.useState(null)
      const pair = useProjectRelay(props.sessionId, picked)
      const st = pair[0], refresh = pair[1]
      const btnStyle = st.busy ? Object.assign({}, S.button, { opacity: 0.5, cursor: 'default' }) : S.button
      const head = h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 } },
        h('div', null,
          h('h1', { style: S.h1 }, 'Project Relay'),
          h('div', { style: S.sub }, (st.data && st.data.followed ? '当前会话跟进的项目：' + ((st.data.project && st.data.project.name) || st.data.root) : '来自 .project-relay 档案的会话视图') + (st.at ? ' · 更新于 ' + new Date(st.at).toLocaleTimeString() : ''))),
        h('button', { type: 'button', style: btnStyle, disabled: st.busy, onClick: refresh }, st.busy ? '刷新中…' : '刷新'))

      if (!st.data) {
        if (st.busy) return h('div', { style: S.page }, head, h('p', { style: S.dim, role: 'status' }, '加载中…'))
        return h('div', { style: S.page }, head, h(ErrorBox, { title: '读取失败，请重试。', detail: st.error, retry: refresh }))
      }

      const d = st.data
      if (!d.ok) return h('div', { style: S.page }, head, h(ErrorBox, { title: errorText(d.error), detail: d.error, retry: refresh }))
      if (!d.found) {
        const known = d.knownProjects || []
        return h('div', { style: S.page }, head,
          h('div', { style: S.card },
            h('div', { style: S.sectionTitle }, '当前会话目录没有 Project Relay 档案'),
            h('div', { style: S.dim }, '工作目录：' + (d.cwd || '（未知）')),
            h('div', { style: S.dim }, '在项目根运行 relay init，或把工作目录切到一个有 .project-relay 的项目。')),
          known.length === 0 ? null : h('div', { style: S.card },
            h('div', { style: S.sectionTitle }, '本机已知的最近项目（不是当前会话的档案，点击后才显示）'),
            known.map(function (k) {
              return h('div', { style: S.row, key: k.path },
                h('span', { style: S.name }, k.name || k.path),
                h('span', { style: S.dim }, k.path),
                h('button', { type: 'button', style: S.button, onClick: function () { setPicked(k.path) } }, '查看'))
            })))
      }

      return h('div', { style: S.page }, head,
        st.error ? h('div', { style: Object.assign({}, S.warn, { marginTop: 8 }) }, '刷新失败，仍显示上次数据。') : null,
        d.fallback ? h('div', { style: S.banner },
          h('span', null, '⚠ 非当前会话档案：你正在看「' + ((d.project && d.project.name) || d.root) + '」（' + d.root + '）。当前会话目录：' + (d.cwd || '未知') + '。'),
          h('button', { type: 'button', style: S.button, onClick: function () { setPicked(null) } }, '返回当前会话')) : null,
        detailBlocks(d))
    }

    function ProjectRelayMain() {
      const [picked, setPicked] = React.useState(null)
      const pair = useProjectRelay(undefined, picked)
      const st = pair[0], refresh = pair[1]
      const d = st.data
      if (!st.data) {
        if (st.busy) return h('div', { style: S.page }, h('h1', { style: S.h1 }, 'Project Relay 总览'), h('p', { style: S.dim, role: 'status' }, '加载中…'))
        return h('div', { style: S.page }, h('h1', { style: S.h1 }, 'Project Relay 总览'), h(ErrorBox, { title: '读取失败，请重试。', detail: st.error, retry: refresh }))
      }
      if (!d.ok) return h('div', { style: S.page }, h('h1', { style: S.h1 }, 'Project Relay 总览'), h(ErrorBox, { title: errorText(d.error), detail: d.error, retry: refresh }))
      if (!d.found) {
        const known = d.knownProjects || []
        return h('div', { style: S.page },
          h('h1', { style: S.h1 }, 'Project Relay 总览'),
          h('div', { style: S.sub }, '本机登记的所有 Project Relay 项目（不跟当前会话走）'),
          known.length === 0 ? h('div', { style: S.card }, h('div', { style: S.dim }, '本机还没有登记的 Project Relay 项目。'))
            : h('div', { style: S.card },
                h('h2', { style: S.sectionTitle }, '本机项目 ' + known.length + ' 个'),
                known.map(function (k) {
                  return h('div', { style: S.row, key: k.path },
                    h('button', { type: 'button', style: S.button, onClick: function () { setPicked(k.path) } }, k.name || k.path),
                    h('span', { style: S.dim }, k.path))
                })))
      }
      return h('div', { style: S.page },
        h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center' } },
          h('div', null, h('h1', { style: S.h1 }, 'Project Relay 总览'), h('div', { style: S.sub }, '本机项目'))
          , h('button', { type: 'button', style: S.button, onClick: function () { setPicked(null); refresh() } }, '全部项目')),
        detailBlocks(d))
    }

    function ProjectRelayPanel(props) {
      const pair = useProjectRelay(props.sessionId)
      const st = pair[0]
      if (!st.data || !st.data.ok || !st.data.found) return null
      const d = st.data
      const a0 = (d.agents || [])[0]
      const card0 = (d.cards || [])[0]
      return h('div', null,
        h('div', { style: S.dim }, (d.project && d.project.name) || d.root),
        a0 && a0.doing ? h('div', null, a0.doing + (a0.next ? '（下一动作：' + a0.next + '）' : '')) : h('div', { style: S.dim }, '未登记「正在做什么」'),
        h('div', { style: S.dim }, '待办 ' + ((d.todos && d.todos.count) || 0) + ' 条' + (card0 ? ' · 最新 card-' + String(card0.seq).padStart(4, '0') : ' · 暂无会话卡')))
    }

    function SidebarIcon() {
      return h('svg', { width: 18, height: 18, viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', strokeWidth: 1.8, strokeLinecap: 'round', 'aria-hidden': true },
        h('circle', { cx: 5, cy: 12, r: 2.5 }),
        h('circle', { cx: 19, cy: 12, r: 2.5 }),
        h('path', { d: 'M7.5 12h9' }))
    }

    return {
      inject: ['slots'],
      apply(ctx) {
        ctx.slots.inject('conversation.view', function () {
          return ctx.slots.register({ name: 'conversation.view', id: 'project-relay-view', order: 30, label: function () { return 'Project Relay' } }, ProjectRelayView)
        })
        ctx.slots.inject('conversation.session.panel.section', function () {
          return ctx.slots.register({ name: 'conversation.session.panel.section', id: 'project-relay-view', order: 120, label: function () { return 'Project Relay' } }, ProjectRelayPanel)
        })
        ctx.slots.inject('sidebar.panellist', function () {
          return ctx.slots.register({ name: 'sidebar.panellist', id: 'project-relay-view', order: 30, label: function () { return 'Project Relay' } }, SidebarIcon)
        })
        ctx.slots.inject('main', function () {
          return ctx.slots.register({ name: 'main', key: 'project-relay-view' }, ProjectRelayMain)
        })
      },
    }
  },
})
