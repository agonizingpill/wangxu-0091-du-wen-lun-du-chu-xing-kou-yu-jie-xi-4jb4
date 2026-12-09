"""Archive every answer reported to a passenger together with its basis."""

import json

from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.network import SAILING_DOCKS, SAILING_FIELDS
from domain.understanding import PARSER_VERSION


def _jsonable(obj):
    return json.loads(json.dumps(obj, default=str))


def record_reply(conn, inquiry_id: int, note: str | None, actor: int) -> dict:
    inquiry = conn.execute(
        "SELECT id,state,interpretation FROM ferry_inquiries WHERE id=%s FOR UPDATE",
        (inquiry_id,),
    ).fetchone()
    if inquiry is None:
        raise DomainError(404, "查询不存在")
    if inquiry["state"] == "queued":
        raise DomainError(409, "查询仍在排队，尚无可以报告的答复")
    matches = conn.execute(
        f"""SELECT m.rank,{SAILING_FIELDS} FROM ferry_inquiry_matches m
            JOIN ferry_sailings s ON s.code=m.sailing_code {SAILING_DOCKS}
            WHERE m.inquiry_id=%s ORDER BY m.rank""",
        (inquiry_id,),
    ).fetchall()
    basis = _jsonable({
        "interpretation": inquiry["interpretation"],
        "matches": matches,
        "parser": inquiry["interpretation"].get("parser", "legacy"),
    })
    reply = {
        "state": inquiry["state"],
        "sailings": [match["code"] for match in matches],
        "note": note,
    }
    row = conn.execute(
        """INSERT INTO ferry_inquiry_replies(inquiry_id,parser_version,reply,basis,replied_by)
           VALUES (%s,%s,%s,%s,%s)
           RETURNING id,inquiry_id,parser_version,replied_at""",
        (inquiry_id, PARSER_VERSION, Jsonb(reply), Jsonb(basis), actor),
    ).fetchone()
    return {**row, "reply": reply, "basis": basis}


def list_replies(conn, inquiry_id: int) -> list[dict]:
    return conn.execute(
        """SELECT id,inquiry_id,parser_version,reply,basis,replied_by,replied_at
           FROM ferry_inquiry_replies WHERE inquiry_id=%s ORDER BY id""",
        (inquiry_id,),
    ).fetchall()
