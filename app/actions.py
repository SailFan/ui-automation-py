"""动作注册表：UI 自动化动作的单一来源。

executor 执行、agent 生成用例、前端动作下拉、未来外部工具，都引用这里的定义，
避免「执行逻辑」与「动作清单」多处漂移。

每个动作的 handler 签名统一为：
    handler(page, selector, value, timeout, ctx) -> None

- page: playwright.sync_api.Page
- selector / value / timeout: 步骤里的原始字段（已做变量替换）
- ctx: 执行上下文 dict，含 base_url、variables、device 等
"""

import re

VAR_PATTERN = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")


def substitute(text, variables):
    """变量替换：把 {{key}} 替换为 variables 里的值。"""
    if not text:
        return text

    def repl(match):
        key = match.group(1)
        return str(variables.get(key, match.group(0)))

    return VAR_PATTERN.sub(repl, str(text))


# ---------------------------------------------------------------- 基础动作

def _goto(page, selector, value, timeout, ctx):
    base_url = ((ctx or {}).get("base_url") or "").rstrip("/")
    url = selector or ""
    if not url.startswith(("http://", "https://")):
        url = base_url + ("" if url.startswith("/") else "/") + url
    # domcontentloaded 快速返回；SPA 内容渲染交给 executor 的「等待内容出现」处理
    page.goto(url, wait_until="domcontentloaded", timeout=timeout)


def _click(page, selector, value, timeout, ctx):
    page.locator(selector).first.click(timeout=timeout)


def _fill(page, selector, value, timeout, ctx):
    page.locator(selector).first.fill(value or "", timeout=timeout)


def _select(page, selector, value, timeout, ctx):
    page.locator(selector).first.select_option(value or "", timeout=timeout)


def _assert_text(page, selector, value, timeout, ctx):
    locator = page.locator(selector).first
    locator.wait_for(state="visible", timeout=timeout)
    text = locator.text_content() or ""
    if value and value not in text:
        raise AssertionError(f"文本不匹配，实际为：{text}")


def _assert_visible(page, selector, value, timeout, ctx):
    page.locator(selector).first.wait_for(state="visible", timeout=timeout)


def _wait(page, selector, value, timeout, ctx):
    if selector:
        # 等待元素出现；value 可指定状态 visible / attached（默认 attached）
        state = "visible" if str(value or "").strip().lower() in ("visible", "可见") else "attached"
        page.locator(selector).first.wait_for(state=state, timeout=timeout)
    else:
        ms = int(value) if value and str(value).strip().isdigit() else timeout
        page.wait_for_timeout(ms)


def _js(page, selector, value, timeout, ctx):
    page.evaluate(value or "")


def _upload(page, selector, value, timeout, ctx):
    page.set_input_files(selector, value, timeout=timeout)


# ---------------------------------------------------------------- 移动端动作

def _touch_swipe(page, x0, y0, x1, y1):
    """触屏滑动。Chromium 走 CDP dispatchTouchEvent 保证真实 touch 事件；
    WebKit/Firefox 降级为 mouse 拖动。"""
    client = None
    try:
        client = page.context.new_cdp_session(page)
    except Exception:
        client = None

    if client:
        steps = 10
        for i in range(1, steps + 1):
            x = x0 + (x1 - x0) * i / steps
            y = y0 + (y1 - y0) * i / steps
            client.send(
                "Input.dispatchTouchEvent",
                {
                    "type": "touchMove" if i > 1 else "touchStart",
                    "touchPoints": [{"x": x, "y": y}],
                },
            )
        client.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    else:
        page.mouse.move(x0, y0)
        page.mouse.down()
        page.mouse.move(x1, y1, steps=10)
        page.mouse.up()


def _swipe(page, selector, value, timeout, ctx):
    v = (value or "").strip()
    if ":" in v:
        direction, _, dist = v.partition(":")
        distance = int(dist) if dist.strip().isdigit() else None
    else:
        direction, distance = v or "down", None
    direction = direction.lower()
    if direction not in ("up", "down", "left", "right"):
        raise ValueError(f"swipe 方向无效: {direction}（应为 up/down/left/right）")

    if selector:
        box = page.locator(selector).first.bounding_box(timeout=timeout)
        if not box:
            raise ValueError("swipe 目标元素不可见或无法定位")
        x0 = box["x"] + box["width"] / 2
        y0 = box["y"] + box["height"] / 2
        span = box["height"] if direction in ("up", "down") else box["width"]
    else:
        vp = page.viewport_size or {"width": 1280, "height": 800}
        x0 = vp["width"] / 2
        y0 = vp["height"] / 2
        span = vp["height"] if direction in ("up", "down") else vp["width"]

    if distance is None:
        distance = int(span * 0.6)
    dx = dy = 0
    if direction == "up":
        dy = -distance
    elif direction == "down":
        dy = distance
    elif direction == "left":
        dx = -distance
    else:
        dx = distance
    _touch_swipe(page, x0, y0, x0 + dx, y0 + dy)


def _scroll(page, selector, value, timeout, ctx):
    if selector:
        page.locator(selector).first.scroll_into_view_if_needed(timeout=timeout)
        return
    v = (value or "").strip().lower()
    if v == "top":
        page.evaluate("() => window.scrollTo(0, 0)")
    elif v == "bottom":
        page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
    elif v.lstrip("-").isdigit():
        page.evaluate("(n) => window.scrollBy(0, n)", int(v))
    else:
        page.mouse.wheel(0, 500)


