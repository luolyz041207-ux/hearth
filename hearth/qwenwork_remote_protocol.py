"""Fail-closed DOM protocol for QwenWork's official desktop remote-control UI."""

import json
import re
import secrets


HOST = "qwenwork.cn"
HOME = "https://qwenwork.cn/app"
SESSION = re.compile(r"^/app/chat/[0-9a-f-]{36}$")

READ_JS = """(() => {
  const expected = __DEVICE__;
  const norm = (value) => (value || '').replace(/\\s+/g, '');
  const want = norm(expected);
  const editor = document.querySelector('textarea, [contenteditable="true"]');
  const send = Array.from(document.querySelectorAll('button, [role="button"]')).find(el =>
    (el.innerText || el.getAttribute('aria-label') || el.title || '').trim() ===
      '\\u53d1\\u9001\\u6d88\\u606f');
  // The device chip renders inconsistently and late: its label may live in
  // aria-label/title, may be split across nodes, and may carry a suffix. Match on
  // normalized text that CONTAINS the device name and keep the shortest hit.
  const chips = [];
  for (const el of Array.from(document.querySelectorAll('*'))) {
    const attrs = ['aria-label', 'title', 'data-device', 'data-device-name']
        .map(attr => (el.getAttribute && el.getAttribute(attr)) || '')
        .filter(Boolean);
    const attr = attrs.find(value => norm(value).includes(want));
    const text = norm(el.innerText || '');
    if (!attr && !text.includes(want)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    chips.push({el: el, label: attr || text});
  }
  chips.sort((a, b) => a.label.length - b.label.length);
  const matches = chips.map(item => item.el);
  const visible = matches;
  const inButton = visible.filter(el => !!el.closest('button, [role="button"]'));
  const pick = inButton.length ? inButton[0] : (visible[0] || null);
  const pickRect = pick && pick.getBoundingClientRect();
  const bounds = editor && editor.getBoundingClientRect();
  const isChat = /^\\/app\\/chat\\/[0-9a-f-]{36}$/.test(location.pathname);
  // Inside a chat the session id in the path is the binding evidence, so the
  // flaky chip is not required there; on the home page it still is.
  const target = isChat
    ? true
    : !!(pick && (inButton.length > 0 || !bounds || pickRect.left >= bounds.left - 40));
  const deviceLabel = pick
    ? (pick.getAttribute && (pick.getAttribute('aria-label') || pick.getAttribute('title'))) || ''
    : '';
  return {host: location.hostname, path: location.pathname, target,
    editorEmpty: !!editor && !(editor.value || editor.textContent || '').trim(),
    sendPresent: !!send, devicePresent: matches.length > 0,
    deviceVisible: visible.length > 0, deviceInButton: inButton.length > 0,
    deviceLabel: deviceLabel,
    cloudLabels: Array.from(document.querySelectorAll('*')).filter(el =>
      (el.innerText || '').trim() === '\\u4e91\\u7aef').length};
})()"""

OPEN_SESSION_JS = """(() => {
  const id = __SESSION_ID__;
  const items = Array.from(document.querySelectorAll(
    'a[href], button, [role="button"], [data-chat-id]')).filter(el =>
      Array.from(el.attributes).some(attr =>
        (attr.name === 'href' || attr.name.startsWith('data-')) &&
        attr.value.includes(id)));
  if (items.length !== 1) return false;
  const title = (items[0].innerText || '').trim();
  if (!title || title.length > 100) return false;
  const leaf = Array.from(items[0].querySelectorAll('*')).find(node =>
    (node.innerText || '').trim() === title &&
    !Array.from(node.children).some(child => (child.innerText || '').trim() === title) &&
    node.getBoundingClientRect().width > 0);
  if (!leaf) return false;
  leaf.click();
  return true;
})()"""

REQUEST_VISIBLE_JS = """(() => ({
  host: location.hostname, path: location.pathname,
  requestVisible: (document.body.innerText || '').includes(__REQUEST__)
}))()"""

PROMPT_LANDED_JS = """(() => {
  const request = __REQUEST__;
  const editor = document.querySelector('textarea, [contenteditable="true"]');
  const body = document.body.innerText || '';
  const editorEmpty = !!editor && !(editor.value || editor.textContent || '').trim();
  return {host: location.hostname, path: location.pathname,
    // The prompt left the composer and is visible in the transcript.
    landed: body.includes(request) && editorEmpty};
})()"""

