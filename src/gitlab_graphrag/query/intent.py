"""Interpret a natural-language question as a typed intent.

The LLM only fills a fixed schema. It never writes Cypher here: the intent is validated and
grounded against the graph's real values, and a separate compiler turns it into
parameterised Cypher. If the model is unavailable or returns junk, the pipeline degrades to a
plain search on the question instead of failing.
"""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from gitlab_graphrag.llm import LLM, LLMError, parse_json_object
from gitlab_graphrag.query.catalog import Catalog

log = logging.getLogger(__name__)

# Relationships traversal may follow. Anything else the model proposes is dropped.
EXPANDABLE = (
    "IMPORTS",
    "IMPORTS_EXTERNAL",
    "EXTENDS",
    "NEEDS",
    "INCLUDES",
    "INCLUDES_EXTERNAL",
    "TRIGGERS",
    "IN_STAGE",
    "DEFINES",
    "HAS_JOB",
)
DEFAULT_EXPAND = ("IMPORTS", "EXTENDS", "NEEDS", "INCLUDES", "TRIGGERS", "IN_STAGE")

# Properties a post-filter may test, per node label. Nodes whose label lacks the property
# are not judged by that filter.
FILTERABLE: dict[str, tuple[str, ...]] = {
    "Job": ("name", "stage", "image", "hidden", "triggers", "environment", "tags"),
    "Symbol": ("name", "kind", "qualname"),
    "File": ("path", "language", "is_ci"),
    "Chunk": ("kind", "language", "path"),
    "Package": ("name", "stdlib"),
}
ALL_FILTER_PROPS = sorted({p for props in FILTERABLE.values() for p in props})

Op = Literal["eq", "contains", "not_eq"]


class PropertyFilter(BaseModel):
    property: str
    op: Op = "eq"
    value: str | bool


class Intent(BaseModel):
    search_query: str  # what to look for, rewritten for keyword and semantic search
    # "structural" questions ask about the graph's shape (counts, lists of jobs that extend
    # something, files that import X) and also get a guarded graph query; the rest are lookups.
    question_type: Literal["lookup", "structural"] = "lookup"
    projects: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    path_contains: list[str] = Field(default_factory=list)
    chunk_kinds: list[str] = Field(default_factory=list)
    symbol_names: list[str] = Field(default_factory=list)
    job_names: list[str] = Field(default_factory=list)
    stages: list[str] = Field(default_factory=list)
    ci_only: bool | None = None
    expand: list[str] = Field(default_factory=lambda: list(DEFAULT_EXPAND))
    post_filters: list[PropertyFilter] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)  # grounding decisions, for --explain

    @property
    def has_scope(self) -> bool:
        return bool(
            self.projects
            or self.languages
            or self.path_contains
            or self.chunk_kinds
            or self.symbol_names
            or self.job_names
            or self.stages
            or self.ci_only is not None
        )


SYSTEM_PROMPT = """You turn a developer's question about a set of GitLab repositories into a \
JSON query intent. Reply with one JSON object only, no prose.

The knowledge graph holds repositories, files, Python symbols, text chunks, and GitLab CI \
jobs, stages and includes.

Fields (omit or leave empty anything the question does not state; never guess):
- search_query: the topic to search for, 3-12 words, keywords plus the question's meaning.
- question_type: "structural" if the question asks to list, count or relate items by graph \
structure (which jobs extend X, how many files import Y, what stages exist); otherwise "lookup".
- projects: project paths from KNOWN PROJECTS the question is restricted to.
- languages: from KNOWN LANGUAGES, only if the question says the files or code to search are \
in that language ("in the Python files", "the YAML"). A technology word that merely describes \
the topic ("Python runtime version", "the Python template") is not a language filter.
- path_contains: file path fragments the question names (e.g. "tests", "Dockerfile").
- chunk_kinds: from KNOWN CHUNK KINDS, only if the question asks for that kind of thing \
("ci_job" for CI jobs, "function"/"class"/"method" for code).
- symbol_names: exact function/class/method names the question names.
- job_names: exact CI job names the question names.
- stages: CI stages named in the question, from KNOWN STAGES.
- ci_only: true only if the question itself says it is about CI/CD (pipeline, job, stage, \
.gitlab-ci); false only if it says it is about source code; otherwise omit. A topic such as \
"pages", "registries" or "variables" does not imply either.
- expand: relationships to follow from each hit, chosen from {expandable}. Use EXTENDS/NEEDS \
for job dependencies, IMPORTS for code dependencies, INCLUDES/TRIGGERS for pipeline structure. \
Leave empty to use the default.
- post_filters: property conditions on result nodes, each {{"property", "op", "value"}} with op \
in eq|contains|not_eq and property in {props}. Use for statements like "jobs in the test stage" \
or "using a python image".

KNOWN PROJECTS: {projects}
KNOWN LANGUAGES: {languages}
KNOWN CHUNK KINDS: {kinds}
KNOWN STAGES: {stages}
"""


