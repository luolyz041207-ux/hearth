"""Open the official QwenWork web client in an isolated Hearth WebView profile.

This is an onboarding probe, not a message adapter. It never reads credentials,
message bodies, or URL query strings and does not send a model request.
"""

import json
import os
import sys
import time
from pathlib import Path

import webview


PAGE = "https://qwenwork.cn/app"
STATUS_JS = """(() => ({
  host: location.hostname,
  path: location.pathname,
  editors: document.querySelectorAll('textarea, [contenteditable="true"]').length,
  controls: Array.from(document.querySelectorAll('button, [role="button"]'))
    .map(el => (el.innerText || el.getAttribute('aria-label') || '').trim())
    .filter(text => /^(login|sign in|remote|device|session|task|chat|send|\\u8fdc\\u7a0b\\u63a7\\u5236|\\u65b0\\u4efb\\u52a1|\\u4e91\\u7aef|\\u6b64\\u7535\\u8111|\\u53d1\\u9001\\u6d88\\u606f)$/i.test(text))
    .slice(0, 12),
  locationLabels: Array.from(document.querySelectorAll('*'))
    .filter(el => !el.children.length && /^(\\u4e91\\u7aef|\\u6b64\\u7535\\u8111)$/.test((el.textContent || '').trim()))
    .slice(0, 6).map(el => ({
      text: el.textContent.trim(), tag: el.tagName,
      parentTag: el.parentElement && el.parentElement.tagName,
      parentRole: el.parentElement && el.parentElement.getAttribute('role')
    })),
  menus: Array.from(document.querySelectorAll('[role="menu"], [role="listbox"], [role="option"], [role="menuitem"]'))
    .filter(el => !!(el.offsetWidth || el.offsetHeight))
    .slice(0, 12).map(el => {
      const text = (el.innerText || '').trim();
      return {role: el.getAttribute('role'), children: el.children.length,
        cloud: text.includes('\\u4e91\\u7aef'),
        computer: text.includes('\\u7535\\u8111'),
        matebook: /matebook/i.test(text)};
    })
}))()"""
OPEN_LOCATION_JS = """(() => {
  const label = Array.from(document.querySelectorAll('*'))
    .find(el => !el.children.length && (el.textContent || '').trim() === '\\u4e91\\u7aef');
  const control = label && (label.closest('button, [role="button"]') || label.parentElement);
  if (!control) return false;
  control.click();
  return true;
})()"""


def observe(window, open_location=False, once=False):
    previous = None
    attempted = False
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        try:
            status = window.evaluate_js(STATUS_JS)
            if isinstance(status, dict) and status.get("host", "").endswith("qwenwork.cn"):
                safe = {key: status.get(key) for key in
                        ("host", "path", "editors", "controls", "locationLabels", "menus")}
                if safe != previous:
                    print(json.dumps(safe, ensure_ascii=True), flush=True)
                    previous = safe
                if once and safe["path"] == "/app/" and safe["editors"]:
                    print(json.dumps({"hidden_view_ready": True}), flush=True)
                    window.destroy()
                    return
                if open_location and not attempted and safe["path"] == "/app/" and safe["locationLabels"]:
                    attempted = True
                    print(json.dumps({"opened_location_menu": bool(window.evaluate_js(OPEN_LOCATION_JS))}),
                          flush=True)
        except Exception:
            pass  # Navigation and browser-based sign-in temporarily unload the page.
        time.sleep(5)


def main():
    profile = Path(os.environ.get("APPDATA") or Path.home()) / "Hearth" / "qwenwork-web"
    profile.mkdir(parents=True, exist_ok=True)
    window = webview.create_window(
        "QwenWork - Hearth connection check", PAGE, width=1100, height=740,
        hidden="--hidden" in sys.argv, focus="--hidden" not in sys.argv
    )
    webview.start(
        observe, (window, "--open-location" in sys.argv, "--once" in sys.argv),
        gui="edgechromium", debug=False,
        private_mode=False, storage_path=str(profile),
    )


if __name__ == "__main__":
    main()
