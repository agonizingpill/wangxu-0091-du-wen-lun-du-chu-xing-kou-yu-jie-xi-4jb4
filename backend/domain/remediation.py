"""Re-derive affected registered inquiries from their original utterance.

A remediation order snapshots the affected inquiry ids at creation, then works
through them in id order. Each chunk commits with its checkpoint, so a rerun or
a resumed run never files a second answer for the same inquiry.
"""

import re

from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain.alias_catalog import read_dictionary
from domain.schedule import eligible_sailings
from domain.text_normalization import normalize
from domain.travel_contracts import InquiryState
from domain.understanding import PARSER_VERSION, finalize, interpret

JOB_KIND = "run_ferry_remediation"
CHUNK_SIZE = 500

# 旧解析漏读的中文分钟写法：点/时 后接 十分、二十五分、五分、零八分 等
AFFECTED_CLOCK = re.compile(r"[点时](?:[零一二两三四五六七八九]?十[零一二两三四五六七八九]?|[零一二两三四五六七八九]{1,2}分)")

REMEDIATION_FIELDS = "id,title,reason,parser_version,state,candidate_ids,processed,created_by,created_at,completed_at"


def affected(utterance: str) -> bool:
    return bool(AFFECTED_CLOCK.search(normalize(utterance)))


def create(conn, title: str, reason: str, actor: int) -> dict:
    rows = conn.execute(
        """SELECT id,utterance FROM ferry_inquiries
           WHERE state <> 'queued' AND utterance ~ '[点时]' ORDER BY id""",
    ).fetchall()
    candidate_ids = [row["id"] for row in rows if affected(row["utterance"])]
    remediation = conn.execute(
        """INSERT INTO ferry_remediations(title,reason,parser_version,candidate_ids,created_by)
           VALUES (%s,%s,%s,%s,%s)
           RETURNING """ + REMEDIATION_FIELDS,
        (title, reason, PARSER_VERSION, Jsonb(candidate_ids), actor),
    ).fetchone()
    job = enqueue(conn, JOB_KIND, {"remediation": remediation["id"]})
    return {**remediation, "total": len(candidate_ids), "job": job}


def _load(conn, remediation_id: int) -> dict:
    remediation = conn.execute(
        "SELECT " + REMEDIATION_FIELDS + " FROM ferry_remediations WHERE id=%s FOR UPDATE",
        (remediation_id,),
    ).fetchone()
    if remediation is None:
        raise DomainError(404, "补救单不存在")
    return remediation


def _recompute(conn, inquiry, dictionary) -> tuple[dict, list[str], str]:
    intent = interpret(inquiry["utterance"], inquiry["service_day"], dictionary)
    intent = finalize(intent, inquiry["explicit_departure"], inquiry["explicit_arrival"])
    codes = [] if intent["clarifications"] else eligible_sailings(conn, intent)
    if intent["clarifications"]:
        state = InquiryState.CLARIFY
    else:
        state = InquiryState.READY if codes else InquiryState.NO_SAILING
    return intent, codes, state.value


