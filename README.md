# Pulse UI Automation（Python）

对标 Pulse 平台里的 UI 自动化模块，提供一套独立可运行的 Python 版本：

- UI 用例管理（步骤 DSL、变量）
- Playwright 执行（Chromium / Firefox / WebKit）
- 每步截图与运行记录
- 编辑期试运行（无需保存）
- Runner 协议（`/api/info`、`/api/run`、`/api/run/{id}`），可直接被 Pulse 平台当作 UI Runner 使用
- 自带一个轻量管理页面（`/`）

## 启动

```bash
cd ui-automation-py
python -m venv .venv
# Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
uvicorn app.main:app --host 0.0.0.0 --port 9100
```

打开 http://localhost:9100 即可管理用例。

## 用 PyCharm 打开

1. `File → Open`，选择本目录 `ui-automation-py`；
2. `Settings → Project → Python Interpreter → Add Interpreter → Virtualenv`，
   **建议 Python 3.12**（3.14 对 Playwright/FastAPI 兼容性还不稳）；
3. 打开 Terminal（PyCharm 会自动激活 venv），执行：
   ```bash
   pip install -r requirements.txt
   playwright install chromium
   ```
4. 右键 `run.py` → `Run 'run'`，或新建 Run Configuration：
   - Module name: `uvicorn`
   - Parameters: `app.main:app --host 127.0.0.1 --port 9100 --reload`
   - Working directory: 项目根目录
5. 需要看到浏览器窗口时，在 Run Configuration 的 Environment variables 里加：
   ```
   HEADLESS=false
   ```

> 复制项目时不要复制 `.venv`（里面的解释器路径会失效），到新机器重新建一个虚拟环境即可。

想直接看到浏览器窗口：

```bash
set HEADLESS=false
uvicorn app.main:app --port 9100
```

## 作为 Pulse 的 UI Runner

在 Pulse 平台「公共资源 → UI Runner 管理」注册 `http://<host>:9100`，
即可在 UI 用例里选择「平台 Runner」执行。

## 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/api/ui-cases` | 用例列表 / 创建 |
| GET/PUT/DELETE | `/api/ui-cases/{id}` | 用例详情 / 更新 / 删除 |
| POST | `/api/ui-cases/{id}/trigger` | 触发执行（`{"baseUrl": "..."}`） |
| POST | `/api/ui-cases/debug` | 编辑期试运行，返回每步截图 |
| GET | `/api/ui-cases/runs?caseId=` | 运行记录 |
| GET | `/api/ui-runs/{id}` | 运行详情 |
| GET | `/api/info` | Runner 心跳 |
| POST | `/api/run` | Runner 受理执行 |
| GET | `/api/run/{id}` | Runner 执行状态 |

## 步骤动作

`goto / click / fill / select / assertText / assertVisible / wait / js / upload`

```json
[
  {"action": "goto", "selector": "https://www.saucedemo.com", "timeout": 15000},
  {"action": "fill", "selector": "#user-name", "value": "{{username}}"},
  {"action": "fill", "selector": "#password", "value": "{{password}}"},
  {"action": "click", "selector": "#login-button"},
  {"action": "assertText", "selector": ".title", "value": "Products"}
]
```

变量：`{"username": "standard_user", "password": "secret_sauce"}`。

## Docker

```bash
docker build -t pulse-ui-automation-py .
docker run -p 9100:9100 -e HEADLESS=true pulse-ui-automation-py
```
