"""Pure deliverable checks: what passes, what fails, and that hostile shapes never raise."""

import copy

import pytest

from app import agents, pipeline, verifier

CORPUS = pipeline.load_corpus()
TOPIC = CORPUS["consensus-quorums"]


def good():
    research = agents.local_research(TOPIC)
    return {"research": research, "brief": agents.local_brief(TOPIC, research)}


def problems(d):
    return [(i.step, i.problem) for i in verifier.verify(d, TOPIC).issues]


@pytest.mark.parametrize("name", sorted(CORPUS))
def test_local_engine_output_passes_on_every_topic(name):
    research = agents.local_research(CORPUS[name])
    assert verifier.verify({"research": research, "brief": agents.local_brief(CORPUS[name], research)},
                           CORPUS[name]).ok


@pytest.mark.parametrize("kind,params,answer", [
    ("subnet_hosts", {"prefix": 24}, 254), ("subnet_hosts", {"prefix": 30}, 2),
    ("majority_quorum", {"n": 5}, 3), ("majority_quorum", {"n": 8}, 5),
    ("bft_replicas", {"f": 2}, 7), ("mod_pow", {"base": 3, "exp": 4, "mod": 5}, 1)])
def test_formulas_against_hand_worked_answers(kind, params, answer):
    assert verifier.compute(kind, params) == answer


@pytest.mark.parametrize("kind,params", [
    ("rm -rf", {}), ("subnet_hosts", {"prefix": 31}), ("subnet_hosts", {"prefix": "24"}),
    ("subnet_hosts", {"prefix": True}), ("subnet_hosts", {}), ("mod_pow", {"base": 2, "exp": 10**9, "mod": 7})])
def test_bad_formula_inputs_are_refused(kind, params):
    with pytest.raises(ValueError):
        verifier.compute(kind, params)


def test_research_faults_blame_research():
    d = good()
    d["research"]["facts"][0]["snippet_id"] = "ghost-1"
    d["research"]["facts"][1]["quote"] = "this passage is nowhere in the corpus"
    d["research"]["facts"][2]["claim"] = "Bananas ripen faster beside apples"
    found = [p for s, p in problems(d) if s == "research"]
    assert "does not exist" in found[0] and "not an exact passage" in found[1] and "too few keywords" in found[2]


def test_author_faults_blame_the_author():
    d = good()
    qs = d["brief"]["questions"]
    qs[0]["answer"] += 1
    qs[1]["citations"] = ["made-up-source-9"]
    del qs[2]["citations"]
    found = problems(d)
    assert {s for s, _ in found} == {"author"} and len(found) == 3
    assert "recomputed 3" in found[0][1] and "made-up-source-9" in found[1][1] and "missing" in found[2][1]


HOSTILE = [None, 1, "x", [], {}, [[]], {"a": []}, [{}], [None], True, 1e308]


def test_hostile_values_anywhere_are_reported_and_never_raise():
    """Regression: a list as `kind` or as a citation used to raise TypeError and strand the run."""
    def paths(node, at=()):
        yield at
        for k, v in (node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()):
            yield from paths(v, (*at, k))

    for path in list(paths(good())):
        for value in HOSTILE:
            d = {"root": copy.deepcopy(good())}
            node = d
            for k in ("root", *path)[:-1]:
                node = node[k]
            node[("root", *path)[-1]] = value
            verifier.verify(d["root"], TOPIC)
    assert problems({"research": {}, "brief": {}})
