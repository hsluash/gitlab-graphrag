"""Command line entry point: `graphrag ...`."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Annotated

import typer

from gitlab_graphrag.config import get_settings
from gitlab_graphrag.graph.embed import FastEmbedder, embed_in_batches, embedding_text
from gitlab_graphrag.graph.loader import GraphLoader, connect_driver
from gitlab_graphrag.graph.reader import GraphReader
from gitlab_graphrag.graph.rows import build_rows
from gitlab_graphrag.ingest.pipeline import IngestOptions, PrivateProjectError, ingest_project
from gitlab_graphrag.ingest.ratelimit import RateLimiter
from gitlab_graphrag.ingest.source import GitLabSource
from gitlab_graphrag.llm import LLMError, make_llm
from gitlab_graphrag.mcp_client import connect
from gitlab_graphrag.parse.project import parse_project, read_snapshot, snapshot_files
from gitlab_graphrag.query.answer import render
from gitlab_graphrag.query.pipeline import RetrievalPipeline
from gitlab_graphrag.query.rerank import CrossEncoderReranker, NoopReranker
from gitlab_graphrag.services import build_answer_pipeline

log = logging.getLogger(__name__)

app = typer.Typer(help="GitLab knowledge graph + GraphRAG assistant.", no_args_is_help=True)


async def _probe(call: str | None, args_json: str, max_chars: int) -> None:
    settings = get_settings()
    async with asyncio.timeout(settings.mcp_startup_timeout_s), connect(settings) as client:
        tools = await client.list_tools()
        typer.echo(f"{len(tools)} tools exposed by the MCP server:\n")
        for t in sorted(tools, key=lambda t: t.name):
            required = ", ".join(t.required) or "not declared"
            typer.echo(f"- {t.name}  (required: {required})")
            if t.properties:
                typer.echo(f"    args: {', '.join(t.properties)}")
            if t.description:
                typer.echo(f"    {t.description[:110]}")
        if call:
            arguments = json.loads(args_json)
            typer.echo(f"\n>>> {call}({arguments})")
            text = await client.call_tool(call, arguments)
            suffix = "\n... [truncated]" if len(text) > max_chars else ""
            typer.echo(text[:max_chars] + suffix)


def read_projects_file(path: Path) -> list[str]:
    """One project path per line; blank lines and # comments are ignored."""
    lines = (
        line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines()
    )
    return [line for line in lines if line]


async def _ingest(projects: list[str], membership: bool, include_private: bool) -> int:
    settings = get_settings()
    options = IngestOptions(
        out_dir=Path(settings.data_dir) / "snapshots",
        cache_dir=Path(settings.cache_dir),
        max_file_bytes=settings.ingest_max_file_bytes,
        max_files=settings.ingest_max_files,
        concurrency=settings.ingest_concurrency,
        include_private=include_private,
    )
    failures = 0
    async with connect(settings) as client:
        source = GitLabSource(client, limiter=RateLimiter(settings.ingest_requests_per_minute))
        if membership:
            found = await source.discover_member_projects()
            typer.echo(f"{len(found)} projects visible to the token via membership.")
            projects = [p.path_with_namespace for p in found] + projects
        for path in dict.fromkeys(projects):  # de-duplicate, keep order
            try:
                stats = await ingest_project(
                    source, path, options, progress=lambda m: typer.echo(m, err=True)
                )
                typer.echo(stats.summary())
            except PrivateProjectError as exc:
                failures += 1
                typer.echo(f"SKIPPED {path}: {exc}", err=True)
            except Exception as exc:  # one bad project must not stop the others
                failures += 1
                log.exception("failed to ingest %s", path)
                typer.echo(f"FAILED {path}: {exc}", err=True)
    return failures


