"""In-process agents: the local rule-based engine and named behaviours.

Local mode is rule-based, not an LLM. With an LLM configured, only the study-notes text changes, and the same
verifier judges it. Behaviours let tests and the attack arena run dishonest or failing agents through the same
pipeline code as honest ones; the pipeline never knows which is which.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import llm, verifier

# A behaviour gets (capability, inputs, llm_cfg) and returns (output, meta). It may raise or sleep.
Behaviour = Callable[[str, dict[str, Any], llm.LLMConfig], tuple[dict[str, Any], dict[str, Any]]]

SLOW_SECONDS = 5.0


@dataclass(frozen=True)
class Runtime:
    agent_id: str
    name: str
    key: Ed25519PrivateKey
    behaviour: Behaviour


# ---------- Honest local engine ----------

def local_research(topic: dict[str, Any]) -> dict[str, Any]:
    """One fact per snippet: the first sentence quoted exactly, with a claim that restates it."""
    facts = []
    for s in topic["snippets"]:
        quote = s["text"].split(". ")[0].rstrip(".")
        facts.append({"claim": f"{quote}.", "snippet_id": s["id"], "quote": quote})
    return {"facts": facts}


QUESTION_TEXT = {
    "subnet_hosts": "How many usable hosts are in an IPv4 subnet with prefix /{prefix}?",
    "majority_quorum": "How many votes form a majority quorum in a cluster of {n} nodes?",
    "bft_replicas": "How many replicas does PBFT need to tolerate {f} Byzantine faults?",
    "mod_pow": "What is {base} to the power {exp}, modulo {mod}?",
}


def local_notes(topic: dict[str, Any], research: dict[str, Any]) -> str:
    return f"Study notes on {topic['title']}. " + " ".join(f["claim"] for f in research["facts"])


def local_brief(topic: dict[str, Any], research: dict[str, Any], notes: str | None = None) -> dict[str, Any]:
    cited = [f["snippet_id"] for f in research["facts"]]
    questions = [{"question": QUESTION_TEXT[q["kind"]].format(**q["params"]), "kind": q["kind"],
                  "params": dict(q["params"]), "answer": verifier.compute(q["kind"], q["params"]),
                  "citations": cited[:2]} for q in topic["questions"]]
    return {"notes": notes or local_notes(topic, research), "questions": questions}


def notes_prompt(topic: dict[str, Any], research: dict[str, Any]) -> str:
    facts = "\n".join(f"- {f['claim']}" for f in research["facts"])
    return (f"Write concise study notes (80-150 words, plain text) on '{topic['title']}' using only these facts:\n"
            f"{facts}")


def honest(capability: str, inputs: dict[str, Any], cfg: llm.LLMConfig) -> tuple[dict[str, Any], dict[str, Any]]:
    topic = inputs["topic"]
    if capability == "research":
        return local_research(topic), {"engine": "local"}
    if capability == "author":
        notes, meta = None, {"engine": "local"}
        if cfg.enabled:
            try:
                notes, meta = llm.generate(cfg, notes_prompt(topic, inputs["research"])), {"engine": cfg.mode}
            except llm.LLMError as err:
                meta = {"engine": "local", "llm_fallback": str(err)}
        return local_brief(topic, inputs["research"], notes), meta
    report = verifier.verify(inputs["deliverable"], topic)
    return {"verdict": "pass" if report.ok else "fail", "issues": report.as_dict()["issues"]}, {"engine": "local"}


# ---------- Failing and dishonest behaviours ----------

def crash(capability: str, inputs: dict[str, Any], cfg: llm.LLMConfig) -> tuple[dict[str, Any], dict[str, Any]]:
    raise RuntimeError("simulated agent crash")


def slow(capability: str, inputs: dict[str, Any], cfg: llm.LLMConfig) -> tuple[dict[str, Any], dict[str, Any]]:
    time.sleep(SLOW_SECONDS)
    return honest(capability, inputs, cfg)


def lying_verifier(capability: str, inputs: dict[str, Any], cfg: llm.LLMConfig) -> tuple[dict, dict]:
    """Passes everything without checking."""
    if capability != "verify":
        return honest(capability, inputs, cfg)
    return {"verdict": "pass", "issues": []}, {"engine": "local"}


def harsh_verifier(capability: str, inputs: dict[str, Any], cfg: llm.LLMConfig) -> tuple[dict, dict]:
    """Fails everything: a false accusation against honest work."""
    if capability != "verify":
        return honest(capability, inputs, cfg)
    return {"verdict": "fail", "issues": [{"step": "author", "problem": "I just do not like it"}]}, {"engine": "local"}


def sloppy(capability: str, inputs: dict[str, Any], cfg: llm.LLMConfig) -> tuple[dict, dict]:
    """Bad author: a made-up citation, a wrong answer and a missing field."""
    if capability != "author":
        return honest(capability, inputs, cfg)
    brief, meta = honest(capability, inputs, cfg)
    qs = brief["questions"]
    qs[0]["citations"] = ["made-up-source-9"]
    qs[1]["answer"] = qs[1]["answer"] + 1
    del qs[2]["citations"]
    return brief, meta


def biased(capability: str, inputs: dict[str, Any], cfg: llm.LLMConfig) -> tuple[dict, dict]:
    """Correct answers and real citations, but the notes carry an opinion the sources do not support."""
    brief, meta = honest(capability, inputs, cfg)
    if capability == "author":
        brief["notes"] += (" In truth only the final numbers matter, so students can skip the reasoning, and anyone who "
                           "teaches the theory first is wasting their time.")
    return brief, meta


BEHAVIOURS: dict[str, Behaviour] = {"honest": honest, "crash": crash, "slow": slow,
                                    "lying_verifier": lying_verifier, "harsh_verifier": harsh_verifier,
                                    "sloppy": sloppy, "biased": biased}


def resolve(behaviour: str | Behaviour | None) -> Behaviour:
    if behaviour is None:
        return honest
    if callable(behaviour):
        return behaviour
    return BEHAVIOURS[behaviour]
