"""执行器：Playwright 执行引擎。

职责：
- 细粒度原语：screenshot() / perform_step() / locate()，供 execute() 编排，
  也为后续 Agent 逐步介入（观察、修复、重试）预留扩展点。
- 设备模拟：device 参数支持 Playwright 内置 device preset（移动端 H5）。
- 资源治理：并发信号量 + 整体超时 + 浏览器回收。

对外保持向后兼容：execute(run_id, browser, steps, variables, base_url, debug, on_update[, device])。
"""

import base64
import json
import os
import threading
import time
import uuid

from playwright.sync_api import sync_playwright

from . import actions
from .actions import substitute

HEADLESS = os.environ.get("HEADLESS", "true").lower() != "false"
SLOWMO = int(os.environ.get("SLOWMO", "0") or "0")
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "2") or "2")
RUN_TIMEOUT = float(os.environ.get("RUN_TIMEOUT", "300") or "300")
# 截图前等待页面内容出现的最大时长（ms）：SPA 页面渲染慢且不稳定，固定等待不可靠
SETTLE_MS = int(os.environ.get("SETTLE_MS", "15000") or "15000")
ARTIFACT_DIR = os.environ.get(
    "ARTIFACT_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "artifacts")
)
os.makedirs(ARTIFACT_DIR, exist_ok=True)

# 内置设备清单（前端下拉使用；值对应 Playwright devices 注册表键）
DEVICES = {
    "desktop": None,
    "iPhone 15": "iPhone 15",
    "iPhone 15 Pro": "iPhone 15 Pro",
    "iPhone SE": "iPhone SE",
    "Pixel 7": "Pixel 7",
    "Galaxy S9+": "Galaxy S9+",
    "iPad Pro 11": "iPad Pro 11",
}

_semaphore = threading.Semaphore(MAX_CONCURRENT)


def _engine(browser):
    name = (browser or "chrome").lower()
    if "firefox" in name:
        return "firefox"
    if "webkit" in name:
        return "webkit"
    return "chromium"


def _new_context(browser_obj, p, device, headless=True):
    """根据 device 创建浏览器上下文：preset 命中则用设备模拟，否则默认桌面视口。

    有头调试时把 device_scale_factor 降到 1，避免高清屏模拟让窗口物理尺寸
    变成 viewport 的数倍（如 iPhone 15 的 393x659 → 1179x1977），显得像 PC 窗口。
    """
    device = (device or "").strip()
    if device and device.lower() != "desktop":
        preset = p.devices.get(device)
        if preset:
            options = dict(preset)
            if not headless and options.get("device_scale_factor", 1) > 1:
                options["device_scale_factor"] = 1
            return browser_obj.new_context(**options)
    return browser_obj.new_context(viewport={"width": 1280, "height": 800})


