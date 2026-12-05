"""Answer generation with citations that are checked, not trusted.

The model writes the answer using only the numbered evidence, citing it as [n]. The validator
then removes any citation that does not exist and requires at least one real one; URLs are
attached from the graph afterwards, never taken from the model's text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from gitlab_graphrag.llm import LLM, LLMError
from gitlab_graphrag.query.evidence import Evidence, EvidenceSet, build_evidence
from gitlab_graphrag.query.pipeline import Retrieval, RetrievalPipeline
from gitlab_graphrag.query.structural import StructuralQuery

NOT_FOUND_MARK = "NOT_FOUND"
NOT_FOUND_TEXT = (
    "I could not find this in the indexed repositories, so I won't guess. "
    "Try naming the project, file or CI job you mean."
)

SYSTEM_PROMPT = f"""You answer questions about GitLab repositories (code and CI/CD configuration) \
using only the numbered EVIDENCE provided.

Rules:
- Every factual statement must end with its citation(s) like [2] or [1][4]. Cite only numbers \
that appear in EVIDENCE.
- Use GRAPH RELATIONSHIPS for questions about what extends, needs, imports or includes what; \
they are also citable through the numbers they contain.
- Never write URLs, file paths you were not given, or details not in the evidence.
- If the evidence does not answer the question, reply with exactly {NOT_FOUND_MARK} alone.
- Be concise: a direct answer first, then supporting detail. Use a short list for several items.
"""

_CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_SENTENCE = re.compile(r"(?<=[.!?:])\s+|\n+")


@dataclass
class Citation:
    n: int
    title: str
    url: str | None


@dataclass
class Validation:
    text: str
    cited: list[int]
    invalid: list[int]
    uncited_sentences: int


def validate_citations(text: str, valid_numbers: set[int]) -> Validation:
    """Strip citations to evidence that does not exist; report what is left."""
    invalid: list[int] = []
    cited: list[int] = []

    def fix(match: re.Match) -> str:
        numbers = [int(n) for n in re.split(r"\s*,\s*", match.group(1))]
        good = [n for n in numbers if n in valid_numbers]
        invalid.extend(n for n in numbers if n not in valid_numbers)
        cited.extend(good)
        return "".join(f"[{n}]" for n in good)

    cleaned = _CITATION.sub(fix, text).strip()
    sentences = [s for s in _SENTENCE.split(cleaned) if len(s.strip()) > 25]
    uncited = sum(1 for s in sentences if not _CITATION.search(s) and "[" not in s)
    return Validation(cleaned, sorted(set(cited)), sorted(set(invalid)), uncited)


def build_prompt(question: str, evidence: EvidenceSet) -> str:
    parts = [f"QUESTION: {question}", "", "EVIDENCE:"]
    for e in evidence.items:
        parts.append(f"[{e.n}] {e.title}\n{e.text}\n")
    if evidence.relations:
        parts.append("GRAPH RELATIONSHIPS:")
        parts.extend(evidence.relations)
    return "\n".join(parts)


@dataclass
class Answer:
    question: str
    text: str
    citations: list[Citation]
    grounded: bool
    retrieval: Retrieval
    cypher: str | None = None
    notes: list[str] = field(default_factory=list)


class AnswerPipeline:
    def __init__(
        self,
        retrieval: RetrievalPipeline,
        llm: LLM,
        structural: StructuralQuery | None = None,
    ) -> None:
        self.retrieval, self.llm, self.structural = retrieval, llm, structural

    def ask(self, question: str, k: int = 8) -> Answer:
        retrieved = self.retrieval.run(question, k=k)
        notes = list(retrieved.notes)

        rows: list[dict] = []
        cypher = None
        if self.structural and retrieved.intent.question_type == "structural":
            result = self.structural.run(question)
            rows, cypher = result.rows, result.cypher
            notes.extend(result.notes)

        evidence = build_evidence(retrieved, rows)
        if not evidence.items:
            return Answer(question, NOT_FOUND_TEXT, [], False, retrieved, cypher, notes)

        text, validation, grounded = self._generate(question, evidence, notes)
        by_number = evidence.by_number()
        citations = [Citation(n, by_number[n].title, by_number[n].url) for n in validation.cited]
        return Answer(question, text, citations, grounded, retrieved, cypher, notes)

    def _generate(
        self, question: str, evidence: EvidenceSet, notes: list[str]
    ) -> tuple[str, Validation, bool]:
        valid = {e.n for e in evidence.items}
        prompt = build_prompt(question, evidence)
        validation = Validation("", [], [], 0)
        for attempt in (1, 2):
            try:
                raw = self.llm.complete(SYSTEM_PROMPT, prompt).strip()
            except LLMError as exc:
                notes.append(f"answer generation failed: {exc}")
                return self._extractive(evidence), validation, False
            if raw.startswith(NOT_FOUND_MARK):
                return NOT_FOUND_TEXT, Validation(NOT_FOUND_TEXT, [], [], 0), False
            validation = validate_citations(raw, valid)
            if validation.cited and not validation.invalid:
                return validation.text, validation, True
            problem = (
                f"it cited unknown evidence {validation.invalid}"
                if validation.invalid
                else "it had no citations"
            )
            notes.append(f"answer attempt {attempt}: {problem}")
            prompt = (
                f"{build_prompt(question, evidence)}\n\nYour previous answer was rejected: "
                f"{problem}. Answer again, citing only numbers in EVIDENCE."
            )
        grounded = bool(validation.cited)
        return validation.text, validation, grounded

    @staticmethod
    def _extractive(evidence: EvidenceSet) -> str:
        """No LLM available: list the best evidence verbatim, each with its citation."""
        lines = [f"- {e.title} [{e.n}]" for e in evidence.items[:5]]
        return "The answer model was unavailable; the most relevant sources are:\n" + "\n".join(
            lines
        )


def render(answer: Answer) -> str:
    lines = [answer.text.strip(), ""]
    if answer.citations:
        lines.append("Sources:")
        for c in answer.citations:
            lines.append(f"[{c.n}] {c.title}" + (f"\n    {c.url}" if c.url else ""))
    if not answer.grounded:
        lines.append("\n(Not fully grounded: check the sources before relying on this.)")
    return "\n".join(lines)


__all__ = ["Answer", "AnswerPipeline", "Citation", "Evidence", "render", "validate_citations"]
