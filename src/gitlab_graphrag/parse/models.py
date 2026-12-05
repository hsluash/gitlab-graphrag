"""Parsed representation of a repository. This is what the graph loader consumes."""

from __future__ import annotations

from pydantic import BaseModel, Field


class Symbol(BaseModel):
    name: str
    qualname: str
    kind: str  # function | method | class
    start_line: int
    end_line: int
    signature: str = ""
    docstring: str | None = None


class ImportRef(BaseModel):
    module: str  # dotted name; empty for `from . import x`
    names: list[str] = Field(default_factory=list)
    level: int = 0  # number of leading dots for relative imports
    line: int = 0
    resolved_paths: list[str] = Field(default_factory=list)  # files inside this repo


class Chunk(BaseModel):
    """The unit of retrieval: a span of one file with a stable id and a citation URL."""

    id: str
    project: str
    commit_sha: str
    path: str
    kind: str  # function | method | class | module | ci_job | section | window
    name: str
    start_line: int
    end_line: int
    text: str
    language: str
    url: str
    symbol: str | None = None  # qualname of the Symbol this chunk covers
    job: str | None = None  # CI job name


class CiJob(BaseModel):
    name: str
    hidden: bool = False  # `.name` jobs are templates that others `extends`
    stage: str | None = None  # effective stage, following `extends` and GitLab's default
    image: str | None = None
    script: list[str] = Field(default_factory=list)
    needs: list[str] = Field(default_factory=list)
    extends: list[str] = Field(default_factory=list)
    trigger_include: list[str] = Field(default_factory=list)  # child pipeline files
    triggers: bool = False
    rules_count: int = 0
    environment: str | None = None
    tags: list[str] = Field(default_factory=list)
    start_line: int = 0
    end_line: int = 0


class CiInclude(BaseModel):
    kind: str  # local | project | remote | template | component
    target: str
    project: str | None = None
    ref: str | None = None
    resolved_path: str | None = None  # set when the target is a file in this repo

    @property
    def resolved(self) -> bool:
        return self.resolved_path is not None


class CiConfig(BaseModel):
    stages: list[str] = Field(default_factory=list)
    jobs: list[CiJob] = Field(default_factory=list)
    includes: list[CiInclude] = Field(default_factory=list)


class ParsedFile(BaseModel):
    path: str
    language: str
    blob_id: str
    url: str
    size: int
    line_count: int
    symbols: list[Symbol] = Field(default_factory=list)
    imports: list[ImportRef] = Field(default_factory=list)
    ci: CiConfig | None = None
    chunks: list[Chunk] = Field(default_factory=list)
    parse_error: str | None = None


class ParsedProject(BaseModel):
    project: str
    commit_sha: str
    web_url: str
    default_branch: str | None = None
    files: list[ParsedFile] = Field(default_factory=list)
