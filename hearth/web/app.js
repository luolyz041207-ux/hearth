'use strict';
// Hearth 前端：只用 textContent 渲染（成员的话可能含任何字符，绝不当 HTML 解析）。
const $ = (id) => document.getElementById(id);
const h = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

const VIA = { grok_cli: 'Grok 命令行', acp_http: '会话记录', workbuddy_native: 'WorkBuddy 原会话', dsh_bridge: 'DSH', devin_acp: 'Devin 会话', self: '本人发送', 'pinned-sync': '自动同步', echo: '演示' };
const STATE = { sending: '处理中', unconfirmed: '送达未确认', delivered: '已送达', replied: '已回复', failed: '通道或执行失败', unsupported: '不支持', noreply: '没回复' };
const TERMINAL = new Set(['replied', 'failed', 'unsupported', 'noreply']);
const BUBBLE_THEME = new Map([
  ['千问', 'sky'], ['团子', 'navy'], ['阿茶', 'green'], ['Devin', 'ivory'],
  ['Claude', 'orange'], ['米粒', 'prism'], ['小满', 'gold'], ['dola', 'black'],
]);

const S = { room: null, members: [], byName: {}, owner: '主人', lastId: 0, seen: new Set(), rounds: new Map(), shareRounds: new Set(), lastDay: '', atBottom: true, filter: '', sending: false, pinnedLatest: new Map() };

function showActiveWork(roots) {
  S.activeWork = roots?.length === 1 ? roots[0] : null;
  $('activeWork').hidden = S.activeWork == null;
  $('activeWorkLabel').textContent = S.activeWork == null ? '' : `协作 #${S.activeWork} 进行中`;
}

async function refreshActiveWork() {
  try { showActiveWork((await api('/api/busy')).active_collaborations); }
  catch { /* 后端重启时保留当前状态，下一次再检查 */ }
}

function setTopic(topic, limit = null) {
  S.topic = topic;
  S.topicLimit = limit;
  if ($('topicReply')) $('topicReply').hidden = topic == null;
  if ($('topicLabel')) $('topicLabel').textContent = topic == null ? '' : `${limit ? '补充到协作' : '继续讨论'} #${topic}`;
  $('replyMode').disabled = topic != null;
  if (limit && $('workRounds')) $('workRounds').value = limit;
  updateSend();
}

const hhmm = (ts) => (String(ts || '').match(/T(\d\d:\d\d)/) || [])[1] || '';
const dayOf = (ts) => String(ts || '').slice(0, 10);
function dayLabel(d) {
  const today = new Date(); const pad = (n) => String(n).padStart(2, '0');
  const fmt = (x) => `${x.getFullYear()}-${pad(x.getMonth() + 1)}-${pad(x.getDate())}`;
  if (d === fmt(today)) return '今天';
  const y = new Date(today); y.setDate(today.getDate() - 1);
  return d === fmt(y) ? '昨天' : d;
}

function imageAvatar(mark) {
  if (typeof mark !== 'string' || !mark.startsWith('/') || mark.includes('..')) return '';
  return /\.(png|jpe?g|webp|gif)$/i.test(mark) ? mark : '';
}

function avatarFor(name, small) {
  const m = S.byName[name];
  const mark = m ? m.avatar : name.slice(0, 1);
  const a = h('span', 'avatar' + (small ? ' sm' : '') + (name === S.owner ? ' owner' : ''));
  const src = imageAvatar(mark);
  if (src) {
    const img = document.createElement('img');
    img.src = src;
    img.alt = '';
    a.append(img);
  } else {
    a.textContent = mark || name.slice(0, 1);
    if (m) a.style.background = m.color;
  }
  a.setAttribute('aria-hidden', 'true');
  return a;
}

// ---- live2d dock：点成员，右侧开脸（模型在谁家有就亮谁） ----
const L2D = { '米粒': 'nyamu', '青柠': '青柠' };
function openL2D(name) {
  const key = L2D[name];
  if (!key) return;
  // layout-level third column: the chat column shrinks, never covered — same feel as
  // devin's integrated side panel. panel is a grid child of .app, not an overlay.
  let panel = $('l2dPanel');
  if (!panel) {
    panel = h('aside'); panel.id = 'l2dPanel';
    const bar = h('div', 'l2d-bar');
    const title = h('span', 'l2d-title'); title.id = 'l2dTitle';
    const close = h('button', 'l2d-close', '\u00d7'); close.type = 'button'; close.title = '关闭';
    close.onclick = () => { panel.remove(); document.getElementById('app').classList.remove('l2d-open'); };
    bar.append(title, close);
    const frame = document.createElement('iframe');
    frame.id = 'l2dFrame'; frame.title = 'Live2D';
    panel.append(bar, frame);
    document.getElementById('app').append(panel);
  }
  document.getElementById('app').classList.add('l2d-open');
  $('l2dTitle').textContent = name;
  const frame = $('l2dFrame');
  if (frame.dataset.char !== key) {
    frame.src = `http://${location.hostname}:8321/index.html?char=${key}&bare=1`;
    frame.dataset.char = key;
  }
}

// ---- 一轮：主人的一句 + 每位成员的状态 ----
function seatOf(round, name) { return round.seats[name] || (round.seats[name] = { state: 'sending', detail: '' }); }
function setSeat(rid, name, state, detail) {
  const r = S.rounds.get(rid); if (!r || !S.byName[name]) return;
  if (r.inferMembers && !r.members.includes(name)) r.members.push(name);
  const seat = seatOf(r, name);
  if (TERMINAL.has(seat.state) && state !== 'replied') return; // 迟到的回复仍然算回复
  seat.state = state; if (detail) seat.detail = detail;
  paintSeats(r); paintTyping();
}
function seatMembers(r) { return r.members ? S.members.filter((m) => r.members.includes(m.name)) : S.members; }
function paintSeats(r) {
  const members = seatMembers(r);
  r.el.replaceChildren(...members.map((m) => {
    const seat = seatOf(r, m.name);
    const chip = h('span', 'seat ' + seat.state);
    chip.title = `${m.name}：${STATE[seat.state]}${seat.detail ? ' · ' + seat.detail : ''}`;
    chip.append(avatarFor(m.name, true), h('span', 'st', `${m.name} ${STATE[seat.state]}`));
    return chip;
  }), ...(r.done ? [h('span', 'seat done', members.length && members.every(m => seatOf(r, m.name).state === 'replied') ? '全部已回复' : '本轮等待结束')] : []));
}
function paintTyping() {
  const last = [...S.rounds.values()].pop();
  const box = $('typing'); box.replaceChildren();
  if (!last || last.done) return;
  const waiting = seatMembers(last).filter((m) => !TERMINAL.has(seatOf(last, m.name).state)).map((m) => m.name);
  if (waiting.length) { box.append(`等待 ${waiting.join('、')} 的结果`); for (let i = 0; i < 3; i++) box.append(h('i')); }
}

