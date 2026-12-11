# Pulse UI Automation（Python）演进设计文档

> 目标：在现有 PC Web UI 自动化能力之上，扩展「移动端 H5」执行能力，并预留「AI Agent」集成的扩展空间。

## 1. 现状与目标

### 现状（模块边界已清晰）

```
app/
  main.py       — FastAPI 路由（管理端 + Runner 协议）
  db.py         — SQLite 存储
  executor.py   — Playwright 执行（纯函数，不依赖 FastAPI）
  agent.py      — AI 生成用例 + 失败诊断（依赖 llm）
  llm.py        — LLM 调用封装（OpenAI 兼容，chat 单次调用）
  static/index.html — 单文件管理页
```

执行模型：管理端与执行端一体，执行在**本服务进程内**用后台线程跑 Playwright，结果回写 SQLite（`ui_runs`）或内存（`_runner_runs`）。

### 目标架构（演进后）

```
app/
  main.py       — FastAPI 路由（管理端 + Runner 协议）
  db.py         — 存储（新增 device 字段）
  actions.py    — 单一动作来源：schema + handler（执行/生成/工具三处共用）
  executor.py   — 执行器：细粒度原语 step()/snapshot()/locate() + run() 编排
  llm.py        — LLMClient 抽象（chat + tools/function calling + streaming）
  agent.py      — 生成/诊断增强 + 自主执行/自愈循环（plan→act→observe→retry）
  static/       — 前端（新增设备选择）
```

核心原则：**动作定义、执行原语、LLM 调用三处各只有一份真相**，移动端和 agent 都长在这三块之上，互不侵入。

## 2. 分阶段路线（含依赖关系）

```
A. 地基重构 ──▶ B. 移动端 H5 ──▶ D. 生成/诊断增强 ──▶ E. 自愈 Agent
     │
     └────────▶ C. 资源治理（可与 B 并行）
```

| 阶段 | 内容 | 依赖 |
|---|---|---|
| A 地基重构 | 抽 `actions.py`、执行器细粒度化、`LLMClient` 抽象 | — |
| B 移动端 H5 | device 模拟、移动端动作、数据/接口/前端 | A |
| C 资源治理 | 并发信号量、整体超时/取消、浏览器回收 | A |
| D 生成/诊断增强 | 动作表 + 移动端动作 + device 感知 | A、B |
| E 自愈 Agent | tools/function calling、agent 循环、失败自愈 | A、D |

**建议执行顺序**：`A → B → C → D → E`（C 可插在 B 之后、E 之前）。

## 3. 阶段 A：地基重构

### 3.1 动作注册表（`actions.py`）

把 `executor._perform` 里的 if/elif 硬编码改成带 schema 的注册表，`executor`、`agent`、未来外部工具三处共用，消除现在的「执行逻辑」与「agent 的 ACTIONS 字符串集」双份漂移。

```python
# 每个动作：label（展示）、description（供 agent/提示词）、params（参数说明）、handler
ACTIONS = {
    "goto":         {"label": "打开页面",   "handler": _goto, ...},
    "click":        {"label": "点击",      "handler": _click, ...},
    "fill":         {"label": "输入",      "handler": _fill, ...},
    ...
    "swipe":        {"label": "滑动",      "handler": _swipe, ...},   # 移动端
    "scroll":       {"label": "滚动",      "handler": _scroll, ...},
    "tap":          {"label": "触屏点击",   "handler": _tap, ...},
    "longPress":    {"label": "长按",      "handler": _long_press, ...},
}
```

统一 handler 签名：`handler(page, selector, value, timeout, ctx)`，`ctx` 携带 `base_url`、`device`、`variables` 等执行上下文。

### 3.2 执行器细粒度化（`executor.py`）

从「一把梭」的 `execute()` 拆出可交互原语，`run()` 编排并保持对外黑盒不变：

- `step(ctx, step_dict)` — 单步执行（agent 可在步间介入）
- `snapshot(ctx)` — 截图 + 页面状态
- `locate(ctx, selector)` — 元素定位（预留 AI 智能定位钩子）
- `run(...)` / `execute(...)` — 编排（向后兼容）

