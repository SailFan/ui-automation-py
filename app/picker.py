"""元素拾取器：在浏览器里点一下元素，自动生成稳定的 CSS 选择器。

流程：打开有头浏览器 → 注入高亮/拾取脚本 → 用户点击元素 → 生成 CSS 选择器
（优先 data-testid / id / name / aria-label / 稳定 class，兜底 CSS 路径，均做唯一性校验）。
"""

import threading
import time
import uuid

from playwright.sync_api import sync_playwright

# 注入浏览器的拾取脚本（悬停高亮 + 点击生成选择器）
PICK_INJECT = r"""
(function() {
  function esc(s) {
    if (window.CSS && CSS.escape) return CSS.escape(s);
    return String(s).replace(/([^a-zA-Z0-9_-])/g, '\\$1');
  }
  function unique(sel) {
    try { return document.querySelectorAll(sel).length === 1; } catch (e) { return false; }
  }
  function buildPath(el) {
    if (el.id && unique('#' + esc(el.id))) return '#' + esc(el.id);
    if (el === document.body) return 'body';
    var parts = [];
    var cur = el;
    while (cur && cur !== document.body) {
      var parent = cur.parentElement;
      if (!parent) break;
      var tag = cur.tagName.toLowerCase();
      var siblings = Array.prototype.filter.call(parent.children, function(c) { return c.tagName === cur.tagName; });
      var idx = siblings.indexOf(cur) + 1;
      parts.unshift(tag + ':nth-of-type(' + idx + ')');
      cur = parent;
    }
    parts.unshift('body');
    var sel = parts.join(' > ');
    return unique(sel) ? sel : null;
  }
  function attrVal(v) { return String(v).replace(/"/g, '\\"'); }
  function generate(el) {
    var testid = el.getAttribute && el.getAttribute('data-testid');
    if (testid) { var s = '[data-testid="' + attrVal(testid) + '"]'; if (unique(s)) return s; }
    if (el.id) { var s = '#' + esc(el.id); if (unique(s)) return s; }
    var name = el.getAttribute && el.getAttribute('name');
    if (name) { var s = el.tagName.toLowerCase() + '[name="' + attrVal(name) + '"]'; if (unique(s)) return s; }
    var al = el.getAttribute && el.getAttribute('aria-label');
    if (al) { var s = '[aria-label="' + attrVal(al) + '"]'; if (unique(s)) return s; }
    var classes = Array.prototype.filter.call(el.classList || [], function(c) {
      return !/\d{3,}/.test(c) && !/^(active|selected|hover|focus|disabled|open|show|hide|visible|hidden|checked|current)$/.test(c);
    });
    if (classes.length) {
      var s = el.tagName.toLowerCase() + '.' + classes.map(esc).join('.');
      if (unique(s)) return s;
    }
    return buildPath(el) || el.tagName.toLowerCase();
  }
  var last = null;
  document.addEventListener('mouseover', function(e) {
    if (last && last !== e.target) last.style.outline = '';
    last = e.target;
    if (last && last.style) last.style.outline = '2px solid #ff4d4f';
  }, true);
  document.addEventListener('click', function(e) {
    e.preventDefault();
    e.stopPropagation();
    var el = e.target;
    if (last && last.style) last.style.outline = '';
    window.__pickResult = {
      selector: generate(el),
      text: ((el.innerText || el.textContent || '') + '').trim().slice(0, 80),
      tag: el.tagName.toLowerCase()
    };
  }, true);
})();
"""

# 拾取会话：pick_id -> 状态信息（浏览器对象只由专属线程访问，避免跨线程用 Playwright 对象）
_picks = {}
_lock = threading.Lock()

# 拾取窗口最长存活时间（秒），超时自动关闭，防止浏览器窗口泄漏
PICK_TIMEOUT = float(__import__("os").environ.get("PICK_TIMEOUT", "120") or "120")


def start_pick(base_url=None):
    """打开有头浏览器并注入拾取脚本，返回 pick_id。"""
    pick_id = str(uuid.uuid4())
    with _lock:
        _picks[pick_id] = {
            "id": pick_id,
            "status": "starting",
            "selector": None,
            "text": None,
            "tag": None,
            "error": None,
        }

    def run():
        browser = context = page = None
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=False)
                context = browser.new_context(viewport={"width": 1280, "height": 800})
                page = context.new_page()
                if base_url:
                    page.goto(base_url, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(2000)
                else:
                    page.goto("about:blank")
                page.evaluate(PICK_INJECT)
                with _lock:
                    if pick_id in _picks:
                        _picks[pick_id]["status"] = "ready"
                deadline = time.time() + PICK_TIMEOUT
                while time.time() < deadline:
                    time.sleep(0.5)
                    with _lock:
                        info = _picks.get(pick_id)
                        if not info or info["status"] == "closed":
                            break
                    try:
                        result = page.evaluate("window.__pickResult || null")
                    except Exception:
                        result = None
                    if result:
                        with _lock:
                            if pick_id in _picks:
                                _picks[pick_id]["selector"] = result.get("selector")
                                _picks[pick_id]["text"] = result.get("text")
                                _picks[pick_id]["tag"] = result.get("tag")
                                _picks[pick_id]["status"] = "picked"
                        break
                # 超时未拾取则标记关闭
                with _lock:
                    if pick_id in _picks and _picks[pick_id]["status"] == "ready":
                        _picks[pick_id]["status"] = "closed"
        except Exception as exc:  # noqa: BLE001
            with _lock:
                if pick_id in _picks:
                    _picks[pick_id]["status"] = "error"
                    _picks[pick_id]["error"] = str(exc)
        finally:
            try:
                if context:
                    context.close()
                if browser:
                    browser.close()
            except Exception:
                pass

    threading.Thread(target=run, daemon=True).start()
    return pick_id


def get_pick(pick_id):
    """读取拾取会话状态与结果。"""
    with _lock:
        info = _picks.get(pick_id)
    if not info:
        return None
    return {
        "id": info["id"],
        "status": info["status"],
        "selector": info["selector"],
        "text": info["text"],
        "tag": info["tag"],
        "error": info["error"],
    }


def stop_pick(pick_id):
    """主动关闭拾取会话（关闭浏览器）。"""
    with _lock:
        if pick_id in _picks:
            _picks[pick_id]["status"] = "closed"
    return {"ok": True}
