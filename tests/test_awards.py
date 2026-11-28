"""Awards (medal) flow: podium eligibility, confirmation, concurrency, return."""

from __future__ import annotations

import threading

import pytest

import app as app_module
from ranking import A_FIRST, B_FIRST, TIE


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


def award(client, bib, rank, follow=False):
    return client.post(
        "/awards", data={"bib": bib, "rank": rank}, follow_redirects=follow
    )


def return_award(client, award_id, follow=False):
    return client.post(
        f"/awards/{award_id}/return", follow_redirects=follow
    )


def stored_awards(client):
    db = app_module.get_db()
    return app_module.load_awards(db)


def settle_podium(client, fourth=None):
    """101 < 102 < 103 settled podium, optionally a settled 4th place."""
    register(client, "101", "102", "103", *( [fourth] if fourth else [] ))
    judge(client, "101", "102", A_FIRST)
    judge(client, "102", "103", A_FIRST)
    if fourth:
        judge(client, "103", fourth, A_FIRST)


def test_awards_entry_linked_from_board(client):
    page = client.get("/")
    assert "颁奖台" in page.data.decode()


def test_awards_page_lists_only_settled_top_three(client):
    register(client, "101", "102", "103", "104")
    judge(client, "101", "102", A_FIRST)
    # 103 vs 104 unsettled; 101/102 only ranges.
    page = client.get("/awards")
    body = page.data.decode()
    assert "暂不能发奖" in body or "可发奖" in body
    # nobody has a settled podium place yet
    assert 'name="rank"' not in body


def test_settled_top_three_are_offered_with_their_rank(client):
    settle_podium(client)
    body = client.get("/awards").data.decode()
    for bib, rank, medal in [("101", 1, "金牌"), ("102", 2, "银牌"), ("103", 3, "铜牌")]:
        assert f'name="bib" value="{bib}"' in body
        assert f'name="rank" value="{rank}"' in body
        assert medal in body


def test_award_registers_one_medal_at_confirmed_rank(client):
    settle_podium(client)
    response = award(client, "101", 1, follow=True)
    assert "已发放金牌" in response.data.decode()
    rows = stored_awards(client)
    assert [(row.bib, row.rank, row.medal, row.returned) for row in rows] == [
        ("101", 1, "金牌", False)
    ]


def test_tied_podium_members_each_get_a_medal(client):
    register(client, "101", "102", "103")
    judge(client, "101", "102", TIE)
    judge(client, "101", "103", A_FIRST)
    # 101 and 102 share rank 1, 103 is rank 3.
    body = client.get("/awards").data.decode()
    assert 'name="bib" value="101"' in body
    assert 'name="bib" value="102"' in body
    assert 'name="bib" value="103"' in body
    first = award(client, "101", 1, follow=True)
    second = award(client, "102", 1, follow=True)
    assert "已发放金牌" in first.data.decode()
    assert "已发放金牌" in second.data.decode()
    rows = stored_awards(client)
    assert sorted((row.bib, row.rank) for row in rows) == [("101", 1), ("102", 1)]


def test_only_top_three_medals_exist(client):
    settle_podium(client, fourth="104")
    # 104 is a settled 4th place: not offered, and a forged rank is refused.
    body = client.get("/awards").data.decode()
    assert 'name="bib" value="104"' not in body
    response = award(client, "104", 3, follow=True)
    assert "不在前三名" in response.data.decode()
    assert stored_awards(client) == []


def test_pending_rank_is_refused_with_reason_and_nothing_stored(client):
    register(client, "101", "102", "103")
    judge(client, "101", "102", A_FIRST)
    # 101 is (1,2): not settled.
    response = award(client, "101", 1, follow=True)
    body = response.data.decode()
    assert "尚未确定" in body
    assert "发奖未登记" in body
    assert stored_awards(client) == []