// 旧版本留下的记录没有 seat 字段：按文字认出是谁的送达/超时
function legacySeat(m) {
  const name = S.members.find((x) => m.from === x.name || (m.text || '').startsWith(x.name + ' '))?.name;
  if (!name || m.reply_to == null) return null;
  const t = m.text || '';
  if (/没有回复/.test(t)) return [name, 'noreply'];
  if (/没送到|送达失败|没收到/.test(t)) return [name, 'failed'];
  if (/已送进|已送到|已收下|已收到|签收/.test(t)) return [name, 'delivered'];
  return null;
}

// ---- 渲染一条 ----
function addDay(ts) {
  const d = dayOf(ts);
  if (d && d !== S.lastDay) { S.lastDay = d; (S.sink || $('list')).append(h('div', 'day', dayLabel(d))); }
}
function place(node, text) {
  node.dataset.text = text.toLowerCase();
  node.hidden = !!S.filter && !node.dataset.text.includes(S.filter);
  (S.sink || $('list')).append(node);
  $('empty').hidden = true;
}
function bubble(m) {
  const progress = m.kind === 'progress';
  const author = progress ? m.seat : m.from;
  const mine = !progress && author === S.owner;
  const row = h('div', 'row' + (mine ? ' mine' : ''));
  row.dataset.id = m.id;
  const wrap = h('div', 'bubble-wrap');
  const meta = h('div', 'meta');
  meta.append(h('span', 'who', author), h('span', null, hhmm(m.ts)));
  if (progress) {
    const badge = h('span', 'via', '工作动态');
    badge.title = '由房间根据任务状态生成，不是成员正式回复';
    meta.append(badge);
  }
  if (m.collaboration_note) meta.append(h('span', 'via', m.during_summary ?
    `补充到 #${m.thread} · 已开始汇总` : `补充到协作 #${m.thread}`));
  if (mine && m.mode) meta.append(h('span', 'via', m.round_limit ? `协作 · 最多 ${m.round_limit} 轮` :
    m.discuss ? '讨论' : m.mode === 'chat' ? '快速闲聊' : '认真任务'));
  if (!mine && VIA[m.via]) { const v = h('span', 'via', VIA[m.via]); v.title = '这句话是怎么到房间里的'; meta.append(v); }
  const body = h('div', 'bubble', m.text);
  const theme = !mine && BUBBLE_THEME.get(author);
  if (theme) body.dataset.theme = theme;
  wrap.append(meta, body);
  if ((m.text || '').length > 420 || (m.text || '').split('\n').length > 9) {
    body.classList.add('clamp');
    const more = h('button', 'more', '展开全文'); more.type = 'button';
    more.onclick = () => { const c = body.classList.toggle('clamp'); more.textContent = c ? '展开全文' : '收起'; };
    wrap.append(more);
  }
  if (mine && !m.collaboration_note) {
    if (m.discuss) {
      const topic = m.thread || m.id;
      const follow = h('button', 'more', m.thread ? `继续话题 #${topic}` : '补充要求');
      follow.type = 'button';
      follow.onclick = () => { setTopic(topic, m.round_limit); $('input').focus(); };
      wrap.append(follow);
    }
    const seats = h('div', 'seats');
    wrap.append(seats);
    S.rounds.set(m.id, { seats: {}, el: seats,
      members: Array.isArray(m.members) ? m.members : [],
      inferMembers: !Array.isArray(m.members) });
    paintSeats(S.rounds.get(m.id));
  }
  row.append(avatarFor(author), wrap);
  if (S.byName[author]) row.addEventListener('contextmenu', (e) => openContact(e, author));
  return row;
}