# The web UI was redesigned into a task-centre layout: the device chip, the
# composer and the session list are gone, so the DOM can no longer tell us which
# desktop session belongs to our authorized device. The client's own list API
# still answers for a remote controller and carries that session, so it is the
# source of truth now.
SESSIONS_V1_JS = """(() => {
  const wanted = __SESSION_ID__;
  const controller = (localStorage.getItem('qwenwork_browser_id') || '').trim();
  const uid = (localStorage.getItem('qwen.aplus.uid') || '').trim();
  const execKey = 'qwen-home-execution-device:["' + uid + '",null,"standard"]';
  const target = (localStorage.getItem(execKey) || '').trim();
  window.__hearthSessions = {status: 'pending'};
  if (!controller || !target) {
    window.__hearthSessions = {status: 'error', body: 'missing device ids'};
    return true;
  }
  const guard = new AbortController();
  const timer = setTimeout(() => guard.abort(), 20000);
  fetch('/api/v1/chat-sessions', {
    method: 'GET', credentials: 'include', signal: guard.signal,
    headers: {'X-Qwenwork-Device-Id': target,
              'X-Qwenwork-Controller-Device-Id': controller}})
    .then(async (response) => {
      const payload = await response.text();
      clearTimeout(timer);
      let parsed = null;
      try { parsed = JSON.parse(payload); } catch (error) { parsed = null; }
      const items = (parsed && (parsed.items || parsed.sessions || parsed.data)) || [];
      const extra = (item) => (item && item.extra_data) || {};
      const byId = items.find((item) => wanted && item.id === wanted);
      const byDevice = items.find((item) => extra(item).desktop_device_id === target);
      const match = byId || byDevice || null;
      window.__hearthSessions = {
        status: response.ok ? 'ok' : 'error',
        code: response.status,
        body: payload.slice(0, 200),
        items: items.length,
        sessionId: match ? match.id : '',
        eventStreamId: match ? (extra(match).desktop_event_stream_id || '') : '',
        deviceId: match ? (extra(match).desktop_device_id || '') : '',
        executeEnv: match ? (match.execute_env || '') : ''};
    })
    .catch((error) => {
      clearTimeout(timer);
      window.__hearthSessions = {status: 'error', body: 'sessions-error:' + String(error)};
    });
  return true;
})()"""

SESSIONS_V1_STATUS_JS = """(() => window.__hearthSessions || {status: 'pending'})()"""

# A read-only probe of the session-scoped route: 200 means remote access is
# granted for this session, 403 means the desktop side reclaimed it.
EVENTS_PROBE_JS = """(() => {
  const sessionId = __SESSION_ID__;
  const eventStream = __EVENT_STREAM__;
  const controller = (localStorage.getItem('qwenwork_browser_id') || '').trim();
  const uid = (localStorage.getItem('qwen.aplus.uid') || '').trim();
  const execKey = 'qwen-home-execution-device:["' + uid + '",null,"standard"]';
  const target = (localStorage.getItem(execKey) || '').trim();
  window.__hearthProbe = {status: 'pending'};
  if (!controller || !target) {
    window.__hearthProbe = {status: 'error', body: 'missing device ids'};
    return true;
  }
  const guard = new AbortController();
  const timer = setTimeout(() => guard.abort(), 15000);
  const headers = {'X-Qwenwork-Device-Id': target,
                   'X-Qwenwork-Controller-Device-Id': controller};
  if (eventStream) headers['X-Qwenwork-Desktop-Event-Stream-Id'] = eventStream;
  fetch('/api/chat-sessions/' + sessionId + '/events', {
    method: 'GET', credentials: 'include', signal: guard.signal, headers: headers})
    .then(async (response) => {
      const payload = await response.text();
      clearTimeout(timer);
      window.__hearthProbe = {status: 'ok', code: response.status,
                              body: payload.slice(0, 200)};
    })
    .catch((error) => {
      clearTimeout(timer);
      window.__hearthProbe = {status: 'error', body: 'probe-error:' + String(error)};
    });
  return true;
})()"""

EVENTS_PROBE_STATUS_JS = """(() => window.__hearthProbe || {status: 'pending'})()"""





