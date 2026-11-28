"""Web-layer tests: registration, ties, conflicts, retraction."""

from __future__ import annotations

import pytest

import app as app_module
from ranking import A_FIRST, B_FIRST, TIE, compute_standings


@pytest.fixture()
def client(tmp_path):
    application = app_module.create_app(str(tmp_path / "test.sqlite3"))
    application.config["TESTING"] = True
    with application.test_client() as test_client:
        yield test_client


def register(client, *bibs):
    for bib in bibs:
        response = client.post("/athletes", data={"bib": bib, "name": ""})
        assert response.status_code == 302


def judge(client, a, b, relation):
    return client.post("/records", data={"a": a, "b": b, "relation": relation})


def test_register_and_index(client):
    register(client, "101", "102")
    page = client.get("/")
    assert page.status_code == 200
    assert "101".encode() in page.data


def test_duplicate_registration_is_rejected(client):
    register(client, "101")
    response = client.post("/athletes", data={"bib": "101", "name": ""}, follow_redirects=True)
    assert "已存在".encode() in response.data


def test_bib_is_normalized_to_upper(client):
    register(client, "ab12")
    page = client.get("/")
    assert "AB12".encode() in page.data


def test_unregistered_bib_cannot_be_judged(client):
    register(client, "101")
    response = judge(client, "101", "999", A_FIRST)
    assert response.status_code == 302
    follow = client.get(response.headers["Location"])
    assert "尚未登记".encode() in follow.data


def test_same_pair_rejected(client):
    register(client, "101")
    response = judge(client, "101", "101", A_FIRST)
    follow = client.get(response.headers["Location"])
    assert "不能相同".encode() in follow.data


def test_judgment_and_standings(client):
    register(client, "101", "102", "103")
    judge(client, "101", "102", A_FIRST)
    judge(client, "102", "103", A_FIRST)
    page = client.get("/")
    assert "已定第 1 名".encode() in page.data
    assert "已定第 3 名".encode() in page.data


def test_tie_shares_rank_and_skips(client):
    register(client, "101", "102", "103")
    judge(client, "101", "102", TIE)
    judge(client, "101", "103", A_FIRST)
    page = client.get("/")
    assert "已定第 1 名".encode() in page.data
    assert "并列".encode() in page.data
    assert "已定第 3 名".encode() in page.data


def test_duplicate_judgment_rejected(client):
    register(client, "101", "102")
    judge(client, "101", "102", A_FIRST)
    response = judge(client, "101", "102", A_FIRST)
    follow = client.get(response.headers["Location"])
    assert "同样的判定已经存在".encode() in follow.data


def test_conflict_lists_culprit_and_keeps_board(client):
    register(client, "101", "102", "103")
    judge(client, "101", "102", A_FIRST)
    judge(client, "102", "103", A_FIRST)
    response = judge(client, "103", "101", A_FIRST)
    assert response.status_code == 409
    body = response.data
    assert b"#1" in body and b"#2" in body
    assert "造成矛盾的已有判定".encode() in body
    # The rejected judgment was not stored; the board still has 2 records.
    page = client.get("/")
    assert "（2 条）".encode() in page.data
    standings = compute_standings(
        ["101", "102", "103"],
        [
            app_module.Record(1, "101", "102", A_FIRST),
            app_module.Record(2, "102", "103", A_FIRST),
        ],
    )
    assert standings.by_bib["103"].best == 3


def test_conflict_against_tie(client):
    register(client, "101", "102")
    judge(client, "101", "102", TIE)
    response = judge(client, "102", "101", B_FIRST)
    assert response.status_code == 409
    assert "判为并列".encode() in response.data


def test_retraction_recomputes_and_allows_new_judgment(client):
    register(client, "101", "102", "103")
    judge(client, "101", "102", A_FIRST)
    judge(client, "102", "103", A_FIRST)
    # retract record #1
    response = client.post("/records/1/delete", follow_redirects=True)
    assert response.status_code == 200
    assert "已撤回判定 #1".encode() in response.data
    # after retraction, 103 before 101 must now be accepted
    response = client.post(
        "/records",
        data={"a": "103", "b": "101", "relation": A_FIRST},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert "已登记判定".encode() in response.data


def test_retracting_missing_record(client):
    response = client.post("/records/999/delete")
    page = client.get(response.headers["Location"])
    assert "不存在".encode() in page.data


def test_tie_is_symmetric_and_transitive_in_ui(client):
    register(client, "101", "102", "103")
    judge(client, "102", "101", TIE)
    judge(client, "103", "102", TIE)
    page = client.get("/")
    assert "已定第 1 名".encode() in page.data
    assert b'tag-pending' not in page.data


def test_redundant_tie_is_explained_not_stored(client):
    register(client, "101", "102", "103")
    judge(client, "101", "102", TIE)
    judge(client, "102", "103", TIE)
    # 101 and 103 are already tied transitively; this adds nothing but is not a conflict.
    response = judge(client, "101", "103", TIE)
    assert response.status_code == 302
    page = client.get(response.headers["Location"])
    assert "同一并列组".encode() in page.data
    assert "（2 条）".encode() in page.data


def test_reversed_strict_duplicate_is_rejected(client):
    register(client, "101", "102")
    judge(client, "101", "102", A_FIRST)
    # b=101, b=102, relation=A_FIRST says 102 before 101 -- a conflict, not a dup.
    response = judge(client, "102", "101", A_FIRST)
    assert response.status_code == 409
    # but b=102, b=101 with B_FIRST says 101 before 102 -- same judgment.
    response = client.post(
        "/records", data={"a": "102", "b": "101", "relation": B_FIRST}
    )
    page = client.get(response.headers["Location"])
    assert "同样的判定已经存在".encode() in page.data


def test_bad_bib_input(client):
    response = client.post("/athletes", data={"bib": "  ", "name": ""})
    follow = client.get(response.headers["Location"])
    assert "参赛号码无效".encode() in follow.data


def test_unknown_relation(client):
    register(client, "101", "102")
    response = judge(client, "101", "102", "NOPE")
    follow = client.get(response.headers["Location"])
    assert "判定类型无效".encode() in follow.data


def test_validate_and_insert_serialized(tmp_path):
    """Concurrent write route must hold BEGIN IMMEDIATE around validate+insert."""
    import inspect

    body = inspect.getsource(app_module.register_routes)
    assert "BEGIN IMMEDIATE" in body
    assert "db.rollback()" in body


def test_cycle_cannot_be_built_sequentially(client):
    register(client, "101", "102", "103")
    judge(client, "101", "102", A_FIRST)
    judge(client, "102", "103", A_FIRST)
    assert judge(client, "103", "101", A_FIRST).status_code == 409