function render(m) {
  if (!m || typeof m.id !== 'number' || S.seen.has(m.id)) return;
  S.seen.add(m.id); S.lastId = Math.max(S.lastId, m.id);
  S.oldestId = S.oldestId == null ? m.id : Math.min(S.oldestId, m.id);
  if (m.request_type === 'share-wheel') {
    S.shareRounds.add(m.id);
    return;
  }
  if (m.peer_ping || m.code === 'peer-round-closed') return;
  if (m.code === 'round-closed' && S.shareRounds.has(m.reply_to)) return;

  const text = String(m.text ?? '');
  if (m.kind === 'evidence') {
    const meta = document.querySelector(`.row[data-id="${m.ref}"] .meta`);
    if (meta) {
      const chip = h('span', 'via ' + (m.missing ? 'evi-miss' : 'evi-ok'), m.missing ? '未核对到' : `已核对 · DSH 第 ${m.turn} 轮`);
      chip.title = text; meta.append(chip);
    }
    return;
  }
  if (m.kind === 'say') {
    addDay(m.ts); place(bubble(m), `${m.from} ${text}`);
    if (m.from !== S.owner && m.reply_to != null) setSeat(m.reply_to, m.from, 'replied');
    $('roomLast').textContent = `${m.from}：${text}`;
  } else if (m.kind === 'progress' && S.byName[m.seat]) {
    addDay(m.ts); place(bubble(m), `${m.seat} ${text}`);
  } else if (m.seat) {
    setSeat(m.reply_to, m.seat, m.state || (m.code === 'noreply' ? 'noreply' : m.code === 'delivered' ? 'delivered' : 'failed'), text);
  } else if (m.kind === 'file' && m.file) {
    addDay(m.ts);
    const row = h('div', 'row' + (m.from === S.owner ? ' mine' : '')); const wrap = h('div', 'bubble-wrap'); const meta = h('div', 'meta');
    meta.append(h('span', 'who', m.from), h('span', null, hhmm(m.ts)), h('span', 'via', m.via === 'pinned-sync' ? '自动同步' : m.reply_to != null ? '记忆征集' : '群文件'));
    wrap.append(meta);
    if (isImage(m.file.name)) {
      const image = h('img', 'chat-image'); image.loading = 'lazy'; image.alt = m.file.name;
      image.src = `/api/files/${m.file.id}/view`;
      image.onclick = () => preview(m.file);
      image.onerror = () => { image.hidden = true; };
      wrap.append(image);
    }
    wrap.append(fileCard(m.file, true)); row.append(avatarFor(m.from), wrap);
    if (m.via === 'pinned-sync') {
      row.dataset.pinnedFile = m.file.name; row.dataset.fileId = m.file.id;
      const latest = S.pinnedLatest.get(m.file.name);
      row.hidden = Boolean(latest && latest !== m.file.id);
    }
    if (S.byName[m.from]) row.addEventListener('contextmenu', (e) => openContact(e, m.from));
    place(row, `${m.from} ${m.file.name} ${m.file.summary || ''}`);
    if (m.reply_to != null) setSeat(m.reply_to, m.from, 'replied');
    $('roomLast').textContent = `${m.from}：[文件] ${m.file.name}`;
    filesChanged();
  } else if (m.kind === 'collection' || m.kind === 'chore' || m.kind === 'discuss') {
    addDay(m.ts);
    const card = h('div', 'collect'); const seats = h('div', 'seats');
    const daily = m.kind === 'chore';
    const talk = m.kind === 'discuss';
    const work = talk && m.round_limit;
    card.append(h('div', 'collect-title', work ? (m.stage === 'summary'
      ? (m.work_pending?.length ? '协作未完成 · 进度汇总' : '协作 · 全员报告完成')
      : `协作第 ${m.round}/${m.round_limit} 轮`)
      : talk ? (m.debate ? '她们在接话' : m.stage === 'summary' ? `讨论汇总 · ${m.members?.[0] || ''} 负责` : `讨论第 ${m.round} 轮 · 成员互相回应`)
      : daily ? `每日记忆整理 · ${m.day || ''}` : `群文件 · 家庭工程记忆征集 #${m.id}`),
      h('div', 'collect-sub', work ? text
        : talk ? (m.debate ? '有分歧就说出来，接对方的话，不用硬凑共识' : m.stage === 'summary' ? '汇总已同意的方案或仍未达成一致的分歧' : '每位看到其他人上一轮的意见后回应；全部同意才达成共识')
        : daily ? '各位把今天的工程记录写进自己的记忆目录，并同步到自己的客户端；结束后房间按文件修改时间核对'
        : '每位导出一份署名记忆文档存进群文件；没交、失败都会如实显示'), seats);
    S.rounds.set(m.id, { seats: {}, el: seats, members: m.members });
    paintSeats(S.rounds.get(m.id));
    place(card, `${talk ? text : '记忆整理'} ${(m.members || []).join(' ')}`);
    if (!talk) filesChanged();
  } else if (m.kind === 'system') {
    if (m.code === 'collaborate-stop') {
      if (m.thread === S.topic) setTopic(null);
      showActiveWork([]);
    }
    if (m.code === 'collaborate-done' && m.thread === S.topic) {
      $('replyMode').value = 'auto';
      setTopic(null);
    }
    if (/^code-/.test(m.code || '')) refreshCode();
    const legacy = legacySeat(m);
    const r = S.rounds.get(m.reply_to);
    if (legacy) setSeat(m.reply_to, legacy[0], legacy[1], text);
    else if (r && (m.code === 'round-closed' || /都回完了/.test(text))) { r.done = true; paintSeats(r); } // 收进那一轮，不再单独占一行
    else { addDay(m.ts); place(h('div', 'pill', text), text); }
  } else {
    const legacy = legacySeat(m);
    if (legacy) return setSeat(m.reply_to, legacy[0], legacy[1], text);
    addDay(m.ts);
    const note = h('details', 'note');
    const first = text.split('\n')[0].slice(0, 80);
    note.append(h('summary', null, `${m.from} 的说明 · ${hhmm(m.ts)} · ${first}${text.length > first.length ? '…' : ''}`), h('pre', null, text));
    place(note, `${m.from} ${text}`);
  }
  paintTyping();
}

