"""AI Agent 能力：自然语言生成用例 + 失败自动诊断。

只做「生成」和「诊断」两类任务，不触碰 executor.py 的确定性执行路径，
保证原有 DSL 执行的稳定、快速、可复现。

动作清单来自 actions.py 单一来源，移动端动作与设备（device）一并纳入生成与诊断。
"""

import base64
import json
import os
import re

from . import llm
from .actions import action_names, describe_for_prompt
from .executor import ARTIFACT_DIR, DEVICES

SYSTEM_PROMPT = (
    "你是一名资深的 UI 自动化测试工程师，精通 Playwright 和网页（含移动端 H5）测试。"
    "你的输出必须是合法 JSON，不要输出 JSON 以外的任何内容，"
    "不要用 Markdown 代码块包裹，不要加解释。"
)

# 触发移动端设备默认值的关键词
_MOBILE_HINTS = (
    "手机", "移动端", "移动", "iphone", "ios", "android", "安卓",
    "h5", "触屏", "触摸", "微信", "小程序", "响应式", "mobile",
)


def _extract_json(text):
    """从模型输出中稳健地解析 JSON（容忍代码块包裹、前后杂质）。"""
    if not text:
        raise ValueError("模型未返回内容")
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("模型输出不是合法 JSON")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"模型输出 JSON 解析失败: {exc}") from exc


def _resolve_screenshot(step):
    """从步骤里取失败截图，返回 base64 字符串（不含 data: 前缀），没有则返回 None。

    兼容两种来源：调试模式返回的 data URI，以及运行记录里的 artifactUrl 本地文件。
    """
    shot = step.get("screenshot")
    if shot:
        if isinstance(shot, str) and shot.startswith("data:"):
            return shot.split(",", 1)[1]
        return shot

    url = step.get("artifactUrl")
    if url:
        rel = url.replace("/artifacts/", "").lstrip("/")
        if ".." in rel.split("/"):
            return None  # 防路径穿越
        path = os.path.join(ARTIFACT_DIR, rel)
        if os.path.isfile(path):
            with open(path, "rb") as f:
                return base64.b64encode(f.read()).decode()
    return None


def _detect_device(prompt: str) -> str | None:
    """根据自然语言描述推断默认设备；提到移动端则返回 iPhone 15。"""
    text = (prompt or "").lower()
    for hint in _MOBILE_HINTS:
        if hint in text:
            return "iPhone 15"
    return None


# ---------------------------------------------------------------- 生成用例

def generate_case(prompt: str, base_url: str | None = None) -> dict:
    """把一句自然语言需求转换成可执行的步骤 DSL（含移动端设备推断）。"""
    device = _detect_device(prompt)
    device_hint = (
        f"目标设备：{device}（移动端 H5）。请优先使用移动端动作（swipe/scroll/tap/longPress），"
        "断言和输入输出按触屏交互习惯设计。"
        if device
        else "目标设备：桌面浏览器。"
    )

    user = f"""请把下面这条自然语言测试需求，转换成一个 UI 自动化用例。

测试需求：
{prompt}

baseUrl：{base_url or "未提供，goto 动作需要填完整 URL"}

{device_hint}

可用动作（action 字段只能是以下值之一）：
{describe_for_prompt()}

要求：
1. 优先使用稳定、语义化的 CSS 选择器（id、name、class）
2. 可变数据（账号、密码等）用 {{{{变量}}}} 占位，并把默认值放进 variables
3. 每个步骤带 timeout，默认 15000
4. steps 里只允许出现上面列出的 action

只输出一个 JSON 对象，结构如下：
{{"name": "用例名", "description": "一句话描述", "steps": [{{"action": "goto", "selector": "...", "value": "", "timeout": 15000}}], "variables": {{"username": "..."}}}}"""

    raw = llm.chat(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        temperature=0.2,
        max_tokens=2000,
    )
    data = _extract_json(raw)

    steps = data.get("steps")
    if not isinstance(steps, list):
        raise ValueError("模型返回的 steps 不是数组")

    allowed = set(action_names())
    clean = []
    for s in steps:
        if not isinstance(s, dict):
            continue
        action = str(s.get("action") or "").strip().lower()
        if action not in allowed:
            continue
        clean.append(
            {
                "action": action,
                "selector": str(s.get("selector") or ""),
                "value": str(s.get("value") or ""),
                "timeout": int(s.get("timeout") or 15000),
            }
        )
    if not clean:
        raise ValueError("模型未能生成有效步骤")

    variables = data.get("variables")
    if not isinstance(variables, dict):
        variables = {}

    return {
        "name": str(data.get("name") or "AI 生成用例"),
        "description": str(data.get("description") or ""),
        "steps": clean,
        "variables": variables,
        "device": device or "desktop",
    }


# ---------------------------------------------------------------- 失败诊断

def diagnose_failure(steps, message: str | None, device: str | None = None) -> dict:
    """结合失败步骤与截图，让多模态模型诊断失败原因并给出修复建议。"""
    steps = steps or []

    brief = [
        {
            "seq": s.get("seq"),
            "action": s.get("action"),
            "selector": s.get("selector"),
            "value": s.get("value"),
            "status": s.get("status"),
            "durationMs": s.get("durationMs"),
            "error": s.get("error"),
        }
        for s in steps
    ]

    shot = None
    for s in reversed(steps):
        shot = _resolve_screenshot(s)
        if shot:
            break

    device_hint = f"目标设备：{device}（移动端 H5）" if device else "目标设备：桌面浏览器"
    prompt = f"""下面是一个 UI 自动化用例的执行结果，请诊断失败原因并给出修复建议。

整体信息：{message or "无"}
{device_hint}

步骤明细：
{json.dumps(brief, ensure_ascii=False)}

请结合失败步骤的页面截图，输出诊断结论。只输出一个 JSON 对象：
{{"summary": "一句话结论", "root_cause": "根因分析（定位失效 / 文案变化 / 超时 / 业务阻断等）", "suggestion": "可操作的修复建议", "fixed_selector": "建议替换的新选择器（如适用，否则空字符串）", "confidence": "高/中/低"}}"""

    content = [{"type": "text", "text": prompt}]
    if shot:
        content.append(llm.image_url(shot))

    raw = llm.chat(
        [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        temperature=0.2,
        max_tokens=1024,
    )
    return _extract_json(raw)
