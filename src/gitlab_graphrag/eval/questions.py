"""The labelled question set. Each question lists the places a correct answer must come from."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator


class Expect(BaseModel):
    path: str  # substring of the file path
    project: str | None = None  # substring of the project path

    def matches(self, haystack: str) -> bool:
        return self.path in haystack and (self.project is None or self.project in haystack)


class Question(BaseModel):
    id: str
    question: str
    type: Literal["lookup", "code", "ci", "structural"]
    expect: list[Expect] = Field(min_length=1)  # any one of these counts as a hit

    def hit(self, project: str | None, path: str | None, url: str | None = None) -> bool:
        haystack = f"{project}/{path}" if path else (url or "")
        return any(e.matches(haystack) for e in self.expect)


class QuestionSet(BaseModel):
    questions: list[Question]

    @model_validator(mode="after")
    def unique_ids(self) -> QuestionSet:
        ids = [q.id for q in self.questions]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate question ids: {sorted(dupes)}")
        return self


def load_questions(path: Path) -> list[Question]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return QuestionSet(questions=data["questions"]).questions