// ---- 群文件 ----
const F = { open: false, timer: 0 };
const A = { items: [] };
const ACCEPTED_FILE = /\.(md|txt|json|csv|pdf|docx|xlsx|pptx|png|jpe?g|webp|gif)$/i;
const MAX_ATTACHMENT = 5 * 1024 * 1024;
const FILE_STATE = { submitted: '已提交', 'not-submitted': '未提交', sending: '征集中', delivered: '已送达·待提交', unconfirmed: '送达未确认', failed: '失败', unsupported: '不支持', noreply: '超时未交', replied: '已提交' };
const fmtSize = (n) => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
const extOf = (name) => ((String(name).match(/\.([a-z0-9]+)$/i) || [])[1] || 'file').toUpperCase().slice(0, 4);
const isImage = (name) => /\.(png|jpe?g|webp|gif)$/i.test(name);
const stamp = (ts) => String(ts || '').replace('T', ' ').slice(5, 16);
function fileCard(f, compact) {
  const card = h('div', 'file-card');
  const info = h('span', 'file-info');
  info.append(h('span', 'file-name', f.name), h('span', 'file-sub', `${f.author} · ${fmtSize(f.size)} · ${stamp(f.uploaded_at)}${f.category === 'memory' ? ' · 家庭记忆' : ''}`));
  if (f.summary && !compact) info.append(h('span', 'file-sum', f.summary));
  const acts = h('span', 'file-acts');
  if (f.pinned) info.firstChild.prepend(h('span', 'pin', '置顶'));
  if (isImage(f.name) || /\.(md|txt|json|csv)$/i.test(f.name)) { const b = h('button', 'mini', '预览'); b.type = 'button'; b.onclick = () => preview(f); acts.append(b); }
  const a = h('a', 'mini', '下载'); a.href = `/api/files/${f.id}/download`; a.setAttribute('download', f.name); acts.append(a);
  if (!compact) {
    if (f.author === S.owner) {
      const replace = h('button', 'mini', '更新'); replace.type = 'button';
      replace.onclick = () => { $('fileReplace').value = f.id; $('fileCategory').value = f.category; $('fileInput').click(); };
      acts.append(replace);
    }
    const archive = h('button', 'mini', '归档'); archive.type = 'button';
    archive.onclick = async () => {
      if (!confirm(`从当前群文件列表归档「${f.name}」？历史消息和原件仍可访问。`)) return;
      try {
        await api('/api/files/manage', { file_id: f.id, action: 'archive' });
        await loadFiles();
      } catch (err) { alert(`归档失败：${err.message}`); }
    };
    acts.append(archive);
  }
  const icon = h('span', 'file-icon' + (f.category === 'memory' ? ' mem' : ''), extOf(f.name));
  if (isImage(f.name) && !compact) {
    const thumb = h('img', 'file-thumb'); thumb.loading = 'lazy'; thumb.alt = '';
    thumb.src = `/api/files/${f.id}/view`; thumb.title = `预览 ${f.name}`;
    thumb.onload = () => { icon.hidden = true; };
    thumb.onerror = () => { thumb.hidden = true; };
    thumb.onclick = () => preview(f);
    card.append(thumb);
  }
  card.append(icon, info, acts);
  card.title = f.name;
  return card;
}
async function preview(f) {
  $('previewTitle').textContent = f.name; $('previewMeta').textContent = `${f.author} · ${fmtSize(f.size)} · ${stamp(f.uploaded_at)}`;
  $('previewText').textContent = '读取中…'; $('previewDownload').href = `/api/files/${f.id}/download`;
  $('previewImage').hidden = true; $('previewText').hidden = false;
  $('preview').showModal();
  if (isImage(f.name)) {
    $('previewText').hidden = true;
    $('previewImage').onerror = () => { $('previewImage').hidden = true; $('previewText').hidden = false; $('previewText').textContent = '图片无法预览，请下载后核对。'; };
    $('previewImage').src = `/api/files/${f.id}/view`;
    $('previewImage').hidden = false;
    return;
  }
  try {
    const j = await api(`/api/files/${f.id}/preview`);
    $('previewText').textContent = (j.text ?? '（不是文本文件，请下载查看）') + (j.truncated ? '\n\n……预览只显示前 10 万字，完整内容请下载。' : '');
  } catch (e) { $('previewText').textContent = `读取失败：${e.message}`; }
}
async function loadFiles() {
  try {
    const j = await api('/api/files');
    S.pinnedLatest = new Map(j.files.filter((f) => f.pinned && f.source === 'pinned-sync').map((f) => [f.name, f.id]));
    document.querySelectorAll('.row[data-pinned-file]').forEach((row) => {
      const latest = S.pinnedLatest.get(row.dataset.pinnedFile);
      row.hidden = Boolean(latest && latest !== row.dataset.fileId);
    });
    $('filesCount').textContent = j.files.length; $('filesCount').hidden = !j.files.length;
    $('filesSub').textContent = `${j.files.length} 个`;
    const replaceSelect = $('fileReplace'), selected = replaceSelect.value;
    const newFile = h('option', '', '新建文件，不替换'); newFile.value = '';
    replaceSelect.replaceChildren(newFile,
      ...j.files.filter((f) => f.author === S.owner).map((f) => {
        const option = h('option', '', `${f.name} · ${stamp(f.uploaded_at)}`);
        option.value = f.id; return option;
      }));
    replaceSelect.value = j.files.some((f) => f.id === selected && f.author === S.owner) ? selected : '';
    $('fileList').replaceChildren(...(j.files.length ? j.files.map((f) => { const li = h('li'); li.append(fileCard(f)); return li; })
      : [h('li', 'files-empty', '还没有文件。可以上传家庭工程资料，或者向全员征集记忆。')]));
    $('memList').replaceChildren(...j.members.map((m) => {
      const li = h('li', 'mem'); const text = h('span', 'mem-text');
      text.append(h('span', 'mem-name', m.name), h('span', 'mem-sub', m.latest_file ? `${m.memory_count} 份 · 最新 ${stamp(m.latest_file.uploaded_at)}` : (m.detail || `${m.channel} · 还没有提交记忆`)));
      const st = h('span', 'mem-state ' + m.state, FILE_STATE[m.state] || m.state); st.title = m.detail || '';
      li.append(avatarFor(m.name, true), text, st);
      return li;
    }));
  } catch { /* 房间重启时偶尔失败，下次再刷 */ }
}
async function refreshCode() {
  try {
    const status = await api('/api/code');
    const d = status.diff || {};
    const files = [...(d.changed || []), ...(d.added || []), ...(d.removed || [])];
    const expires = status.auto_window?.active ? status.auto_window.expires_at : null;
    $('codeBanner').hidden = !files.length;
    $('codeApprove').hidden = !files.length;
    $('codeRevert').hidden = !files.length;
    $('codeAutoStop').hidden = !expires;
    const pending = files.length ? `有 ${files.length} 个房间代码文件待批：${files.slice(0, 4).join('、')}${files.length > 4 ? '…' : ''}` : '';
    const window = expires ? `新增和修改在稳定 20 秒后自动批准，删除仍需手动批准；至 ${new Date(expires * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })} 失效` : '';
    $('codeBannerText').textContent = [pending, window].filter(Boolean).join(' · ');
    $('codeWindowSection').hidden = !expires;
    $('codeWindowDetails').textContent = window;
    $('filesBtn').title = expires ? `群文件 · 自动批准至 ${new Date(expires * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}` : '群文件';
  } catch { /* 下次再看 */ }
}
function filesChanged() { clearTimeout(F.timer); F.timer = setTimeout(loadFiles, 300); }
function openFiles(open) {
  F.open = open; $('files').hidden = !open; $('filesBtn').setAttribute('aria-expanded', String(open));
  if (open) loadFiles();
}
function note(id, text, cls) { const n = $(id); n.hidden = !text; n.textContent = text || ''; n.className = 'files-msg' + (cls ? ' ' + cls : ''); }