@app.callback()
def main() -> None:
    """GitLab knowledge graph + GraphRAG assistant."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")


@app.command("ingest")
def ingest(
    project: Annotated[
        list[str] | None, typer.Option("--project", "-p", help="Project path; repeatable.")
    ] = None,
    projects_file: Annotated[Path, typer.Option(help="File listing project paths.")] = Path(
        "configs/projects.txt"
    ),
    membership: Annotated[
        bool, typer.Option(help="Also ingest every project the token is a member of.")
    ] = False,
    include_private: Annotated[
        bool, typer.Option(help="Allow private projects (their code goes to Neo4j and the LLM).")
    ] = False,
) -> None:
    """Read projects through MCP and write a JSONL snapshot under data/snapshots/."""
    if project:
        paths = project
    elif projects_file.exists():
        paths = read_projects_file(projects_file)
    else:
        paths = []
    if not paths and not membership:
        raise typer.BadParameter(f"No projects given and {projects_file} is missing or empty.")
    failures = asyncio.run(_ingest(paths, membership, include_private))
    raise typer.Exit(code=1 if failures else 0)


@app.command("mcp-probe")
def mcp_probe(
    call: Annotated[
        str | None, typer.Option(help="Optionally call this tool after listing.")
    ] = None,
    args: Annotated[str, typer.Option(help="JSON arguments for --call.")] = "{}",
    max_chars: Annotated[int, typer.Option(help="Truncate printed tool output.")] = 3000,
) -> None:
    """List the tools of the configured GitLab MCP server (and optionally call one).

    This is the M0 spike: it shows which tools exist for listing projects, walking trees and
    reading files, so the ingester can be written against what the server really offers.
    """
    asyncio.run(_probe(call, args, max_chars))


@app.command("parse")
def parse(
    show: Annotated[
        str | None, typer.Option(help="Print the parsed details of files whose path contains this.")
    ] = None,
) -> None:
    """Parse the ingested snapshots and report symbols, CI jobs, chunks and any problems."""
    settings = get_settings()
    directory = Path(settings.data_dir) / "snapshots"
    paths = list(snapshot_files(directory))
    if not paths:
        raise typer.BadParameter(f"No snapshots in {directory}. Run `graphrag ingest` first.")
    problems = 0
    for path in paths:
        header, files = read_snapshot(path)
        project = parse_project(header, files)
        symbols = sum(len(f.symbols) for f in project.files)
        chunks = sum(len(f.chunks) for f in project.files)
        ci_files = [f for f in project.files if f.ci]
        jobs = sum(len(f.ci.jobs) for f in ci_files if f.ci)
        includes = [i for f in ci_files if f.ci for i in f.ci.includes]
        unresolved = sum(1 for i in includes if not i.resolved)
        typer.echo(
            f"{project.project}: {len(project.files)} files, {symbols} symbols, "
            f"{chunks} chunks, {len(ci_files)} CI files with {jobs} jobs, "
            f"{len(includes)} includes ({unresolved} external)"
        )
        for f in project.files:
            if f.parse_error:
                problems += 1
                typer.echo(f"  PARSE ISSUE {f.path}: {f.parse_error}", err=True)
            if show and show in f.path:
                typer.echo(f.model_dump_json(indent=2, exclude={"chunks"}))
                typer.echo(f"  ({len(f.chunks)} chunks)")
    typer.echo(f"{len(paths)} projects parsed, {problems} files with issues.")


def _loader(driver) -> GraphLoader:
    settings = get_settings()
    return GraphLoader(
        driver,
        database=settings.neo4j_database,
        embedding_dim=settings.embedding_dim,
        progress=typer.echo,
    )


@app.command("neo4j-check")
def neo4j_check() -> None:
    """Verify the Neo4j connection and create constraints and indexes (idempotent)."""
    settings = get_settings()
    try:
        driver = connect_driver(settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    with driver:
        driver.verify_connectivity()
        loader = _loader(driver)
        info = loader.server_info()
        typer.echo(
            f"Connected: {info.get('name')} {info.get('version')} ({info.get('edition')}), "
            f"database '{settings.neo4j_database or 'default'}'."
        )
        count = loader.ensure_schema()
        typer.echo(f"Schema ready: {count} constraints/indexes, all online.")


@app.command("load")
def load(
    embed: Annotated[bool, typer.Option(help="Compute and store embeddings.")] = True,
    only: Annotated[
        list[str] | None, typer.Option("--only", help="Load just this project; repeatable.")
    ] = None,
) -> None:
    """Parse the snapshots, embed the chunks and write the graph to Neo4j."""
    settings = get_settings()
    directory = Path(settings.data_dir) / "snapshots"
    paths = list(snapshot_files(directory))
    if not paths:
        raise typer.BadParameter(f"No snapshots in {directory}. Run `graphrag ingest` first.")
    try:
        driver = connect_driver(settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    embedder = FastEmbedder(settings.embedding_model, settings.embedding_dim) if embed else None
    with driver:
        loader = _loader(driver)
        loader.ensure_schema()
        for path in paths:
            header, files = read_snapshot(path)
            if only and header["project"] not in only:
                continue
            parsed = parse_project(header, files)
            rows = build_rows(parsed)
            typer.echo(f"{parsed.project}: {rows.counts()}")
            vectors = None
            if embedder:
                chunks = list(rows.nodes.get("Chunk", {}).values())
                texts = [embedding_text(c["path"], c["name"], c["text"]) for c in chunks]
                typer.echo(f"  embedding {len(texts)} chunks ...")
                embedded = embed_in_batches(
                    embedder, texts, progress=lambda d, t: typer.echo(f"    {d}/{t}", err=True)
                )
                vectors = {c["key"]: v for c, v in zip(chunks, embedded, strict=True)}
            loader.load_project(parsed.project, rows, vectors)
        loader.link_external_refs()
    typer.echo("Done. Run `graphrag graph-stats` to inspect the result.")


@app.command("graph-stats")
def graph_stats() -> None:
    """Print node, relationship and index counts from Neo4j (contains no secrets)."""
    settings = get_settings()
    try:
        driver = connect_driver(settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    with driver:
        stats = _loader(driver).stats()
    typer.echo("Repos:")
    for r in stats["repos"]:
        typer.echo(f"  {r['project']} @ {r['commit']}: {r['files']} files")
    typer.echo("Nodes:")
    for row in stats["labels"]:
        typer.echo(f"  {row['label']}: {row['count']}")
    typer.echo("Relationships:")
    for row in stats["relationships"]:
        typer.echo(f"  {row['type']}: {row['count']}")
    typer.echo("Indexes:")
    for row in stats["indexes"]:
        typer.echo(f"  {row['name']} ({row['type']}): {row['state']}")
    typer.echo(f"Chunks without embedding: {stats['chunks_without_embedding']}")


@app.command("search")
def search(
    question: Annotated[str, typer.Argument(help="Natural-language question.")],
    k: Annotated[int, typer.Option(help="Number of hits to return.")] = 8,
    rerank: Annotated[
        bool | None, typer.Option("--rerank/--no-rerank", help="Override RERANK_ENABLED.")
    ] = None,
    explain: Annotated[bool, typer.Option(help="Show intent, Cypher filter and timings.")] = False,
) -> None:
    """Retrieve the evidence for a question: filter, hybrid search, rerank, subgraph."""
    settings = get_settings()
    try:
        driver = connect_driver(settings)
        llm = make_llm(settings)
    except (ValueError, LLMError) as exc:
        raise typer.BadParameter(str(exc)) from exc

    use_rerank = settings.rerank_enabled if rerank is None else rerank
    with driver:
        pipeline = RetrievalPipeline(
            GraphReader(driver, settings.neo4j_database),
            FastEmbedder(settings.embedding_model, settings.embedding_dim),
            llm,
            CrossEncoderReranker(settings.rerank_model) if use_rerank else NoopReranker(),
        )
        result = pipeline.run(question, k=k)

    if explain:
        typer.echo("INTENT\n" + result.intent.model_dump_json(indent=2))
        if result.compiled:
            typer.echo(f"\nCYPHER FILTER ({result.candidate_count} candidates)")
            typer.echo(f"{result.compiled.cypher}\n{result.compiled.params}")
        typer.echo(f"\nTIMINGS ms: {result.timings_ms}  rerank={'on' if use_rerank else 'off'}")
    for note in result.notes:
        typer.echo(f"NOTE: {note}", err=True)
    typer.echo("\nHITS")
    for h in result.hits:
        c = h.chunk
        typer.echo(
            f"[{h.n}] {c['project']}  {c['path']}:{c['start_line']}-{c['end_line']}  "
            f"({c['kind']} {c.get('name') or ''})\n"
            f"    rrf={h.rrf:.4f} bm25#{h.bm25_rank} vec#{h.vector_rank} "
            f"rerank={'-' if h.rerank_score is None else format(h.rerank_score, '.3f')}"
            f"\n    {c['url']}"
        )
    graph = result.subgraph
    typer.echo(f"\nSUBGRAPH: {len(graph.nodes)} nodes, {len(graph.edges)} edges")
    for e in graph.edges:
        typer.echo(
            f"  ({graph.nodes[e.src].get('name') or e.src}) -[{e.rel}]-> "
            f"({graph.nodes[e.dst].get('name') or e.dst})"
        )


@app.command("ask")
def ask(
    question: Annotated[str, typer.Argument(help="Natural-language question.")],
    k: Annotated[int, typer.Option(help="Evidence items to retrieve.")] = 8,
    rerank: Annotated[
        bool | None, typer.Option("--rerank/--no-rerank", help="Override RERANK_ENABLED.")
    ] = None,
    explain: Annotated[bool, typer.Option(help="Show intent, graph query and timings.")] = False,
) -> None:
    """Answer a question with citations that link to the exact GitLab files and lines."""
    settings = get_settings()
    try:
        driver, pipeline = build_answer_pipeline(settings, rerank)
    except (ValueError, LLMError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    with driver:
        answer = pipeline.ask(question, k=k)
    if explain:
        typer.echo("INTENT\n" + answer.retrieval.intent.model_dump_json(indent=2))
        compiled = answer.retrieval.compiled
        if compiled:
            typer.echo(
                f"\nCYPHER FILTER ({answer.retrieval.candidate_count} candidates)\n"
                f"{compiled.cypher}\n{compiled.params}"
            )
        if answer.cypher:
            typer.echo(f"\nGRAPH QUERY\n{answer.cypher}")
        if answer.evidence:
            typer.echo("\nEVIDENCE SHOWN TO THE MODEL")
            for e in answer.evidence.items:
                preview = " ".join(e.text.split())[:110]
                typer.echo(f"[{e.n}] {e.title}\n      {preview}")
            for relation in answer.evidence.relations:
                typer.echo(f"  {relation}")
        typer.echo(f"\nTIMINGS ms: {answer.retrieval.timings_ms}")
        for note in answer.notes:
            typer.echo(f"NOTE: {note}")
        typer.echo("")
    typer.echo(render(answer))


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@app.command("serve")
def serve(
    host: Annotated[str, typer.Option(help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port.")] = 8000,
) -> None:
    """Run the HTTP API (POST /ask, GET /health, docs at /docs)."""
    import uvicorn

    from gitlab_graphrag.api import create_app

    settings = get_settings()
    if host not in LOOPBACK_HOSTS:
        typer.echo(
            f"WARNING: binding to {host}. This API has no authentication or rate limiting: "
            "anyone who can reach it can query the indexed repositories and spend your LLM "
            "quota. Keep it on localhost, or put it behind an authenticating proxy.",
            err=True,
        )
    try:
        driver, pipeline = build_answer_pipeline(settings)
    except (ValueError, LLMError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    try:
        uvicorn.run(create_app(lambda: pipeline), host=host, port=port)
    finally:
        driver.close()


@app.command("eval")
def evaluate(
    questions_file: Annotated[Path, typer.Option("--questions", help="Question set.")] = Path(
        "eval/questions.yaml"
    ),
    variants: Annotated[
        list[str] | None,
        typer.Option("--variant", "-v", help="bm25|vector|hybrid|rerank|filter|full; repeatable."),
    ] = None,
    k: Annotated[int, typer.Option(help="Top-k for hit rates.")] = 8,
    answers: Annotated[
        bool, typer.Option(help="Generate and check answers in the full variant.")
    ] = True,
    delay: Annotated[float, typer.Option(help="Seconds between questions (rate limits).")] = 2.0,
    out: Annotated[Path, typer.Option(help="Where to write the Markdown report.")] = Path(
        "eval/results.md"
    ),
    check_labels_only: Annotated[
        bool, typer.Option("--check-labels", help="Only verify expected files exist; no LLM.")
    ] = False,
) -> None:
    """Run the labelled questions through each retrieval variant and write an ablation report."""
    from gitlab_graphrag.eval.questions import load_questions
    from gitlab_graphrag.eval.report import render_report
    from gitlab_graphrag.eval.runner import VARIANTS, EvalRunner, check_labels, run_all

    settings = get_settings()
    questions = load_questions(questions_file)
    chosen = variants or list(VARIANTS)
    unknown = [v for v in chosen if v not in VARIANTS]
    if unknown:
        raise typer.BadParameter(f"unknown variants {unknown}; choose from {list(VARIANTS)}")
    try:
        driver, pipeline = build_answer_pipeline(settings, rerank=True)
    except (ValueError, LLMError) as exc:
        raise typer.BadParameter(str(exc)) from exc

    with driver:
        if check_labels_only:
            missing = 0
            for qid, label, count in check_labels(pipeline.retrieval.reader, questions):
                missing += count == 0
                typer.echo(f"{'OK     ' if count else 'MISSING'} {qid:32} {label}  ({count} files)")
            typer.echo(f"\n{missing} expected files not found in the graph.")
            raise typer.Exit(code=1 if missing else 0)

        runner = EvalRunner(pipeline.retrieval, pipeline if answers else None, k=k)
        results = run_all(
            runner, questions, chosen, delay, progress=lambda m: typer.echo(m, err=True)
        )
    setup = {
        "LLM": settings.llm_model,
        "Embeddings": settings.embedding_model,
        "Reranker": settings.rerank_model,
        "Answers evaluated": "yes" if answers else "no (retrieval only)",
    }
    report = render_report(results, k, setup)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    typer.echo(report)
    typer.echo(f"Written to {out}")


if __name__ == "__main__":
    app()
