"""What values exist in the graph. Grounds the intent parser so it cannot invent a project
name, and lets the pipeline repair near-misses ("python-getting-started" -> full path)."""

from __future__ import annotations

from dataclasses import dataclass, field

from gitlab_graphrag.graph.reader import GraphReader


@dataclass
class Catalog:
    projects: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    chunk_kinds: list[str] = field(default_factory=list)
    stages: list[str] = field(default_factory=list)

    def match_project(self, value: str) -> str | None:
        """Exact, then case-insensitive, then unique suffix/substring match."""
        low = value.strip().lower().strip("/")
        if not low:
            return None
        for project in self.projects:
            if project.lower() == low:
                return project
        hits = [p for p in self.projects if p.lower().endswith("/" + low) or low in p.lower()]
        return hits[0] if len(hits) == 1 else None

    def match_value(self, value: str, allowed: list[str]) -> str | None:
        low = value.strip().lower()
        return next((a for a in allowed if a.lower() == low), None)


def load_catalog(reader: GraphReader) -> Catalog:
    def column(query: str, name: str) -> list[str]:
        return [r[name] for r in reader.run(query) if r.get(name)]

    return Catalog(
        projects=column("MATCH (r:Repo) RETURN r.project AS v ORDER BY v", "v"),
        languages=column("MATCH (c:Chunk) RETURN DISTINCT c.language AS v ORDER BY v", "v"),
        chunk_kinds=column("MATCH (c:Chunk) RETURN DISTINCT c.kind AS v ORDER BY v", "v"),
        stages=column("MATCH (s:Stage) RETURN DISTINCT s.name AS v ORDER BY v", "v"),
    )