def process_chunk(conn, remediation_id: int, chunk_size: int = CHUNK_SIZE) -> dict:
    remediation = _load(conn, remediation_id)
    if remediation["state"] == "done":
        return {"remediation": remediation_id, "state": "done", "processed": remediation["processed"]}
    remaining = remediation["candidate_ids"][remediation["processed"]:]
    chunk = remaining[:chunk_size]
    if not chunk:
        return _finish(conn, remediation)
    if remediation["state"] == "queued":
        conn.execute("UPDATE ferry_remediations SET state='running' WHERE id=%s", (remediation_id,))

    inquiries = conn.execute(
        """SELECT id,utterance,service_day,context_scope,explicit_departure,explicit_arrival,
                  state,interpretation
           FROM ferry_inquiries WHERE id = ANY(%s) ORDER BY id FOR UPDATE""",
        (chunk,),
    ).fetchall()
    replies = {
        row["inquiry_id"]: row
        for row in conn.execute(
            """SELECT DISTINCT ON (inquiry_id) inquiry_id,parser_version,reply,basis,replied_at
               FROM ferry_inquiry_replies WHERE inquiry_id = ANY(%s)
               ORDER BY inquiry_id,id DESC""",
            (chunk,),
        ).fetchall()
    }
    prior_matches: dict[int, list[str]] = {inquiry_id: [] for inquiry_id in chunk}
    for row in conn.execute(
        """SELECT inquiry_id,sailing_code FROM ferry_inquiry_matches
           WHERE inquiry_id = ANY(%s) ORDER BY inquiry_id,rank""",
        (chunk,),
    ).fetchall():
        prior_matches[row["inquiry_id"]].append(row["sailing_code"])

    dictionaries: dict[str | None, dict] = {}
    items, refreshed, matches_rows = [], [], []
    for inquiry in inquiries:
        scope = inquiry["context_scope"]
        if scope not in dictionaries:
            dictionaries[scope] = read_dictionary(conn, scope)
        intent, codes, state = _recompute(conn, inquiry, dictionaries[scope])
        reply = replies.get(inquiry["id"])
        if reply:
            prior_reply = {
                "parser_version": reply["parser_version"],
                "reply": reply["reply"],
                "basis": reply["basis"],
                "replied_at": reply["replied_at"].isoformat(),
            }
            old_answer = (reply["reply"]["state"], reply["reply"]["sailings"])
        else:
            prior_reply = None
            old_answer = (inquiry["state"], prior_matches[inquiry["id"]])
        changed = old_answer != (state, codes)
        if reply:
            action = "callback" if changed else "kept"
        else:
            action = "refresh" if changed else "kept"
        if action == "refresh":
            refreshed.append((state, Jsonb(intent), inquiry["id"]))
            matches_rows.extend((inquiry["id"], code, rank) for rank, code in enumerate(codes, 1))
        items.append((
            remediation_id, inquiry["id"], inquiry["state"], Jsonb(inquiry["interpretation"]),
            Jsonb(prior_matches[inquiry["id"]]),
            reply is not None, Jsonb(prior_reply) if prior_reply else None, action,
            Jsonb({"state": state, "sailings": codes, "interpretation": intent}),
        ))

    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO ferry_remediation_items(remediation_id,inquiry_id,prior_state,
                   prior_interpretation,prior_sailings,had_reply,prior_reply,action,current)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (remediation_id,inquiry_id) DO NOTHING""",
            items,
        )
    if refreshed:
        with conn.cursor() as cur:
            cur.executemany(
                "UPDATE ferry_inquiries SET state=%s,interpretation=%s WHERE id=%s",
                refreshed,
            )
        conn.execute(
            "DELETE FROM ferry_inquiry_matches WHERE inquiry_id = ANY(%s)",
            ([inquiry_id for _, _, inquiry_id in refreshed],),
        )
        if matches_rows:
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO ferry_inquiry_matches(inquiry_id,sailing_code,rank) VALUES (%s,%s,%s)",
                    matches_rows,
                )
    processed = remediation["processed"] + len(chunk)
    if processed >= len(remediation["candidate_ids"]):
        conn.execute(
            "UPDATE ferry_remediations SET state='done',processed=%s,completed_at=now() WHERE id=%s",
            (processed, remediation_id),
        )
        return {"remediation": remediation_id, "state": "done", "processed": processed}
    conn.execute(
        "UPDATE ferry_remediations SET processed=%s WHERE id=%s",
        (processed, remediation_id),
    )
    enqueue(conn, JOB_KIND, {"remediation": remediation_id})
    return {"remediation": remediation_id, "state": "running", "processed": processed}


def _finish(conn, remediation: dict) -> dict:
    conn.execute(
        "UPDATE ferry_remediations SET state='done',completed_at=now() WHERE id=%s",
        (remediation["id"],),
    )
    return {"remediation": remediation["id"], "state": "done", "processed": remediation["processed"]}


def resume(conn, remediation_id: int) -> dict:
    remediation = _load(conn, remediation_id)
    if remediation["state"] == "done":
        return {**remediation, "job": None}
    job = enqueue(conn, JOB_KIND, {"remediation": remediation_id})
    return {**remediation, "job": job}


def detail(conn, remediation_id: int) -> dict:
    remediation = conn.execute(
        "SELECT " + REMEDIATION_FIELDS + " FROM ferry_remediations WHERE id=%s",
        (remediation_id,),
    ).fetchone()
    if remediation is None:
        raise DomainError(404, "补救单不存在")
    items = conn.execute(
        """SELECT i.inquiry_id,i.prior_state,i.prior_sailings,i.had_reply,i.action,
                  i.prior_reply,i.current,i.processed_at,q.utterance
           FROM ferry_remediation_items i JOIN ferry_inquiries q ON q.id=i.inquiry_id
           WHERE i.remediation_id=%s ORDER BY i.inquiry_id LIMIT 500""",
        (remediation_id,),
    ).fetchall()
    return {"remediation": remediation, "total": len(remediation["candidate_ids"]), "items": items}


def callbacks(conn, remediation_id: int) -> list[dict]:
    return conn.execute(
        """SELECT i.inquiry_id,i.prior_reply,i.current,q.utterance,q.service_day
           FROM ferry_remediation_items i JOIN ferry_inquiries q ON q.id=i.inquiry_id
           WHERE i.remediation_id=%s AND i.action='callback' ORDER BY i.inquiry_id""",
        (remediation_id,),
    ).fetchall()