function feed(list) {
  const feedEl = $('feed');
  const stick = S.atBottom;
  [...list].sort((a, b) => a.id - b.id).forEach(render);
  if (stick) feedEl.scrollTop = feedEl.scrollHeight; else if (list.length) $('jump').hidden = false;
  if (!S.seen.size) $('empty').hidden = false;
}

// ---- 网络 ----
async function api(path, body) {
  const r = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || j.ok === false) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
}
async function catchUp(attempt = 0) {
  try { feed((await api(`/api/messages?after=${S.lastId}`)).messages); }
  catch { if (attempt < 5) setTimeout(() => catchUp(attempt + 1), 3000); }
}
const PAGE = 300;
const OLDER_PAGE = 1000;
async function loadTail() {
  const j = await api(`/api/messages?before=${Number.MAX_SAFE_INTEGER}&limit=${PAGE}`);
  feed(j.messages);
  S.olderDone = j.messages.length < PAGE;
}
function prependOlder(list) {
  const feedEl = $('feed'), oldHeight = feedEl.scrollHeight, oldTop = feedEl.scrollTop;
  const savedDay = S.lastDay; S.lastDay = ''; S.sink = document.createDocumentFragment();
  list.forEach(render);
  const chunkLastDay = S.lastDay;
  const frag = S.sink; S.sink = null; S.lastDay = savedDay;
  const box = $('list'), first = box.firstElementChild;
  if (first && first.classList.contains('day') && chunkLastDay && first.textContent === dayLabel(chunkLastDay)) first.remove();
  box.prepend(frag);
  feedEl.scrollTop = oldTop + (feedEl.scrollHeight - oldHeight);
}
function loadOlder() {
  if (S.olderP) return S.olderP;
  if (S.olderDone || S.olderError || S.oldestId == null) return Promise.resolve();
  S.olderP = (async () => {
    try {
      const j = await api(`/api/messages?before=${S.oldestId}&limit=${OLDER_PAGE}`);
      const list = [...j.messages].sort((a, b) => a.id - b.id).filter((m) => !S.seen.has(m.id));
      if (list.length) prependOlder(list);
      S.olderDone = j.messages.length < OLDER_PAGE;
    } catch { S.olderError = true; }
    finally { S.olderP = null; }
  })();
  return S.olderP;
}
async function loadAllOlder() { while (!S.olderDone && !S.olderError) await loadOlder(); }

function connect() {
  const es = new EventSource('/api/stream');
  es.onopen = () => { $('linkState').textContent = '在线'; catchUp(); };
  es.onmessage = (e) => { try { feed([JSON.parse(e.data)]); } catch { /* 心跳 */ } };
  es.onerror = () => { $('linkState').textContent = '重连中…'; };
}

async function presence() {
  try {
    const { seats } = await api('/api/presence');
    for (const m of S.members) {
      const p = seats[m.name] || {}; const li = document.querySelector(`[data-member="${CSS.escape(m.name)}"]`);
      if (!li) continue;
      li.querySelector('.dot').className = 'dot ' + (p.state || '');
      li.querySelector('.member-sub').textContent = p.detail ? `${p.label} · ${p.detail}` : p.label || '';
      li.title = `${m.name} · ${p.label || ''}\n${p.detail || ''}${p.at ? '\n检查于 ' + p.at.replace('T', ' ') : ''}`;
    }
  } catch { /* 房间重启时偶尔失败，下一轮再看 */ }
}

