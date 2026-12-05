"""Plain data models shared by the ingestion code."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, field_validator


class ProjectInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    path_with_namespace: str
    web_url: str
    default_branch: str | None = None
    # Anything we cannot positively identify as public is treated as private.
    visibility: str = "private"

    @field_validator("id", mode="before")
    @classmethod
    def _id_to_str(cls, value: object) -> str:
        return str(value)

    @property
    def is_public(self) -> bool:
        return self.visibility == "public"


class TreeEntry(BaseModel):
    path: str
    blob_id: str


class FileContent(BaseModel):
    path: str
    blob_id: str
    size: int
    content: str


class SourceFile(BaseModel):
    """One line of the snapshot: a file at a pinned commit, ready for parsing."""

    type: str = "file"
    project: str
    commit_sha: str
    path: str
    blob_id: str
    size: int
    language: str
    url: str
    content: str