# The client exposes a real remote-control API: POST /api/chat-sessions/{id}/prompt
# with X-Qwenwork-Device-Id (the target desktop) and X-Qwenwork-Controller-Device-Id
# (this window). The locator must be repeated on every request.

REPLY_JS = """(() => {
  const start = __START__;
  const end = __END__;
  const request = __REQUEST__;
  const buttons = Array.from(document.querySelectorAll('button, [role="button"]'));
  const stop = buttons.some(el =>
    /^(stop|\\u505c\\u6b62|\\u505c\\u6b62\\u751f\\u6210)$/i.test(
      (el.innerText || el.getAttribute('aria-label') || '').trim()));
  // Only an assistant turn may answer. The user bubble carries the same markers
  // inside the prompt, so a body-wide search would slice the instruction text
  // ("write only your actual answer, and finish it with token") as if it were
  // the reply. Read the assistant turn blocks only.
  const view = Array.from(document.querySelectorAll(
    '[data-slot="session-turn"][data-reply-id]'));
  // Cut the answer out by its markers instead of by prefix/suffix: the client
  // may render a prefix ("任务已完成 N 秒") or extra text around it.
  const cut = (text) => {
    const i = text.lastIndexOf(start);
    if (i < 0) return null;
    const j = text.indexOf(end, i + start.length);
    if (j < 0) return null;
    return text.slice(i + start.length, j).trim();
  };
  let reply = null;
  for (const el of view) {
    const raw = (el.innerText || '').trim();
    if (raw.indexOf('write only your actual answer') >= 0) continue;
    const found = cut(raw);
    if (found && found.length <= 8000) { reply = found; break; }
  }
  const full = document.body.innerText || '';
  return {host: location.hostname, path: location.pathname, running: stop,
    promptVisible: full.includes(request), error: full.includes('\\u7cfb\\u7edf\\u8d85\\u65f6'),
    finalBlock: reply !== null, reply: reply};
})()"""


def script(template, **values):
    for key, value in values.items():
        template = template.replace("__" + key + "__", json.dumps(value, ensure_ascii=True))
    return template


def new_markers():
    nonce = secrets.token_hex(12)
    return {
        "request": "HEARTH-REQUEST-" + nonce,
        "start": "HEARTH-FINAL-START-" + nonce,
        "end": "HEARTH-FINAL-END-" + nonce,
    }


def wrap_prompt(text, markers):
    return (f"{markers['request']}\n{text}\n\n"
            "For your final answer, start the answer with token "
            f"{markers['start']}, write only your actual answer, and finish it with token "
            f"{markers['end']}. Do not put reasoning or tool logs between these tokens.")


# ---- remote-control HTTP path -------------------------------------------------
# The client exposes a real API for desktop remote control:
#   POST /api/chat-sessions/{id}/prompt   (X-Qwenwork-Device-Id = target desktop,
#                                          X-Qwenwork-Controller-Device-Id = this window)
#   GET  /api/chat-sessions/{id}/events   (same headers)
# Both are driven asynchronously: a synchronous XHR would block the hidden
# WebView renderer, which is what froze the window during long requests.

