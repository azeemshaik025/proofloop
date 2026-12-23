from teruji.discover import propose

TOKEN = ("Authorization", "Token {{ steps.alice.res.body.token }}")


def item(uri, check, body=None, method="GET", headers=None):
    return {
        "request": {"uri": f"http://h:1{uri}", "method": method, "headers": headers or {}, "body": body},
        "checks": [{"name": check, "status": "FAILURE"}, {"name": "use_after_free", "status": "FAILURE"}],
    }


def test_keeps_the_shortest_request_per_operation_and_check():
    found = propose(
        [
            item("/a?limit=0&offset=99", "negative_data_rejection"),
            item("/a?limit=0", "negative_data_rejection", headers={"Authorization": ["Token secret"]}),
            item("/a", "not_a_server_error", {"string": '{"x": 1}'}, "POST", {"Content-Type": ["application/json"]}),
        ],
        TOKEN,
    )
    assert list(found) == ["get-a-negative-data-rejection", "post-a-not-a-server-error"]
    step = found["get-a-negative-data-rejection"]["steps"]["proof"]
    assert step == {
        "req": {"/a?limit=0": {"get": {"body": None, "headers": {"Authorization": TOKEN[1]}}}},
        "test": "current.res.status >= 400",
    }
    sent = found["post-a-not-a-server-error"]["steps"]["proof"]["req"]["/a"]["post"]
    assert sent == {"body": {"application/json": {"x": 1}}}


def test_nothing_found():
    assert propose([], None) == {}
