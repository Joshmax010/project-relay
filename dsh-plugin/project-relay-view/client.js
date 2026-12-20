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
      row: { display: 'flex', alignItems: 'baseline', gap: 8, margin: '4px 0' },
      name: { fontWeight: 600 },
      dim: { color: 'var(--dsw-alias-label-secondary)', fontSize: 12 },
      ok: { color: 'var(--dsw-alias-state-success-primary)' },
      warn: { color: 'var(--dsw-alias-state-warn-primary)' },
      err: { color: 'var(--dsw-alias-state-error-primary)' },
      button: { border: '1px solid var(--dsw-alias-border-l2)', background: 'var(--dsw-alias-bg-layer-2)', color: 'var(--dsw-alias-label-primary)', borderRadius: 6, padding: '4px 12px', cursor: 'pointer' },
      banner: { border: '1px solid var(--dsw-alias-state-warn-primary)', background: 'var(--dsw-alias-bg-layer-2)', borderRadius: 8, padding: '8px 12px', marginTop: 12, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' },
      pre: { whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: 12, margin: 0 },
    }

    function fmtTime(s) {
      if (!s) return '—'
      try { return new Date(s).toLocaleString() } catch (e) { return String(s) }
    }

    function errorText(code) {
      if (code === 'no_session') return '没有拿到当前会话 ID，无法读取档案。'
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

    function StatusBlock(props) {
      const s = props.status
      return h('div', { style: S.row, key: s.agent },
        h('span', { style: S.name }, s.agent),
        h('span', null, s.doing || '（未填）'),
        s.next ? h('span', { style: S.dim }, '下一动作：' + s.next) : null,
        s.blocked ? h('span', { style: S.err }, '阻塞：' + s.blocked) : null,
        h('span', { style: S.dim }, fmtTime(s.updated_at)))
    }

    function ErrorBox(props) {
      return h('div', { style: S.card, role: 'alert' },
        h('div', { style: S.err }, props.title || '读取失败，请重试。'),
        h('div', { style: Object.assign({}, S.row, { marginTop: 8 }) },
          h('button', { type: 'button', style: S.button, onClick: props.retry }, '重试')),
        props.detail ? h('details', null, h('summary', { style: S.dim }, '详情'), h('pre', { style: S.pre }, String(props.detail))) : null)
    }

    function ProjectRelayView(props) {
      const [picked, setPicked] = React.useState(null)
      const pair = useProjectRelay(props.sessionId, picked)
      const st = pair[0], refresh = pair[1]
      const btnStyle = st.busy ? Object.assign({}, S.button, { opacity: 0.5, cursor: 'default' }) : S.button
      const head = h('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 } },
        h('div', null,
          h('h1', { style: S.h1 }, 'Project Relay'),
          h('div', { style: S.sub }, '来自 .project-relay 档案的会话视图' + (st.at ? ' · 更新于 ' + new Date(st.at).toLocaleTimeString() : ''))),
        h('button', { type: 'button', style: btnStyle, disabled: st.busy, onClick: refresh }, st.busy ? '刷新中…' : '刷新'))

      if (!st.data) {
        if (st.busy) return h('div', { style: S.page }, head, h('p', { style: S.dim, role: 'status' }, '加载中…'))
        return h('div', { style: S.page }, head, h(ErrorBox, { title: '读取失败，请重试。', detail: st.error, retry: refresh }))
      }

      const d = st.data
      if (!d.ok) {
        return h('div', { style: S.page }, head,
          h(ErrorBox, { title: errorText(d.error), detail: d.error, retry: refresh }))
      }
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

      const proj = d.project || {}
      const integ = d.integrity || {}
      const cost = d.cost || {}
      const cards = d.cards || []
      const statuses = d.statuses || []
      const todos = d.todos || { count: 0, items: [] }
      return h('div', { style: S.page }, head,
        st.error ? h('div', { style: Object.assign({}, S.warn, { marginTop: 8 }) }, '刷新失败，仍显示上次数据。') : null,
        d.fallback ? h('div', { style: S.banner },
          h('span', null, '⚠ 非当前会话档案：你正在看「' + (proj.name || d.root) + '」（' + d.root + '）。当前会话目录：' + (d.cwd || '未知') + '。'),
          h('button', { type: 'button', style: S.button, onClick: function () { setPicked(null) } }, '返回当前会话')) : null,
        h('div', { style: S.card },
          h('div', { style: S.row }, h('span', { style: S.name }, proj.name || d.root), h('span', { style: S.dim }, '项目 ID：' + (proj.project_id || '—'))),
          h('div', { style: S.dim }, '档案：' + d.archive),
          d.goal ? h('div', { style: S.dim }, '总目标：' + d.goal) : null),
        h('div', { style: S.card },
          h('h2', { style: S.sectionTitle }, '正在做什么'),
          statuses.length === 0
            ? h('div', { style: S.dim }, '还没有人登记。让 Agent 运行 relay status set --agent <名> --doing "…"')
            : statuses.map(function (s) { return h(StatusBlock, { status: s, key: s.agent }) })),
        h('div', { style: S.card },
          h('h2', { style: S.sectionTitle }, '待办 ' + todos.count + ' 条'),
          todos.items.length === 0 ? h('div', { style: S.dim }, '暂无未闭环待办') : todos.items.map(function (t) {
            return h('div', { style: S.row, key: t.id }, h('span', { style: S.name }, t.id), h('span', null, t.title || '（无标题）'))
          })),
        h('div', { style: S.card },
          h('h2', { style: S.sectionTitle }, '最近会话卡 ' + cards.length + ' 张'),
          cards.length === 0 ? h('div', { style: S.dim }, '暂无会话卡') : cards.map(function (c) {
            return h('div', { key: c.seq, style: { padding: '6px 0', borderTop: '1px solid var(--dsw-alias-border-l1)' } },
              h('div', { style: S.row }, h('span', { style: S.name }, 'card-' + String(c.seq).padStart(4, '0')), h('span', { style: S.dim }, (c.stage || '') + ' · ' + fmtTime(c.captured_at) + ' · ' + (c.semantic_chars || 0) + ' 字')),
              h('div', { style: S.dim }, c.snippet))
          })),
        h('div', { style: S.card },
          h('h2', { style: S.sectionTitle }, '健康'),
          integ.ok === true ? h('div', { style: S.ok }, '✓ 校验清单匹配（' + integ.checked + ' 个文件）')
            : integ.ok === false ? h('div', { style: S.err }, '✗ 校验清单不符：' + (integ.mismatches || []).concat(integ.missing || []).join('、'))
            : h('div', { style: S.warn }, '没有校验清单')),
        h('div', { style: S.card },
          h('h2', { style: S.sectionTitle }, '成本'),
          h('div', null, '本月 LLM：' + (cost.month_tokens || 0) + ' tokens' + (cost.monthly_cap != null ? ' / 上限 ' + cost.monthly_cap : ''))))
    }

    function ProjectRelayPanel(props) {
      const pair = useProjectRelay(props.sessionId)
      const st = pair[0]
      if (!st.data || !st.data.ok || !st.data.found) return null
      const d = st.data
      const s0 = (d.statuses || [])[0]
      const card0 = (d.cards || [])[0]
      return h('div', null,
        h('div', { style: S.dim }, (d.project && d.project.name) || d.root),
        s0 ? h('div', null, s0.doing + (s0.next ? '（下一动作：' + s0.next + '）' : '')) : h('div', { style: S.dim }, '未登记「正在做什么」'),
        h('div', { style: S.dim }, '待办 ' + ((d.todos && d.todos.count) || 0) + ' 条' + (card0 ? ' · 最新 card-' + String(card0.seq).padStart(4, '0') : ' · 暂无会话卡')))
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
      },
    }
  },
})
