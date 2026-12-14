const $ = (query, root = document) => root.querySelector(query);
const $$ = (query, root = document) => [...root.querySelectorAll(query)];
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const state = {
  sessions: [], tickets: [], activeId: null, details: null, filter: 'all',
  contextTab: '客户资料', search: '', summary: null, showAllOrders: false,
  knowledge: null, kbTab: 'all', kbQuery: '', kbDocs: [], kbActiveDoc: null,
  settings: null, quickReplies: [], agentStatus: localStorage.getItem('shiguang-agent-status') || '在线',
  ticketStatus: '', ticketCategory: '', ticketQuery: '', ticketPriority: '', ticketAssignee: '',
  ticketOverdue: false, ticketPage: 1, ticketPageSize: 20, ticketView: 'queue',
  ticketDetail: null, ticketMeta: null, ticketStats: null, ticketTotal: 0, ticketPages: 1,
  suggestions: [], suggestionSource: 'manual', copilot: null, copilotResult: null,
};
const avatarColors = ['', 'orange', 'blue', 'rose'];
const statusClass = status => status === '在线' ? 'online' : status === '处理中' ? 'processing' : '';
const intentLabels = {presale: '售前', aftersale: '售后', ticket: '工单', complaint: '投诉/人工', chitchat: '闲聊', human: '人工', note: '内部备注'};
const statusLabels = {pending: '待付款', paid: '待发货', shipped: '已发货', completed: '已完成', refunding: '退款中', closed: '已关闭'};

function toast(text) {
  const el = $('#toast');
  el.textContent = text;
  el.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove('show'), 2600);
}

async function api(path, options = {}) {
  const response = await fetch(path, {headers: {'Content-Type': 'application/json', ...(options.headers || {})}, ...options});
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || '请求失败');
  }
  return response.json();
}

async function refresh() {
  const data = await api('/api/overview');
  state.sessions = data.sessions;
  state.tickets = data.tickets;
  state.knowledge = data.knowledge;
  $('#count-all').textContent = state.sessions.length;
  $('#count-waiting').textContent = state.sessions.filter(s => s.status === '待接入').length;
  $('#count-active').textContent = state.sessions.filter(s => s.status === '处理中').length;
  renderSessions();
  renderTicketsCount();
  renderAgentStatus();
  if (!$('#ticket-overlay').hidden) {
    await loadTicketStats();
    await loadTicketQueue();
  }
  if (state.activeId) {
    const exists = state.sessions.some(s => s.session_id === state.activeId);
    if (exists) await openSession(state.activeId, false);
  } else if (state.sessions.length) {
    await openSession(state.sessions[0].session_id, false);
  }
}

function renderTicketsCount() {
  const active = state.tickets.filter(t => t.status !== '已解决').length;
  $('#tickets-nav').title = `工单管理 · ${active} 个待处理`;
}

function renderSessions() {
  const root = $('#conversation-list');
  const keyword = state.search.toLowerCase();
  const filtered = state.sessions.filter(s => (state.filter === 'all' || s.status === state.filter) && `${s.name} ${s.preview} ${s.channel}`.toLowerCase().includes(keyword));
  if (!filtered.length) {
    root.innerHTML = '<div class="empty-state">没有匹配的会话</div>';
    return;
  }
  root.innerHTML = filtered.map((s, i) => `
    <article class="conversation-item ${s.session_id === state.activeId ? 'active' : ''}" data-id="${esc(s.session_id)}">
      <div class="customer-avatar ${avatarColors[i % 4]}">${esc(s.name.slice(0, 1))}</div>
      <div class="conversation-body">
        <div class="conversation-top"><div><span class="customer-name">${esc(s.name)}</span><span class="channel-label">${esc(s.channel)}</span></div><span class="conversation-time">${esc(s.updated_at)}</span></div>
        <div class="conversation-preview">${esc(s.preview || '暂无消息')}</div>
        <div class="conversation-bottom"><span class="status-pill ${statusClass(s.status)}">${esc(s.status)}</span><span class="conversation-time">${esc(s.level)}</span></div>
      </div>
    </article>`).join('');
  $$('.conversation-item', root).forEach(el => el.addEventListener('click', () => openSession(el.dataset.id)));
}

async function openSession(id, scroll = true) {
  state.activeId = id;
  state.details = await api(`/api/sessions/${encodeURIComponent(id)}`);
  state.summary = null;
  state.copilot = null;
  state.copilotResult = null;
  state.showAllOrders = false;
  closeMenus();
  renderSessions();
  renderHeader();
  renderMessages(scroll);
  renderContext();
  await refreshSuggestions();
}

function renderHeader() {
  const s = state.details.session;
  $('#chat-header').innerHTML = `
    <button class="header-action back-mobile" id="back-mobile">←</button>
    <div class="customer-avatar">${esc(s.name.slice(0, 1))}</div>
    <div><div class="chat-title">${esc(s.name)} <span class="channel-label">${esc(s.channel)}</span></div>
    <div class="chat-subtitle">客户 ID ${s.user_id} · ${esc(s.level)}会员 · ${esc(s.phone)}</div></div>
    <div class="header-spacer"></div>
    ${s.status === '处理中' ? '<button class="header-action primary" id="resolve-session">结束接待</button>' : '<button class="header-action" id="takeover">接管会话</button>'}
    <button class="header-action" id="more-actions">···</button>`;
  $('#takeover')?.addEventListener('click', async () => {
    await api(`/api/sessions/${encodeURIComponent(state.activeId)}/takeover`, {method: 'POST'});
    await refresh();
    toast('已接管会话');
  });
  $('#resolve-session')?.addEventListener('click', async () => {
    await api(`/api/sessions/${encodeURIComponent(state.activeId)}/resolve`, {method: 'POST'});
    await refresh();
    toast('接待已结束，会话交还 Agent');
  });
  $('#back-mobile')?.addEventListener('click', () => $('.layout').classList.remove('chat-open'));
  $('#more-actions')?.addEventListener('click', event => openMenu(event.currentTarget, [
    {label: '添加内部备注', icon: '▤', onClick: addNote},
    {label: '复制会话摘要', icon: '⧉', onClick: copySummary},
    {label: '转回人工队列', icon: '⇄', onClick: transferToHuman},
    {label: '查看客户订单', icon: '▦', onClick: () => { state.contextTab = '订单信息'; renderContext(); }},
    {label: '刷新当前会话', icon: '↻', onClick: () => openSession(state.activeId)},
    {label: '标记已解决', icon: '✓', danger: true, onClick: resolveCurrentSession},
  ]));
}

