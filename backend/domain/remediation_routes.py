"""Remediation orders that re-derive affected inquiries before shift handover."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from core.access import allow
from core.db import transaction
from domain import remediation

router = APIRouter(prefix="/remediations", tags=["Remediation"])


class RemediationOrder(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=2, max_length=80)
    reason: str = Field(min_length=2, max_length=200)


@router.post("", status_code=202)
def order_remediation(data: RemediationOrder, user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return remediation.create(conn, data.title, data.reason, user["id"])


@router.get("")
def list_remediations(_user=Depends(allow())):
    with transaction() as conn:
        rows = conn.execute(
            "SELECT " + remediation.REMEDIATION_FIELDS.replace(",candidate_ids", "")
            + " FROM ferry_remediations ORDER BY id DESC LIMIT 50"
        ).fetchall()
    return {"remediations": rows}


@router.get("/{remediation_id}")
def read_remediation(remediation_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return remediation.detail(conn, remediation_id)


@router.get("/{remediation_id}/callbacks")
def read_callbacks(remediation_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return {"callbacks": remediation.callbacks(conn, remediation_id)}


@router.post("/{remediation_id}/resume", status_code=202)
def resume_remediation(remediation_id: int, _user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return remediation.resume(conn, remediation_id)