def test_rank_changed_between_page_and_submit_is_refused(client):
    settle_podium(client)
    # The page confirmed rank 1.  Retract 101<102, then re-judge so that
    # 101 is still settled but now at rank 2 (102 < 101 < 103).
    client.post("/records/1/delete")
    judge(client, "102", "101", A_FIRST)
    judge(client, "101", "103", A_FIRST)
    response = award(client, "101", 1, follow=True)
    body = response.data.decode()
    assert "名次已由第 1 名变为" in body
    assert "与页面确认的名次不一致" in body
    assert stored_awards(client) == []


def test_second_unreturned_medal_is_refused(client):
    settle_podium(client)
    award(client, "101", 1)
    body = award(client, "101", 1, follow=True).data.decode()
    assert "已有未归还的金牌" in body
    assert "原记录保持不变" in body
    assert len(stored_awards(client)) == 1


def test_award_for_unregistered_bib_is_refused(client):
    settle_podium(client)
    body = award(client, "999", 1, follow=True).data.decode()
    assert "尚未登记参赛号码" in body
    assert stored_awards(client) == []


def test_invalid_rank_input_is_refused(client):
    settle_podium(client)
    for rank in ["0", "4", "x", ""]:
        body = award(client, "101", rank, follow=True).data.decode()
        assert "奖牌只发给第 1 至第 3 名" in body
    assert stored_awards(client) == []


def test_stale_award_is_kept_and_flagged_when_rank_changes(client):
    settle_podium(client, fourth="104")
    award(client, "102", 2)  # silver, #1
    # A new judgment puts 104 ahead of the whole podium: 102 drops to rank 3,
    # still settled but no longer matching the silver.
    judge(client, "104", "101", A_FIRST)
    body = client.get("/awards").data.decode()
    rows = stored_awards(client)
    assert len(rows) == 1 and rows[0].id == 1 and not rows[0].returned
    assert "名次已变" in body
    assert "需收回" in body
    assert "#1" in body


def test_stale_award_is_flagged_when_rank_becomes_pending(client):
    settle_podium(client)
    award(client, "102", 2)
    # 101<102 and 102<103; retract 101<102 -> 102's place is no longer settled.
    client.post("/records/1/delete")
    body = client.get("/awards").data.decode()
    assert "名次重新待定" in body
    assert "需收回" in body
    rows = stored_awards(client)
    assert len(rows) == 1 and rows[0].returned is False


def test_new_award_is_blocked_while_stale_medal_is_out(client):
    settle_podium(client)
    award(client, "101", 1)
    # 101 becomes pending but its gold is still out: no second medal.
    client.post("/records/1/delete")
    body = client.get("/awards").data.decode()
    assert "名次重新待定" in body
    body = award(client, "101", 1, follow=True).data.decode()
    assert "已有未归还的金牌" in body
    assert "原记录保持不变" in body
    assert len(stored_awards(client)) == 1


def test_second_unreturned_medal_blocks_candidate(client):
    settle_podium(client, fourth="104")
    award(client, "102", 2)  # silver
    # 104 < 101 < 102 < 103: 102 is still settled on the podium at rank 3,
    # but its silver no longer matches, so re-awarding must wait for a return.
    judge(client, "104", "101", A_FIRST)
    body = client.get("/awards").data.decode()
    assert "名次已变" in body
    assert "已发奖牌未归还" in body


def test_return_marks_only_the_target_record(client):
    settle_podium(client)
    award(client, "101", 1)  # #1
    # Make #1 stale and return it.
    client.post("/records/1/delete")
    body = return_award(client, 1, follow=True).data.decode()
    assert "已收回发奖记录 #1" in body
    rows = stored_awards(client)
    assert rows[0].returned and rows[0].id == 1


def test_return_then_rejudge_reports_eligibility(client):
    settle_podium(client)
    award(client, "101", 1)
    # Change: 102 first, 101 second (101<103 still holds).
    client.post("/records/1/delete")
    judge(client, "102", "101", A_FIRST)
    judge(client, "101", "103", A_FIRST)
    body = return_award(client, 1, follow=True).data.decode()
    assert "已收回发奖记录 #1" in body
    assert "可重新发放银牌" in body
    # And the re-award at the new settled rank is accepted.
    body = award(client, "101", 2, follow=True).data.decode()
    assert "已发放银牌" in body
    rows = stored_awards(client)
    assert [(r.id, r.rank, r.medal, r.returned) for r in rows] == [
        (1, 1, "金牌", True),
        (2, 2, "银牌", False),
    ]


