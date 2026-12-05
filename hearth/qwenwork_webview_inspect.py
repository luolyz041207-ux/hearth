"""Read only a Hearth-marked QwenWork turn after a worker stopped.

Only a bounded excerpt around our unique test marker can leave the browser.
Credentials, unrelated chats and URL query strings are not collected.
"""

import json
import os
import re
import time
from pathlib import Path

import webview

from .qwenwork_native_evidence import completed
from .qwenwork_remote_protocol import REPLY_JS, final_from_snapshot, script as js_script


STRUCTURE_JS = """(() => {
  const marker = __MARKER__;
  const answer = 'ACK ' + marker;
  const elements = Array.from(document.querySelectorAll('*'));
  const body = document.body.innerText || '';
  const isNew = marker.startsWith('HEARTH-REQUEST-');
  const nonce = isNew ? marker.slice('HEARTH-REQUEST-'.length) : '';
  const start = 'HEARTH-FINAL-START-' + nonce;
  const end = 'HEARTH-FINAL-END-' + nonce;
  const found = body.indexOf(marker);
  const matching = elements.filter(el => (el.innerText || '').trim() === answer &&
    (el.parentElement && (el.parentElement.innerText || '').trim() !== answer)).slice(0, 4);
  return {
    host: location.hostname, path: location.pathname,
    requestVisible: found >= 0,
    startVisible: isNew && body.includes(start),
    endVisible: isNew && body.includes(end),
    excerpt: isNew && found >= 0 ? body.slice(found, found + 1000) : '',
    answerLeaves: matching.length,
    replyBlocks: Array.from(document.querySelectorAll('[data-reply-id]')).slice(-4).map(el => ({
      slot: el.getAttribute('data-slot'),
      state: el.getAttribute('data-state'),
      length: (el.innerText || '').length,
      excerpt: isNew && found >= 0 ? (el.innerText || '').slice(0, 400) : ''
    })),
    markerNodes: elements.filter(el => !el.children.length &&
      (el.textContent || '').includes(marker)).length,
    answers: matching.map(el => {
      const tree = [];
      for (let node = el, i = 0; node && i < 7; node = node.parentElement, i++) {
        tree.push({
          tag: node.tagName,
          role: node.getAttribute('role'),
          classes: String(node.className || '').slice(0, 100),
          attributes: Array.from(node.attributes).map(x => x.name)
            .filter(x => x.startsWith('data-') || x.startsWith('aria-')).slice(0, 12),
          children: node.children.length,
          length: (node.innerText || '').length
        });
      }
      return tree;
    }),
    stopVisible: Array.from(document.querySelectorAll('button')).some(el =>
      /^(stop|\\u505c\\u6b62|\\u505c\\u6b62\\u751f\\u6210)$/.test(
        (el.innerText || el.getAttribute('aria-label') || '').trim()))
  };
})()"""
OWN_TASK_JS = """(() => {
  const label = __LABEL__;
  const sessionId = __SESSION_ID__;
  const matches = Array.from(document.querySelectorAll('*')).filter(el =>
    (el.innerText || '').trim() === label && !Array.from(el.children).some(child =>
      (child.innerText || '').trim() === label));
  const names = Array.from(document.querySelectorAll('*')).filter(el => {
    const text = (el.innerText || '').trim();
    return text.includes('Hearth') && text.length < 70 &&
      !Array.from(el.children).some(child => (child.innerText || '').trim() === text);
  }).map(el => (el.innerText || '').trim());
  const linked = Array.from(document.querySelectorAll('a, button, [role="button"], [data-chat-id]'))
    .filter(el => Array.from(el.attributes).some(attr =>
      (attr.name === 'href' || attr.name.startsWith('data-')) && attr.value.includes(sessionId)));
  return {path: location.pathname, count: matches.length,
    target: matches.some(el => el.getBoundingClientRect().width > 0),
    ownTitles: Array.from(new Set(names)).slice(0, 8), linked: linked.length};
})()"""
OPEN_TASK_JS = """(() => {
  const label = __LABEL__;
  const el = Array.from(document.querySelectorAll('*')).find(node =>
    (node.innerText || '').trim() === label && !Array.from(node.children).some(child =>
      (child.innerText || '').trim() === label) && node.getBoundingClientRect().width > 0);
  if (!el) return false;
  el.click();
  return true;
})()"""