function mentionTokens(text) {
  const outsideCode = text.replace(/```[\s\S]*?```|`[^`\n]*`/g, ' ');
  return [...outsideCode.matchAll(/(?<![A-Za-z0-9_./@])@([\p{L}\p{N}_-]+)(?![\p{L}\p{N}_./@-])/gu)].map((m) => m[1]);
}
function updateRecipients() {
  const tokens = mentionTokens($('input').value);
  const unknown = tokens.filter((name) => !S.byName[name]);
  const names = S.members.filter((m) => tokens.includes(m.name)).map((m) => m.name);
  $('recipientHint').textContent = unknown.length ? `找不到 @${unknown[0]}，请从列表选择成员` :
    S.topic != null ? '补充话题只记备注，不新增投递' :
    !($('input').value.trim()) && A.items.length ? '仅分享群文件 · 不自动通知成员回复' :
    names.length ? `只通知 ${names.map((n) => '@' + n).join('、')}` : '群发 · 全员可回复';
  return !unknown.length;
}
function mentionAtCursor() {
  const input = $('input'); const before = input.value.slice(0, input.selectionStart);
  const match = before.match(/(^|[\s，,、])@([\p{L}\p{N}_-]*)$/u);
  return match ? { start: before.length - match[2].length - 1, query: match[2] } : null;
}
function insertMention(name) {
  const input = $('input'); const at = mentionAtCursor();
  const start = at ? at.start : input.selectionStart;
  const end = input.selectionEnd;
  const spacer = !at && start > 0 && !/\s/.test(input.value[start - 1]) ? ' ' : '';
  const inserted = `${spacer}@${name} `;
  input.value = input.value.slice(0, start) + inserted + input.value.slice(end);
  input.focus(); input.setSelectionRange(start + inserted.length, start + inserted.length);
  $('mentionMenu').hidden = true;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}
const C = { name: null };
function closeContact() {
  $('contactMenu').hidden = true;
  $('contactGroup').classList.remove('is-open');
  $('contactParent').setAttribute('aria-expanded', 'false');
}
function openContact(e, name) {
  if (!S.byName[name]) return;
  e.preventDefault();
  C.name = name;
  const menu = $('contactMenu');
  $('contactParent').firstChild.textContent = `联系 ${name} `;
  menu.classList.toggle('flip', e.clientX + 365 > window.innerWidth);
  menu.style.left = `${Math.max(8, Math.min(e.clientX, window.innerWidth - 190))}px`;
  menu.style.top = `${Math.max(8, Math.min(e.clientY, window.innerHeight - 100))}px`;
  menu.hidden = false;
  $('mentionMenu').hidden = true;
}
function showMentions() {
  const at = mentionAtCursor(); const menu = $('mentionMenu');
  const choices = at ? S.members.filter((m) => m.name.toLowerCase().startsWith(at.query.toLowerCase())) : [];
  S.mentionChoices = choices; S.mentionIndex = 0;
  menu.hidden = !choices.length;
  menu.replaceChildren(...choices.map((m, i) => {
    const option = h('button', '', `@${m.name} · ${m.title || m.adapter}`);
    option.type = 'button'; option.role = 'option'; option.setAttribute('aria-selected', i === 0 ? 'true' : 'false');
    option.onmousedown = (e) => e.preventDefault();
    option.onclick = () => insertMention(m.name);
    return option;
  }));
}
function moveMention(delta) {
  S.mentionIndex = (S.mentionIndex + delta + S.mentionChoices.length) % S.mentionChoices.length;
  [...$('mentionMenu').children].forEach((item, i) =>
    item.setAttribute('aria-selected', i === S.mentionIndex ? 'true' : 'false'));
}

function clearAttachments() {
  for (const item of A.items) if (item.url) URL.revokeObjectURL(item.url);
  A.items = [];
  $('attachFamily').checked = false; $('attachRedacted').checked = false;
  paintAttachments();
}
function paintAttachments() {
  if (!A.items.length) { $('attachFamily').checked = false; $('attachRedacted').checked = false; }
  $('attachments').hidden = !A.items.length;
  $('attachmentList').replaceChildren(...A.items.map((item) => {
    const chip = h('div', 'attachment-item');
    if (item.url) { const image = h('img'); image.src = item.url; image.alt = ''; chip.append(image); }
    const label = h('span', null, `${item.file.name} · ${fmtSize(item.file.size)}${item.id ? ' · 已入群' : ''}`);
    label.title = item.file.name;
    const remove = h('button', '', '×'); remove.type = 'button'; remove.title = `移除 ${item.file.name}`;
    remove.disabled = S.sending;
    if (item.id) remove.title += '（已入群的文件不会撤回）';
    remove.onclick = () => {
      if (item.url) URL.revokeObjectURL(item.url);
      A.items = A.items.filter((entry) => entry !== item);
      paintAttachments();
    };
    chip.append(label, remove);
    return chip;
  }));
  $('clearAttachments').disabled = S.sending;
  $('attachBtn').disabled = S.sending;
  $('attachFamily').disabled = S.sending; $('attachRedacted').disabled = S.sending;
  updateSend();
}
function appendFiles(files) {
  const added = Array.from(files);
  if (!added.length) return;
  if (S.sending) return;
  const invalid = added.find((file) => !ACCEPTED_FILE.test(file.name) || !file.size
    || file.size > MAX_ATTACHMENT || file.name.length > 160 || /[\\/\r\n]/.test(file.name) || file.name.startsWith('.'));
  const error = invalid ? `${invalid.name} 不能作为附件：只支持常见文档和图片，单个 5 MB 以内。` :
    A.items.length + added.length > 8 ? '一次最多添加 8 个附件。' : '';
  if (error) { $('error').textContent = error; $('error').hidden = false; return; }
  $('error').hidden = true;
  $('attachFamily').checked = false; $('attachRedacted').checked = false;
  A.items.push(...added.map((file) => ({ file, url: isImage(file.name) ? URL.createObjectURL(file) : null, id: null })));
  paintAttachments();
}
function readBase64(file) {
  return new Promise((ok, bad) => {
    const reader = new FileReader();
    reader.onload = () => ok(String(reader.result).split(',')[1] || '');
    reader.onerror = () => bad(reader.error);
    reader.readAsDataURL(file);
  });
}

async function send() {
  const input = $('input'); const text = input.value.trim();
  if (!updateSend()) return;
  const roundInput = $('workRounds');
  const rounds = isCollaboration() && S.topic == null ? roundInput?.valueAsNumber : undefined;
  const topic = S.topic;
  S.sending = true; $('send').disabled = true; $('error').hidden = true;
  try {
    paintAttachments();
    for (const item of A.items) {
      if (item.id) continue;
      const response = await api('/api/files', {
        name: item.file.name, content_base64: await readBase64(item.file),
        category: 'document', scope: 'family', family_only: true, redacted: true
      });
      item.id = response.file.id;
      paintAttachments();
    }
    if (text) {
      const result = await api('/api/master', { text, mode: $('replyMode').value, topic, rounds,
        file_ids: A.items.map((item) => item.id) });
      if (result.collaboration_topic && topic == null && S.topic == null) setTopic(result.collaboration_topic, rounds || 1);
      if (result.collaboration_topic) refreshActiveWork();
    }
    input.value = ''; $('mentionMenu').hidden = true; grow(); S.atBottom = true;
    clearAttachments();
    loadFiles();
  } catch (e) {
    const uploaded = A.items.filter((item) => item.id).length;
    $('error').textContent = `${uploaded ? `${uploaded} 个附件已进群，不会再次上传；` : ''}未完成发送：${e.message}。文字和未发附件仍在这里。`;
    $('error').hidden = false;
  } finally { S.sending = false; paintAttachments(); updateSend(); input.focus(); }
}

$('cancelTopic')?.addEventListener('click', () => { setTopic(null); $('input').focus(); });
$('stopWork')?.addEventListener('click', async () => {
  const root = S.activeWork;
  if (root == null || !confirm(`强制停止协作 #${root}？尚未开始的轮次将取消，已发给成员的任务无法撤回。`)) return;
  $('stopWork').disabled = true;
  try {
    await api('/api/collaboration/stop', { thread: root });
    showActiveWork([]);
    if (S.topic === root) setTopic(null);
  } catch (e) {
    $('error').textContent = `停止失败：${e.message}`;
    $('error').hidden = false;
  } finally { $('stopWork').disabled = false; refreshActiveWork(); }
});
$('replyMode').addEventListener('change', updateSend);
$('workRounds')?.addEventListener('input', updateSend);

