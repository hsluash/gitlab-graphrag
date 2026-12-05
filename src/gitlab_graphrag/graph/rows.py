"""Turn a ParsedProject into node and relationship rows (pure functions, no database).

Keeping this separate from the Neo4j loader means the whole graph model can be unit tested
without a database, and the loader stays a thin, generic writer.

Every node carries `key` (unique per label), and, apart from Package, `project`, `path` and
`commit_sha` where meaningful, plus a `url` permalink so any hit can be cited without a lookup.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field

from gitlab_graphrag.ingest.urls import blob_url
from gitlab_graphrag.parse.models import ParsedFile, ParsedProject

# Load order matters: relationships are written after all nodes exist.
NODE_LABELS = ("Repo", "File", "Symbol", "Chunk", "Job", "Stage", "Package", "ExternalRef")
# Labels that belong to exactly one project and are removed when that project is reloaded.
PROJECT_LABELS = tuple(label for label in NODE_LABELS if label != "Package")

MAX_SEARCH_TEXT = 8000
MAX_IDENT_TOKENS = 300


@dataclass(frozen=True)
class RelSpec:
    type: str
    src: str
    dst: str


CONTAINS = RelSpec("CONTAINS", "Repo", "File")
DEFINES = RelSpec("DEFINES", "File", "Symbol")
IMPORTS = RelSpec("IMPORTS", "File", "File")
IMPORTS_EXTERNAL = RelSpec("IMPORTS_EXTERNAL", "File", "Package")
FILE_HAS_CHUNK = RelSpec("HAS_CHUNK", "File", "Chunk")
SYMBOL_HAS_CHUNK = RelSpec("HAS_CHUNK", "Symbol", "Chunk")
JOB_HAS_CHUNK = RelSpec("HAS_CHUNK", "Job", "Chunk")
HAS_JOB = RelSpec("HAS_JOB", "File", "Job")
IN_STAGE = RelSpec("IN_STAGE", "Job", "Stage")
NEEDS = RelSpec("NEEDS", "Job", "Job")
EXTENDS = RelSpec("EXTENDS", "Job", "Job")
TRIGGERS = RelSpec("TRIGGERS", "Job", "File")
INCLUDES = RelSpec("INCLUDES", "File", "File")
INCLUDES_EXTERNAL = RelSpec("INCLUDES_EXTERNAL", "File", "ExternalRef")

ALL_RELS = (
    CONTAINS,
    DEFINES,
    IMPORTS,
    IMPORTS_EXTERNAL,
    FILE_HAS_CHUNK,
    SYMBOL_HAS_CHUNK,
    JOB_HAS_CHUNK,
    HAS_JOB,
    IN_STAGE,
    NEEDS,
    EXTENDS,
    TRIGGERS,
    INCLUDES,
    INCLUDES_EXTERNAL,
)


@dataclass
class GraphRows:
    nodes: dict[str, dict[str, dict]] = field(default_factory=dict)
    rels: dict[RelSpec, dict[tuple[str, str], dict]] = field(default_factory=dict)

    def add_node(self, label: str, key: str, **props: object) -> None:
        self.nodes.setdefault(label, {})[key] = {"key": key, **props}

    def add_rel(self, spec: RelSpec, src: str, dst: str, **props: object) -> None:
        self.rels.setdefault(spec, {})[(src, dst)] = props

    def node_rows(self, label: str) -> list[dict]:
        return [{"key": key, "props": props} for key, props in self.nodes.get(label, {}).items()]

    def rel_rows(self, spec: RelSpec) -> list[dict]:
        return [
            {"from": a, "to": b, "props": props}
            for (a, b), props in self.rels.get(spec, {}).items()
        ]

    def counts(self) -> dict[str, int]:
        out = {label: len(rows) for label, rows in self.nodes.items()}
        for spec, rows in self.rels.items():
            out[spec.type] = out.get(spec.type, 0) + len(rows)
        return out


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def split_identifiers(text: str, limit: int = MAX_IDENT_TOKENS) -> str:
    """Sub-words of snake_case and camelCase identifiers, so BM25 can match `parse_config`
    for the query "parse config". The standard analyzer keeps `parse_config` as one token."""
    seen: dict[str, None] = {}
    for match in _IDENT.finditer(text):
        word = match.group()
        for piece in word.split("_"):
            for part in _CAMEL.findall(piece):
                low = part.lower()
                if len(low) > 1 and low != word.lower():
                    seen.setdefault(low)
        if len(seen) >= limit:
            break
    return " ".join(seen)


def search_text(path: str, name: str, kind: str, text: str) -> str:
    """The text the fulltext index sees: location words, identifier parts, then the code."""
    path_words = re.sub(r"[^A-Za-z0-9]+", " ", path)
    head = f"{path} {path_words} {name} {kind} {split_identifiers(name + ' ' + text)}"
    return f"{head}\n{text}"[:MAX_SEARCH_TEXT]


def _top_level(module: str) -> str:
    return module.split(".", 1)[0]


def build_rows(project: ParsedProject) -> GraphRows:
    rows = GraphRows()
    name, sha, web = project.project, project.commit_sha, project.web_url
    repo_key = name
    rows.add_node(
        "Repo",
        repo_key,
        project=name,
        name=name,
        web_url=web,
        url=web,
        commit_sha=sha,
        default_branch=project.default_branch,
    )

    known = {f.path for f in project.files}
    file_key = {f.path: f"{name}|{f.path}" for f in project.files}
    jobs_by_file: dict[str, dict[str, str]] = {}
    jobs_by_name: dict[str, str] = {}
    for f in project.files:
        if f.ci:
            for job in f.ci.jobs:
                key = f"{name}|{f.path}|{job.name}"
                jobs_by_file.setdefault(f.path, {})[job.name] = key
                jobs_by_name.setdefault(job.name, key)

    def resolve_job(job_name: str, from_path: str) -> str | None:
        return jobs_by_file.get(from_path, {}).get(job_name) or jobs_by_name.get(job_name)

    for f in project.files:
        _add_file(rows, project, f, repo_key, file_key, known)
        if f.ci:
            _add_ci(rows, project, f, file_key, resolve_job)
    return rows


def _add_file(
    rows: GraphRows,
    project: ParsedProject,
    f: ParsedFile,
    repo_key: str,
    file_key: dict[str, str],
    known: set[str],
) -> None:
    name, sha, web = project.project, project.commit_sha, project.web_url
    fkey = file_key[f.path]
    rows.add_node(
        "File",
        fkey,
        project=name,
        path=f.path,
        language=f.language,
        size=f.size,
        line_count=f.line_count,
        blob_id=f.blob_id,
        url=f.url,
        commit_sha=sha,
        is_ci=f.ci is not None,
        parse_error=f.parse_error,
    )
    rows.add_rel(CONTAINS, repo_key, fkey)

    symbol_keys: dict[str, str] = {}
    for s in f.symbols:
        skey = f"{name}|{f.path}|{s.qualname}"
        symbol_keys[s.qualname] = skey
        rows.add_node(
            "Symbol",
            skey,
            project=name,
            path=f.path,
            name=s.name,
            qualname=s.qualname,
            kind=s.kind,
            start_line=s.start_line,
            end_line=s.end_line,
            signature=s.signature,
            docstring=s.docstring,
            language=f.language,
            commit_sha=sha,
            url=blob_url(web, sha, f.path, s.start_line, s.end_line),
        )
        rows.add_rel(DEFINES, fkey, skey)

    for imp in f.imports:
        for target in imp.resolved_paths:
            if target in known and target != f.path:
                rows.add_rel(IMPORTS, fkey, file_key[target], line=imp.line)
        if not imp.resolved_paths and imp.level == 0 and imp.module:
            top = _top_level(imp.module)
            rows.add_node("Package", top, name=top, stdlib=top in sys.stdlib_module_names)
            rows.add_rel(IMPORTS_EXTERNAL, fkey, top, line=imp.line)

    job_names = {j.name for j in f.ci.jobs} if f.ci else set()
    for c in f.chunks:
        rows.add_node(
            "Chunk",
            c.id,
            id=c.id,
            project=name,
            path=c.path,
            kind=c.kind,
            name=c.name,
            start_line=c.start_line,
            end_line=c.end_line,
            text=c.text,
            language=c.language,
            commit_sha=c.commit_sha,
            url=c.url,
            symbol=c.symbol,
            job=c.job,
            search_text=search_text(c.path, c.name, c.kind, c.text),
        )
        rows.add_rel(FILE_HAS_CHUNK, fkey, c.id)
        if c.symbol and c.symbol in symbol_keys:
            rows.add_rel(SYMBOL_HAS_CHUNK, symbol_keys[c.symbol], c.id)
        if c.job and c.job in job_names:
            rows.add_rel(JOB_HAS_CHUNK, f"{name}|{f.path}|{c.job}", c.id)


def _add_ci(rows: GraphRows, project: ParsedProject, f: ParsedFile, file_key, resolve_job) -> None:
    assert f.ci is not None
    name, sha, web = project.project, project.commit_sha, project.web_url
    fkey = file_key[f.path]
    known = set(file_key)

    stage_names = list(f.ci.stages) + [j.stage for j in f.ci.jobs if j.stage]
    for stage in dict.fromkeys(stage_names):
        rows.add_node("Stage", f"{name}|{stage}", project=name, name=stage)

    for job in f.ci.jobs:
        jkey = f"{name}|{f.path}|{job.name}"
        rows.add_node(
            "Job",
            jkey,
            project=name,
            path=f.path,
            name=job.name,
            hidden=job.hidden,
            stage=job.stage,
            image=job.image,
            script=job.script,
            needs=job.needs,
            extends=job.extends,
            triggers=job.triggers,
            rules_count=job.rules_count,
            environment=job.environment,
            tags=job.tags,
            start_line=job.start_line,
            end_line=job.end_line,
            commit_sha=sha,
            url=blob_url(web, sha, f.path, job.start_line or None, job.end_line or None),
        )
        rows.add_rel(HAS_JOB, fkey, jkey)
        if job.stage:
            rows.add_rel(IN_STAGE, jkey, f"{name}|{job.stage}")
        for need in job.needs:
            if (target := resolve_job(need, f.path)) and target != jkey:
                rows.add_rel(NEEDS, jkey, target)
        for parent in job.extends:
            if (target := resolve_job(parent, f.path)) and target != jkey:
                rows.add_rel(EXTENDS, jkey, target)
        for trigger in job.trigger_include:
            clean = trigger.lstrip("/")
            if clean in known:
                rows.add_rel(TRIGGERS, jkey, file_key[clean])

    for inc in f.ci.includes:
        if inc.resolved_path and inc.resolved_path in known:
            if inc.resolved_path != f.path:
                rows.add_rel(INCLUDES, fkey, file_key[inc.resolved_path], kind=inc.kind)
            continue
        ekey = f"{name}|{f.path}|{inc.kind}|{inc.target}"
        rows.add_node(
            "ExternalRef",
            ekey,
            project=name,
            path=f.path,
            kind=inc.kind,
            target=inc.target,
            ref_project=inc.project,
            ref=inc.ref,
        )
        rows.add_rel(INCLUDES_EXTERNAL, fkey, ekey)
