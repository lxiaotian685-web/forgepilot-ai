import json

from scripts import evaluate_national


def test_national_eval_set_shape():
    data = json.loads(
        evaluate_national.EVAL_PATH.read_text(encoding="utf-8")
    )
    cases = data["cases"]

    assert len(cases) >= evaluate_national.MIN_SAMPLES
    categories = {case["category"] for case in cases}
    assert evaluate_national.REQUIRED_CATEGORIES <= categories
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))


def test_national_eval_compares_three_systems():
    data = json.loads(
        evaluate_national.EVAL_PATH.read_text(encoding="utf-8")
    )
    report = evaluate_national.evaluate(data)

    assert report["sample_size"] >= 30
    systems = report["systems"]
    assert set(systems) == {
        "plain_qa",
        "existing_rag",
        "enhanced_guided",
    }
    assert systems["plain_qa"]["citation_accuracy"] == 0.0
    assert systems["existing_rag"]["citation_accuracy"] == 1.0
    assert systems["enhanced_guided"]["citation_accuracy"] == 1.0
    assert systems["enhanced_guided"]["proper_refusal_rate"] == 1.0
    assert systems["existing_rag"]["version_isolation_rate"] == 1.0
    assert systems["enhanced_guided"]["version_isolation_rate"] == 1.0
    assert systems["existing_rag"]["dedupe_rate"] == 1.0
    assert systems["enhanced_guided"]["dedupe_rate"] == 1.0
    assert report["human_review"]["performed"] is False