function citationChips(meta) {
  const citations = meta?.citations || [];
  const unique = [];
  const seen = new Set();
  for (const citation of citations) {
    const key = `${citation.kind}:${citation.doc_id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    unique.push(citation);
  }
  if (!unique.length) return '';
  return `<div class="citation-row">${unique.slice(0, 4).map(c => `<span class="citation-chip" title="${esc(c.snippet || c.source)}">${esc(c.source || c.title)}</span>`).join('')}</div>`;
}

function renderMessages(scroll = true) {
  const root = $('#messages');
  const messages = state.details.messages;
  if (!messages.length) {
    root.innerHTML = '<div class="empty-state">暂无消息，开始与客户沟通</div>';
    return;
  }
  root.innerHTML = '<div class="date-divider">今天</div>' + messages.map(m => {
    if (m.role === 'note') {
      return `<div class="note-row"><div class="note-head"><span>▤ 内部备注</span><span>${esc(m.created_at || '刚刚')}</span></div><div class="note-text">${esc(m.content).replace(/\n/g, '<br>')}</div></div>`;
    }
    const meta = m.meta || {};
    const confidence = meta.confidence && meta.confidence !== 'high' ? `<span class="confidence-chip ${meta.confidence}">置信度 · ${meta.confidence === 'medium' ? '中' : '低'}</span>` : '';
    return `<div class="message-row ${m.role === 'user' ? 'user' : 'assistant'}">
      <div class="message-avatar">${m.role === 'user' ? esc(state.details.session.name.slice(0, 1)) : m.role === 'human' ? '林' : '时'}</div>
      <div class="message-content">
        <div class="message-meta">${m.role === 'user' ? esc(state.details.session.name) : m.role === 'human' ? '客服 林晓' : '拾光智能助手'} · ${esc(m.created_at || '刚刚')}</div>
        <div class="bubble">${esc(m.content).replace(/\n/g, '<br>')}</div>
        ${m.role === 'user' && m.source && m.source !== 'manual' ? `<div class="message-origin">${m.source === 'first_screen' ? '首屏推荐' : '来自猜你想问'}</div>` : ''}
        ${m.intent && m.role !== 'human' ? `<div class="message-tags"><span class="intent-chip">意图 · ${esc(intentLabels[m.intent] || m.intent)}</span>${confidence}</div>` : ''}
        ${citationChips(meta)}
      </div>
    </div>`;
  }).join('');
  if (scroll) requestAnimationFrame(() => { root.scrollTop = root.scrollHeight; });
}

function renderContext() {
  if (!state.details) return;
  const root = $('#context-content');
  const s = state.details.session;
  const orders = state.details.orders || [];
  $$('.context-tabs button').forEach(button => button.classList.toggle('active', button.textContent.trim() === state.contextTab));

  if (state.contextTab === 'AI 辅助') {
    renderCopilot(root);
    return;
  }
  if (state.contextTab === '会话摘要') {
    renderSummary(root);
    return;
  }
  if (state.contextTab === '订单信息') {
    root.innerHTML = `<div class="section-label">订单信息 <span class="muted">共 ${orders.length} 笔</span></div>
      ${orders.length ? orders.map(o => `<div class="order-card"><span class="order-status">${statusLabels[o.status] || o.status}</span><div class="order-code">${esc(o.order_id)}</div><div class="order-title">${esc(o.title)}</div><div class="order-foot"><span>${esc(o.created_at)}</span><span>¥${Number(o.amount).toFixed(2)}</span></div></div>`).join('') : '<div class="no-order">暂无关联订单</div>'}`;
    return;
  }
  const shownOrders = state.showAllOrders ? orders : orders.slice(0, 2);
  root.innerHTML = `<div class="section-label">客户资料 <button class="link-button" id="edit-profile">编辑资料</button></div>
    <div class="profile"><div class="customer-avatar">${esc(s.name.slice(0, 1))}</div><div><div class="profile-name">${esc(s.name)} <span class="channel-label">${esc(s.level)}</span></div><div class="profile-meta">客户 ID：${s.user_id}</div></div></div>
    <div class="data-list">
      <div class="data-row"><span>手机号</span><span>${esc(s.phone)}</span></div>
      <div class="data-row"><span>会员等级</span><span>${esc(s.level)}</span></div>
      <div class="data-row"><span>来源渠道</span><span>${esc(s.channel)}</span></div>
      <div class="data-row"><span>会话状态</span><span>${esc(s.status)}</span></div>
    </div>
    <div class="subsection"><div class="section-label">近期订单 <button class="link-button" id="toggle-orders">${state.showAllOrders ? '收起⌃' : `全部 ${orders.length} 笔⌄`}</button></div>
    ${shownOrders.length ? shownOrders.map(o => `<div class="order-card"><span class="order-status">${statusLabels[o.status] || o.status}</span><div class="order-code">${esc(o.order_id)}</div><div class="order-title">${esc(o.title)}</div><div class="order-foot"><span>${esc(o.created_at)}</span><span>¥${Number(o.amount).toFixed(2)}</span></div></div>`).join('') : '<div class="no-order">暂无关联订单</div>'}
    </div>
    <div class="subsection"><div class="section-label">关联工单</div>
    ${(state.details.tickets || []).length ? (state.details.tickets || []).map(t => `<div class="data-row"><span>TK-${String(t.ticket_id).padStart(4, '0')} · ${esc(t.category)}</span><span>${esc(t.status)}</span></div>`).join('') : '<div class="no-order">暂无工单</div>'}
    </div>`;
  $('#edit-profile')?.addEventListener('click', openProfileEditor);
  $('#toggle-orders')?.addEventListener('click', () => { state.showAllOrders = !state.showAllOrders; renderContext(); });
}

function renderSummary(root) {
  if (!state.summary) {
    root.innerHTML = '<div class="empty-state">正在生成会话摘要…</div>';
    loadSummary();
    return;
  }
  const summary = state.summary;
  root.innerHTML = `<section class="summary-view">
    <div class="section-label">智能会话摘要 <button class="link-button" id="refresh-summary">重新生成</button></div>
    <div class="ai-card"><div class="ai-card-title"><span>✦ 会话概览</span><span class="muted">结构化摘要</span></div>
      <p>${esc(state.details.session.name)}通过${esc(state.details.session.channel)}咨询，当前状态 ${esc(state.details.session.status)}。</p></div>
    <h3>问题类别</h3><p>${esc(summary.category)}</p>
    <h3>用户诉求</h3><p>${esc(summary.demand)}</p>
    <h3>涉及订单</h3><p>${esc(summary.order_id || '未提供')}${summary.order_title ? ` · ${esc(summary.order_title)}` : ''}</p>
    <h3>用户情绪</h3><p>${esc(summary.sentiment)}</p>
    <h3>已尝试步骤</h3><p>${esc((summary.tried || []).join(' · '))}</p>
    <h3>建议处理</h3><p>${esc(summary.suggestion || summary.text.split('\n').find(line => line.startsWith('建议处理')) || '')}</p>
    ${summary.ticket_id ? `<h3>关联工单</h3><p>TK-${String(summary.ticket_id).padStart(4, '0')}</p>` : ''}
  </section>`;
  $('#refresh-summary')?.addEventListener('click', loadSummary);
}

async function loadSummary() {
  if (!state.activeId) return;
  try {
    state.summary = await api(`/api/sessions/${encodeURIComponent(state.activeId)}/summary`);
    if (state.contextTab === '会话摘要') renderContext();
  } catch (error) {
    toast(error.message);
  }
}

async function loadCopilot(force = false) {
  if (!state.activeId) return;
  if (state.copilot && !force && state.copilot.session_id === state.activeId) return;
  try {
    state.copilot = await api(`/api/sessions/${encodeURIComponent(state.activeId)}/copilot`);
    state.copilotResult = null;
    if (state.contextTab === 'AI 辅助') renderCopilot($('#context-content'));
  } catch (error) {
    toast(error.message);
  }
}

function renderCopilot(root) {
  if (!state.copilot || state.copilot.session_id !== state.activeId) {
    root.innerHTML = '<div class="empty-state">正在生成坐席辅助建议…</div>';
    loadCopilot();
    return;
  }
  const data = state.copilot;
  const risk = data.risk || {level: 'low', label: '正常', reasons: []};
  const riskClass = {high: 'high', medium: 'medium', low: 'low'}[risk.level] || 'low';
  const stats = data.agent_stats || {};
  const replies = data.suggested_replies || [];
  const result = state.copilotResult;
  root.innerHTML = `<section class="copilot">
    <div class="copilot-head">
      <div><span class="copilot-brand">✦ 坐席 Copilot</span><span class="risk-badge risk-${riskClass}">${esc(risk.label)}</span></div>
      <button class="link-button" id="copilot-refresh">重新生成</button>
    </div>
    <div class="copilot-stats">
      <div><span>待接入</span><b>${stats.waiting_sessions || 0}</b></div>
      <div><span>未完结工单</span><b>${stats.open_tickets || 0}</b></div>
      <div><span>已超时</span><b class="${stats.overdue_tickets ? 'danger-text' : ''}">${stats.overdue_tickets || 0}</b></div>
      <div><span>今日解决</span><b>${stats.resolved_today || 0}</b></div>
    </div>
    <div class="copilot-risk">
      <b>风险提示</b><span>${esc((risk.reasons || []).join('；'))}</span>
    </div>
    <div class="copilot-summary">${esc(data.summary || '暂无摘要')}</div>

    <section class="copilot-section">
      <div class="copilot-section-head"><h4>推荐回复</h4><small>采纳后填入输入框，可继续编辑</small></div>
      <div class="copilot-replies">${replies.map((reply, index) => `<article class="copilot-reply">
        <div class="copilot-reply-head"><span class="tone-chip">${esc(reply.tone)}</span><span class="grounded-chip">${esc(reply.grounded)}</span></div>
        <p>${esc(reply.text)}</p>
        <div class="copilot-reply-actions"><button class="ghost-button" data-adopt-reply="${index}">采纳</button><button class="link-button" data-copy-reply="${index}">复制</button></div>
      </article>`).join('') || '<div class="empty-state">暂无推荐回复</div>'}</div>
    </section>

    <section class="copilot-section">
      <div class="copilot-section-head"><h4>推荐操作</h4><small>只读操作不会修改客户数据</small></div>
      <div class="copilot-actions">${(data.next_actions || []).map(action => `<button class="copilot-action" data-copilot-action="${esc(action.key)}" data-copilot-kind="${esc(action.kind)}" title="${esc(action.description || '')}">${esc(action.label)}</button>`).join('')}</div>
    </section>

    ${result ? `<div class="copilot-result"><div class="copilot-result-head"><b>${esc(result.title || '执行结果')}</b><button class="link-button" id="copilot-insert-result">插入回复</button></div><pre>${esc(result.text || '')}</pre>${(result.citations || []).length ? `<div class="copilot-citations">${result.citations.map(item => `<span>${esc(item.doc_id)}</span>`).join('')}</div>` : ''}</div>` : ''}

    <section class="copilot-section">
      <div class="copilot-section-head"><h4>知识依据</h4><small>来自政策 / FAQ / 商品库</small></div>
      <div class="copilot-knowledge">${(data.knowledge || []).map(item => `<div class="copilot-kb-item"><div><b>${esc(item.title || item.doc_id)}</b><span>${esc(item.source || '')}</span></div><p>${esc(item.snippet || '')}</p></div>`).join('') || '<div class="empty-state">暂无直接依据，建议转人工核实</div>'}</div>
    </section>

    <section class="copilot-section">
      <div class="copilot-section-head"><h4>质检建议</h4><small>回复前自检</small></div>
      <ul class="copilot-tips">${(data.quality_tips || []).map(tip => `<li>${esc(tip)}</li>`).join('')}</ul>
    </section>
  </section>`;

  $('#copilot-refresh')?.addEventListener('click', () => loadCopilot(true));
  $$('[data-adopt-reply]', root).forEach(button => button.addEventListener('click', () => {
    const reply = replies[Number(button.dataset.adoptReply)];
    if (!reply) return;
    $('#message-input').value = reply.text;
    $('#message-input').focus({preventScroll: true});
    requestAnimationFrame(() => window.scrollTo(0, 0));
    toast(`已采纳「${reply.tone}」话术`);
  }));
  $$('[data-copy-reply]', root).forEach(button => button.addEventListener('click', async () => {
    const reply = replies[Number(button.dataset.copyReply)];
    if (!reply) return;
    try { await navigator.clipboard.writeText(reply.text); toast('话术已复制'); } catch { toast('复制失败'); }
  }));
  $$('[data-copilot-action]', root).forEach(button => button.addEventListener('click', () => runCopilotAction(button.dataset.copilotAction, button.dataset.copilotKind)));
  $('#copilot-insert-result')?.addEventListener('click', () => {
    if (!state.copilotResult) return;
    $('#message-input').value = state.copilotResult.text;
    $('#message-input').focus({preventScroll: true});
    requestAnimationFrame(() => window.scrollTo(0, 0));
    toast('已插入输入框，请确认后发送');
  });
}

async function runCopilotAction(key, kind) {
  if (kind === 'ticket') return openNewTicketModal();
  if (kind === 'transfer') return transferToHuman();
  if (kind === 'resolve') return resolveCurrentSession();
  try {
    const result = await api(`/api/sessions/${encodeURIComponent(state.activeId)}/copilot/action`, {method: 'POST', body: JSON.stringify({key})});
    if (result.kind === 'ticket') return openNewTicketModal();
    if (result.kind === 'escalate') return transferToHuman();
    if (result.kind === 'resolve') return resolveCurrentSession();
    state.copilotResult = result;
    renderCopilot($('#context-content'));
  } catch (error) {
    toast(error.message);
  }
}

async function openTicketCenter() {
  $('#settings-overlay').hidden = true;
  $('#kb-overlay').hidden = true;
  $('#ticket-overlay').hidden = false;
  await loadTicketMeta();
  await loadTicketStats();
  await loadTicketQueue();
}

async function loadTicketMeta() {
  if (state.ticketMeta) return state.ticketMeta;
  state.ticketMeta = await api('/api/tickets/meta');
  return state.ticketMeta;
}

async function loadTicketStats() {
  try {
    state.ticketStats = await api('/api/tickets/stats');
    renderTicketKPIs(state.ticketStats);
    if (state.ticketView === 'dashboard') renderTicketDashboard();
  } catch (error) {
    toast(error.message);
  }
}

function renderTicketKPIs(stats) {
  const cards = [
    ['工单总数', stats.total, '全部工单'],
    ['未完结', stats.open, '待处理 + 处理中 + 待客户回复'],
    ['已超时', stats.overdue, '超过 SLA 未解决', stats.overdue ? 'danger' : ''],
    ['今日解决', stats.resolved_today, '今天完成'],
    ['平均解决时长', stats.avg_resolution_hours < 0.1 ? '<1h' : `${stats.avg_resolution_hours}h`, '从创建到解决'],
    ['SLA 达成率', `${Math.round((stats.sla_compliance || 0) * 100)}%`, '按时解决占比', 'ok'],
  ];
  $('#ticket-summary').innerHTML = cards.map(([label, value, note, tone]) => `<div class="ticket-kpi ${tone || ''}"><span>${label}</span><b>${value}</b><small>${note}</small></div>`).join('');
}

async function loadTicketQueue() {
  const params = new URLSearchParams({page: state.ticketPage, page_size: state.ticketPageSize});
  if (state.ticketStatus) params.set('status', state.ticketStatus);
  if (state.ticketCategory) params.set('category', state.ticketCategory);
  if (state.ticketPriority) params.set('priority', state.ticketPriority);
  if (state.ticketAssignee) params.set('assignee', state.ticketAssignee);
  if (state.ticketQuery.trim()) params.set('q', state.ticketQuery.trim());
  if (state.ticketOverdue) params.set('overdue', 'true');
  try {
    const data = await api(`/api/tickets?${params.toString()}`);
    state.ticketTotal = data.total;
    state.ticketPages = data.pages;
    if (state.ticketPage > data.pages) {
      state.ticketPage = data.pages;
      return loadTicketQueue();
    }
    $('#ticket-caption').textContent = `共 ${data.total} 张工单 · 第 ${data.page}/${data.pages} 页`;
    renderTicketList(data.tickets);
    renderTicketPagination();
  } catch (error) {
    toast(error.message);
  }
}

function ticketSlaChip(ticket) {
  if (ticket.sla_state === 'done') return '<span class="sla-chip done">已完成</span>';
  if (ticket.sla_state === 'overdue') return `<span class="sla-chip overdue">${esc(ticket.sla_remaining_label)}</span>`;
  if (ticket.sla_state === 'soon') return `<span class="sla-chip soon">${esc(ticket.sla_remaining_label)}</span>`;
  return `<span class="sla-chip">${esc(ticket.sla_remaining_label)}</span>`;
}

function renderTicketList(tickets) {
  const root = $('#ticket-list');
  if (!tickets.length) {
    root.innerHTML = '<div class="empty-state">没有匹配的工单，调整筛选或新建工单。</div>';
    return;
  }
  root.innerHTML = tickets.map(ticket => `<button class="ticket-row-card ${state.ticketDetail?.ticket?.ticket_id === ticket.ticket_id ? 'active' : ''} ${ticket.sla_state === 'overdue' ? 'overdue' : ''}" data-ticket-id="${ticket.ticket_id}">
    <div class="trc-top">
      <span class="ticket-code">TK-${String(ticket.ticket_id).padStart(4, '0')}</span>
      <span class="priority-pill p${ticket.priority}">${esc(ticket.priority_label)}</span>
      <span class="ticket-status ${ticketStatusClass(ticket.status)}">${esc(ticket.status)}</span>
      ${ticketSlaChip(ticket)}
    </div>
    <div class="trc-title">${esc(ticket.title || ticket.summary)}</div>
    <div class="trc-meta"><span>${esc(ticket.customer_name || '客户')}</span><span>${esc(ticket.category)}</span><span>${esc(ticket.assignee || '未分配')}</span></div>
  </button>`).join('');
  $$('.ticket-row-card', root).forEach(button => button.addEventListener('click', () => loadTicketDetail(Number(button.dataset.ticketId))));
}

function renderTicketPagination() {
  const root = $('#ticket-pagination');
  if (state.ticketPages <= 1) {
    root.innerHTML = `<span class="pagination-info">共 ${state.ticketTotal} 张</span>`;
    return;
  }
  root.innerHTML = `<button class="ghost-button" data-page="${state.ticketPage - 1}" ${state.ticketPage <= 1 ? 'disabled' : ''}>上一页</button>
    <span class="pagination-info">${state.ticketPage} / ${state.ticketPages}</span>
    <button class="ghost-button" data-page="${state.ticketPage + 1}" ${state.ticketPage >= state.ticketPages ? 'disabled' : ''}>下一页</button>`;
  $$('[data-page]', root).forEach(button => button.addEventListener('click', () => {
    state.ticketPage = Number(button.dataset.page);
    loadTicketQueue();
  }));
}

function ticketStatusClass(status) {
  return {'待处理': 'waiting', '处理中': 'processing', '待客户回复': 'customer', '已解决': 'resolved', '已关闭': 'closed'}[status] || 'waiting';
}

async function loadTicketDetail(ticketId, keepScroll = false) {
  try {
    const data = await api(`/api/tickets/${ticketId}`);
    state.ticketDetail = data;
    renderTicketList(await currentTicketItems());
    renderTicketDetail(data);
    if (!keepScroll) $('#ticket-detail').scrollTop = 0;
  } catch (error) {
    toast(error.message);
  }
}

async function currentTicketItems() {
  // 重新渲染列表时保留当前筛选结果，避免详情刷新后列表丢失。
  const params = new URLSearchParams({page: state.ticketPage, page_size: state.ticketPageSize});
  if (state.ticketStatus) params.set('status', state.ticketStatus);
  if (state.ticketCategory) params.set('category', state.ticketCategory);
  if (state.ticketPriority) params.set('priority', state.ticketPriority);
  if (state.ticketAssignee) params.set('assignee', state.ticketAssignee);
  if (state.ticketQuery.trim()) params.set('q', state.ticketQuery.trim());
  if (state.ticketOverdue) params.set('overdue', 'true');
  const data = await api(`/api/tickets?${params.toString()}`);
  state.ticketTotal = data.total;
  state.ticketPages = data.pages;
  renderTicketPagination();
  return data.tickets;
}

async function refreshTicketAfterChange() {
  await loadTicketStats();
  await loadTicketQueue();
  if (state.ticketDetail?.ticket?.ticket_id) await loadTicketDetail(state.ticketDetail.ticket.ticket_id, true);
}

function transitionLabel(status) {
  return {'处理中': '接单处理', '待客户回复': '等待客户', '已解决': '标记解决', '已关闭': '关闭工单'}[status] || status;
}

function renderTicketDetail(data) {
  const ticket = data.ticket;
  const root = $('#ticket-detail');
  const transitions = (state.ticketMeta?.transitions || {})[ticket.status] || [];
  const tags = (ticket.tags || []).map(tag => `<span class="td-tag">${esc(tag)}</span>`).join('');
  const orders = (data.orders || []).slice(0, 3);
  const messages = (data.messages || []).slice(-8);
  const actionButtons = transitions.map(status => {
    const label = status === '处理中' && ['已解决', '已关闭'].includes(ticket.status) ? '重开工单' : status === '处理中' && ticket.status === '待客户回复' ? '恢复处理' : transitionLabel(status);
    return `<button class="ghost-button ${status === '已解决' ? 'primary-outline' : ''}" data-status-action="${esc(status)}">${label}</button>`;
  }).join('');
  root.innerHTML = `<article class="ticket-detail">
    <header class="td-header">
      <div class="td-topline"><span class="ticket-code">TK-${String(ticket.ticket_id).padStart(4, '0')}</span>
        <span class="ticket-status ${ticketStatusClass(ticket.status)}">${esc(ticket.status)}</span>
        <span class="priority-pill p${ticket.priority}">${esc(ticket.priority_label)}</span>
        ${ticket.sla_state === 'overdue' ? '<span class="sla-chip overdue">已超时</span>' : ''}
        <span class="td-created">创建 ${esc(ticket.created_display)}</span>
      </div>
      <h3>${esc(ticket.title || ticket.summary)}</h3>
      <div class="td-tags">${tags || '<span class="muted">暂无标签</span>'}<span class="td-source">来源 ${esc(ticket.source || 'manual')}</span></div>
      <div class="td-actions">${actionButtons}
        ${ticket.session_id ? `<button class="ghost-button" data-detail-session="${esc(ticket.session_id)}" data-detail-user="${ticket.user_id}" data-detail-name="${esc(ticket.customer_name || '')}">打开会话</button>` : ''}
        <button class="ghost-button" data-detail-assign="1">转派</button>
        <button class="ghost-button" data-detail-edit="1">编辑</button>
      </div>
    </header>

    <div class="td-sla ${ticket.sla_state}">
      <span>SLA 截止 ${esc(ticket.sla_due_display)}</span>
      <b>${esc(ticket.sla_remaining_label)}</b>
      <span class="td-sla-note">${ticket.first_response_at ? `首次响应 ${esc(ticket.first_response_at)}` : '尚未首次响应'}</span>
    </div>

    <div class="td-meta-grid">
      <div><span>客户</span><b>${esc(ticket.customer_name || `ID ${ticket.user_id}`)}</b><small>${esc(ticket.customer_level || '')} ${esc(ticket.customer_phone || '')}</small></div>
      <div><span>处理人</span><b>${esc(ticket.assignee || '未分配')}</b><small>${esc(ticket.team || '')}</small></div>
      <div><span>分类</span><b>${esc(ticket.category)}</b><small>${ticket.order_id ? `订单 ${esc(ticket.order_id)}` : '无关联订单'}</small></div>
      <div><span>会话</span><b>${esc(ticket.session_id || '未关联')}</b><small>${esc(ticket.session_channel || '')} ${esc(ticket.session_status || '')}</small></div>
    </div>

    <section class="td-section"><h4>问题摘要</h4><p>${esc(ticket.summary)}</p></section>
    ${ticket.resolution ? `<section class="td-section"><h4>处理结果</h4><p>${esc(ticket.resolution)}</p></section>` : ''}

    ${orders.length ? `<section class="td-section"><h4>关联订单</h4><div class="td-orders">${orders.map(order => `<div class="td-order"><span>${esc(order.order_id)}</span><b>${esc(order.title)}</b><small>¥${Number(order.amount).toFixed(2)} · ${esc(order.status)} · ${esc(order.created_at)}</small></div>`).join('')}</div></section>` : ''}

    <section class="td-section td-compose">
      <div class="td-compose-head"><h4>沟通记录</h4><div class="segmented small"><button class="active" data-comment-mode="reply">公开回复</button><button data-comment-mode="note">内部备注</button></div></div>
      <textarea id="ticket-comment" rows="3" class="modal-textarea" placeholder="公开回复会写入会话；内部备注仅坐席可见"></textarea>
      <div class="td-compose-foot"><span class="muted" id="comment-hint">公开回复会同步给客户</span><button class="primary-button" id="ticket-comment-submit">发送</button></div>
    </section>

    <section class="td-section"><h4>处理时间线</h4><div class="td-timeline">${(data.events || []).map(event => `<div class="td-event ev-${esc(event.event_type)}">
      <div class="td-event-dot">${eventIcon(event.event_type)}</div>
      <div class="td-event-body"><div class="td-event-head"><b>${esc(eventTypeLabel(event.event_type))}</b><span>${esc(event.actor || '系统')} · ${esc(event.created_display)}</span></div>
      ${event.content ? `<p>${esc(event.content)}</p>` : ''}
      ${event.old_value || event.new_value ? `<small>${esc(event.old_value || '-')} → ${esc(event.new_value || '-')}</small>` : ''}</div>
    </div>`).join('')}</div></section>

    ${messages.length ? `<details class="td-messages"><summary>最近会话记录（${messages.length} 条）</summary><div class="td-message-list">${messages.map(message => `<div class="td-message ${message.role}"><span>${messageRole(message.role)} · ${esc(message.created_at || '')}</span><p>${esc(message.content)}</p></div>`).join('')}</div></details>` : ''}
  </article>`;

  $$('[data-status-action]', root).forEach(button => button.addEventListener('click', () => changeTicketStatus(ticket, button.dataset.statusAction)));
  $('[data-detail-session]', root)?.addEventListener('click', event => openTicketSession(event.currentTarget.dataset.detailSession, Number(event.currentTarget.dataset.detailUser), event.currentTarget.dataset.detailName));
  $('[data-detail-assign]', root)?.addEventListener('click', () => openAssignModal(ticket));
  $('[data-detail-edit]', root)?.addEventListener('click', () => openTicketEditModal(ticket));
  $$('[data-comment-mode]', root).forEach(button => button.addEventListener('click', () => {
    $$('[data-comment-mode]', root).forEach(item => item.classList.toggle('active', item === button));
    root.dataset.commentMode = button.dataset.commentMode;
    $('#comment-hint').textContent = button.dataset.commentMode === 'note' ? '内部备注仅坐席可见，不会发送给客户' : '公开回复会同步给客户';
  }));
  $('#ticket-comment-submit', root)?.addEventListener('click', () => submitTicketComment(ticket.ticket_id, root.dataset.commentMode || 'reply'));
}

function eventIcon(type) {
  return {created: '✦', status: '◉', assign: '⇄', priority: '↑', category: '▤', reply: '✉', note: '▤', resolution: '✓', reopened: '↻', escalated: '⚠', updated: '✎'}[type] || '·';
}

function eventTypeLabel(type) {
  return {created: '工单创建', status: '状态变更', assign: '分派', priority: '优先级调整', category: '分类调整', reply: '公开回复', note: '内部备注', resolution: '处理结果', reopened: '重开', escalated: '转人工', updated: '信息更新'}[type] || type;
}

function messageRole(role) {
  return {user: '客户', assistant: '智能助手', human: '人工客服', note: '内部备注'}[role] || role;
}

async function changeTicketStatus(ticket, status) {
  if (status === '已关闭') {
    openModal({
      title: '关闭工单',
      submitLabel: '确认关闭',
      body: `<p class="settings-hint">关闭前请确认问题已处理或客户不再跟进。</p><textarea id="ticket-action-reason" rows="3" class="modal-textarea" placeholder="关闭原因（可选）"></textarea>`,
      onSubmit: async () => {
        await api(`/api/tickets/${ticket.ticket_id}`, {method: 'PATCH', body: JSON.stringify({status, resolution: $('#ticket-action-reason').value.trim() || ticket.resolution || ''})});
        await refreshTicketAfterChange();
        toast('工单已关闭');
      },
    });
    return;
  }
  if (status === '已解决') {
    openModal({
      title: '标记工单解决',
      submitLabel: '确认解决',
      body: `<p class="settings-hint">请填写处理结果，便于后续复盘和客户回访。</p><textarea id="ticket-action-resolution" rows="3" class="modal-textarea" placeholder="例如：已补发商品，客户确认收到"></textarea>`,
      onSubmit: async () => {
        const resolution = $('#ticket-action-resolution').value.trim();
        if (!resolution) throw new Error('请填写处理结果');
        await api(`/api/tickets/${ticket.ticket_id}`, {method: 'PATCH', body: JSON.stringify({status, resolution})});
        await refreshTicketAfterChange();
        toast('工单已解决');
      },
    });
    return;
  }
  try {
    await api(`/api/tickets/${ticket.ticket_id}`, {method: 'PATCH', body: JSON.stringify({status})});
    await refreshTicketAfterChange();
    toast(`工单状态已更新为「${status}」`);
  } catch (error) {
    toast(error.message);
  }
}

async function submitTicketComment(ticketId, mode) {
  const input = $('#ticket-comment');
  const content = input.value.trim();
  if (!content) return toast('请输入回复内容');
  const button = $('#ticket-comment-submit');
  button.disabled = true;
  try {
    await api(`/api/tickets/${ticketId}/comments`, {method: 'POST', body: JSON.stringify({content, internal: mode === 'note'})});
    input.value = '';
    await refreshTicketAfterChange();
    toast(mode === 'note' ? '内部备注已保存' : '回复已发送');
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
}

function openAssignModal(ticket) {
  const meta = state.ticketMeta || {};
  openModal({
    title: `转派工单 TK-${String(ticket.ticket_id).padStart(4, '0')}`,
    submitLabel: '确认转派',
    body: `<div class="form-grid"><label>处理人<select id="assign-assignee">${(meta.assignees || ['未分配']).map(name => `<option ${name === ticket.assignee ? 'selected' : ''}>${esc(name)}</option>`).join('')}</select></label>
      <label>处理组<select id="assign-team">${(meta.teams || []).map(name => `<option ${name === ticket.team ? 'selected' : ''}>${esc(name)}</option>`).join('')}</select></label></div>`,
    onSubmit: async () => {
      await api(`/api/tickets/${ticket.ticket_id}/assign`, {method: 'POST', body: JSON.stringify({assignee: $('#assign-assignee').value, team: $('#assign-team').value})});
      await refreshTicketAfterChange();
      toast('工单已转派');
    },
  });
}

function openTicketEditModal(ticket) {
  const meta = state.ticketMeta || {};
  openModal({
    title: '编辑工单',
    submitLabel: '保存修改',
    body: `<div class="form-grid">
      <label class="full">标题<input id="edit-ticket-title" value="${esc(ticket.title || '')}"></label>
      <label>分类<select id="edit-ticket-category">${(meta.categories || []).map(name => `<option ${name === ticket.category ? 'selected' : ''}>${esc(name)}</option>`).join('')}</select></label>
      <label>优先级<select id="edit-ticket-priority">${(meta.priorities || []).map(item => `<option value="${item.value}" ${Number(ticket.priority) === item.value ? 'selected' : ''}>${esc(item.label)}</option>`).join('')}</select></label>
      <label>关联订单<input id="edit-ticket-order" value="${esc(ticket.order_id || '')}" placeholder="SG 开头，可选"></label>
      <label>标签<input id="edit-ticket-tags" value="${esc((ticket.tags || []).join(', '))}" placeholder="逗号分隔"></label>
      <label class="full">问题摘要<textarea id="edit-ticket-summary" rows="3">${esc(ticket.summary)}</textarea></label>
      <label class="full">处理结果<textarea id="edit-ticket-resolution" rows="2" placeholder="可选">${esc(ticket.resolution || '')}</textarea></label>
    </div>`,
    onSubmit: async () => {
      await api(`/api/tickets/${ticket.ticket_id}`, {method: 'PATCH', body: JSON.stringify({
        title: $('#edit-ticket-title').value.trim(),
        category: $('#edit-ticket-category').value,
        priority: Number($('#edit-ticket-priority').value),
        order_id: $('#edit-ticket-order').value.trim() || null,
        tags: $('#edit-ticket-tags').value.split(',').map(item => item.trim()).filter(Boolean),
        summary: $('#edit-ticket-summary').value.trim(),
        resolution: $('#edit-ticket-resolution').value.trim(),
      })});
      await refreshTicketAfterChange();
      toast('工单信息已更新');
    },
  });
}

async function renderTicketDashboard() {
  if (!state.ticketStats) await loadTicketStats();
  const stats = state.ticketStats;
  if (!stats) return;
  const bars = (data, colors = {}) => Object.entries(data).map(([label, value]) => {
    const max = Math.max(...Object.values(data), 1);
    return `<div class="dash-bar-row"><span>${esc(label)}</span><div class="dash-bar"><i style="width:${Math.round((value / max) * 100)}%;${colors[label] ? `background:${colors[label]}` : ''}"></i></div><b>${value}</b></div>`;
  }).join('');
  const trendMax = Math.max(...stats.trend.map(item => Math.max(item.created, item.resolved)), 1);
  $('#ticket-dashboard-view').innerHTML = `<div class="dash-grid">
    <section class="dash-card dash-wide"><h3>近 7 天工单趋势</h3><div class="dash-trend">${stats.trend.map(item => `<div class="trend-col"><div class="trend-bars"><i class="created" style="height:${Math.round((item.created / trendMax) * 100)}%" title="新建 ${item.created}"></i><i class="resolved" style="height:${Math.round((item.resolved / trendMax) * 100)}%" title="解决 ${item.resolved}"></i></div><span>${esc(item.date)}</span></div>`).join('')}</div><div class="dash-legend"><span><i class="created"></i> 新建</span><span><i class="resolved"></i> 解决</span></div></section>
    <section class="dash-card"><h3>状态分布</h3>${bars(stats.by_status)}</section>
    <section class="dash-card"><h3>分类分布</h3>${bars(stats.by_category)}</section>
    <section class="dash-card"><h3>优先级分布</h3>${bars(stats.by_priority)}</section>
    <section class="dash-card"><h3>处理人负载</h3>${bars(stats.by_assignee)}</section>
    <section class="dash-card dash-wide"><h3>运营摘要</h3><div class="dash-insights">
      <div><span>平均解决时长</span><b>${stats.avg_resolution_hours} 小时</b></div>
      <div><span>SLA 达成率</span><b>${Math.round((stats.sla_compliance || 0) * 100)}%</b></div>
      <div><span>当前超时</span><b class="${stats.overdue ? 'danger-text' : ''}">${stats.overdue} 张</b></div>
      <div><span>2 小时内到期</span><b>${stats.due_soon} 张</b></div>
    </div></section>
  </div>`;
}

function switchTicketView(view) {
  state.ticketView = view;
  $$('[data-ticket-view]').forEach(button => button.classList.toggle('active', button.dataset.ticketView === view));
  $('#ticket-queue-view').hidden = view !== 'queue';
  $('#ticket-dashboard-view').hidden = view !== 'dashboard';
  if (view === 'dashboard') {
    loadTicketStats().then(renderTicketDashboard);
  } else {
    loadTicketQueue();
  }
}

async function openTicketSession(sessionId, userId, customerName) {
  $('#ticket-overlay').hidden = true;
  selectRail('sessions-nav');
  $('.layout').classList.add('chat-open');
  state.filter = 'all';
  state.contextTab = '客户资料';
  $$('.inbox-tabs button[data-filter]').forEach(button => button.classList.toggle('active', button.dataset.filter === 'all'));
  $('#queue-caption').textContent = '收件箱 · 全部渠道';
  let target = sessionId;
  if (!target && userId) target = state.sessions.find(session => Number(session.user_id) === userId)?.session_id || '';
  if (!target) {
    toast('该工单没有关联会话，已为你定位到客户资料');
    return;
  }
  try {
    await openSession(target);
    renderSessions();
    toast(`已打开${customerName ? `${customerName}的` : ''}会话 ${target}`);
  } catch (error) {
    await refresh().catch(() => {});
    const fallback = userId ? state.sessions.find(session => Number(session.user_id) === userId)?.session_id : '';
    if (fallback && fallback !== target) {
      await openSession(fallback);
      toast(`已打开${customerName || ''}的最新会话 ${fallback}`);
    } else {
      toast(`会话打开失败：${error.message}`);
    }
  }
}

function openNewTicketModal() {
  const customers = [];
  const seen = new Set();
  for (const session of state.sessions) {
    if (seen.has(session.user_id)) continue;
    seen.add(session.user_id);
    customers.push({id: session.user_id, name: `${session.name}（ID ${session.user_id}）`});
  }
  if (!customers.length) return toast('暂无可选客户');
  const activeSession = state.sessions.find(session => session.session_id === state.activeId);
  const defaultUserId = activeSession ? Number(activeSession.user_id) : Number(customers[0].id);
  const meta = state.ticketMeta || {};
  const body = `<div class="form-grid">
    <label class="full">工单标题<input id="modal-form-title" placeholder="不填则自动截取问题摘要"></label>
    <label>客户<select id="modal-form-user">${customers.map(c => `<option value="${c.id}" ${Number(c.id) === defaultUserId ? 'selected' : ''}>${esc(c.name)}${Number(c.id) === defaultUserId ? ' · 当前会话' : ''}</option>`).join('')}</select></label>
    <label>关联会话<select id="modal-form-session"></select></label>
    <label>分类<select id="modal-form-category">${(meta.categories || ['其他']).map(name => `<option>${esc(name)}</option>`).join('')}</select></label>
    <label>优先级<select id="modal-form-priority">${(meta.priorities || [{value: 3, label: 'P3 普通'}]).map(item => `<option value="${item.value}">${esc(item.label)} · ${item.sla_hours}h</option>`).join('')}</select></label>
    <label>处理人<select id="modal-form-assignee">${(meta.assignees || ['未分配']).map(name => `<option>${esc(name)}</option>`).join('')}</select></label>
    <label>关联订单<input id="modal-form-order" placeholder="SG 开头，可选"></label>
    <label class="full">标签<input id="modal-form-tags" placeholder="逗号分隔，例如：物流, 催单"></label>
    <label class="full">问题摘要<textarea id="modal-form-summary" rows="4" placeholder="简要描述客户问题、已核实信息和客户诉求"></textarea></label>
  </div>`;
  openModal({
    title: '新建工单',
    body,
    submitLabel: '创建工单',
    onSubmit: async () => {
      const summary = $('#modal-form-summary').value.trim();
      if (summary.length < 2) throw new Error('请填写问题摘要');
      const userId = Number($('#modal-form-user').value);
      const sessionId = $('#modal-form-session').value || null;
      const ticket = await api('/api/tickets', {method: 'POST', body: JSON.stringify({
        user_id: userId,
        session_id: sessionId,
        title: $('#modal-form-title').value.trim() || null,
        category: $('#modal-form-category').value,
        priority: Number($('#modal-form-priority').value),
        assignee: $('#modal-form-assignee').value,
        tags: $('#modal-form-tags').value.split(',').map(item => item.trim()).filter(Boolean),
        order_id: $('#modal-form-order').value.trim() || null,
        summary,
      })});
      await refresh();
      await loadTicketStats();
      await loadTicketQueue();
      await loadTicketDetail(ticket.ticket_id);
      toast(`工单 TK-${String(ticket.ticket_id).padStart(4, '0')} 已创建`);
    },
  });
  const renderSessionsForCustomer = () => {
    const userId = Number($('#modal-form-user').value);
    const sessions = state.sessions.filter(session => Number(session.user_id) === userId);
    $('#modal-form-session').innerHTML = `<option value="">不关联会话</option>` + sessions.map(session => `<option value="${esc(session.session_id)}" ${session.session_id === state.activeId ? 'selected' : ''}>${esc(session.session_id)} · ${esc(session.status)}</option>`).join('');
  };
  $('#modal-form-user').addEventListener('change', renderSessionsForCustomer);
  renderSessionsForCustomer();
}

/* ---------------- 通用弹窗 / 菜单 / 坐席状态 ---------------- */
let modalSubmitHandler = null;

function openModal({title, body, submitLabel = '确定', onSubmit = null}) {
  $('#modal-title').textContent = title;
  $('#modal-body').innerHTML = body;
  $('#modal-submit').textContent = submitLabel;
  $('#modal-submit').hidden = !onSubmit;
  modalSubmitHandler = onSubmit;
  $('#modal-overlay').hidden = false;
  setTimeout(() => $('#modal-body input, #modal-body textarea, #modal-body select')?.focus(), 40);
}

function closeModal() {
  $('#modal-overlay').hidden = true;
  modalSubmitHandler = null;
}

function openMenu(anchor, items) {
  closeMenus();
  const menu = document.createElement('div');
  menu.className = 'popover-menu';
  menu.innerHTML = items.map((item, index) => `<button data-menu-index="${index}" class="${item.danger ? 'danger' : ''}">
    <span class="popover-icon">${esc(item.icon || '·')}</span>
    <span class="popover-copy"><b>${esc(item.label)}</b>${item.description ? `<small>${esc(item.description)}</small>` : ''}</span>
  </button>`).join('');
  document.body.appendChild(menu);
  const rect = anchor.getBoundingClientRect();
  const width = 232;
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 12));
  const height = menu.offsetHeight;
  const top = rect.bottom + 6 + height > window.innerHeight ? Math.max(8, rect.top - height - 6) : rect.bottom + 6;
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
  menu.style.width = `${width}px`;
  $$('button', menu).forEach((button, index) => button.addEventListener('click', async () => {
    closeMenus();
    try {
      await items[index].onClick?.();
    } catch (error) {
      toast(error.message);
    }
  }));
  setTimeout(() => {
    document.addEventListener('click', event => {
      if (!menu.contains(event.target)) closeMenus();
    }, {once: true});
  }, 0);
}

function closeMenus() {
  $$('.popover-menu').forEach(menu => menu.remove());
}

function renderAgentStatus() {
  const label = $('#agent-status-label');
  const dot = $('#agent-status-dot');
  if (!label || !dot) return;
  label.textContent = `工作状态：${state.agentStatus}`;
  dot.className = `live-dot agent-${state.agentStatus === '在线' ? 'online' : state.agentStatus === '忙碌' ? 'busy' : 'offline'}`;
}

function setAgentStatus(status) {
  state.agentStatus = status;
  localStorage.setItem('shiguang-agent-status', status);
  renderAgentStatus();
  toast(`工作状态已切换为${status}`);
}

async function loadSettings(force = false) {
  if (state.settings && !force) return state.settings;
  state.settings = await api('/api/settings');
  state.quickReplies = state.settings.quick_replies || [];
  return state.settings;
}

async function openSettings() {
  try {
    $('#ticket-overlay').hidden = true;
    $('#kb-overlay').hidden = true;
    await loadSettings(true);
    const settings = state.settings;
    $('#settings-body').innerHTML = `
      <section class="settings-section">
        <h3>坐席工作状态</h3>
        <p class="settings-hint">状态仅影响本工作台提示；离线时会阻止发送消息。</p>
        <div class="segmented">${['在线', '忙碌', '离线'].map(status => `<button data-agent-status="${status}" class="${state.agentStatus === status ? 'active' : ''}">${status}</button>`).join('')}</div>
      </section>
      <section class="settings-section">
        <h3>模型配置</h3>
        <div class="settings-grid">
          <div><span>LLM 状态</span><b class="${settings.llm.configured ? 'ok-text' : 'muted'}">${settings.llm.configured ? '已配置' : '未配置（本地模式）'}</b></div>
          <div><span>模型</span><b>${esc(settings.llm.model)}</b></div>
          <div><span>接口地址</span><b>${esc(settings.llm.base_url)}</b></div>
        </div>
      </section>
      <section class="settings-section">
        <h3>知识库</h3>
        <div class="settings-grid">
          <div><span>商品知识库</span><b>${settings.knowledge.product.docs} 文档 / ${settings.knowledge.product.chunks} 切片</b></div>
          <div><span>售后政策库</span><b>${settings.knowledge.policy.docs} 文档 / ${settings.knowledge.policy.chunks} 切片</b></div>
          <div><span>FAQ 库</span><b>${settings.knowledge.faq.docs} 文档 / ${settings.knowledge.faq.chunks} 切片</b></div>
          <div><span>最近索引</span><b>${esc(settings.knowledge.indexed_at)}</b></div>
        </div>
        <div class="settings-actions"><button class="ghost-button" id="settings-reload-kb">重新索引知识库</button><a class="ghost-button" href="/docs" target="_blank" rel="noopener">打开 API 文档</a></div>
      </section>
      <section class="settings-section">
        <h3>猜你想问数据</h3>
        <div class="settings-grid">
          <div><span>建议展示率</span><b>${Math.round((settings.suggestions?.display_rate || 0) * 100)}%</b></div>
          <div><span>点击率 CTR</span><b>${Math.round((settings.suggestions?.ctr || 0) * 100)}%</b></div>
          <div><span>点击轮次</span><b>${settings.suggestions?.clicks || 0} 次</b></div>
          <div><span>平均对话轮次</span><b>${settings.suggestions?.avg_turns || 0}</b></div>
        </div>
        <p class="settings-hint">展示率 = 有建议的回复 / 总回复；CTR = 点选消息 / 建议曝光数。</p>
      </section>
      <section class="settings-section">
        <h3>运行环境</h3>
        <div class="settings-grid"><div class="full"><span>数据库</span><b>${esc(settings.db_path)}</b></div></div>
        <p class="settings-hint">生产环境建议替换为 MySQL/Redis，并补充鉴权、限流与审计。</p>
      </section>`;
    $$('[data-agent-status]', $('#settings-body')).forEach(button => button.addEventListener('click', () => {
      setAgentStatus(button.dataset.agentStatus);
      $$('[data-agent-status]', $('#settings-body')).forEach(item => item.classList.toggle('active', item === button));
    }));
    $('#settings-reload-kb')?.addEventListener('click', async () => {
      await api('/api/knowledge/reload', {method: 'POST'});
      await loadSettings(true);
      await openSettings();
      toast('知识库已重新索引');
    });
    $('#settings-overlay').hidden = false;
  } catch (error) {
    toast(error.message);
  }
}

function openQuickReplies(anchor) {
  const fallback = [
    {label: '欢迎语', text: '您好，我是拾光商城客服，很高兴为您服务。'},
    {label: '查询订单', text: '麻烦提供一下订单号（以 SG 开头），我帮您查询订单和物流进度。'},
    {label: '退货指引', text: '您可以在订单详情提交退货退款申请，选择原因后按提示寄回。'},
  ];
  const replies = state.quickReplies.length ? state.quickReplies : fallback;
  openMenu(anchor, replies.map(reply => ({
    label: reply.label,
    icon: '✦',
    description: reply.text,
    onClick: () => {
      const input = $('#message-input');
      input.value = input.value ? `${input.value}\n${reply.text}` : reply.text;
      input.focus();
    },
  })));
}

function addNote() {
  if (!state.activeId) return;
  openModal({
    title: '添加内部备注',
    submitLabel: '保存备注',
    body: `<p class="settings-hint">备注仅坐席可见，不会发送给客户，也不会触发 Agent。</p><textarea id="note-content" rows="5" class="modal-textarea" placeholder="例如：已电话核实订单，客户同意等待补发"></textarea>`,
    onSubmit: async () => {
      const content = $('#note-content').value.trim();
      if (!content) throw new Error('备注内容不能为空');
      await api(`/api/sessions/${encodeURIComponent(state.activeId)}/notes`, {method: 'POST', body: JSON.stringify({content})});
      await openSession(state.activeId);
      toast('内部备注已保存');
    },
  });
}

async function copySummary() {
  if (!state.activeId) return;
  if (!state.summary) await loadSummary();
  const text = state.summary?.text || '';
  if (!text) return toast('暂无可复制的会话摘要');
  try {
    await navigator.clipboard.writeText(text);
    toast('会话摘要已复制');
  } catch {
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
    toast('会话摘要已复制');
  }
}

function transferToHuman() {
  if (!state.activeId) return;
  openModal({
    title: '转回人工队列',
    submitLabel: '确认转人工',
    body: `<p class="settings-hint">转人工后会话进入待接入队列，Agent 将停止自动回复，并同步结构化摘要与工单。</p><div class="confirm-card"><b>${esc(state.details.session.name)}</b><span>${esc(state.details.session.channel)} · 当前状态 ${esc(state.details.session.status)}</span></div>`,
    onSubmit: async () => {
      const result = await api(`/api/sessions/${encodeURIComponent(state.activeId)}/escalate`, {method: 'POST'});
      await refresh();
      toast(`已转人工 · 排位 ${result.queue_position} · 工单 TK-${String(result.ticket_id).padStart(4, '0')}`);
    },
  });
}

function resolveCurrentSession() {
  if (!state.activeId) return;
  openModal({
    title: '结束接待',
    submitLabel: '确认解决',
    body: `<p class="settings-hint">结束后会话状态将回到在线，关联工单标记为已解决。</p>`,
    onSubmit: async () => {
      await api(`/api/sessions/${encodeURIComponent(state.activeId)}/resolve`, {method: 'POST'});
      await refresh();
      toast('接待已结束，关联工单已解决');
    },
  });
}

function openProfileEditor() {
  if (!state.details) return;
  const session = state.details.session;
  openModal({
    title: '编辑客户资料',
    submitLabel: '保存资料',
    body: `<div class="form-grid">
      <label>客户昵称<input id="profile-name" value="${esc(session.name)}"></label>
      <label>会员等级<select id="profile-level">${['普通', '银卡', '金卡', '黑金'].map(level => `<option ${level === session.level ? 'selected' : ''}>${level}</option>`).join('')}</select></label>
      <label class="full">手机号<input id="profile-phone" value="${esc(session.phone)}" placeholder="支持脱敏格式，如 138****2048"></label>
    </div>`,
    onSubmit: async () => {
      const name = $('#profile-name').value.trim();
      if (!name) throw new Error('客户昵称不能为空');
      await api(`/api/customers/${session.user_id}`, {method: 'PATCH', body: JSON.stringify({
        name,
        level: $('#profile-level').value,
        phone: $('#profile-phone').value.trim(),
      })});
      await refresh();
      toast('客户资料已更新');
    },
  });
}

async function refreshSuggestions() {
  const bar = $('#suggestion-bar');
  if (!bar || !state.details) return;
  const session = state.details.session;
  const messages = state.details.messages || [];
  const lastAssistant = [...messages].reverse().find(message => message.role === 'assistant');
  const lastMeta = lastAssistant?.meta || {};
  if (session.status === '处理中' || session.status === '待接入' || lastMeta.need_human) {
    state.suggestions = [];
    renderSuggestionBar();
    return;
  }
  const hasUserMessage = messages.some(message => message.role === 'user');
  let items = Array.isArray(lastMeta.suggestions) ? lastMeta.suggestions : [];
  let source = 'suggestion_click';
  if (!items.length && !hasUserMessage) {
    try {
      const data = await api('/api/suggestions/first-screen');
      items = data.items || [];
      source = 'first_screen';
    } catch {
      items = [];
    }
  }
  state.suggestions = items;
  state.suggestionSource = source;
  renderSuggestionBar();
  const messagesRoot = $('#messages');
  requestAnimationFrame(() => { if (messagesRoot) messagesRoot.scrollTop = messagesRoot.scrollHeight; });
}

function renderSuggestionBar() {
  const bar = $('#suggestion-bar');
  if (!bar) return;
  if (!state.suggestions.length) {
    bar.hidden = true;
    bar.innerHTML = '';
    requestAnimationFrame(() => { const root = $('#messages'); if (root) root.scrollTop = root.scrollHeight; });
    return;
  }
  const icons = {aftersale: '📦', presale: '🛍️', ticket: '🎫'};
  bar.hidden = false;
  bar.innerHTML = `<span class="suggestion-label">猜你想问</span><div class="suggestion-chips">${state.suggestions.slice(0, 3).map(item => `<button class="suggestion-chip" data-suggestion="${esc(item.text)}">
    <span>${icons[item.type] || '💡'}</span>${esc(item.text)}
  </button>`).join('')}</div>`;
  $$('.suggestion-chip', bar).forEach(button => button.addEventListener('click', () => {
    const text = button.dataset.suggestion;
    bar.hidden = true;
    state.suggestions = [];
    const input = $('#message-input');
    input.value = text;
    send(state.suggestionSource === 'first_screen' ? 'first_screen' : 'suggestion_click');
  }));
}

async function send(source = 'manual') {
  const input = $('#message-input');
  const message = input.value.trim();
  if (!message || !state.activeId) return;
  if (state.agentStatus === '离线') {
    toast('当前为离线状态，请先在设置中切换为在线');
    return;
  }
  if (state.details?.session.status === '待接入') {
    toast('该会话在待接入队列，请先点击“接管会话”');
    return;
  }
  state.suggestions = [];
  renderSuggestionBar();
  input.value = '';
  $('#send-button').disabled = true;
  try {
    const mode = state.details?.session.status === '处理中' ? 'human' : 'agent';
    const result = await api('/api/chat', {method: 'POST', body: JSON.stringify({session_id: state.activeId, message, mode, source})});
    await refresh();
    if (result.need_human) {
      const position = result.queue_position ? `，当前排位第 ${result.queue_position} 位` : '';
      toast(`已转人工${position}${result.ticket_id ? ` · 工单 TK-${String(result.ticket_id).padStart(4, '0')}` : ''}`);
    } else if (result.citations?.length) {
      toast(`知识库命中 ${result.citations.length} 条依据 · 置信度 ${result.confidence === 'high' ? '高' : result.confidence === 'medium' ? '中' : '低'}`);
    }
  } catch (error) {
    toast(error.message);
    input.value = message;
  } finally {
    $('#send-button').disabled = false;
    input.focus();
  }
}

/* ---------------- 知识库 ---------------- */
function kbLabel(kb) {
  return {product: '商品知识库', policy: '售后政策库', faq: 'FAQ 库'}[kb] || kb;
}

async function openKnowledge() {
  $('#ticket-overlay').hidden = true;
  $('#settings-overlay').hidden = true;
  $('#kb-overlay').hidden = false;
  if (!state.knowledge) {
    try {
      const overview = await api('/api/knowledge/overview');
      state.knowledge = overview.stats;
    } catch (error) {
      toast(error.message);
      return;
    }
  }
  await loadKnowledge();
}

async function loadKnowledge() {
  try {
    const overview = await api('/api/knowledge/overview');
    state.knowledge = overview.stats;
    renderKnowledgeStats(overview);
    await loadKnowledgeDocs();
  } catch (error) {
    toast(error.message);
  }
}

function renderKnowledgeStats(overview) {
  const stats = overview.stats || {};
  const cards = [
    ['商品知识库', stats.product?.docs || 0, stats.product?.chunks || 0, 'SKU 资料 / 参数 / 尺码 / 单 SKU FAQ'],
    ['售后政策库', stats.policy?.docs || 0, stats.policy?.chunks || 0, '条款级切分，policy_id 可溯源'],
    ['FAQ 库', stats.faq?.docs || 0, stats.faq?.chunks || 0, '一问一答整条召回'],
  ];
  $('#kb-stats').innerHTML = cards.map(([name, docs, chunks, note]) => `<div class="kb-stat-card"><div class="kb-stat-name">${name}</div><div class="kb-stat-value">${docs}<span> 文档 / ${chunks} 切片</span></div><div class="kb-stat-note">${note}</div></div>`).join('') +
    `<div class="kb-stat-card muted-card"><div class="kb-stat-name">索引信息</div><div class="kb-stat-value">${stats.total_chunks || 0}<span> 切片</span></div><div class="kb-stat-note">最近索引 ${esc(stats.indexed_at || '-')} · ${Object.entries(overview.categories || {}).map(([k, v]) => `${esc(k)} ${v}`).join(' / ')}</div></div>`;
}

async function loadKnowledgeDocs() {
  const kb = state.kbTab === 'all' ? 'product' : state.kbTab;
  try {
    const data = await api(`/api/knowledge/documents?kb=${kb}&limit=60`);
    state.kbDocs = data.documents;
    if (state.kbTab === 'all') {
      state.kbDocs = [
        ...(state.kbDocs.slice(0, 5).map(d => ({...d, _kb: 'product'}))),
        ...(await api('/api/knowledge/documents?kb=policy&limit=5')).documents.map(d => ({...d, _kb: 'policy'})),
        ...(await api('/api/knowledge/documents?kb=faq&limit=5')).documents.map(d => ({...d, _kb: 'faq'})),
      ];
    } else {
      state.kbDocs = state.kbDocs.map(d => ({...d, _kb: kb}));
    }
    $('#kb-side-title').textContent = state.kbTab === 'all' ? '知识概览' : `${kbLabel(state.kbTab)}条目`;
    renderKnowledgeDocs();
  } catch (error) {
    toast(error.message);
  }
}

function renderKnowledgeDocs() {
  const root = $('#kb-doc-list');
  if (!state.kbDocs.length) {
    root.innerHTML = '<div class="empty-state">暂无条目</div>';
    return;
  }
  root.innerHTML = state.kbDocs.map(doc => `<button class="kb-doc ${state.kbActiveDoc === String(doc.id) ? 'active' : ''}" data-doc="${esc(doc.id)}">
    <span class="kb-doc-kb">${kbLabel(doc._kb)}</span>
    <span class="kb-doc-title">${esc(doc.title)}</span>
    <span class="kb-doc-sub">${esc(doc.subtitle || doc.category || '')}</span>
  </button>`).join('');
  $$('.kb-doc', root).forEach(button => button.addEventListener('click', () => showKnowledgeDoc(button.dataset.doc)));
}

async function showKnowledgeDoc(docId) {
  try {
    const document = await api(`/api/knowledge/documents/${encodeURIComponent(docId)}`);
    state.kbActiveDoc = String(docId);
    renderKnowledgeDocs();
    const item = document.item;
    let body = '';
    if (document.kind === 'products') {
      body = `<p>${esc(item.detail)}</p><h4>规格参数</h4><div class="kb-attr-grid">${Object.entries(item.specs || {}).map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('')}</div>
        ${item.size_chart ? `<h4>尺码表</h4><div class="kb-attr-grid">${Object.entries(item.size_chart).map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join('')}</div>` : ''}
        <h4>单 SKU 常见问题</h4>${(item.faqs || []).map(faq => `<div class="kb-qa"><b>${esc(faq.q)}</b><p>${esc(faq.a)}</p></div>`).join('')}`;
    } else if (document.kind === 'policies') {
      body = `<p>${esc(item.text)}</p>`;
    } else {
      body = `<p><b>问：</b>${esc(item.question)}</p><p><b>答：</b>${esc(item.answer)}</p>`;
    }
    $('#kb-results').innerHTML = `<article class="kb-detail"><div class="kb-detail-head"><span class="kb-detail-kind">${kbLabel(document.kind === 'products' ? 'product' : document.kind === 'policies' ? 'policy' : 'faq')}</span><h3>${esc(item.title || item.question)}</h3><div class="kb-meta-line"><span>ID ${esc(item.sku_id || item.policy_id || item.faq_id)}</span><span>${esc(item.category || '')}</span></div></div>${body}</article>`;
  } catch (error) {
    toast(error.message);
  }
}

async function searchKnowledge() {
  const query = $('#kb-search').value.trim();
  if (!query) {
    await loadKnowledgeDocs();
    $('#kb-results').innerHTML = '<div class="empty-state">输入关键词开始检索，例如“羽绒服 尺码”“七天无理由”“退款到账”。</div>';
    return;
  }
  state.kbQuery = query;
  try {
    const data = await api(`/api/knowledge/search?q=${encodeURIComponent(query)}&kb=${state.kbTab === 'all' ? 'all' : state.kbTab}&limit=10`);
    if (!data.results.length) {
      $('#kb-results').innerHTML = `<div class="empty-state">没有命中“${esc(query)}”的知识片段，可以换个说法或降低关键词数量。</div>`;
      return;
    }
    $('#kb-results').innerHTML = `<div class="kb-result-head">检索“${esc(query)}” · 命中 ${data.count} 条 · 召回后重排</div>` + data.results.map(item => `<article class="kb-result-card" data-doc="${esc(item.doc_id)}">
      <div class="kb-result-top"><span class="kb-detail-kind">${kbLabel(item.kb)}</span><span class="kb-source">${esc(item.source)}</span><span class="kb-score">${Number(item.score).toFixed(3)}</span></div>
      <h4>${esc(item.title)}</h4>
      <p>${esc(item.text)}</p>
      <div class="kb-score-bar"><i style="width:${Math.min(100, Number(item.score) * 100)}%"></i></div>
    </article>`).join('');
    $$('.kb-result-card').forEach(card => card.addEventListener('click', () => showKnowledgeDoc(card.dataset.doc)));
  } catch (error) {
    toast(error.message);
  }
}

/* ---------------- 事件绑定 ---------------- */
$('.inbox-tabs').addEventListener('click', event => {
  const button = event.target.closest('button[data-filter]');
  if (!button) return;
  applyFilter(button.dataset.filter);
});
$('#search').addEventListener('input', event => { state.search = event.target.value; renderSessions(); });
$('#send-button').addEventListener('click', () => send('manual'));
$('#message-input').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send('manual'); }
});
$('#refresh').addEventListener('click', () => refresh().then(() => toast('数据已刷新')));
$('#sessions-nav').addEventListener('click', () => {
  selectRail('sessions-nav');
  $('#ticket-overlay').hidden = true;
  $('#settings-overlay').hidden = true;
  $('#kb-overlay').hidden = true;
  toast('已返回会话工作台');
});
$('#tickets-nav').addEventListener('click', () => { selectRail('tickets-nav'); openTicketCenter(); });
$('#kb-nav').addEventListener('click', () => { selectRail('kb-nav'); openKnowledge(); });
$('#settings-nav').addEventListener('click', () => { selectRail('settings-nav'); openSettings(); });
$('#summary-toggle').addEventListener('click', () => { state.contextTab = '会话摘要'; renderContext(); toast('正在生成会话摘要'); });
$('.context-tabs').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  state.contextTab = button.textContent.trim();
  renderContext();
});
$('#kb-close').addEventListener('click', () => { $('#kb-overlay').hidden = true; selectRail('sessions-nav'); });
$('#kb-overlay').addEventListener('click', event => { if (event.target.id === 'kb-overlay') { $('#kb-overlay').hidden = true; selectRail('sessions-nav'); } });
$('#kb-search-button').addEventListener('click', searchKnowledge);
$('#kb-search').addEventListener('keydown', event => { if (event.key === 'Enter') searchKnowledge(); });
$('#kb-reload').addEventListener('click', async () => {
  await api('/api/knowledge/reload', {method: 'POST'});
  await loadKnowledge();
  toast('知识库已重新索引');
});
$('#kb-tabs').addEventListener('click', event => {
  const button = event.target.closest('button[data-kb]');
  if (!button) return;
  state.kbTab = button.dataset.kb;
  $$('#kb-tabs button').forEach(item => item.classList.toggle('active', item === button));
  state.kbActiveDoc = null;
  loadKnowledgeDocs();
});

$('#filter-button').addEventListener('click', event => openMenu(event.currentTarget, [
  {label: '全部会话', icon: '▤', onClick: () => applyFilter('all')},
  {label: '待接入', icon: '◷', onClick: () => applyFilter('待接入')},
  {label: '处理中', icon: '◉', onClick: () => applyFilter('处理中')},
  {label: '在线', icon: '●', onClick: () => applyFilter('在线')},
]));
$('#status-menu-button').addEventListener('click', event => openMenu(event.currentTarget, [
  {label: '在线', icon: '●', onClick: () => setAgentStatus('在线')},
  {label: '忙碌', icon: '◐', onClick: () => setAgentStatus('忙碌')},
  {label: '离线', icon: '○', onClick: () => setAgentStatus('离线')},
]));
$('#copilot-button').addEventListener('click', () => { state.contextTab = 'AI 辅助'; state.copilot = null; renderContext(); toast('正在生成坐席辅助建议'); });
$('#quick-reply-button').addEventListener('click', event => openQuickReplies(event.currentTarget));
$('#add-note-button').addEventListener('click', addNote);
$('#transfer-human-button').addEventListener('click', transferToHuman);

$('#ticket-close').addEventListener('click', () => { $('#ticket-overlay').hidden = true; selectRail('sessions-nav'); });
$('#ticket-overlay').addEventListener('click', event => { if (event.target.id === 'ticket-overlay') { $('#ticket-overlay').hidden = true; selectRail('sessions-nav'); } });
$('#ticket-search').addEventListener('input', event => {
  state.ticketQuery = event.target.value;
  state.ticketPage = 1;
  clearTimeout(window.__ticketTimer);
  window.__ticketTimer = setTimeout(loadTicketQueue, 240);
});
$('#ticket-status-filter').addEventListener('change', event => { state.ticketStatus = event.target.value; state.ticketPage = 1; loadTicketQueue(); });
$('#ticket-category-filter').addEventListener('change', event => { state.ticketCategory = event.target.value; state.ticketPage = 1; loadTicketQueue(); });
$('#ticket-priority-filter').addEventListener('change', event => { state.ticketPriority = event.target.value; state.ticketPage = 1; loadTicketQueue(); });
$('#ticket-assignee-filter').addEventListener('change', event => { state.ticketAssignee = event.target.value; state.ticketPage = 1; loadTicketQueue(); });
$('#ticket-overdue-filter').addEventListener('change', event => { state.ticketOverdue = event.target.checked; state.ticketPage = 1; loadTicketQueue(); });
$('#ticket-refresh').addEventListener('click', async () => {
  await loadTicketStats();
  await loadTicketQueue();
  toast('工单数据已刷新');
});
$('#new-ticket-button').addEventListener('click', openNewTicketModal);
$$('[data-ticket-view]').forEach(button => button.addEventListener('click', () => switchTicketView(button.dataset.ticketView)));

$('#settings-close').addEventListener('click', () => { $('#settings-overlay').hidden = true; selectRail('sessions-nav'); });
$('#settings-overlay').addEventListener('click', event => { if (event.target.id === 'settings-overlay') { $('#settings-overlay').hidden = true; selectRail('sessions-nav'); } });

$('#modal-close').addEventListener('click', closeModal);
$('#modal-cancel').addEventListener('click', closeModal);
$('#modal-overlay').addEventListener('click', event => { if (event.target.id === 'modal-overlay') closeModal(); });
$('#modal-submit').addEventListener('click', async () => {
  if (!modalSubmitHandler) return;
  const button = $('#modal-submit');
  button.disabled = true;
  try {
    await modalSubmitHandler();
    closeModal();
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});

document.addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    closeMenus();
    if (!$('#modal-overlay').hidden) return closeModal();
    if (!$('#ticket-overlay').hidden) { $('#ticket-overlay').hidden = true; return selectRail('sessions-nav'); }
    if (!$('#settings-overlay').hidden) { $('#settings-overlay').hidden = true; return selectRail('sessions-nav'); }
    $('#kb-overlay').hidden = true;
  }
});

function selectRail(activeId) {
  $$('.rail-item').forEach(item => item.classList.toggle('selected', item.id === activeId));
}

function applyFilter(filter) {
  state.filter = filter;
  $$('.inbox-tabs button[data-filter]').forEach(button => button.classList.toggle('active', button.dataset.filter === filter));
  const caption = $('#queue-caption');
  if (caption) caption.textContent = filter === 'all' ? '收件箱 · 全部渠道' : `筛选 · ${filter}`;
  renderSessions();
  const visible = state.sessions.filter(session => filter === 'all' || session.status === filter);
  if (visible.length && !visible.some(session => session.session_id === state.activeId)) {
    openSession(visible[0].session_id).catch(error => toast(error.message));
  }
}

window.addEventListener('scroll', () => {
  if (window.scrollY || document.documentElement.scrollTop) window.scrollTo(0, 0);
}, {passive: true});

refresh()
  .then(() => loadSettings())
  .catch(error => toast(error.message));
