from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import List
import json
import os
import secrets
import sqlite3
import workspace

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from assistant_query import interpret, validate, MODEL
from business import FMT, demo, evaluate, query, draft, OK
from sheets import read_table, write_table
from insights import report

ROOT = Path(__file__).parent.resolve()
DB = (
    Path(os.getenv("CLOUDOPS_HOME") or Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "CloudOps")
    / "orders.db"
)
app = FastAPI(title="CloudOps", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.middleware("http")
async def same_origin(request: Request, call_next):
    if request.method == "POST" and request.headers.get("x-cloudops") != "1":
        return Response(status_code=403)
    route = request.url.path
    if route.startswith("/api/") and route not in workspace.PUBLIC:
        with connection() as db:
            if not workspace.logged_in(db, request):
                return JSONResponse({"detail": "请先登录云仓工作台。"}, status_code=401)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    return response


def clock():
    return datetime.now().replace(second=0, microsecond=0)


@contextmanager
def connection():
    DB.parent.mkdir(exist_ok=True, parents=True)
    conn = sqlite3.connect(str(DB), timeout=8)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            conn.executescript(
                workspace.SCHEMA
                + """
            CREATE TABLE IF NOT EXISTS batches(
                id TEXT PRIMARY KEY, created TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS tickets(
                num INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, oid TEXT,
                kind TEXT, created TEXT, done INTEGER DEFAULT 0, note TEXT,
                UNIQUE(batch,oid,kind));
            """
            )
            yield conn
    finally:
        conn.close()


workspace.register(app, connection)


def snapshot(db, batch):
    now = clock()
    daily = "demo-v2-" + now.date().isoformat()
    batch = batch or daily
    if batch == daily and not db.execute("SELECT 1 FROM batches WHERE id=?", (daily,)).fetchone():
        db.execute(
            "INSERT OR IGNORE INTO batches VALUES (?,?,?)",
            (daily, now.strftime(FMT), json.dumps(demo(now), ensure_ascii=False)),
        )
    rec = db.execute("SELECT * FROM batches WHERE id=?", (batch,)).fetchone()
    if not rec:
        raise HTTPException(404, "找不到这批数据，请切换到模拟数据。")
    return batch, json.loads(rec["data"]), datetime.strptime(rec["created"], FMT)


def attach(db, batch, rows, tickets_only=False):
    by_id = {r["id"]: r for r in rows}
    tickets = []
    notes = {}
    for item in db.execute(
        """SELECT f.* FROM followups f JOIN tickets t ON f.ticket=t.num
                            WHERE t.batch=? ORDER BY f.seq DESC""",
        (batch,),
    ):
        notes.setdefault(item["ticket"], []).append(dict(item))
    for t in db.execute("SELECT * FROM tickets WHERE batch=? ORDER BY num DESC", (batch,)):
        r = by_id.get(t["oid"])
        if not r:
            continue
        fields = {
            "ticket": "WO%05d" % t["num"],
            "progress": "已完成" if t["done"] else "待跟进",
            "created": t["created"],
            "note": t["note"],
            "followups": notes.get(t["num"], []),
        }
        if tickets_only:
            tickets.append(dict(r, kind=t["kind"], **fields))
        elif r["kind"] == t["kind"]:
            r.update(fields)
    return tickets if tickets_only else rows


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/state")
def state(batch: str = ""):
    with connection() as db:
        batch, rows, now = snapshot(db, batch)
        orders = list(evaluate(rows, now))
        return {
            "batch": batch,
            "now": now.strftime(FMT),
            "rows": attach(db, batch, orders),
            "tickets": attach(db, batch, orders, True),
            "model": MODEL if os.getenv("DEEPSEEK_API_KEY") and batch.startswith("demo-") else None,
        }


class Query(BaseModel):
    batch: str
    chat: str = Field(default="", max_length=40)
    filters: dict = Field(default_factory=dict)
    text: str = Field(default="", max_length=600)
    ai: bool = False


@app.post("/api/query")
def ask(req: Query):
    with connection() as db:
        batch, rows, now = snapshot(db, req.batch)
        trace = {}
        try:
            if req.text.strip():
                if req.chat:
                    previous = db.execute(
                        """SELECT t.answer FROM turns t JOIN chats c ON t.chat=c.id
                       WHERE c.id=? AND c.batch=? ORDER BY t.seq DESC LIMIT 1""",
                        (req.chat, batch),
                    ).fetchone()
                    if not previous:
                        raise HTTPException(409, "请在对应批次打开历史对话。")
                    previous = json.loads(previous[0])
                    if req.ai and batch.startswith("demo-"):
                        if previous.get("reply"):
                            trace["_background"] = previous["reply"][:1000]
                        elif previous["filters"] == req.filters:
                            trace["_background"] = "上一轮查询结果摘要：" + json.dumps(
                                {
                                    "匹配数": previous["stats"]["count"],
                                    "分组": previous.get("analysis", {}).get("chart", {}),
                                    "说明": previous.get("analysis", {}).get("summary", "")[:600],
                                },
                                ensure_ascii=False,
                            )
                f, action, source = interpret(
                    req.text.strip(), req.filters, rows, now, req.ai and batch.startswith("demo-"), trace
                )
            else:
                f, action, source = validate(req.filters, rows), "查询", "条件筛选"
            meta = {}
            found = [] if action == "解答" else attach(db, batch, query(rows, f, now, meta))
        except (ValueError, TypeError) as error:
            raise HTTPException(400, str(error))
        result = {"rows": found, "filters": f, "action": action, "source": source}
        if req.text.strip():
            trace.pop("_background", None)
            if action == "解答":
                result["reply"] = trace.pop("reply")
            else:
                if trace.get("notice"):
                    meta["notice"] = trace["notice"]
                result["analysis"] = report(rows, found, f, now, meta)
            result["trace"] = trace
            result["chat"] = workspace.save_turn(db, req.chat, batch, req.text.strip(), result)
        return result


class Selection(BaseModel):
    batch: str
    ids: List[str] = Field(min_length=1, max_length=5000)
    filters: dict
    tickets: bool = False


def select_rows(req, db):
    batch, rows, now = snapshot(db, req.batch)
    try:
        if req.tickets:
            matches = attach(db, batch, list(evaluate(rows, now)), True)
        else:
            matches = attach(db, batch, query(rows, validate(req.filters, rows), now))
    except (ValueError, TypeError):
        raise HTTPException(400, "筛选条件无效，请重新筛选。")
    by_id = {r["id"]: r for r in matches}
    if not set(req.ids) <= set(by_id):
        raise HTTPException(409, "结果范围发生变化，请重新查询。")
    return [by_id[oid] for oid in dict.fromkeys(req.ids)], now


@app.post("/api/preview")
def preview(req: Selection):
    with connection() as db:
        rows, _ = select_rows(req, db)
    groups = {}
    for r in rows:
        if r["kind"] != OK and not r.get("ticket"):
            groups.setdefault(r["carrier"], []).append(r)
    return [
        {"carrier": key, "ids": [r["id"] for r in group], "text": draft(group)}
        for key, group in groups.items()
    ]


@app.post("/api/tickets")
def create(req: Selection):
    with connection() as db:
        rows, _ = select_rows(req, db)
        count = 0
        for r in rows:
            if r["kind"] == OK or r.get("ticket"):
                continue
            cursor = db.execute(
                "INSERT OR IGNORE INTO tickets(batch,oid,kind,created,note) VALUES(?,?,?,?,?)",
                (req.batch, r["id"], r["kind"], clock().strftime(FMT), draft([r])),
            )
            count += cursor.rowcount
        return {"count": count}


class Progress(BaseModel):
    batch: str
    ticket: str = Field(pattern=r"^WO\d+$")
    done: bool = None
    comment: str = Field(default="", max_length=500)


@app.post("/api/progress")
def progress(req: Progress):
    with connection() as db:
        number = int(req.ticket[2:])
        if not db.execute(
            "SELECT 1 FROM tickets WHERE batch=? AND num=?", (req.batch, number)
        ).fetchone():
            raise HTTPException(404, "工单不存在。")
        body = req.comment.strip()
        if req.done is not None:
            db.execute("UPDATE tickets SET done=? WHERE num=?", (req.done, number))
            body = ("标记完成" if req.done else "重新打开") + (" · " + body if body else "")
        if not body:
            raise HTTPException(400, "请输入跟进记录。")
        author = db.execute("SELECT username FROM owner").fetchone()[0]
        db.execute(
            "INSERT INTO followups(ticket,created,author,body) VALUES(?,?,?,?)",
            (number, clock().strftime(FMT), author, body),
        )
    return {"ok": True}


def download(data):
    return Response(
        data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="CloudOps.xlsx"'},
    )


@app.post("/api/export")
def export(req: Selection):
    with connection() as db:
        rows, now = select_rows(req, db)
    return download(write_table(rows, now))


@app.get("/api/template")
def template():
    now = clock()
    data = demo(now)
    return download(write_table([data[i] for i in [0, 6, 17, 45, 70, 91]], now, True))


@app.post("/api/import")
async def upload(request: Request):
    now = clock()
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > 4000000:
            raise HTTPException(413, "文件过大，最多 4 MB。")
        raw.extend(part)
    try:
        rows = read_table(raw, now)
    except ValueError as error:
        raise HTTPException(400, str(error))
    except Exception:
        raise HTTPException(400, "文件无法解析，请使用未加密的 .xlsx 工作簿。")
    batch = "local-" + secrets.token_hex(10)
    with connection() as db:
        db.execute(
            "INSERT INTO batches VALUES(?,?,?)",
            (batch, now.strftime(FMT), json.dumps(rows, ensure_ascii=False)),
        )
    return {"batch": batch}


@app.get("/api/history")
def history():
    with connection() as db:
        return [
            dict(r)
            for r in db.execute("SELECT id,created FROM batches ORDER BY created DESC,rowid DESC")
        ]


@app.post("/api/rehearse")
def rehearse():
    now = clock()
    batch = "demo-" + secrets.token_hex(5)
    with connection() as db:
        db.execute(
            "INSERT INTO batches VALUES(?,?,?)",
            (batch, now.strftime(FMT), json.dumps(demo(now), ensure_ascii=False)),
        )
    return {"batch": batch}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8765)
