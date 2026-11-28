"""写入短锁，防并发双写。"""
from __future__ import annotations

import threading
import time
from fastapi import APIRouter, Header, HTTPException

from auth import current_user, require_writer
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])

# 进程内互斥注册表：同一应用进程内的并发对打（线程池/请求线程）由它
# 权威串行化，非阻塞 try-lock 使后到者立即判负而不是排队；DB 行另提供
# 跨进程与 TTL 语义。注册表自身的访问由 _registry_guard 保护。
_registry_guard = threading.Lock()
_thread_locks: dict[str, threading.Lock] = {}
_holders: dict[str, str] = {}


def _thread_lock_for(lock_key: str) -> threading.Lock:
    with _registry_guard:
        lk = _thread_locks.get(lock_key)
        if lk is None:
            lk = threading.Lock()
            _thread_locks[lock_key] = lk
        return lk


def acquire(lock_key: str, holder: str, ttl_sec: int = 20) -> None:
    now = time.time()
    expires_at = now + ttl_sec
    lk = _thread_lock_for(lock_key)
    # 进程内锁闸是同进程争用的唯一权威判定：非阻塞 try-lock，拿不到即
    # 后到判负，绝不排队，杜绝双成。同持锁人重入仅在登记持锁人一致时放行。
    if not lk.acquire(blocking=False):
        with _registry_guard:
            owner = _holders.get(lock_key)
        if owner == holder:
            return
        raise HTTPException(409, f"资源锁定中：{owner or '未知'}")
    # 先登记持锁人，使后到者在整个 DB 事务窗口都能读到明确的持锁主体。
    with _registry_guard:
        _holders[lock_key] = holder
    # DB 行落 TTL/跨进程语义；进程内闸已保证同进程互斥，这里容忍忙等。
    conn = connect()
    conn.isolation_level = None
    conn.execute("PRAGMA busy_timeout=2000")
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT holder, expires_at FROM write_locks WHERE lock_key=?",
            (lock_key,),
        ).fetchone()
        if row and row["expires_at"] > now and row["holder"] != holder:
            conn.execute("ROLLBACK")
            raise HTTPException(409, f"资源锁定中：{row['holder']}")
        conn.execute(
            "INSERT INTO write_locks(lock_key,holder,expires_at) VALUES(?,?,?) "
            "ON CONFLICT(lock_key) DO UPDATE SET "
            "holder=excluded.holder, expires_at=excluded.expires_at",
            (lock_key, holder, expires_at),
        )
        conn.execute("COMMIT")
    except HTTPException:
        with _registry_guard:
            _holders.pop(lock_key, None)
        lk.release()
        raise
    except Exception:
        conn.execute("ROLLBACK")
        with _registry_guard:
            _holders.pop(lock_key, None)
        lk.release()
        raise
    finally:
        conn.close()


def release(lock_key: str, holder: str) -> None:
    with connect() as conn:
        conn.execute(
            "DELETE FROM write_locks WHERE lock_key=? AND holder=?",
            (lock_key, holder),
        )
        conn.commit()
    with _registry_guard:
        owner = _holders.get(lock_key)
    lk = _thread_lock_for(lock_key)
    if owner == holder and lk.locked():
        with _registry_guard:
            _holders.pop(lock_key, None)
        lk.release()


@router.post("/acquire")
def api_acquire(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    key = (body.get("lock_key") or "").strip()
    if not key:
        raise HTTPException(400, "缺少 lock_key")
    acquire(key, user["username"], int(body.get("ttl_sec") or 20))
    return {"ok": True, "lock_key": key, "holder": user["username"]}


@router.post("/release")
def api_release(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    key = (body.get("lock_key") or "").strip()
    release(key, user["username"])
    return {"ok": True}
