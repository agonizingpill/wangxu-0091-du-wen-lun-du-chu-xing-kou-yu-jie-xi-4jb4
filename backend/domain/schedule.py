"""Enforce route, service-day, departure time and vehicle capacity together."""

from datetime import date, datetime

from core.errors import DomainError


def eligible_sailings(conn, intent: dict) -> list[str]:
    origin, destination = (intent["docks"][role]["selected"] for role in ("departure", "arrival"))
    rows = conn.execute(
        """SELECT code FROM ferry_sailings WHERE sailing_day=%s AND departure_dock=%s
           AND arrival_dock=%s AND departure_minute >= %s AND departure_minute < %s
           AND state='scheduled' AND passenger_space > 0
           AND (%s <> 'bicycle' OR cycle_space > 0) AND (%s <> 'car' OR car_space > 0)
           ORDER BY departure_minute,code LIMIT 12""",
        (
            date.fromisoformat(intent["day"]), origin, destination,
            intent["start_minute"], intent["end_minute"], intent["vehicle"], intent["vehicle"],
        ),
    )
    return [row["code"] for row in rows]


def apply_capacity_report(conn, code: str, spaces: dict, recorded_at: datetime) -> dict:
    sailing = conn.execute(
        """SELECT code,passenger_space,cycle_space,car_space,capacity_recorded_at
           FROM ferry_sailings WHERE code=%s FOR UPDATE""",
        (code,),
    ).fetchone()
    if sailing is None:
        raise DomainError(404, "班次不存在")
    current = sailing["capacity_recorded_at"]
    applied = current is None or recorded_at > current
    if applied:
        conn.execute(
            """UPDATE ferry_sailings
               SET passenger_space=%s,cycle_space=%s,car_space=%s,capacity_recorded_at=%s
               WHERE code=%s""",
            (spaces["passenger_space"], spaces["cycle_space"], spaces["car_space"],
             recorded_at, code),
        )
    report = conn.execute(
        """INSERT INTO ferry_capacity_reports(sailing_code,passenger_space,cycle_space,car_space,
                                              recorded_at,applied)
           VALUES (%s,%s,%s,%s,%s,%s)
           RETURNING id,sailing_code,recorded_at,applied,received_at""",
        (code, spaces["passenger_space"], spaces["cycle_space"], spaces["car_space"],
         recorded_at, applied),
    ).fetchone()
    return {
        **report,
        "effective": applied,
        "superseded_by": None if applied else current,
        "spaces": {
            "passenger_space": spaces["passenger_space"] if applied else sailing["passenger_space"],
            "cycle_space": spaces["cycle_space"] if applied else sailing["cycle_space"],
            "car_space": spaces["car_space"] if applied else sailing["car_space"],
        },
    }
