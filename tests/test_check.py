import json

import pytest

from teruji.check import crashed
from teruji.kit import Result

WRONG = {"validator": "scenario", "step": "proof", "message": "x"}


@pytest.mark.parametrize(
    ("answers", "failures", "expected"),
    [
        ([("order", 201), ("proof", 500)], [WRONG], True),
        ([("order", 201), ("proof", 200), ("proof2", 503)], [WRONG], True),
        ([("order", 201), ("proof", 404)], [WRONG], False),
        ([("order", 500), ("proof", 500)], [WRONG], False),  # the setup may have sent something wrong
        ([("order", 422), ("proof", 500)], [{**WRONG, "step": "order"}], False),
        ([("order", 201), ("proof", "refused")], [WRONG], False),  # as when the app is not running
        ([("order", 201), ("proof", "TimeoutError: timed out")], [WRONG], True),
        ([("order", "TimeoutError: timed out"), ("proof", 404)], [WRONG], False),
    ],
)
def test_only_a_server_error_or_no_answer_of_the_proof_counts(tmp_path, answers, failures, expected):
    traffic = [{"step": s} | ({"status": n} if type(n) is int else {"status": 502, "error": n}) for s, n in answers]
    (tmp_path / "traffic.json").write_text(json.dumps(traffic))
    assert crashed(Result(failures, evidence=str(tmp_path))) == expected
