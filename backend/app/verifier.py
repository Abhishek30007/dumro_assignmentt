"""Pure deliverable checks. No database, no network, no eval (docs/HLD.md section 7).

    verify(deliverable, topic) -> Report(ok, issues)

A deliverable is {"research": {...}, "brief": {...}}. Each issue names the step at fault ("research" or "author"),
so the pipeline knows whose work to reject. Answers are recomputed from FORMULAS, a fixed table of small
functions with range-checked integer inputs.

Limit: these are rules. They cannot judge meaning, so a fluent but biased summary that cites real snippets passes.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

MIN_FACTS, MAX_FACTS = 3, 8
QUESTION_COUNT = 3
MIN_QUOTE_CHARS = 20
MIN_NOTES_CHARS = 50
MIN_KEYWORD_OVERLAP = 0.5
STOPWORDS = frozenset("""a an and are as at be by for from has have in is it its of on or so such that the their there
these this those to was were which with every each than then into only once same says""".split())


def _subnet_hosts(prefix: int) -> int:
    return 2 ** (32 - prefix) - 2


def _majority_quorum(n: int) -> int:
    return n // 2 + 1


def _bft_replicas(f: int) -> int:
    return 3 * f + 1


def _mod_pow(base: int, exp: int, mod: int) -> int:
    return pow(base, exp, mod)


# name -> (function, {param: (min, max)})
FORMULAS: dict[str, tuple[Callable[..., int], dict[str, tuple[int, int]]]] = {
    "subnet_hosts": (_subnet_hosts, {"prefix": (8, 30)}),
    "majority_quorum": (_majority_quorum, {"n": (1, 1000)}),
    "bft_replicas": (_bft_replicas, {"f": (0, 100)}),
    "mod_pow": (_mod_pow, {"base": (0, 10**6), "exp": (0, 10**6), "mod": (2, 10**6)}),
}


def compute(kind: str, params: Any) -> int:
    """Recompute an answer. Raises ValueError for an unknown kind or bad parameters."""
    if kind not in FORMULAS:
        raise ValueError(f"unknown question kind {kind!r}")
    fn, spec = FORMULAS[kind]
    if not isinstance(params, dict) or set(params) != set(spec):
        raise ValueError(f"{kind} needs exactly the parameters {sorted(spec)}")
    for name, (lo, hi) in spec.items():
        v = params[name]
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            raise ValueError(f"{kind}.{name} must be an integer in [{lo}, {hi}]")
    return fn(**params)


def keywords(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 3 and w not in STOPWORDS}


def keyword_overlap(claim: str, quote: str) -> float:
    claim_words = keywords(claim)
    return len(claim_words & keywords(quote)) / len(claim_words) if claim_words else 0.0


@dataclass(frozen=True)
class Issue:
    step: str      # "research" | "author"
    problem: str


@dataclass(frozen=True)
class Report:
    ok: bool
    issues: tuple[Issue, ...] = field(default_factory=tuple)

    @property
    def faulted_steps(self) -> set[str]:
        return {i.step for i in self.issues}

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "issues": [{"step": i.step, "problem": i.problem} for i in self.issues]}


def check_research(research: Any, topic: dict[str, Any]) -> list[Issue]:
    def bad(msg: str) -> Issue:
        return Issue("research", msg)

    if not isinstance(research, dict) or not isinstance(research.get("facts"), list):
        return [bad("research must be an object with a 'facts' list")]
    facts = research["facts"]
    issues = []
    if not MIN_FACTS <= len(facts) <= MAX_FACTS:
        issues.append(bad(f"needs {MIN_FACTS} to {MAX_FACTS} facts, got {len(facts)}"))
    snippets = {s["id"]: s["text"] for s in topic["snippets"]}
    for i, fact in enumerate(facts):
        if not isinstance(fact, dict) or not all(isinstance(fact.get(k), str) for k in ("claim", "snippet_id", "quote")):
            issues.append(bad(f"fact {i}: needs string claim, snippet_id and quote"))
            continue
        text = snippets.get(fact["snippet_id"])
        if text is None:
            issues.append(bad(f"fact {i}: cites snippet {fact['snippet_id']!r}, which does not exist"))
        elif len(fact["quote"]) < MIN_QUOTE_CHARS or fact["quote"] not in text:
            issues.append(bad(f"fact {i}: quote is not an exact passage of {fact['snippet_id']}"))
        elif keyword_overlap(fact["claim"], fact["quote"]) < MIN_KEYWORD_OVERLAP:
            issues.append(bad(f"fact {i}: claim shares too few keywords with its quote"))
    return issues


def check_brief(brief: Any, research: Any, topic: dict[str, Any]) -> list[Issue]:
    def bad(msg: str) -> Issue:
        return Issue("author", msg)

    if not isinstance(brief, dict):
        return [bad("brief must be an object")]
    issues = []
    notes, questions = brief.get("notes"), brief.get("questions")
    if not isinstance(notes, str) or len(notes) < MIN_NOTES_CHARS:
        issues.append(bad(f"notes must be text of at least {MIN_NOTES_CHARS} characters"))
    if not isinstance(questions, list) or len(questions) != QUESTION_COUNT:
        return [*issues, bad(f"needs exactly {QUESTION_COUNT} questions")]
    # Lists, not sets: agent output may hold unhashable values, and `in` on a list is safe for any type.
    allowed = [q["kind"] for q in topic["questions"]]
    facts = research.get("facts") if isinstance(research, dict) else None
    cited_by_research = [f.get("snippet_id") for f in facts if isinstance(f, dict)] if isinstance(facts, list) else []
    for i, q in enumerate(questions):
        missing = [k for k in ("question", "kind", "params", "answer", "citations") if not isinstance(q, dict) or k not in q]
        if missing:
            issues.append(bad(f"question {i}: missing {missing}"))
            continue
        if not isinstance(q["question"], str) or not q["question"].strip():
            issues.append(bad(f"question {i}: question text is empty"))
        if q["kind"] not in allowed:
            issues.append(bad(f"question {i}: kind {q['kind']!r} is not part of this topic"))
        else:
            try:
                expected = compute(q["kind"], q["params"])
                if q["answer"] != expected or isinstance(q["answer"], bool):
                    issues.append(bad(f"question {i}: answer {q['answer']!r} is wrong; recomputed {expected}"))
            except ValueError as err:
                issues.append(bad(f"question {i}: {err}"))
        cites = q["citations"]
        if not isinstance(cites, list) or not cites:
            issues.append(bad(f"question {i}: needs at least one citation"))
        else:
            unknown = [c for c in cites if c not in cited_by_research]
            if unknown:
                issues.append(bad(f"question {i}: cites {unknown}, which the research does not support"))
    return issues


def verify(deliverable: Any, topic: dict[str, Any]) -> Report:
    if not isinstance(deliverable, dict):
        return Report(False, (Issue("author", "deliverable must be an object"),))
    research, brief = deliverable.get("research"), deliverable.get("brief")
    issues = check_research(research, topic) + check_brief(brief, research, topic)
    return Report(not issues, tuple(issues))
