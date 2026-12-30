from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

JobStatus = Literal["new", "saved", "applied", "interview", "closed", "dismissed"]


class JobBase(BaseModel):
    title: str
    url: str
    description: str | None = None
    location: str | None = None
    modality: str | None = None
    seniority: str | None = None
    technologies: list[str] | None = None


class JobCreate(JobBase):
    fingerprint: str
    company_id: int | None = None
    source_id: int | None = None
    raw_payload: dict | None = None


class JobResponse(JobBase):
    id: int
    fingerprint: str
    company_id: int | None
    source_id: int | None
    company_name: str | None = None
    source_name: str | None = None
    final_score: int | None = None
    classification: str | None = None
    status: JobStatus = "new"
    status_changed_at: datetime | None = None
    applied_at: datetime | None = None
    interview_at: datetime | None = None
    notes: str | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class JobUpdate(BaseModel):
    """Só os campos enviados mudam."""

    status: JobStatus | None = None
    notes: str | None = Field(default=None, max_length=5000)


class JobListResponse(BaseModel):
    items: list[JobResponse]
    total: int = Field(description="Total de vagas retornadas")
