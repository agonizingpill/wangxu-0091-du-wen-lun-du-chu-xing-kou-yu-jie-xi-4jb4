"""Enqueue spoken travel searches and preserve read-only trip history."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from core.access import allow
from core.db import transaction
from domain.inquiries import create, inquiry_detail, resolve
from domain.replies import list_replies, record_reply
from domain.travel_contracts import DockChoice, InquiryState, TripQuestion

router = APIRouter(prefix="/inquiries", tags=["Travel inquiries"])


@router.get("")
def list_inquiries(state: InquiryState | None = None, _user=Depends(allow())):
    with transaction() as conn:
        rows = conn.execute(
            """SELECT id,previous_id,utterance,state,service_day FROM ferry_inquiries
               WHERE (%s::text IS NULL OR state=%s) ORDER BY id DESC LIMIT 50""",
            (state.value if state else None, state.value if state else None),
        ).fetchall()
    return {"inquiries": rows}


@router.get("/{inquiry_id}")
def read_inquiry(inquiry_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return inquiry_detail(conn, inquiry_id)


@router.post("", status_code=202)
def submit_question(data: TripQuestion, user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return create(
            conn, utterance=data.utterance, service_day=data.service_day,
            context_scope=data.context_scope, actor=user["id"],
        )


@router.post("/{inquiry_id}/resolve", status_code=202)
def select_dock(inquiry_id: int, data: DockChoice, user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return resolve(conn, inquiry_id, data.departure, data.arrival, user["id"])


class ReplyNote(BaseModel):
    note: str | None = Field(default=None, max_length=200)


@router.post("/{inquiry_id}/replies", status_code=201)
def report_reply(inquiry_id: int, data: ReplyNote, user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return record_reply(conn, inquiry_id, data.note, user["id"])


@router.get("/{inquiry_id}/replies")
def read_replies(inquiry_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return {"replies": list_replies(conn, inquiry_id)}