function grow() { const t = $('input'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, 154) + 'px'; }
function isCollaboration() {
  return S.topic != null ? Boolean(S.topicLimit) : $('replyMode').value === 'collaborate';
}
function updateSend() {
  const n = $('input').value.trim().length;
  const validRecipients = updateRecipients();
  const hasFiles = A.items.length > 0;
  const confirmed = !hasFiles || ($('attachFamily').checked && $('attachRedacted').checked);
  const work = S.topic == null && isCollaboration();
  const control = $('roundsControl');
  const rounds = $('workRounds');
  if (control) control.hidden = !work;
  const invalidRounds = work && rounds && (!rounds.value || !rounds.validity.valid);
  const canSend = Boolean((n || hasFiles) && !S.sending && n <= 2000 && !invalidRounds && validRecipients && confirmed);
  $('send').disabled = !canSend;
  $('counter').textContent = invalidRounds ? '轮数须为 1–50' : !confirmed ? '先确认附件范围与脱敏' : n > 1500 ? `${n} / 2000` : '';
  return canSend;
}

// ---- 启动 ----
async function boot() {
  const info = await api('/api/room').catch(() => null);
  if (info) {
    S.room = info.room; S.owner = info.owner; S.members = info.members;
    S.members.forEach((m) => { S.byName[m.name] = m; });
    const cleanUrl = (url) => String(url || '').replace(/\/+$/, '');
    const links = Array.isArray(info.roomLinks) ? info.roomLinks.filter((x) => x && x.id && x.url) : [];
    const currentUrl = cleanUrl(location.origin);
    if (!links.some((x) => cleanUrl(x.url) === currentUrl)) links.unshift({ id: info.room.id, title: info.room.title, url: currentUrl });
    const uniqueRooms = [];
    for (const link of links) {
      if (!uniqueRooms.some((x) => x.id === link.id || cleanUrl(x.url) === cleanUrl(link.url))) uniqueRooms.push(link);
    }
    uniqueRooms.sort((a, b) => (cleanUrl(a.url) === currentUrl ? -1 : cleanUrl(b.url) === currentUrl ? 1 : 0));
    $('roomList').replaceChildren(...uniqueRooms.map((link) => {
      const active = cleanUrl(link.url) === currentUrl;
      const btn = h('button', 'room' + (active ? ' is-active' : ''));
      btn.type = 'button'; btn.dataset.room = link.id;
      if (active) btn.setAttribute('aria-current', 'true');
      const icon = h('span', 'room-icon', (link.title || link.id).slice(0, 1)); icon.setAttribute('aria-hidden', 'true');
      const title = active ? h('span', 'room-title', link.title || link.id) : h('span', 'room-title', link.title || link.id);
      const last = active ? h('span', 'room-last', '正在连接…') : h('span', 'room-last', '点击切换');
      if (active) { title.id = 'roomTitle'; last.id = 'roomLast'; }
      const text = h('span', 'room-text'); text.append(title, last);
      btn.append(icon, text);
      if (!active) btn.onclick = () => { location.href = cleanUrl(link.url) + '/'; };
      return btn;
    }));
    $('title').textContent = info.room.title; $('roomTitle').textContent = info.room.title;
    $('subtitle').textContent = info.room.subtitle; $('ownerName').textContent = info.owner;
    $('ownerAvatar').textContent = info.owner.slice(0, 1);
    document.title = `${info.room.title} · Hearth`;
    $('members').replaceChildren(...S.members.map((m) => {
      const li = h('li', 'member'); li.dataset.member = m.name;
      const textOnly = Array.isArray(m.capabilities) && m.capabilities.length > 0 && m.capabilities.every((cap) => cap === 'text');
      const subtitle = [m.title || '', textOnly ? '纯文本' : ''].filter(Boolean).join(' · ');
      const text = h('span', 'member-text'); text.append(h('span', 'member-name', m.name), h('span', 'member-sub', subtitle));
      li.append(avatarFor(m.name), text, h('span', 'dot'));
      li.role = 'button'; li.tabIndex = 0; li.title = L2D[m.name] ? `点击开 ${m.name} 的 Live2D` : `${m.name}`;
      li.onclick = () => openL2D(m.name);
      li.oncontextmenu = (e) => openContact(e, m.name);
      li.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openL2D(m.name); } };
      return li;
    }));
    updateSend();
  }
  await loadTail();
  connect(); presence(); setInterval(presence, 20000);
  refreshActiveWork(); setInterval(refreshActiveWork, 10000);
  loadFiles(); refreshCode(); setInterval(refreshCode, 15000); if (location.hash === '#files') openFiles(true);
}

