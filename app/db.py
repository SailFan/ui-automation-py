import json
import os
import sqlite3
import threading
import time
import uuid

DB_PATH = os.environ.get("PULSE_UI_DB", os.path.join(os.path.dirname(os.path.dirname(__file__)), "pulse_ui.db"))
_lock = threading.Lock()


def _conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _conn() as c:
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS ui_cases (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                browser TEXT NOT NULL,
                steps TEXT NOT NULL,
                variables TEXT,
                device TEXT,
                base_url TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        # 兼容迁移：已有旧库缺少新列时自动补充
        cols = {row[1] for row in c.execute("PRAGMA table_info(ui_cases)").fetchall()}
        if "device" not in cols:
            c.execute("ALTER TABLE ui_cases ADD COLUMN device TEXT")
        if "base_url" not in cols:
            c.execute("ALTER TABLE ui_cases ADD COLUMN base_url TEXT")
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS ui_runs (
                id TEXT PRIMARY KEY,
                case_id TEXT,
                case_name TEXT,
                status TEXT NOT NULL,
                message TEXT,
                steps_json TEXT,
                artifacts_json TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )


def _row_to_case(row):
    if row is None:
        return None
    d = dict(row)
    d["steps"] = d.get("steps") or "[]"
    d["variables"] = d.get("variables") or "{}"
    d["device"] = d.get("device") or "desktop"
    d["base_url"] = d.get("base_url") or ""
    return d


def list_cases():
    with _conn() as c:
        rows = c.execute("SELECT * FROM ui_cases ORDER BY created_at DESC").fetchall()
    return [_row_to_case(r) for r in rows]


def get_case(case_id):
    with _conn() as c:
        row = c.execute("SELECT * FROM ui_cases WHERE id = ?", (case_id,)).fetchone()
    return _row_to_case(row)


def create_case(name, description, browser, steps, variables, device="desktop", base_url=""):
    now = time.time()
    case = {
        "id": str(uuid.uuid4()),
        "name": name,
        "description": description or "",
        "browser": browser or "chrome",
        "steps": steps or "[]",
        "variables": variables or "{}",
        "device": device or "desktop",
        "base_url": base_url or "",
        "created_at": now,
        "updated_at": now,
    }
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO ui_cases (id,name,description,browser,steps,variables,device,base_url,created_at,updated_at) "
            "VALUES (:id,:name,:description,:browser,:steps,:variables,:device,:base_url,:created_at,:updated_at)",
            case,
        )
    return case


def update_case(case_id, name, description, browser, steps, variables, device="desktop", base_url=""):
    with _lock, _conn() as c:
        c.execute(
            "UPDATE ui_cases SET name=?, description=?, browser=?, steps=?, variables=?, device=?, base_url=?, updated_at=? WHERE id=?",
            (name, description or "", browser or "chrome", steps or "[]", variables or "{}", device or "desktop", base_url or "", time.time(), case_id),
        )
    return get_case(case_id)


def delete_case(case_id):
    with _lock, _conn() as c:
        c.execute("DELETE FROM ui_cases WHERE id = ?", (case_id,))


def create_run(case_id, case_name):
    now = time.time()
    run = {
        "id": str(uuid.uuid4()),
        "case_id": case_id,
        "case_name": case_name,
        "status": "PENDING",
        "message": "已创建",
        "steps_json": "[]",
        "artifacts_json": "[]",
        "created_at": now,
        "updated_at": now,
    }
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO ui_runs (id,case_id,case_name,status,message,steps_json,artifacts_json,created_at,updated_at) "
            "VALUES (:id,:case_id,:case_name,:status,:message,:steps_json,:artifacts_json,:created_at,:updated_at)",
            run,
        )
    return run


def update_run(run_id, status=None, message=None, steps=None, artifacts=None):
    fields = []
    values = []
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if message is not None:
        fields.append("message = ?")
        values.append(message)
    if steps is not None:
        fields.append("steps_json = ?")
        values.append(json.dumps(steps, ensure_ascii=False))
    if artifacts is not None:
        fields.append("artifacts_json = ?")
        values.append(json.dumps(artifacts, ensure_ascii=False))
    fields.append("updated_at = ?")
    values.append(time.time())
    values.append(run_id)
    with _lock, _conn() as c:
        c.execute(f"UPDATE ui_runs SET {', '.join(fields)} WHERE id = ?", values)


def get_run(run_id):
    with _conn() as c:
        row = c.execute("SELECT * FROM ui_runs WHERE id = ?", (run_id,)).fetchone()
    return _row_to_run(row)


def list_runs(case_id=None):
    with _conn() as c:
        if case_id:
            rows = c.execute(
                "SELECT * FROM ui_runs WHERE case_id = ? ORDER BY created_at DESC LIMIT 50", (case_id,)
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM ui_runs ORDER BY created_at DESC LIMIT 50").fetchall()
    return [_row_to_run(r) for r in rows]


def _row_to_run(row):
    if row is None:
        return None
    d = dict(row)
    d["steps"] = json.loads(d.pop("steps_json") or "[]")
    d["artifacts"] = json.loads(d.pop("artifacts_json") or "[]")
    return d
