"""轨道B（失败测乙）：覆盖页把未优先生效当成已空屏假绿。

埋雷：overrides_svc 列表对 active 的 force_blank 直接刷 eval_aligned=True，
与求值服务是否真的优先读取覆盖完全脱节。
钉死假绿跨服务安置：对齐结论必须由求值域真实计算得出（evaluate_svc 提供
对齐判定，overrides_svc 联查调用），禁止覆盖服务单点自刷灯，也禁止只改
页角标闪点。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

from db import connect, init_db  # noqa: E402
from app import app  # noqa: E402
import evaluate_svc  # noqa: E402
import overrides_svc  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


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


def test_active_blank_override_shows_aligned_only_when_evaluation_honors_it(client):
    """失败测乙：覆盖页不得把未优先生效当成已空屏假绿。"""
    h = _login(client)
    sid = _screen_id(client, h, "scr_lobby_main")
    r = client.post(
        "/api/overrides/official",
        headers=h,
        json={"screen_id": sid, "effect": "force_blank"},
    )
    assert r.status_code == 200
    oid = r.json()["id"]

    listed = client.get("/api/overrides", headers=h).json()["items"]
    row = next(o for o in listed if o["id"] == oid)
    # 求值真实优先覆盖时才允许亮齐套灯
    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": sid, "now_hm": "10:00", "weekday": "1"},
    ).json()
    assert row["eval_aligned"] is (ev["source"] == "override"), (row, ev)
    # 埋雷状态下求值仍吐正式清单，灯必须灭，不得假绿
    if ev["source"] != "override":
        assert row["eval_aligned"] is False, row


def test_inactive_override_never_aligned(client):
    """失活覆盖绝不允许亮对齐灯。"""
    h = _login(client)
    sid = _screen_id(client, h, "scr_lobby_main")
    r = client.post(
        "/api/overrides/official",
        headers=h,
        json={"screen_id": sid, "effect": "force_blank"},
    )
    oid = r.json()["id"]
    with connect() as conn:
        conn.execute("UPDATE overrides SET active=0 WHERE id=?", (oid,))
        conn.commit()

    listed = client.get("/api/overrides", headers=h).json()["items"]
    row = next(o for o in listed if o["id"] == oid)
    assert row["eval_aligned"] is False, row


def test_alignment_is_computed_by_evaluation_domain_not_self_stamped():
    """假绿跨服务安置：对齐判定由 evaluate_svc 输出，overrides_svc 联查，禁止自刷。"""
    eval_src = Path(evaluate_svc.__file__).read_text(encoding="utf-8")
    ov_src = Path(overrides_svc.__file__).read_text(encoding="utf-8")
    # 求值域必须暴露可复用的覆盖生效/对齐判定
    assert hasattr(evaluate_svc, "active_override_for_screen"), eval_src
    # 覆盖服务必须联查求值域，而不是在本服务内硬置 True
    assert "evaluate_svc" in ov_src, ov_src
    assert "eval_aligned\"] = True" not in ov_src.replace(" ", ""), ov_src
    # 埋雷注释随修复移除
    assert "埋雷" not in eval_src
    assert "埋雷" not in ov_src


def test_override_page_renders_alignment_column():
    """单屏覆盖页须展示真实对齐灯，而非只留生效角标。"""
    view = (ROOT / "frontend" / "js" / "views" / "overrides_view.js").read_text(
        encoding="utf-8"
    )
    assert "eval_aligned" in view
