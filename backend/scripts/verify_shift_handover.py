"""End-to-end check of the shift-handover remediation flow.

Rebuilds the morning incident: 300 registered inquiries written with the legacy
(no Chinese-minute) interpretation, some already reported to passengers. Then
runs the remediation order and asserts the handover contract:

- synonymous clock forms read the same bookable sailing
- reported answers and their basis stay archived untouched
- unreported inquiries now show the current correct sailings
- a callback list is produced for passengers who need a corrective call
- 300 inquiries re-read within 2 seconds
- reruns and chunked resumes never file duplicate answers
- late stale capacity records never overwrite an effective correction

Run with the project environment, e.g.:
    docker compose exec backend python -m scripts.verify_shift_handover
"""

import json
import sys
import time

from psycopg.types.json import Jsonb

from core.db import transaction
from domain import remediation
from domain.inquiries import inquiry_detail
from domain.replies import list_replies
from domain.schedule import apply_capacity_report
from domain.seed import seed
from domain.understanding import interpret, finalize
from domain.alias_catalog import read_dictionary
from domain.schedule import eligible_sailings
from datetime import date, datetime, timezone, timedelta

LEGACY_WINDOW = {"day": "2026-12-04", "start_minute": 480, "end_minute": 481}


def legacy_intent():
    return {
        **LEGACY_WINDOW,
        "vehicle": "walk",
        "input_issues": [],
        "docks": {
            "departure": {"candidates": ["SOUTH"], "selected": "SOUTH"},
            "arrival": {"candidates": ["STONE_E"], "selected": "STONE_E"},
        },
        "clarifications": [],
    }


def reset(conn):
    for table in (
        "ferry_remediation_items", "ferry_remediations", "ferry_inquiry_replies",
        "ferry_inquiry_matches", "ferry_inquiries", "ferry_capacity_reports", "jobs",
    ):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("UPDATE ferry_sailings SET capacity_recorded_at=NULL")
    seed(conn)


def fixtures(conn, count=300):
    operator = conn.execute("SELECT id FROM users WHERE username='operator'").fetchone()
    forms = ["八点十分", "8点十分", "八点十分整", "八点一十分"]
    replied = callback_expected = 0
    for i in range(count):
        if i % 17 == 16:
            utterance = f"明天晚上八点十分从南湾渡口去石港东码头，第{i}位旅客"  # 20:10 仍无船
            legacy = {**legacy_intent(), "start_minute": 1200, "end_minute": 1201}
            corrected_changes = False
        elif i % 23 == 22:
            utterance = f"明天八点六十五分从南湾渡口去石港东码头，第{i}位旅客"  # 修复后需澄清
            legacy = legacy_intent()
            corrected_changes = True
        else:
            utterance = f"明天{forms[i % len(forms)]}从南湾渡口去石港东码头，第{i}位旅客"
            legacy = legacy_intent()
            corrected_changes = True
        row = conn.execute(
            """INSERT INTO ferry_inquiries(utterance,service_day,requested_by,state,interpretation)
               VALUES (%s,%s,%s,'no_sailing',%s) RETURNING id""",
            (utterance, date(2026, 12, 3), operator["id"], Jsonb(legacy)),
        ).fetchone()
        if i % 5 == 4:  # 五分之一已电话报告旅客“没船”
            replied += 1
            callback_expected += 1 if corrected_changes else 0
            conn.execute(
                """INSERT INTO ferry_inquiry_replies(inquiry_id,parser_version,reply,basis,replied_by)
                   VALUES (%s,'legacy',%s,%s,%s)""",
                (
                    row["id"],
                    Jsonb({"state": "no_sailing", "sailings": [], "note": "已电话告知旅客没船"}),
                    Jsonb({"interpretation": legacy, "matches": [], "parser": "legacy"}),
                    operator["id"],
                ),
            )
    return replied, callback_expected


def run_all(conn, remediation_id, chunk_size):
    while True:
        result = remediation.process_chunk(conn, remediation_id, chunk_size)
        if result["state"] == "done":
            return result


