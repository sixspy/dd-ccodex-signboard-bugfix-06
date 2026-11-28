"""在线求值：某屏此刻应播什么。

BUGFIX-06 口径（甲路径，当日拒改口）：
存在生效覆盖（official=1 AND active=1）时，求值必须走覆盖结果；
空屏覆盖时求值空播。覆盖生效位与求值在同一事务连接内跨表联查，账实一致。
覆盖页的“求值对齐”结论也由本模块的生效位判定输出，禁止他服务自刷灯。
"""
from __future__ import annotations

from datetime import datetime
from fastapi import APIRouter, Header, HTTPException

from auth import current_user
from db import connect, rows_to_list
from validators import require_hm, require_positive_int, window_covers

router = APIRouter(prefix="/api/evaluate", tags=["evaluate"])


def active_override_for_screen(conn, screen_id: int) -> dict | None:
    """返回该屏当前唯一生效的正式覆盖；无则 None。

    供求值出口与覆盖列表对齐灯在同一套生效位语义下联查复用，
    避免覆盖服务脱离求值自行判定造成假绿。
    """
    row = conn.execute(
        "SELECT * FROM overrides WHERE screen_id=? AND official=1 AND active=1 "
        "ORDER BY id DESC LIMIT 1",
        (screen_id,),
    ).fetchone()
    return dict(row) if row else None


def _override_result(conn, ov: dict, now_hm: str) -> dict:
    result = {
        "source": "override",
        "effect": ov["effect"],
        "playlist_id": ov["playlist_id"],
        "asset_id": ov["asset_id"],
        "now_hm": now_hm,
    }
    if ov["effect"] == "force_blank":
        result["play"] = None
    elif ov["effect"] == "force_asset" and ov["asset_id"]:
        asset = conn.execute("SELECT * FROM assets WHERE id=?", (ov["asset_id"],)).fetchone()
        result["play"] = {"kind": "asset", "asset": dict(asset) if asset else None}
    elif ov["effect"] == "force_playlist" and ov["playlist_id"]:
        items = rows_to_list(
            conn.execute(
                "SELECT * FROM playlist_items WHERE playlist_id=? ORDER BY seq",
                (ov["playlist_id"],),
            ).fetchall()
        )
        result["play"] = {"kind": "playlist", "items": items}
    else:
        result["play"] = None
    return result


@router.post("/screen")
def evaluate_screen(body: dict, authorization: str | None = Header(default=None)):
    current_user(authorization)
    screen_id = require_positive_int(body.get("screen_id"), "屏幕编号")
    now_hm = require_hm(body.get("now_hm") or datetime.now().strftime("%H:%M"), "求值时刻")
    weekday = str(body.get("weekday") or datetime.now().isoweekday())
    with connect() as conn:
        screen = conn.execute("SELECT * FROM screens WHERE id=?", (screen_id,)).fetchone()
        if not screen:
            raise HTTPException(404, "屏幕不存在")
        # 覆盖优先：同事务连接内联查覆盖生效位，生效即走覆盖结果，不得落正式发布
        ov = active_override_for_screen(conn, screen_id)
        if ov:
            return _override_result(conn, ov, now_hm)
        pub = conn.execute(
            "SELECT * FROM publications WHERE screen_id=? AND official=1 AND status='published'",
            (screen_id,),
        ).fetchone()
        if not pub:
            return {"source": "empty", "play": None, "now_hm": now_hm, "reason": "无正式发布"}
        window = conn.execute(
            "SELECT * FROM time_windows WHERE id=?",
            (pub["window_id"],),
        ).fetchone()
        if weekday not in set((window["weekdays"] or "").split(",")):
            return {"source": "publication", "play": None, "reason": "非开放星期", "now_hm": now_hm}
        if not window_covers(window["start_hm"], window["end_hm"], now_hm):
            return {"source": "publication", "play": None, "reason": "不在时段窗内", "now_hm": now_hm}
        items = rows_to_list(
            conn.execute(
                """
                SELECT i.*, a.code asset_code, a.title asset_title, a.kind
                FROM playlist_items i JOIN assets a ON a.id=i.asset_id
                WHERE i.playlist_id=? ORDER BY i.seq
                """,
                (pub["playlist_id"],),
            ).fetchall()
        )
        return {
            "source": "publication",
            "version": pub["version"],
            "playlist_id": pub["playlist_id"],
            "window_id": pub["window_id"],
            "play": {"kind": "playlist", "items": items},
            "now_hm": now_hm,
        }