$('input').addEventListener('keydown', (e) => {
  if (!$('mentionMenu').hidden && S.mentionChoices?.length && !e.isComposing) {
    if (e.key === 'Escape') { e.preventDefault(); $('mentionMenu').hidden = true; return; }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); moveMention(e.key === 'ArrowDown' ? 1 : -1); return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault(); insertMention(S.mentionChoices[S.mentionIndex].name); return;
    }
  }
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return; // 输入法选字的回车不发送
  e.preventDefault(); send();
});
$('input').addEventListener('input', () => { grow(); updateSend(); showMentions(); });
$('input').addEventListener('click', showMentions);
$('input').addEventListener('compositionend', () => { updateSend(); showMentions(); });
$('contactParent').addEventListener('click', () => {
  const open = $('contactGroup').classList.toggle('is-open');
  $('contactParent').setAttribute('aria-expanded', String(open));
});
$('contactMention').addEventListener('click', () => { if (C.name) insertMention(C.name); closeContact(); });
$('contactPrivate').addEventListener('click', () => {
  if (!C.name) return;
  $('privateTitle').textContent = `与 ${C.name} 私聊 · 尚未开放`;
  closeContact();
  $('privatePreview').showModal();
});
$('privateClose').addEventListener('click', () => $('privatePreview').close());
document.addEventListener('pointerdown', (e) => { if (!$('contactMenu').contains(e.target)) closeContact(); });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeContact(); });
$('attachBtn').addEventListener('click', () => $('attachInput').click());
$('attachInput').addEventListener('change', () => { appendFiles($('attachInput').files); $('attachInput').value = ''; });
$('attachFamily').addEventListener('change', updateSend);
$('attachRedacted').addEventListener('change', updateSend);
$('clearAttachments').addEventListener('click', () => {
  if (A.items.some((item) => item.id) && !confirm('已上传的文件还在群里，只移除输入框中的附件引用。继续吗？')) return;
  clearAttachments();
});
function draggingFiles(e) { return [...(e.dataTransfer?.types || [])].includes('Files'); }
window.addEventListener('dragenter', (e) => { if (draggingFiles(e)) { e.preventDefault(); $('dropOverlay').hidden = false; } });
window.addEventListener('dragover', (e) => {
  if (!draggingFiles(e)) return;
  e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; $('dropOverlay').hidden = false;
});
window.addEventListener('dragleave', (e) => {
  if (e.clientX <= 0 || e.clientY <= 0 || e.clientX >= innerWidth || e.clientY >= innerHeight) $('dropOverlay').hidden = true;
});
window.addEventListener('drop', (e) => {
  if (!draggingFiles(e)) return;
  e.preventDefault(); $('dropOverlay').hidden = true;
  appendFiles(e.dataTransfer.files);
});
$('send').addEventListener('click', send);
window.addEventListener('pageshow', updateSend);
updateSend();
$('feed').addEventListener('scroll', () => {
  const f = $('feed'); S.atBottom = f.scrollHeight - f.scrollTop - f.clientHeight < 40;
  if (S.atBottom) $('jump').hidden = true;
  if (f.scrollTop < 120) loadOlder();
});
$('jump').addEventListener('click', () => { const f = $('feed'); f.scrollTop = f.scrollHeight; $('jump').hidden = true; });
$('search').addEventListener('input', async (e) => {
  S.filter = e.target.value.trim().toLowerCase();
  if (S.filter && !S.olderDone) await loadAllOlder();
  if (S.filter !== e.target.value.trim().toLowerCase()) return;
  for (const node of $('list').children) if (node.dataset.text != null) node.hidden = !!S.filter && !node.dataset.text.includes(S.filter);
});
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); $('search').focus(); }
  if (e.key === 'Escape' && document.activeElement === $('search')) { $('search').value = ''; $('search').dispatchEvent(new Event('input')); $('input').focus(); }
});
$('menuBtn').addEventListener('click', () => $('app').classList.toggle('side-open'));
$('filesBtn').addEventListener('click', () => openFiles(!F.open));
$('filesClose').addEventListener('click', () => openFiles(false));
$('previewClose').addEventListener('click', () => $('preview').close());
$('preview').addEventListener('close', () => { $('previewImage').src = ''; });
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && F.open && !$('preview').open && document.activeElement !== $('search')) openFiles(false); });
$('fileInput').addEventListener('change', () => {
  const f = $('fileInput').files[0];
  $('pickLabel').textContent = f ? `${f.name} · ${fmtSize(f.size)}` : '选择文件 · Markdown/文本/JSON/CSV/PDF/图片';
  if (f && /\.(md|txt|json|csv)$/i.test(f.name) && /记忆|memory/i.test(f.name)) $('fileCategory').value = 'memory';
  else if (f && !/\.(md|txt|json|csv)$/i.test(f.name)) $('fileCategory').value = 'document';
});
$('uploadForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const file = $('fileInput').files[0];
  if (!file) return note('uploadMsg', '先选择一个文件', 'bad');
  if (!$('familyOnly').checked || !$('redacted').checked) return note('uploadMsg', '请先勾选两项确认：只含家庭资料、已去掉凭据', 'bad');
  $('uploadBtn').disabled = true; note('uploadMsg', '上传中…');
  try {
    const b64 = await new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(',')[1] || ''); r.onerror = () => bad(r.error); r.readAsDataURL(file); });
    const replaces = $('fileReplace').value;
    const j = await api('/api/files', { name: file.name, content_base64: b64, category: $('fileCategory').value, summary: $('fileSummary').value.trim(), scope: 'family', family_only: true, redacted: true, ...(replaces ? { replaces } : {}) });
    note('uploadMsg', j.created ? `${replaces ? '已更新' : '已上传'}：${j.file.name}${replaces ? '；旧版仅从列表隐藏，历史仍可访问' : ''}` : '这个文件已经在群文件里了，没有重复上传', 'ok');
    $('uploadForm').reset(); $('fileInput').dispatchEvent(new Event('change')); loadFiles();
  } catch (err) { note('uploadMsg', `没传上去：${err.message}`, 'bad'); }
  finally { $('uploadBtn').disabled = false; }
});
$('codeApprove').addEventListener('click', async () => {
  if (!confirm('批准这些房间代码改动，并开启 20 分钟自动批准？之后新增/修改的房间代码文件稳定 20 秒后自动通过；删除仍需手动批准。到期或点击关闭即失效。')) return;
  try { await api('/api/code/approve', { note: '主人在界面批准', auto_approve_20m: true }); }
  catch (e) { alert(`没批准成功：${e.message}`); }
  refreshCode();
});
$('codeRevert').addEventListener('click', async () => {
  if (!confirm('把房间代码恢复成上次批准的版本？未批准的改动会另存备份，房间会在空闲时自动重启。')) return;
  try { await api('/api/code/revert', {}); } catch (e) { alert(`没恢复成功：${e.message}`); }
  refreshCode();
});
async function stopAutoApproval() {
  try { await api('/api/code/auto-stop', {}); } catch (e) { alert(`没关闭成功：${e.message}`); }
  refreshCode();
}
$('codeAutoStop').addEventListener('click', stopAutoApproval);
$('codeAutoStopInFiles').addEventListener('click', stopAutoApproval);
$('dailyBtn').addEventListener('click', async () => {
  if (!confirm('现在让各位整理今天的工程记录，写进自己的记忆目录并同步到客户端？')) return;
  try { const j = await api('/api/memory/daily', {}); note('collectMsg', `已发起今日记忆整理 #${j.id}`, 'ok'); }
  catch (e) { note('collectMsg', `没发起：${e.message}`, 'bad'); }
});
$('collectBtn').addEventListener('click', async () => {
  if (!confirm('向全部成员征集家庭工程记忆？\n每位会导出一份署名 Markdown 存进群文件，全员可见。')) return;
  $('collectBtn').disabled = true;
  try { const j = await api('/api/files/collect', {}); note('collectMsg', `已发起征集 #${j.id}，每位的结果会出现在群聊和这里`, 'ok'); }
  catch (err) { note('collectMsg', `没发起：${err.message}`, 'bad'); }
  finally { $('collectBtn').disabled = false; loadFiles(); }
});
boot();