### 3.3 LLM 抽象（`llm.py`）

抽象成 `LLMClient` 接口，保留 `chat()` 兼容；预留 `chat_with_tools()`（function calling）与流式输出，供阶段 E 使用。

## 4. 阶段 B：移动端 H5（纯 H5 + Playwright 设备模拟）

### 4.1 设备模拟

- `device` 取值：空 / `desktop` → 默认 viewport `1280x800`（向后兼容）；命中 Playwright 内置 preset（`p.devices[...]`）→ 直接用其 viewport/UA/isMobile/hasTouch/deviceScaleFactor。
- 内置设备清单（前端下拉）：`desktop`、`iPhone 15`、`iPhone 15 Pro`、`iPhone SE`、`Pixel 7`、`Galaxy S9+`、`iPad Pro 11`。

### 4.2 移动端动作语义

| 动作 | 参数 | 语义 |
|---|---|---|
| `swipe` | selector 可选；value 方向 `up/down/left/right`，可带距离如 `down:300` | 触屏滑动；Chromium 走 CDP `Input.dispatchTouchEvent` 保证真实 touch 事件，WebKit/Firefox 降级 mouse 拖动 + `scrollBy` |
| `scroll` | selector 可选；value `top/bottom` 或像素 | 滚动；有 selector 则 `scroll_into_view` |
| `tap` | selector | 触屏点击（`touchscreen.tap`，等价 click） |
| `longPress` | selector；value 毫秒（默认 800） | 长按（CDP touch 长按，降级 mouse down→wait→up） |

现有 `click/fill/assert*` 在移动端上下文继续可用。

### 4.3 数据与接口

- `ui_cases` 表新增 `device` 字段（`init_db` 做兼容迁移，已有 `pulse_ui.db` 不丢数据）。
- `CaseIn` / `DebugIn` / `/api/run` payload 增加 `device`。
- `/api/info` 的 `browser` 字段更新为列出引擎 + 支持的设备 preset。

## 5. 阶段 C：资源治理（不拆 Runner）

保持管理端 + 执行端一体，但把执行路径做扎实：

1. **并发信号量**：限制同时启动的浏览器数量（如 `MAX_CONCURRENT`，默认 2），超出排队。
2. **整体超时 + 取消**：`run()` 增加整体超时（`RUN_TIMEOUT`），超时强制 `context.close()` + `browser.close()`。
3. **浏览器回收**：`finally` 中确保浏览器/上下文关闭，异常路径不泄漏进程。

> 何时拆独立 Runner（未来触发条件）：执行量抢占管理 API 资源、需多机/容器水平扩展、执行频繁崩溃需隔离、需异构执行环境。届时管理端只需把「本地线程」换成「HTTP 调 Runner」，Runner 协议已存在。

## 6. 阶段 D：生成/诊断增强

- `agent.generate_case`：动作表来自 `actions.py` 单一来源，补充移动端动作；用户描述提到「手机/移动端」时默认带 `device`。
- `agent.diagnose_failure`：诊断上下文补充 URL、设备、完整步骤链。

## 7. 阶段 E：自主执行 / 自愈 Agent（目标驱动）

1. `llm` 补 `chat_with_tools()`（function calling）。
2. agent 循环：`规划 → 执行（step/snapshot）→ 观察截图 → 失败自动修复（重新定位/改选择器）→ 重试`。
3. 可选：流式进度回传前端。

## 8. 移动端设备清单

| 前端名 | Playwright 键 | 备注 |
|---|---|---|
| desktop | — | 1280x800 |
| iPhone 15 | `iPhone 15` | iOS Safari |
| iPhone 15 Pro | `iPhone 15 Pro` | iOS Safari |
| iPhone SE | `iPhone SE` | 小屏 |
| Pixel 7 | `Pixel 7` | Android Chrome |
| Galaxy S9+ | `Galaxy S9+` | Android Chrome |
| iPad Pro 11 | `iPad Pro 11` | 平板 |
