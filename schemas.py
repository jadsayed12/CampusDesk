from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class DocumentMetadata(BaseModel):
    title: str = Field(max_length=120)
    department: Literal["engineering", "medicine"] | None = None
    course_departments: list[Literal["engineering", "medicine"]] = Field(default_factory=list)


class Login(BaseModel):
    username: str = Field(max_length=30)
    password: str = Field(max_length=100)


class Question(BaseModel):
    question: str = Field(max_length=500)
    document_id: UUID | None = None


class CitedAnswer(BaseModel):
    answer: str
    source_ids: list[int]


class SearchPlan(BaseModel):
    topics: list[str] = Field(min_length=1, max_length=4)