def screenshot(page, run_id, seq, debug=False):
    """截图并落盘，返回 {artifactUrl, screenshot?}。"""
    shot = page.screenshot(type="jpeg", quality=60, full_page=True)
    rel = f"{run_id}/step-{seq}.jpg"
    path = os.path.join(ARTIFACT_DIR, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(shot)
    result = {"artifactUrl": f"/artifacts/{rel}"}
    if debug:
        result["screenshot"] = "data:image/jpeg;base64," + base64.b64encode(shot).decode()
    return result


def locate(page, selector):
    """定位元素（预留 AI 智能定位钩子：将来失败时在此做二次定位）。"""
    return page.locator(selector).first


def _wait_content(page, timeout_ms):
    """等待页面就绪（SPA 渲染完成），最多约 timeout_ms 毫秒。

    固定等待对 SPA 不可靠，这里依次尝试「等 load → 等短暂网络空闲 → 等 body 出现内容」，
    任一先满足即放行；带整体上限兜底，避免被长连接/轮询/动画页面卡死。
    """
    deadline = time.time() + timeout_ms / 1000.0

    def _remaining():
        return max(0, int((deadline - time.time()) * 1000))

    # 1) load：页面资源加载完成
    try:
        page.wait_for_load_state("load", timeout=_remaining())
    except Exception:
        pass
    # 2) networkidle：接口基本返回（用短空闲窗口，别被轮询卡住）
    try:
        page.wait_for_load_state("networkidle", timeout=min(_remaining(), 1500))
    except Exception:
        pass
    # 3) 兜底：body 有内容
    while time.time() < deadline:
        try:
            has = page.evaluate(
                "() => { const b = document.body; return !!b && b.innerText.trim().length > 0; }"
            )
        except Exception:
            has = False
        if has:
            break
        page.wait_for_timeout(200)
    return True


def perform_step(page, step_def, seq, run_id, variables, base_url, debug=False, device=None):
    """执行单步并返回结果 item。step_def 里的 selector/value 会先做变量替换。"""
    started = time.time()
    action = str(step_def.get("action") or "")
    selector = substitute(step_def.get("selector"), variables)
    value = substitute(step_def.get("value"), variables)
    timeout = int(step_def.get("timeout") or 15000)
    item = {
        "seq": seq,
        "action": action,
        "selector": selector,
        "value": value,
        "status": "SUCCESS",
        "durationMs": 0,
        "error": None,
    }
    ctx = {"base_url": base_url, "variables": variables, "device": device}
    try:
        actions.perform(page, action, selector, value, timeout, ctx)
    except Exception as exc:  # noqa: BLE001
        item["status"] = "FAILED"
        item["error"] = str(exc)
        item["durationMs"] = int((time.time() - started) * 1000)
        item.update(screenshot(page, run_id, seq, debug))
        return item
    item["durationMs"] = int((time.time() - started) * 1000)
    # 截图前等待页面内容出现（对 SPA 关键，避免截到黑屏）
    if action.strip().lower() == "goto":
        _wait_content(page, SETTLE_MS)
    elif SETTLE_MS > 0:
        page.wait_for_timeout(min(SETTLE_MS, 800))
    item.update(screenshot(page, run_id, seq, debug))
    return item


def execute(run_id, browser, steps, variables, base_url, debug=False, on_update=None, device=None, headless=None):
    """执行步骤；on_update(status, message, steps, artifacts) 用于回写存储。

    headless=None 时用全局 HEADLESS 默认；显式传 True/False 可覆盖。
    """
    if isinstance(steps, str):
        try:
            steps = json.loads(steps or "[]")
        except json.JSONDecodeError:
            steps = []
    if isinstance(variables, str):
        try:
            variables = json.loads(variables or "{}")
        except json.JSONDecodeError:
            variables = {}

    results = []
    artifacts = []
    status = "SUCCESS"
    message = None
    if on_update:
        on_update("RUNNING", "执行中", None, None)

    acquired = _semaphore.acquire(timeout=int(os.environ.get("MAX_QUEUE_WAIT", "120") or "120"))
    if not acquired:
        status = "FAILED"
        message = "并发执行数已达上限，请稍后再试"
        if on_update:
            on_update(status, message, results, artifacts)
        return {"status": status, "message": message, "steps": results, "artifacts": artifacts}

    try:
        deadline = time.time() + RUN_TIMEOUT
        total = len(steps or [])
        with sync_playwright() as p:
            engine = getattr(p, _engine(browser))
            use_headless = HEADLESS if headless is None else bool(headless)
            try:
                browser_obj = engine.launch(headless=use_headless, slow_mo=SLOWMO)
            except Exception:
                if use_headless:
                    raise
                # 有头启动失败（如无桌面环境），降级为无头重试
                browser_obj = engine.launch(headless=True, slow_mo=SLOWMO)
            context = _new_context(browser_obj, p, device, use_headless)
            page = context.new_page()
            page.set_default_timeout(15000)
            try:
                for index, step in enumerate(steps or []):
                    if time.time() > deadline:
                        status = "FAILED"
                        message = f"执行超时（>{RUN_TIMEOUT}s），已中断"
                        break
                    seq = index + 1
                    item = perform_step(
                        page, step, seq, run_id, variables, base_url, debug=debug, device=device
                    )
                    results.append(item)
                    artifacts.append({
                        "name": f"步骤 {seq} 截图",
                        "url": item.get("artifactUrl"),
                    })
                    if item["status"] == "FAILED":
                        status = "FAILED"
                        message = f"第 {seq} 步失败：{item['error']}"
                        # 每步实时回写，供前端流式展示进度
                        if on_update:
                            on_update("RUNNING", f"执行中（{seq}/{total}）", list(results), list(artifacts))
                        break
                    if on_update:
                        on_update("RUNNING", f"执行中（{seq}/{total}）", list(results), list(artifacts))
                if status == "SUCCESS":
                    message = f"执行完成，共 {len(steps or [])} 步"
            finally:
                context.close()
                browser_obj.close()
    except Exception as exc:  # noqa: BLE001
        status = "FAILED"
        message = f"执行异常：{exc}"
    finally:
        _semaphore.release()

    if on_update:
        on_update(status, message, results, artifacts)
    return {"status": status, "message": message, "steps": results, "artifacts": artifacts}


def new_run_id():
    return str(uuid.uuid4())