def inspect(window, marker, session):
    script = (STRUCTURE_JS.replace("__MARKER__", json.dumps(marker, ensure_ascii=True)))
    label = os.environ.get("HEARTH_QWENWORK_TEST_LABEL", "Hearth link check")
    if not label or len(label) > 100:
        raise ValueError("Invalid test task label")
    find_task = (OWN_TASK_JS.replace("__LABEL__", json.dumps(label, ensure_ascii=True))
                 .replace("__SESSION_ID__", json.dumps(session.rsplit("/", 1)[-1])))
    open_task = OPEN_TASK_JS.replace("__LABEL__", json.dumps(label, ensure_ascii=True))
    opened = False
    last = None
    own = None
    for _ in range(30):
        try:
            if not opened:
                own = window.evaluate_js(find_task)
                if own.get("target"):
                    opened = bool(window.evaluate_js(open_task))
                    print(json.dumps({"own_task_opened": opened}), flush=True)
            state = window.evaluate_js(script)
            last = {key: state.get(key) for key in
                    ("host", "path", "answerLeaves", "markerNodes", "requestVisible")}
            if (state.get("host") == "qwenwork.cn" and state.get("path") == session
                    and (state.get("answerLeaves") or state.get("requestVisible"))):
                if marker.startswith("HEARTH-REQUEST-"):
                    nonce = marker[len("HEARTH-REQUEST-"):]
                    markers = {"request": marker, "start": "HEARTH-FINAL-START-" + nonce,
                               "end": "HEARTH-FINAL-END-" + nonce}
                    snapshot = window.evaluate_js(js_script(
                        REPLY_JS, START=markers["start"], END=markers["end"], REQUEST=marker))
                    reply = final_from_snapshot(snapshot, markers, session)
                    print(json.dumps({
                        "verified_existing_reply": reply,
                        "native_completed": bool(completed(session, marker)),
                        "final_block": snapshot.get("finalBlock"),
                        "running": snapshot.get("running"),
                        "reply_blocks": [{k: block.get(k) for k in ("slot", "state", "length")}
                                         for block in state.get("replyBlocks", [])],
                    }, ensure_ascii=True), flush=True)
                else:
                    print(json.dumps(state, ensure_ascii=True), flush=True)
                window.destroy()
                return
        except Exception:
            pass
        time.sleep(1)
    print(json.dumps({"state": "unavailable", "reason": "verified-answer-not-in-dom",
                      "page": last, "task_lookup": own}), flush=True)
    window.destroy()


def main():
    session = os.environ.get("HEARTH_QWENWORK_TEST_SESSION", "")
    marker = os.environ.get("HEARTH_QWENWORK_TEST_MARKER", "")
    if not re.fullmatch(r"/app/chat/[0-9a-f-]{36}", session) or not re.fullmatch(
            r"(?:HEARTH-QW-[0-9a-f]{12}|HEARTH-REQUEST-[0-9a-f]{24})", marker):
        raise SystemExit("Provide the one-shot session path and marker")
    profile = Path(os.environ.get("APPDATA") or Path.home()) / "Hearth" / "qwenwork-web"
    window = webview.create_window(
        "QwenWork - Hearth read-only inspection", "https://qwenwork.cn/app",
        width=1100, height=740, hidden=True, focus=False)
    webview.start(inspect, (window, marker, session), gui="edgechromium", debug=False,
                  private_mode=False, storage_path=str(profile))


if __name__ == "__main__":
    main()
