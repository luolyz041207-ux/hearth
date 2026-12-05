"""One-shot QwenWork desktop remote-control acceptance check.

The browser profile belongs to Hearth, but the site is QwenWork's official UI.
No credentials, network requests, or model API calls are handled by this code.
This is not a production member adapter.
"""

import json
import os
import secrets
import time
from pathlib import Path

import webview


PAGE = "https://qwenwork.cn/app"
DEVICE_JS = """(() => {
  const editor = document.querySelector('textarea, [contenteditable="true"]');
  const device = __DEVICE__;
  const label = Array.from(document.querySelectorAll('*')).find(el =>
    !el.children.length && (el.textContent || '').trim() === device);
  const a = editor && editor.getBoundingClientRect();
  const b = label && label.getBoundingClientRect();
  const nearby = !!(a && b && b.width && b.height &&
    b.top >= a.top - 30 && b.top <= a.bottom + 130);
  const send = Array.from(document.querySelectorAll('button')).find(el =>
    (el.innerText || el.getAttribute('aria-label') || el.title || '').trim() ===
      '\\u53d1\\u9001\\u6d88\\u606f');
  return {host: location.hostname, path: location.pathname,
    target: nearby, editorEmpty: !!editor && !editor.textContent.trim(),
    sendPresent: !!send};
})()"""
FILL_JS = """(() => {
  const editor = document.querySelector('textarea, [contenteditable="true"]');
  if (!editor || editor.textContent.trim()) return {filled: false, reason: 'nonempty'};
  editor.focus();
  document.execCommand('insertText', false, __PROMPT__);
  return {filled: editor.textContent.trim() === __PROMPT__};
})()"""
SEND_JS = """(() => {
  const editor = document.querySelector('textarea, [contenteditable="true"]');
  const send = Array.from(document.querySelectorAll('button')).find(el =>
    (el.innerText || el.getAttribute('aria-label') || el.title || '').trim() ===
      '\\u53d1\\u9001\\u6d88\\u606f');
  if (!editor || editor.textContent.trim() !== __PROMPT__ ||
      !send || send.disabled || send.getAttribute('aria-disabled') === 'true') {
    return {clicked: false, reason: 'editor-or-send-not-ready'};
  }
  send.click();
  return {clicked: true};
})()"""
OBSERVE_JS = """(() => {
  const editor = document.querySelector('textarea, [contenteditable="true"]');
  const text = document.body.innerText || '';
  const marker = __MARKER__;
  const count = text.split(marker).length - 1;
  const stop = Array.from(document.querySelectorAll('button')).some(el =>
    /^(stop|\\u505c\\u6b62|\\u505c\\u6b62\\u751f\\u6210)$/.test(
      (el.innerText || el.getAttribute('aria-label') || '').trim()));
  return {host: location.hostname, path: location.pathname,
    editorEmpty: !!editor && !editor.textContent.trim(),
    markerCount: count, stopVisible: stop,
    timeoutBubble: text.includes('\\u7cfb\\u7edf\\u8d85\\u65f6'),
    tailFromMarker: count >= 3 ? text.slice(text.lastIndexOf(marker), text.lastIndexOf(marker) + 200) : ''};
})()"""


def expression(template, **values):
    for key, value in values.items():
        template = template.replace("__" + key + "__", json.dumps(value, ensure_ascii=True))
    return template


def check(window, device):
    marker = "HEARTH-QW-" + secrets.token_hex(6)
    prompt = f"Hearth link check {marker}. Reply exactly: ACK {marker}. No tools or files."
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            state = window.evaluate_js(expression(DEVICE_JS, DEVICE=device))
            if state.get("target") and state.get("editorEmpty") and state.get("sendPresent"):
                break
        except Exception:
            pass
        time.sleep(2)
    else:
        print(json.dumps({"phase": "aborted", "reason": "desktop-target-not-confirmed"}), flush=True)
        return

    filled = window.evaluate_js(expression(FILL_JS, PROMPT=prompt))
    if not filled.get("filled"):
        print(json.dumps({"phase": "not-sent", "reason": "editor-refused-input"}), flush=True)
        return
    time.sleep(1)
    if not window.evaluate_js(expression(DEVICE_JS, DEVICE=device)).get("target"):
        print(json.dumps({"phase": "not-sent", "reason": "desktop-target-changed"}), flush=True)
        return
    sent = window.evaluate_js(expression(SEND_JS, PROMPT=prompt))
    print(json.dumps({"phase": "clicked" if sent.get("clicked") else "not-sent",
                      "marker": marker, "reason": sent.get("reason")}), flush=True)
    if not sent.get("clicked"):
        return

    deadline = time.monotonic() + 120
    last = None
    stable = 0
    while time.monotonic() < deadline:
        time.sleep(3)
        state = window.evaluate_js(expression(OBSERVE_JS, MARKER=marker))
        safe = {k: state.get(k) for k in
                ("path", "editorEmpty", "markerCount", "stopVisible", "timeoutBubble",
                 "tailFromMarker")}
        if safe != last:
            print(json.dumps({"phase": "observed", **safe}, ensure_ascii=True), flush=True)
            last = safe
        if state.get("timeoutBubble"):
            print(json.dumps({"phase": "failed", "reason": "app-timeout"}), flush=True)
            return
        if state.get("editorEmpty") and state.get("markerCount", 0) >= 3 and not state.get("stopVisible"):
            stable += 1
        else:
            stable = 0
        if stable >= 2:
            print(json.dumps({"phase": "candidate-response", "marker": marker}), flush=True)
            return
    print(json.dumps({"phase": "unconfirmed", "reason": "no-completed-answer"}), flush=True)


def main():
    device = os.environ.get("HEARTH_QWENWORK_DEVICE")
    if not device:
        raise SystemExit("Set HEARTH_QWENWORK_DEVICE to the authorized desktop name")
    profile = Path(os.environ.get("APPDATA") or Path.home()) / "Hearth" / "qwenwork-web"
    window = webview.create_window("QwenWork - Hearth one-shot check", PAGE, width=1100, height=740)
    webview.start(check, (window, device), gui="edgechromium", debug=False,
                  private_mode=False, storage_path=str(profile))


if __name__ == "__main__":
    main()
