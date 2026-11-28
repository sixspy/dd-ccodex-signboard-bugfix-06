"""轨道A（失败测甲）：存在生效覆盖时，求值必须优先走覆盖结果。

夹具「生效空屏覆盖下求值仍吐清单」：对已有正式发布且时段命中的屏幕
生效一条 force_blank 正式覆盖，当前求值仍返回正式清单——即为埋雷复现。
口径：甲路径——存在生效覆盖时求值必须走覆盖结果；
空屏覆盖时求值空播（play=None, source=override）。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

from db import init_db  # noqa: E402
from app import app  # noqa: E402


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
    return next(s["id"] for s in rows if s["code"] == code)


def _playlist_id(client, h, code):
    rows = client.get("/api/playlists", headers=h).json()["items"]
    return next(p["id"] for p in rows if p["code"] == code)


def _asset_id(client, h, code):
    rows = client.get("/api/assets", headers=h).json()["items"]
    return next(a["id"] for a in rows if a["code"] == code)


def test_fixture_active_blank_override_evaluation_returns_blank_not_playlist(client):
    """夹具：生效空屏覆盖下求值仍吐清单（复现链钉死用例）。"""
    h = _login(client)
    # scr_lobby_main 种子即有正式发布 pl_lobby_day@win_workday，周一 10:00 时段命中
    sid = _screen_id(client, h, "scr_lobby_main")
    r = client.post(
        "/api/overrides/official",
        headers=h,
        json={"screen_id": sid, "effect": "force_blank"},
    )
    assert r.status_code == 200, r.text

    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": sid, "now_hm": "10:00", "weekday": "1"},
    )
    assert ev.status_code == 200, ev.text
    body = ev.json()
    # 甲路径：存在生效覆盖时求值必须走覆盖结果，不得落正式清单
    assert body["source"] == "override", body
    assert body["effect"] == "force_blank", body
    # 绿修条件：空屏覆盖时求值空播
    assert body["play"] is None, body
    # 正式清单字段不得混入覆盖结果（两边不得混用）
    assert "version" not in body, body
    assert "window_id" not in body, body


def test_force_playlist_override_takes_priority_over_publication(client):
    """强制清单覆盖优先：求值返回覆盖清单而非正式发布清单。"""
    h = _login(client)
    sid = _screen_id(client, h, "scr_lobby_main")
    pl_id = _playlist_id(client, h, "pl_lift_loop")
    r = client.post(
        "/api/overrides/official",
        headers=h,
        json={"screen_id": sid, "effect": "force_playlist", "playlist_id": pl_id},
    )
    assert r.status_code == 200, r.text

    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": sid, "now_hm": "10:00", "weekday": "1"},
    )
    body = ev.json()
    assert body["source"] == "override", body
    assert body["effect"] == "force_playlist", body
    assert body["playlist_id"] == pl_id, body
    assert body["play"]["kind"] == "playlist", body
    assert len(body["play"]["items"]) >= 1, body
    # 命中的是覆盖清单而非正式发布清单
    assert body["playlist_id"] != _playlist_id(client, h, "pl_lobby_day"), body


def test_force_asset_override_takes_priority(client):
    """强制单素材覆盖优先：求值返回该素材。"""
    h = _login(client)
    sid = _screen_id(client, h, "scr_lobby_main")
    asset_id = _asset_id(client, h, "img_welcome")
    r = client.post(
        "/api/overrides/official",
        headers=h,
        json={"screen_id": sid, "effect": "force_asset", "asset_id": asset_id},
    )
    assert r.status_code == 200, r.text

    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": sid, "now_hm": "10:00", "weekday": "1"},
    )
    body = ev.json()
    assert body["source"] == "override", body
    assert body["effect"] == "force_asset", body
    assert body["play"]["kind"] == "asset", body
    assert body["play"]["asset"]["id"] == asset_id, body


def test_inactive_override_does_not_block_publication(client):
    """未生效（active=0）覆盖不得拦截正式求值——生效位必须实查。"""
    h = _login(client)
    sid = _screen_id(client, h, "scr_lobby_main")
    r = client.post(
        "/api/overrides/official",
        headers=h,
        json={"screen_id": sid, "effect": "force_blank"},
    )
    assert r.status_code == 200
    # 再上一条生效覆盖把前一条挤为 active=0，随后撤屏式失活全部覆盖
    client.post(
        "/api/panic/official",
        headers=h,
        json={"screen_id": sid, "reason": "撤屏恢复正式求值验证"},
    )
    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": sid, "now_hm": "10:00", "weekday": "1"},
    )
    body = ev.json()
    assert body["source"] != "override", body
    assert body["play"] is None, body  # 撤屏已删正式发布，故空播但来源不是覆盖


def test_override_priority_checked_in_same_transaction_snapshot(client):
    """覆盖生效位与求值须同事务跨表账实：单连接内先查覆盖再查发布，不允许脏窗。"""
    import evaluate_svc

    src = Path(evaluate_svc.__file__).read_text(encoding="utf-8")
    # 求值服务必须实查 overrides 表的 official/active 生效位
    assert "FROM overrides" in src
    assert "official=1" in src and "active=1" in src
    # 不得再出现硬关覆盖分支的埋雷写法
    assert "if False" not in src
