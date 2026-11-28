"""轨道C（争用失败测）：两路「求值覆盖优先互斥」无锁双成。

争用叙述（单独成案，不与甲乙正确性混用）：
同屏两条正式覆盖写入路——甲路 POST /api/overrides/official 与
乙路升正 POST /api/overrides/shadow/{id}/promote——若不持同一把
「求值覆盖优先互斥」锁，并发对打会双成：正式区出现两条 active=1
覆盖，求值“最新一条”语义被打穿，账实不符。
败方零正式：争用失败者不得落任何正式行，仅在 change_history 留失败痕。
"""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

from db import connect, init_db  # noqa: E402
from app import app  # noqa: E402
from locks import acquire, release  # noqa: E402
import overrides_svc  # noqa: E402
from fastapi import HTTPException  # noqa: E402

MUTEX_KEY = "求值覆盖优先互斥"


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    monkeypatch.setattr("db.DB_PATH", db)
    monkeypatch.setattr("db.DATA", tmp_path)
    if db.exists():
        db.unlink()
    init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _login(client, username="writer", password="writer123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _screen_id(client, h, code):
    rows = client.get("/api/screens", headers=h).json()["items"]
    return next(s["id"] for s in rows if s["code"] == "scr_lobby_main")


def _active_official_overrides(screen_id):
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM overrides WHERE screen_id=? AND official=1 AND active=1",
            (screen_id,),
        ).fetchone()["c"]


def _mutex_key_of(screen_id):
    return f"{MUTEX_KEY}:{screen_id}"


def test_mutex_blocks_official_path_when_held(client):
    """持锁期间甲路正式覆盖写入必须 409，且正式区零新增、留失败痕。"""
    h = _login(client)
    sid = _screen_id(client, h, "scr_lobby_main")
    before = _active_official_overrides(sid)
    acquire(_mutex_key_of(sid), "race-holder")
    try:
        r = client.post(
            "/api/overrides/official",
            headers=h,
            json={"screen_id": sid, "effect": "force_blank"},
        )
        assert r.status_code == 409, r.text
    finally:
        release(_mutex_key_of(sid), "race-holder")
    assert _active_official_overrides(sid) == before
    with connect() as conn:
        traces = conn.execute(
            "SELECT action, detail FROM change_history WHERE entity_kind='override' "
            "AND action LIKE '%mutex%'"
        ).fetchall()
    assert traces, "互斥败方必须留失败痕"


def test_mutex_blocks_shadow_promote_when_held(client):
    """持锁期间乙路影子升正必须 409，影子仍 open、正式区零新增。"""
    h = _login(client)
    sid = _screen_id(client, h, "scr_lobby_main")
    sh = client.post(
        "/api/overrides/shadow",
        headers=h,
        json={"screen_id": sid, "effect": "force_blank"},
    )
    assert sh.status_code == 200, sh.text
    shadow_id = sh.json()["id"]
    before = _active_official_overrides(sid)

    acquire(_mutex_key_of(sid), "race-holder")
    try:
        r = client.post(f"/api/overrides/shadow/{shadow_id}/promote", headers=h, json={})
        assert r.status_code == 409, r.text
    finally:
        release(_mutex_key_of(sid), "race-holder")

    assert _active_official_overrides(sid) == before
    with connect() as conn:
        status = conn.execute(
            "SELECT status FROM override_shadows WHERE id=?", (shadow_id,)
        ).fetchone()["status"]
    assert status == "open"
    with connect() as conn:
        traces = conn.execute(
            "SELECT action FROM change_history WHERE entity_kind='override' "
            "AND action LIKE '%mutex%'"
        ).fetchall()
    assert traces, "互斥败方必须留失败痕"


def duel_eval_ovr_pack(client, headers, screen_id):
    """并发对打入口：甲路正式覆盖 vs 乙路影子升正，同屏同互斥键。

    FastAPI TestClient 经门户串行化请求，无法压出真争用；故对打在两个
    真线程内同屏障释放、直调两路服务函数（HTTP 语义由 409/200 等价表达）。
    返回 (outcomes, active_count, shadow_id)。
    无锁双成时两路都成功且正式区出现两条 active=1——即红。
    """
    # 真实争用是两个不同持锁账号对打；同持锁人重入不构成争用。
    # 两个令牌都经登录写入会话，持锁主体分别为 admin / writer。
    admin_login = client.post(
        "/api/auth/login", json={"username": "admin", "password": "admin123"}
    )
    assert admin_login.status_code == 200
    token_a = f"Bearer {admin_login.json()['token']}"
    token_b = headers["Authorization"]
    shadow = client.post(
        "/api/overrides/shadow",
        headers=headers,
        json={"screen_id": screen_id, "effect": "force_blank"},
    )
    assert shadow.status_code == 200, shadow.text
    shadow_id = shadow.json()["id"]

    outcomes = {}
    # 取锁点屏障：仅包测试侧的取锁调用，不改生产逻辑。两路在同一时刻对
    # 同一互斥键发起 acquire，确定性地制造真实交叠，杜绝“一方整条临界区先
    # 跑完、另一方才取锁”的串行漏判，使无锁双成稳定可复现、有锁恰一胜。
    acquire_barrier = threading.Barrier(2)
    real_acquire_mutex = overrides_svc.acquire_eval_ovr_mutex

    def contended_acquire_mutex(screen_id, username, route):
        acquire_barrier.wait()
        return real_acquire_mutex(screen_id, username, route)

    overrides_svc.acquire_eval_ovr_mutex = contended_acquire_mutex
    barrier = threading.Barrier(2)

    def run_official():
        barrier.wait()
        try:
            overrides_svc.override_official(
                {"screen_id": screen_id, "effect": "force_blank"}, token_a
            )
            outcomes["official"] = 200
        except HTTPException as exc:
            outcomes["official"] = exc.status_code

    def run_promote():
        barrier.wait()
        try:
            overrides_svc.promote_override(shadow_id, token_b)
            outcomes["promote"] = 200
        except HTTPException as exc:
            outcomes["promote"] = exc.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(run_official), pool.submit(run_promote)]
            for f in futs:
                f.result()
    finally:
        overrides_svc.acquire_eval_ovr_mutex = real_acquire_mutex

    active = _active_official_overrides(screen_id)
    return outcomes, active, shadow_id


def test_duel_eval_ovr_pack_only_one_wins(client):
    """争用失败测：两路无锁双成则红；互斥下恰一胜、败方零正式仅留痕。"""
    h = _login(client)
    sid = _screen_id(client, h, "scr_lobby_main")
    outcomes, active, shadow_id = duel_eval_ovr_pack(client, h, sid)

    statuses = list(outcomes.values())
    assert sorted(statuses) == [200, 409], outcomes
    # 正式区对同屏只允许一条生效覆盖
    assert active == 1, outcomes
    # 败方零正式：若升正败北，影子必须仍是 open
    if outcomes["promote"] == 409:
        with connect() as conn:
            assert conn.execute(
                "SELECT status FROM override_shadows WHERE id=?", (shadow_id,)
            ).fetchone()["status"] == "open"
    with connect() as conn:
        traces = conn.execute(
            "SELECT action, detail FROM change_history WHERE entity_kind='override' "
            "AND action LIKE '%mutex%'"
        ).fetchall()
    assert traces, "互斥败方仅痕：失败必须落 change_history"
    # 胜方写正式、败方不写：正式覆盖总行数恰为 1
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) c FROM overrides WHERE screen_id=? AND official=1", (sid,)
        ).fetchone()["c"]
    assert total == 1