def build_system_prompt(catalog: Catalog) -> str:
    return SYSTEM_PROMPT.format(
        expandable=", ".join(EXPANDABLE),
        props=", ".join(ALL_FILTER_PROPS),
        projects=", ".join(catalog.projects) or "(none)",
        languages=", ".join(catalog.languages) or "(none)",
        kinds=", ".join(catalog.chunk_kinds) or "(none)",
        stages=", ".join(catalog.stages) or "(none)",
    )


def fallback_intent(question: str, reason: str) -> Intent:
    return Intent(
        search_query=question, notes=[f"intent parser unavailable ({reason}); plain search"]
    )


def parse_intent(question: str, llm: LLM, catalog: Catalog) -> Intent:
    try:
        raw = parse_json_object(
            llm.complete(build_system_prompt(catalog), question, json_mode=True)
        )
        intent = Intent.model_validate(_coerce(raw, question))
    except (LLMError, ValidationError) as exc:
        log.warning("intent parsing failed: %s", exc)
        return fallback_intent(question, type(exc).__name__)
    return keep_named(ground_intent(intent, catalog), question)


def keep_named(intent: Intent, question: str) -> Intent:
    """Keep symbol, job and stage names only if the question actually contains them.

    These names become hard filters, so a name the model guessed ("the deploy job" when no
    such name was written) must not exclude results. A name the user wrote stays hard: if it
    matches nothing, the pipeline says so instead of searching elsewhere.
    """
    text = question.lower()
    notes = list(intent.notes)

    def written(values: list[str], what: str) -> list[str]:
        kept = []
        for value in values:
            if value.strip() and value.strip().lower() in text:
                kept.append(value)
            else:
                notes.append(f"{what} '{value}' is not in the question; not used as a filter")
        return kept

    return intent.model_copy(
        update={
            "symbol_names": written(intent.symbol_names, "symbol name"),
            "job_names": written(intent.job_names, "job name"),
            "stages": written(intent.stages, "stage"),
            "notes": notes,
        }
    )


def _coerce(raw: dict, question: str) -> dict:
    """Models often return null for empty fields or a string for a list; normalise both."""
    out: dict = {"search_query": str(raw.get("search_query") or question)}
    for name in (
        "projects",
        "languages",
        "path_contains",
        "chunk_kinds",
        "symbol_names",
        "job_names",
        "stages",
        "expand",
    ):
        value = raw.get(name)
        if isinstance(value, str):
            value = [value]
        if isinstance(value, list):
            out[name] = [str(v) for v in value if v not in (None, "")]
    if raw.get("question_type") in ("lookup", "structural"):
        out["question_type"] = raw["question_type"]
    if isinstance(raw.get("ci_only"), bool):
        out["ci_only"] = raw["ci_only"]
    filters = raw.get("post_filters")
    if isinstance(filters, list):
        out["post_filters"] = [f for f in filters if isinstance(f, dict)]
    if not out.get("expand"):
        out.pop("expand", None)
    return out


def ground_intent(intent: Intent, catalog: Catalog) -> Intent:
    """Replace or drop values that do not exist in the graph, and say what was done."""
    notes = list(intent.notes)

    projects: list[str] = []
    for value in intent.projects:
        match = catalog.match_project(value)
        if match:
            projects.append(match)
            if match != value:
                notes.append(f"project '{value}' -> '{match}'")
        else:
            notes.append(f"dropped unknown project '{value}'")

    def keep(values: list[str], allowed: list[str], what: str) -> list[str]:
        kept = []
        for v in values:
            match = catalog.match_value(v, allowed)
            if match:
                kept.append(match)
            else:
                notes.append(f"dropped unknown {what} '{v}'")
        return kept

    expand = [r.upper() for r in intent.expand if r.upper() in EXPANDABLE]
    if len(expand) != len(intent.expand):
        notes.append("dropped non-whitelisted relationships from expand")

    filters: list[PropertyFilter] = []
    for f in intent.post_filters:
        if f.property in ALL_FILTER_PROPS:
            filters.append(f)
        else:
            notes.append(f"dropped post-filter on unknown property '{f.property}'")

    return intent.model_copy(
        update={
            "projects": list(dict.fromkeys(projects)),
            "languages": keep(intent.languages, catalog.languages, "language"),
            "chunk_kinds": keep(intent.chunk_kinds, catalog.chunk_kinds, "chunk kind"),
            "stages": keep(intent.stages, catalog.stages, "stage"),
            "expand": list(dict.fromkeys(expand)) or list(DEFAULT_EXPAND),
            "post_filters": filters,
            "notes": notes,
        }
    )
