"""Read the timetable as an itinerary with departure and arrival dock labels."""

from datetime import date

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel, Field

from core.access import allow
from core.db import transaction
from domain.schedule import apply_capacity_report

router = APIRouter(tags=["Ferry network"])

SAILING_FIELDS = """
    s.code,s.sailing_day,s.departure_minute,s.passenger_space,s.cycle_space,s.car_space,s.state,
    s.departure_dock,s.arrival_dock,departure.label AS departure_label,arrival.label AS arrival_label
"""
SAILING_DOCKS = """
    JOIN ferry_docks departure ON departure.code=s.departure_dock
    JOIN ferry_docks arrival ON arrival.code=s.arrival_dock
"""


@router.get("/docks")
def docks(_user=Depends(allow())):
    with transaction() as conn:
        rows = conn.execute("SELECT code,label,municipality FROM ferry_docks ORDER BY code").fetchall()
    return {"docks": rows}


@router.get("/sailings")
def sailings(day: date, _user=Depends(allow())):
    with transaction() as conn:
        rows = conn.execute(
            f"""SELECT {SAILING_FIELDS} FROM ferry_sailings s {SAILING_DOCKS}
                WHERE s.sailing_day=%s ORDER BY s.departure_minute,s.code LIMIT 100""",
            (day,),
        ).fetchall()
    return {"day": day, "sailings": rows}


class CapacityReport(BaseModel):
    passenger_space: int = Field(ge=0, le=30000)
    cycle_space: int = Field(ge=0, le=30000)
    car_space: int = Field(ge=0, le=30000)
    recorded_at: AwareDatetime


@router.post("/sailings/{code}/capacity")
def report_capacity(code: str, data: CapacityReport, _user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        spaces = {
            "passenger_space": data.passenger_space,
            "cycle_space": data.cycle_space,
            "car_space": data.car_space,
        }
        return apply_capacity_report(conn, code, spaces, data.recorded_at)


@router.get("/sailings/{code}/capacity-history")
def capacity_history(code: str, _user=Depends(allow())):
    with transaction() as conn:
        rows = conn.execute(
            """SELECT id,sailing_code,passenger_space,cycle_space,car_space,
                      recorded_at,applied,received_at
               FROM ferry_capacity_reports WHERE sailing_code=%s ORDER BY id""",
            (code,),
        ).fetchall()
    return {"reports": rows}
