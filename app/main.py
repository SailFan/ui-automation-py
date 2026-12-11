import os
import shutil
import threading
import time
from typing import Optional

from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agent, db, executor, llm, picker

BASE_DIR = os.path.dirname(__file__)
STATIC_DIR = os.path.join(BASE_DIR, "static")
APK_DIR = os.environ.get(
    "APK_DIR", os.path.join(os.path.dirname(BASE_DIR), "apks")
)
os.makedirs(APK_DIR, exist_ok=True)

# 调试（试运行）默认有头浏览器，方便直接看到窗口；设 DEBUG_HEADLESS=true 改为无头
DEBUG_HEADLESS = os.environ.get("DEBUG_HEADLESS", "false").lower() == "true"

app = FastAPI(title="Pulse UI Automation (Python)", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
db.init_db()
os.makedirs(executor.ARTIFACT_DIR, exist_ok=True)
app.mount("/artifacts", StaticFiles(directory=executor.ARTIFACT_DIR), name="artifacts")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Runner 协议的内存运行记录（供平台直接调用）
_runner_runs = {}
_runner_lock = threading.Lock()

# 试运行（调试）的内存状态：调试不落库，不留运行记录
_debug_runs = {}
_debug_lock = threading.Lock()


class CaseIn(BaseModel):
    name: str
    description: Optional[str] = None
    browser: str = "chrome"
    steps: str = "[]"
    variables: str = "{}"
    device: str = "desktop"
    baseUrl: Optional[str] = None


class TriggerIn(BaseModel):
    baseUrl: Optional[str] = None


class DebugIn(BaseModel):
    browser: str = "chrome"
    steps: str = "[]"
    variables: str = "{}"
    baseUrl: Optional[str] = None
    device: str = "desktop"
    headless: Optional[bool] = None


class CallbackIn(BaseModel):
    status: str
    message: Optional[str] = None


class GenerateIn(BaseModel):
    prompt: str
    baseUrl: Optional[str] = None


class PickIn(BaseModel):
    baseUrl: Optional[str] = None


class DiagnoseIn(BaseModel):
    steps: list = []
    message: Optional[str] = None


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/health")
def health():
    return {"status": "UP"}


# ---------------------------------------------------------------- 用例

@app.get("/api/ui-cases")
def list_cases():
    return db.list_cases()


@app.get("/api/ui-cases/runs")
def list_runs(caseId: Optional[str] = None):
    return db.list_runs(caseId)


@app.post("/api/ui-cases")
def create_case(body: CaseIn):
    if not body.name.strip():
        raise HTTPException(400, "用例名不能为空")
    return db.create_case(body.name, body.description, body.browser, body.steps, body.variables, body.device, body.baseUrl)


@app.post("/api/ui-cases/debug")
def debug_case(body: DebugIn):
    if not body.steps or body.steps == "[]":
        raise HTTPException(400, "没有可执行的步骤")
    run_id = executor.new_run_id()
    with _debug_lock:
        _debug_runs[run_id] = {
            "id": run_id,
            "case_name": "试运行",
            "status": "RUNNING",
            "message": "执行中",
            "steps": [],
            "artifacts": [],
        }

    def update(status, message, steps, artifacts):
        with _debug_lock:
            run = _debug_runs.get(run_id)
            if run:
                run["status"] = status
                run["message"] = message
                run["steps"] = steps or []
                run["artifacts"] = artifacts or []

    use_headless = DEBUG_HEADLESS if body.headless is None else body.headless
    thread = threading.Thread(
        target=executor.execute,
        args=(run_id, body.browser, body.steps, body.variables, body.baseUrl, False),
        kwargs={"on_update": update, "device": body.device, "headless": use_headless},
        daemon=True,
    )
    thread.start()
    return {"runId": run_id, "status": "RUNNING"}


@app.get("/api/debug-runs/{run_id}")
def get_debug_run(run_id: str):
    with _debug_lock:
        run = _debug_runs.get(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return run


@app.get("/api/ui-cases/{case_id}")
def get_case(case_id: str):
    case = db.get_case(case_id)
    if not case:
        raise HTTPException(404, "用例不存在")
    return case


@app.put("/api/ui-cases/{case_id}")
def update_case(case_id: str, body: CaseIn):
    if not db.get_case(case_id):
        raise HTTPException(404, "用例不存在")
    return db.update_case(case_id, body.name, body.description, body.browser, body.steps, body.variables, body.device, body.baseUrl)


@app.delete("/api/ui-cases/{case_id}")
def delete_case(case_id: str):
    db.delete_case(case_id)
    return {"ok": True}


@app.post("/api/ui-cases/{case_id}/trigger")
def trigger_case(case_id: str, body: TriggerIn = Body(default=TriggerIn())):
    case = db.get_case(case_id)
    if not case:
        raise HTTPException(404, "用例不存在")
    run = db.create_run(case["id"], case["name"])

    def update(status, message, steps, artifacts):
        db.update_run(run["id"], status=status, message=message, steps=steps, artifacts=artifacts)

    base_url = body.baseUrl or case.get("base_url") or None
    thread = threading.Thread(
        target=executor.execute,
        args=(run["id"], case["browser"], case["steps"], case["variables"], base_url, False),
        kwargs={"on_update": update, "device": case.get("device")},
        daemon=True,
    )
    thread.start()
    return db.get_run(run["id"])


@app.get("/api/ui-runs/{run_id}")
def get_run(run_id: str):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(404, "运行记录不存在")
    return run


@app.post("/api/ui-runs/{run_id}/callback")
def callback(run_id: str, body: CallbackIn):
    status = (body.status or "").upper()
    if status not in ("SUCCESS", "FAILED"):
        raise HTTPException(400, "回调状态只能是 SUCCESS 或 FAILED")
    db.update_run(run_id, status=status, message=body.message)
    return db.get_run(run_id)


# ---------------------------------------------------------------- AI Agent（自然语言生成 / 失败诊断）

def _agent_error(exc: Exception):
    if isinstance(exc, llm.LLMNotConfigured):
        return HTTPException(503, str(exc))
    return HTTPException(502, str(exc))


@app.get("/api/agent/status")
def agent_status():
    return {"configured": llm.is_configured(), "model": llm.MODEL}


@app.post("/api/ui-cases/generate")
def generate_case(body: GenerateIn):
    if not body.prompt.strip():
        raise HTTPException(400, "请描述测试需求")
    try:
        return agent.generate_case(body.prompt, body.baseUrl)
    except Exception as exc:  # noqa: BLE001
        raise _agent_error(exc) from exc


@app.post("/api/diagnose")
def diagnose_debug(body: DiagnoseIn):
    """通用诊断：调试模式试运行失败时，前端直接传 steps + message。"""
    try:
        return agent.diagnose_failure(body.steps, body.message)
    except Exception as exc:  # noqa: BLE001
        raise _agent_error(exc) from exc


@app.post("/api/ui-runs/{run_id}/diagnose")
def diagnose_run(run_id: str):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(404, "运行记录不存在")
    if run["status"] != "FAILED":
        return {"skipped": True, "message": "该运行未失败，无需诊断"}
    device = None
    case = db.get_case(run.get("case_id")) if run.get("case_id") else None
    if case:
        device = case.get("device")
    try:
        return agent.diagnose_failure(run.get("steps") or [], run.get("message"), device=device)
    except Exception as exc:  # noqa: BLE001
        raise _agent_error(exc) from exc


# ---------------------------------------------------------------- Runner 协议（供 Pulse 平台直接调用）

@app.get("/api/actions")
def list_actions():
    """动作与设备清单（单一来源，供前端下拉与外部工具使用）。"""
    from .actions import ACTIONS

    return {
        "actions": [
            {"name": name, "label": meta["label"], "description": meta["description"], "mobile": meta["mobile"]}
            for name, meta in ACTIONS.items()
        ],
        "devices": [{"value": k, "label": k} for k in executor.DEVICES.keys()],
    }


@app.get("/api/info")
def runner_info():
    return {
        "status": "UP",
        "version": "1.0.0",
        "browser": "chromium/firefox/webkit",
        "devices": list(executor.DEVICES.keys()),
        "systemCpu": None,
        "memUsedBytes": None,
        "memTotalBytes": None,
    }


@app.post("/api/run")
def runner_start(payload: dict = Body(...)):
    run_id = executor.new_run_id()
    with _runner_lock:
        _runner_runs[run_id] = {
            "id": run_id,
            "caseName": payload.get("caseName"),
            "status": "RUNNING",
            "message": "执行中",
            "steps": [],
            "artifacts": [],
            "startedAt": time.time(),
        }

    def update(status, message, steps, artifacts):
        with _runner_lock:
            run = _runner_runs.get(run_id)
            if run:
                run["status"] = status
                run["message"] = message
                run["steps"] = steps or []
                run["artifacts"] = artifacts or []
                run["finishedAt"] = time.time()

    thread = threading.Thread(
        target=executor.execute,
        args=(
            run_id,
            payload.get("browser", "chrome"),
            payload.get("steps", "[]"),
            payload.get("variables", "{}"),
            payload.get("baseUrl"),
            bool(payload.get("debug")),
        ),
        kwargs={"on_update": update, "device": payload.get("device")},
        daemon=True,
    )
    thread.start()
    return {"runId": run_id, "status": "RUNNING"}


@app.get("/api/run/{run_id}")
def runner_status(run_id: str):
    with _runner_lock:
        run = _runner_runs.get(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return run


# ---------------------------------------------------------------- 系统设置 / APK 管理

def _safe_name(name: str) -> str:
    """防路径穿越：只取文件名部分。"""
    return os.path.basename(name or "")


@app.get("/api/apks")
def list_apks():
    files = []
    for name in os.listdir(APK_DIR):
        if not name.lower().endswith(".apk"):
            continue
        path = os.path.join(APK_DIR, name)
        if not os.path.isfile(path):
            continue
        files.append({
            "name": name,
            "size": os.path.getsize(path),
            "modified_at": os.path.getmtime(path),
        })
    files.sort(key=lambda x: x["modified_at"], reverse=True)
    return files


@app.post("/api/apks")
async def upload_apk(file: UploadFile = File(...)):
    if not (file.filename or "").lower().endswith(".apk"):
        raise HTTPException(400, "仅支持 .apk 文件")
    name = _safe_name(file.filename)
    if not name:
        raise HTTPException(400, "文件名无效")
    path = os.path.join(APK_DIR, name)
    with open(path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    return {"name": name, "size": os.path.getsize(path)}


@app.delete("/api/apks/{name}")
def delete_apk(name: str):
    name = _safe_name(name)
    path = os.path.join(APK_DIR, name)
    if not name or not os.path.isfile(path):
        raise HTTPException(404, "APK 不存在")
    os.remove(path)
    return {"ok": True}


# ---------------------------------------------------------------- 元素拾取器

@app.post("/api/pick/start")
def pick_start(body: PickIn = Body(default=PickIn())):
    pick_id = picker.start_pick(body.baseUrl)
    return {"id": pick_id, "status": "starting"}


@app.get("/api/pick/{pick_id}")
def pick_status(pick_id: str):
    info = picker.get_pick(pick_id)
    if not info:
        raise HTTPException(404, "拾取会话不存在")
    return info


@app.post("/api/pick/{pick_id}/stop")
def pick_stop(pick_id: str):
    return picker.stop_pick(pick_id)