def test_return_reports_ineligibility_when_still_pending(client):
    settle_podium(client)
    award(client, "101", 1)
    client.post("/records/1/delete")
    body = return_award(client, 1, follow=True).data.decode()
    assert "暂不符合发奖条件" in body
    assert stored_awards(client)[0].returned


def test_duplicate_return_cannot_mark_a_later_medal(client):
    settle_podium(client)
    award(client, "101", 1)  # #1
    client.post("/records/1/delete")  # 101 pending -> #1 stale
    return_award(client, 1)  # #1 returned
    judge(client, "102", "101", A_FIRST)  # 102 first
    judge(client, "101", "103", A_FIRST)  # 101 settled at rank 2
    award(client, "101", 2)  # #2 unreturned
    # Repeat the old return submission: it must only refer to #1.
    body = return_award(client, 1, follow=True).data.decode()
    assert "已收回" in body and "重复提交" in body
    rows = stored_awards(client)
    assert rows[0].id == 1 and rows[0].returned is True
    assert rows[1].id == 2 and rows[1].returned is False, "later medal must stay unreturned"


def test_return_missing_record_changes_nothing(client):
    settle_podium(client)
    award(client, "101", 1)
    body = return_award(client, 99, follow=True).data.decode()
    assert "不存在" in body
    assert not stored_awards(client)[0].returned


def test_concurrent_double_confirm_records_one_medal(tmp_path):
    database = str(tmp_path / "race.sqlite3")
    application = app_module.create_app(database)
    with application.test_client() as setup:
        settle_podium(setup)

    results: list[int] = []
    lock = threading.Lock()

    def hit():
        with application.test_client() as worker:
            response = worker.post("/awards", data={"bib": "101", "rank": 1})
            with lock:
                results.append(response.status_code)

    threads = [threading.Thread(target=hit) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    with application.app_context():
        rows = app_module.load_awards(app_module.get_db())
    assert len(rows) == 1, f"expected one medal, got {rows}"
    assert all(status == 302 for status in results)


def test_blocked_candidate_shows_disabled_button_not_a_form(client):
    settle_podium(client)
    award(client, "102", 2)
    # 102 keeps a settled podium place but its silver is stale; it must be
    # flagged, and its issue button disabled (no second medal form).
    register(client, "104")
    judge(client, "104", "101", A_FIRST)  # 104 first; 102 drops to rank 3
    body = client.get("/awards").data.decode()
    assert "名次已变" in body
    assert "已发奖牌未归还" in body
    assert 'disabled' in body
    # 102 is still on the settled podium (rank 3) but offered no issue form.
    assert 'name="bib" value="102"' not in body
    assert "名次已变" in body and "102" in body


def test_stale_awards_are_listed_before_returned_history(client):
    settle_podium(client, fourth="104")
    award(client, "101", 1)  # #1
    award(client, "102", 2)  # #2
    # Make #1 stale by pushing 101 out of its settled place, and return it.
    client.post("/records/1/delete")
    client.post("/awards/1/return")
    # Make #2 stale while leaving it unreturned.
    judge(client, "104", "101", A_FIRST)
    body = client.get("/awards").data.decode()
    stale = body.index("名次已变")
    returned = body.index("已收回，记录留档")
    assert stale < returned


def test_judge_retract_still_work_alongside_awards(client):
    settle_podium(client)
    award(client, "102", 2)
    # Judges keep registering and retracting normally.
    response = judge(client, "103", "102", A_FIRST)
    assert response.status_code == 409
    body = client.post("/records/2/delete", follow_redirects=True).data.decode()
    assert "已撤回判定 #2" in body
    assert len(stored_awards(client)) == 1