def _tap(page, selector, value, timeout, ctx):
    locator = page.locator(selector).first
    locator.wait_for(state="visible", timeout=timeout)
    box = locator.bounding_box()
    if box and hasattr(page, "touchscreen"):
        page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    else:
        locator.click(timeout=timeout)


def _long_press(page, selector, value, timeout, ctx):
    locator = page.locator(selector).first
    locator.wait_for(state="visible", timeout=timeout)
    box = locator.bounding_box()
    if not box:
        raise ValueError("longPress 目标元素不可见或无法定位")
    x = box["x"] + box["width"] / 2
    y = box["y"] + box["height"] / 2
    ms = int(value) if value and str(value).strip().isdigit() else 800

    client = None
    try:
        client = page.context.new_cdp_session(page)
    except Exception:
        client = None
    if client:
        client.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
        page.wait_for_timeout(ms)
        client.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    else:
        page.mouse.move(x, y)
        page.mouse.down()
        page.wait_for_timeout(ms)
        page.mouse.up()


# ---------------------------------------------------------------- 注册表

ACTIONS = {
    "goto": {
        "label": "打开页面 goto",
        "description": "打开页面，selector 填 URL（相对路径拼接 baseUrl）",
        "params": {"selector": "URL（http(s):// 或相对路径）", "value": "可留空"},
        "mobile": False,
        "handler": _goto,
    },
    "click": {
        "label": "点击 click",
        "description": "点击元素，selector 填 CSS/XPath",
        "params": {"selector": "CSS / XPath", "value": "可留空"},
        "mobile": False,
        "handler": _click,
    },
    "fill": {
        "label": "输入 fill",
        "description": "输入内容，selector 填输入框，value 填内容",
        "params": {"selector": "输入框选择器", "value": "要输入的内容"},
        "mobile": False,
        "handler": _fill,
    },
    "select": {
        "label": "下拉选择 select",
        "description": "下拉选择，value 填选项值",
        "params": {"selector": "下拉框选择器", "value": "选项值"},
        "mobile": False,
        "handler": _select,
    },
    "asserttext": {
        "label": "断言文本 assertText",
        "description": "断言元素文本包含 value",
        "params": {"selector": "元素选择器", "value": "预期文本"},
        "mobile": False,
        "handler": _assert_text,
    },
    "assertvisible": {
        "label": "断言可见 assertVisible",
        "description": "断言元素可见",
        "params": {"selector": "元素选择器", "value": "可留空"},
        "mobile": False,
        "handler": _assert_visible,
    },
    "wait": {
        "label": "等待 wait",
        "description": "等待：selector 填元素则等元素出现（value 可填 visible 等可见），留空则 value 填毫秒固定等待",
        "params": {"selector": "元素选择器（等元素出现，可留空）", "value": "毫秒如 1000，或 visible"},
        "mobile": False,
        "handler": _wait,
    },
    "js": {
        "label": "执行 JS",
        "description": "执行 JS，value 填代码",
        "params": {"selector": "可留空", "value": "JS 代码"},
        "mobile": False,
        "handler": _js,
    },
    "upload": {
        "label": "上传文件 upload",
        "description": "上传文件，value 填文件路径",
        "params": {"selector": "file input 选择器", "value": "文件绝对路径"},
        "mobile": False,
        "handler": _upload,
    },
    "swipe": {
        "label": "滑动 swipe",
        "description": "触屏滑动，value 填方向 up/down/left/right（可带距离如 down:300），selector 可留空表示整页",
        "params": {"selector": "滑动区域（可留空）", "value": "方向，如 up / down:300"},
        "mobile": True,
        "handler": _swipe,
    },
    "scroll": {
        "label": "滚动 scroll",
        "description": "滚动页面，value 填 top/bottom 或像素；有 selector 则滚动到该元素",
        "params": {"selector": "目标元素（可留空）", "value": "top / bottom / 像素"},
        "mobile": True,
        "handler": _scroll,
    },
    "tap": {
        "label": "触屏点击 tap",
        "description": "触屏点击元素，等价 click 但走触摸事件",
        "params": {"selector": "CSS / XPath", "value": "可留空"},
        "mobile": True,
        "handler": _tap,
    },
    "longpress": {
        "label": "长按 longPress",
        "description": "长按元素，value 填毫秒（默认 800）",
        "params": {"selector": "CSS / XPath", "value": "毫秒，默认 800"},
        "mobile": True,
        "handler": _long_press,
    },
}

# fill 的别名（历史兼容）
_ALIASES = {"input": "fill"}


def normalize(action):
    """归一化动作名：小写 + 别名映射。"""
    return _ALIASES.get((action or "").lower(), (action or "").lower())


def get(action):
    """返回动作定义；未知动作返回 None。"""
    return ACTIONS.get(normalize(action))


def perform(page, action, selector, value, timeout, ctx):
    """执行单个动作；未知动作抛 ValueError。"""
    item = get(action)
    if not item:
        raise ValueError(f"不支持的动作: {action}")
    item["handler"](page, selector, value, timeout, ctx)


def action_names():
    """所有动作名（小写）。"""
    return list(ACTIONS.keys())


def describe_for_prompt():
    """生成供 agent 提示词使用的动作说明。"""
    lines = []
    for name, meta in ACTIONS.items():
        params = meta["params"]
        seg = f"- {name}（{meta['label']}）：{meta['description']}"
        if params.get("selector"):
            seg += f"；selector 填 {params['selector']}"
        if params.get("value"):
            seg += f"；value 填 {params['value']}"
        lines.append(seg)
    return "\n".join(lines)