def main():
    with transaction() as conn:
        reset(conn)
        replied, callback_expected = fixtures(conn)
    print(f"fixtures: 300 legacy inquiries, {replied} already reported to passengers")

    with transaction() as conn:
        operator = conn.execute("SELECT id FROM users WHERE username='operator'").fetchone()
        order = remediation.create(conn, "早班中文钟点误读补救", "八点十分被读成八点整", operator["id"])
    assert order["total"] == 300, order["total"]

    started = time.perf_counter()
    with transaction() as conn:
        result = run_all(conn, order["id"], 500)
    elapsed = time.perf_counter() - started
    assert result["processed"] == 300, result
    print(f"remediation processed 300 inquiries in {elapsed:.3f}s")
    assert elapsed < 2.0, "三百条问句的回读结果超过 2 秒"

    with transaction() as conn:
        items = conn.execute(
            "SELECT action,count(*) AS n FROM ferry_remediation_items WHERE remediation_id=%s GROUP BY action",
            (order["id"],),
        ).fetchall()
        counts = {row["action"]: row["n"] for row in items}
        assert counts.get("callback") == callback_expected, counts
        assert counts.get("refresh", 0) + counts.get("kept", 0) == 300 - callback_expected, counts

        # 未报旅客的问句：显示现行正确班次
        sample = conn.execute(
            """SELECT i.id FROM ferry_remediation_items r
               JOIN ferry_inquiries i ON i.id=r.inquiry_id
               WHERE r.remediation_id=%s AND r.action='refresh'
                 AND i.utterance LIKE %s LIMIT 1""",
            (order["id"], "%八点十分%"),
        ).fetchone()
        detail = inquiry_detail(conn, sample["id"])
        assert detail["inquiry"]["state"] == "ready", detail["inquiry"]["state"]
        assert [m["code"] for m in detail["matches"]] == ["SW-E-081"], detail["matches"]
        assert detail["inquiry"]["interpretation"]["start_minute"] == 490

        # 已报旅客的问句：问句保持原样，旧答复与依据照留
        reported = conn.execute(
            """SELECT r.inquiry_id,i.state,i.interpretation FROM ferry_remediation_items r
               JOIN ferry_inquiries i ON i.id=r.inquiry_id
               WHERE r.remediation_id=%s AND r.action='callback' LIMIT 1""",
            (order["id"],),
        ).fetchone()
        assert reported["state"] == "no_sailing"
        assert reported["interpretation"]["start_minute"] == 480
        archived = list_replies(conn, reported["inquiry_id"])
        assert len(archived) == 1 and archived[0]["reply"]["state"] == "no_sailing"
        assert archived[0]["basis"]["interpretation"]["start_minute"] == 480

        # 要回电的处理：旧答复没船，现行正确班次是 SW-E-081
        calls = remediation.callbacks(conn, order["id"])
        assert len(calls) == callback_expected
        first = calls[0]
        assert first["prior_reply"]["reply"]["state"] == "no_sailing"
        assert first["current"]["sailings"] == ["SW-E-081"]

        # 回读 300 条结果的接口耗时
        started = time.perf_counter()
        readback = remediation.detail(conn, order["id"])
        read_elapsed = time.perf_counter() - started
        assert len(readback["items"]) == 300
        print(f"readback of 300 items in {read_elapsed:.3f}s")
        assert read_elapsed < 2.0

        # 重跑与断点接续：不重复留答复
        again = remediation.resume(conn, order["id"])
        assert again["job"] is None  # 已完成，幂等空转
    with transaction() as conn:
        rerun = remediation.process_chunk(conn, order["id"], 500)
        assert rerun["state"] == "done"
        n_items = conn.execute(
            "SELECT count(*) AS n FROM ferry_remediation_items WHERE remediation_id=%s",
            (order["id"],),
        ).fetchone()["n"]
        n_replies = conn.execute("SELECT count(*) AS n FROM ferry_inquiry_replies").fetchone()["n"]
        assert n_items == 300 and n_replies == replied, (n_items, n_replies)

    # 断点接续：小批次重放同一批数据，结果一致且不重复
    with transaction() as conn:
        reset(conn)
        fixtures(conn)
        operator = conn.execute("SELECT id FROM users WHERE username='operator'").fetchone()
        order2 = remediation.create(conn, "断点接续演练", "验证小批次续跑", operator["id"])
    with transaction() as conn:
        run_all(conn, order2["id"], 40)
        n_items = conn.execute(
            "SELECT count(*) AS n FROM ferry_remediation_items WHERE remediation_id=%s",
            (order2["id"],),
        ).fetchone()["n"]
        assert n_items == 300, n_items
        detail2 = remediation.detail(conn, order2["id"])
        actions = {item["action"] for item in detail2["items"]}
        assert actions <= {"callback", "refresh", "kept"}

    # 晚到的旧余位记录不能改写已生效的更正
    with transaction() as conn:
        now = datetime(2026, 12, 9, 8, 30, tzinfo=timezone.utc)
        newer = apply_capacity_report(
            conn, "SW-E-081",
            {"passenger_space": 9, "cycle_space": 2, "car_space": 0},
            now,
        )
        assert newer["applied"] is True
        stale = apply_capacity_report(
            conn, "SW-E-081",
            {"passenger_space": 24, "cycle_space": 5, "car_space": 0},
            now - timedelta(minutes=40),
        )
        assert stale["applied"] is False
        row = conn.execute(
            "SELECT passenger_space,cycle_space FROM ferry_sailings WHERE code='SW-E-081'"
        ).fetchone()
        assert (row["passenger_space"], row["cycle_space"]) == (9, 2), row
        reports = conn.execute(
            "SELECT applied FROM ferry_capacity_reports WHERE sailing_code='SW-E-081' ORDER BY id"
        ).fetchall()
        assert [r["applied"] for r in reports] == [True, False]  # 旧记录只留档

    # 同义时刻写法读到同一班可乘船
    with transaction() as conn:
        dictionary = read_dictionary(conn, None)
        readings = {}
        for text in ("明天八点十分从南湾渡口去石港东码头", "明天8:10从南湾渡口去石港东码头"):
            intent = finalize(interpret(text, date(2026, 12, 3), dictionary), None, None)
            readings[text] = eligible_sailings(conn, intent)
        chinese, digital = readings.values()
        assert chinese == digital == ["SW-E-081"], readings

    print("PASS: shift-handover remediation contract holds")


if __name__ == "__main__":
    sys.exit(main())
