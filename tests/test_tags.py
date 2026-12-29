from radar.tags import parse_answers


def _answer(choice, p):
    return {"type": "choice", "choice": choice, "probabilities": {choice: p}}


def test_keeps_only_confident_facts():
    answers = {
        "gender": _answer("women_only", 0.97),
        "language": _answer("not_mentioned", 0.99),
        "registration": _answer("not_possible", 0.45),
    }
    assert parse_answers(answers) == {"gender": "women_only"}


def test_refused_or_missing_answers_are_skipped():
    assert parse_answers({"gender": {"type": "refusal"}}) == {}
