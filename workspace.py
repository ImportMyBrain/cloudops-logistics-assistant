"""本机单账号、会话及按数据批次索引的对话。"""

import hashlib
import hmac
import json
import secrets
import time
from collections import Counter, deque
from datetime import datetime
from threading import Lock

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, Field

COOKIE = "cloudops_session"
LIFETIME = 12 * 3600
PUBLIC = {"/api/account", "/api/setup", "/api/login"}
failures = deque(maxlen=8)
guard = Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS owner(
    id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL, salt BLOB, verifier BLOB);
CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY, expires INTEGER);
CREATE TABLE IF NOT EXISTS chats(
    id TEXT PRIMARY KEY, title TEXT, batch TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS turns(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT, question TEXT, answer TEXT);
CREATE INDEX IF NOT EXISTS idx_chat ON turns(chat,seq);
CREATE TABLE IF NOT EXISTS followups(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, ticket INTEGER, created TEXT, author TEXT, body TEXT);
CREATE INDEX IF NOT EXISTS idx_ticket ON followups(ticket,seq);
"""


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=8, max_length=128)


class PasswordChange(BaseModel):
    password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class ChatChange(BaseModel):
    title: str = Field(default="", max_length=64)
    delete: bool = False


def derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600000)


def digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def logged_in(db, request):
    token = request.cookies.get(COOKIE)
    return bool(
        token
        and db.execute(
            "SELECT 1 FROM sessions WHERE digest=? AND expires>?", (digest(token), time.time())
        ).fetchone()
    )


def issue(db, response):
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
    db.execute("INSERT INTO sessions VALUES(?,?)", (digest(token), int(time.time()) + LIFETIME))
    response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=LIFETIME)


def verify(db, password, username=None):
    now = time.monotonic()
    if len(failures) == failures.maxlen and now - failures[0] < 60:
        raise HTTPException(429, "尝试过于频繁，请一分钟后再试。")
    row = db.execute("SELECT * FROM owner").fetchone()
    if (
        not row
        or not hmac.compare_digest(derive(password, row["salt"]), row["verifier"])
        or (username is not None and username != row["username"])
    ):
        failures.append(now)
        raise HTTPException(401, "账号或密码错误。")
    failures.clear()


def save_turn(db, chat, batch, question, result):
    """只保存聚合结果和少量样例，历史查询无需再次请求模型。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if chat:
        cur = db.execute("UPDATE chats SET updated=? WHERE id=? AND batch=?", (now, chat, batch))
        if not cur.rowcount:
            raise HTTPException(409, "对话已删除或数据批次不匹配，请新建对话。")
    else:
        chat = secrets.token_hex(12)
        db.execute("INSERT INTO chats VALUES(?,?,?,?)", (chat, question[:38], batch, now))
    rows = result["rows"]
    stats = {
        "count": len(rows),
        "carriers": dict(Counter(r["carrier"] for r in rows)),
        "eligible": sum(r["kind"] != "正常" and not r.get("ticket") for r in rows),
    }
    summary = dict(result, stats=stats, rows=rows[:4])
    db.execute(
        "INSERT INTO turns(chat, question, answer) VALUES(?,?,?)",
        (chat, question, json.dumps(summary, ensure_ascii=False)),
    )
    return chat


def register(app, connection):
    @app.get("/api/account")
    def account(request: Request):
        with connection() as db:
            row = db.execute("SELECT username FROM owner").fetchone()
            return {"setup": row is None, "username": row[0] if row and logged_in(db, request) else None}

    @app.post("/api/setup")
    def setup(req: Credentials, response: Response):
        name = req.username.strip()
        if not name or not req.password.strip():
            raise HTTPException(400, "账号和密码不能只包含空格。")
        with guard, connection() as db:
            if db.execute("SELECT 1 FROM owner").fetchone():
                raise HTTPException(409, "账号已创建，请刷新后登录。")
            salt = secrets.token_bytes(24)
            db.execute("INSERT INTO owner VALUES(1,?,?,?)", (name, salt, derive(req.password, salt)))
            issue(db, response)
            return {"username": name}

    @app.post("/api/login")
    def login(req: Credentials, response: Response):
        with guard, connection() as db:
            name = req.username.strip()
            verify(db, req.password, name)
            issue(db, response)
            return {"username": name}

    @app.post("/api/password")
    def password(req: PasswordChange, response: Response):
        with guard, connection() as db:
            verify(db, req.password)
            if not req.new_password.strip() or req.password == req.new_password:
                raise HTTPException(400, "新密码不能为空或与旧密码相同。")
            salt = secrets.token_bytes(24)
            db.execute("UPDATE owner SET salt=?,verifier=?", (salt, derive(req.new_password, salt)))
            db.execute("DELETE FROM sessions")
            issue(db, response)
            return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        with connection() as db:
            db.execute("DELETE FROM sessions WHERE digest=?", (digest(request.cookies.get(COOKIE, "")),))
            response.delete_cookie(COOKIE)
            return {"ok": True}

    @app.get("/api/chats")
    def list_chats():
        with connection() as db:
            return [
                dict(r)
                for r in db.execute("""
                SELECT c.*,count(t.seq) AS n FROM chats c JOIN turns t ON c.id=t.chat
                GROUP BY c.id ORDER BY max(t.seq) DESC
            """)
            ]

    @app.get("/api/chats/{cid}")
    def get_chat(cid: str):
        with connection() as db:
            row = db.execute("SELECT * FROM chats WHERE id=?", (cid,)).fetchone()
            if not row:
                raise HTTPException(404, "对话不存在。")
            turns = [
                {"question": t["question"], "answer": json.loads(t["answer"])}
                for t in db.execute("SELECT * FROM turns WHERE chat=? ORDER BY seq", (cid,))
            ]
            return dict(row, turns=turns)

    @app.post("/api/chats/{cid}")
    def edit_chat(cid: str, req: ChatChange):
        with connection() as db:
            if req.delete:
                db.execute("DELETE FROM turns WHERE chat=?", (cid,))
                db.execute("DELETE FROM chats WHERE id=?", (cid,))
            elif req.title.strip():
                db.execute("UPDATE chats SET title=? WHERE id=?", (req.title.strip(), cid))
            else:
                raise HTTPException(400, "请填写对话标题。")
            return {"ok": True}