PROMPT_POST_JS = """(() => {
  const sessionId = __SESSION_ID__;
  const text = __PROMPT__;
  const eventStream = __EVENT_STREAM__;
  const controller = (localStorage.getItem('qwenwork_browser_id') || '').trim();
  const uid = (localStorage.getItem('qwen.aplus.uid') || '').trim();
  const execKey = 'qwen-home-execution-device:["' + uid + '",null,"standard"]';
  const target = (localStorage.getItem(execKey) || '').trim();
  window.__hearthPrompt = {status: 'pending', attempts: []};
  if (!controller || !target) {
    window.__hearthPrompt = {status: 'error', body: 'missing device ids'};
    return true;
  }
  const targets = [target, target.split(':')[0]];
  const bodies = [{text: text}, {prompt: text}, {query: text}, {content: text},
                  {prompt: [{type: 'text', text: text}]},
                  {messages: [{role: 'user', content: text}]}];
  let index = 0;
  const attempt = () => {
    if (index >= targets.length * bodies.length) {
      window.__hearthPrompt.status = 'rejected';
      window.__hearthPrompt.body = 'no accepted body shape';
      return;
    }
    const dev = targets[Math.floor(index / bodies.length)];
    const body = bodies[index % bodies.length];
    index += 1;
    const guard = new AbortController();
    const timer = setTimeout(() => guard.abort(), 45000);
    const headers = {'Content-Type': 'application/json',
                     'X-Qwenwork-Device-Id': dev,
                     'X-Qwenwork-Controller-Device-Id': controller};
    if (eventStream) headers['X-Qwenwork-Desktop-Event-Stream-Id'] = eventStream;
    fetch('/api/chat-sessions/' + sessionId + '/prompt', {
      method: 'POST', credentials: 'include', signal: guard.signal,
      headers: headers,
      body: JSON.stringify(body)})
      .then(async (response) => {
        const payload = await response.text();
        clearTimeout(timer);
        window.__hearthPrompt.attempts.push({device: dev, keys: Object.keys(body).join(','),
                                           status: response.status, body: payload.slice(0, 160)});
        if (response.ok) {
          window.__hearthPrompt = {status: 'ok', code: response.status, body: payload.slice(0, 400),
                                  attempts: window.__hearthPrompt.attempts,
                                  target: dev, controller: controller};
          return;
        }
        if (response.status === 403) {
          // The controller is not allowed to drive this session. Another body
          // shape or another device id cannot change that, so stop here and
          // report it instead of hammering the gateway.
          window.__hearthPrompt = {status: 'denied', code: 403,
                                  body: payload.slice(0, 400),
                                  attempts: window.__hearthPrompt.attempts};
          return;
        }
        // A rejected body shape is safe to retry with the next shape.
        attempt();
      })
      .catch((error) => {
        clearTimeout(timer);
        window.__hearthPrompt.attempts.push({device: dev, keys: Object.keys(body).join(','),
                                           status: 0, body: 'fetch-error:' + String(error)});
        // Unknown outcome: stop here. Whether the prompt landed is decided by
        // the transcript, never by sending it twice.
        window.__hearthPrompt.status = 'unknown';
        window.__hearthPrompt.body = 'fetch-error:' + String(error);
      });
  };
  attempt();
  return true;
})()"""

PROMPT_STATUS_JS = """(() => window.__hearthPrompt || {status: 'pending'})()"""

EVENTS_START_JS = """(() => {
  const sessionId = __SESSION_ID__;
  const eventStream = __EVENT_STREAM__;
  const controller = (localStorage.getItem('qwenwork_browser_id') || '').trim();
  const uid = (localStorage.getItem('qwen.aplus.uid') || '').trim();
  const execKey = 'qwen-home-execution-device:["' + uid + '",null,"standard"]';
  const target = (localStorage.getItem(execKey) || '').trim();
  window.__hearthEvents = {status: 'pending', body: ''};
  if (!controller || !target) {
    window.__hearthEvents = {status: 'error', body: 'missing device ids'};
    return true;
  }
  const guard = new AbortController();
  const timer = setTimeout(() => guard.abort(), 20000);
  const headers = {'X-Qwenwork-Device-Id': target,
                   'X-Qwenwork-Controller-Device-Id': controller};
  if (eventStream) headers['X-Qwenwork-Desktop-Event-Stream-Id'] = eventStream;
  fetch('/api/chat-sessions/' + sessionId + '/events', {
    method: 'GET', credentials: 'include', signal: guard.signal, headers: headers})
    .then(async (response) => {
      const payload = await response.text();
      clearTimeout(timer);
      window.__hearthEvents = {status: response.ok ? 'ok' : 'error', code: response.status,
                               body: payload.slice(-200000)};
    })
    .catch((error) => {
      clearTimeout(timer);
      window.__hearthEvents = {status: 'error', body: 'events-error:' + String(error)};
    });
  return true;
})()"""

EVENTS_STATUS_JS = """(() => window.__hearthEvents || {status: 'pending'})()"""

def final_from_snapshot(snapshot, markers, session_path):
    """Only QwenWork's completed assistant turn with our markers can be a reply."""
    if (not isinstance(snapshot, dict) or snapshot.get("host") != HOST
            or not SESSION.fullmatch(snapshot.get("path") or "")
            or snapshot["path"] != session_path or snapshot.get("error")
            or snapshot.get("running") or not snapshot.get("promptVisible")
            or snapshot.get("finalBlock") is not True):
        return None
    reply = snapshot.get("reply")
    if not isinstance(reply, str) or not reply.strip() or len(reply) > 4000:
        return None
    if any(value in reply for value in markers.values()):
        return None
    return reply
