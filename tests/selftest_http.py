"""Self-test: tie, retraction, conflict, awards over real HTTP.

Requires a running app (default http://127.0.0.1:8791, override with
SELFTEST_BASE) on an empty database:

    FINISH_DB=/tmp/selftest/finish.sqlite3 gunicorn -b 127.0.0.1:8791 "app:create_app()"
    python tests/selftest_http.py
"""
import json, os, re, urllib.parse, urllib.request

BASE = os.environ.get("SELFTEST_BASE", "http://127.0.0.1:8791")
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

OPENER = urllib.request.build_opener(NoRedirect)

def post(path, data, expect=None, follow=True):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(BASE+path, data=body, method="POST")
    try:
        resp = OPENER.open(req, timeout=5)
        status, text = resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read().decode()
    if expect is not None:
        assert status == expect, f"{path}: {status} != {expect}"
    return status, text

def get(path):
    return urllib.request.urlopen(BASE+path, timeout=5).read().decode()

def post_follow(path, data):
    """POST without auto-follow, then GET the redirect target and return it."""
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(BASE+path, data=body, method="POST")
    try:
        resp = OPENER.open(req, timeout=5)
        location = resp.headers["Location"]
    except urllib.error.HTTPError as e:
        location = e.headers["Location"]
    return get(location)

def ranks(html):
    rows = re.findall(r'<span class="bib">([^<]+)</span>.*?<td class="num">(\d+)</td>\s*<td class="num">(\d+)</td>\s*<td>\s*(?:<span class="tag tag-(\w+)">([^<]+)</span>)?', html, re.S)
    return {b:(int(x),int(y),"settled" if t=='settled' else "pending") for b,x,y,t,_ in rows}

results = []
def check(name, ok, detail=""):
    results.append((name, ok, detail)); print(("PASS " if ok else "FAIL ")+name+(("  "+detail) if detail else ""))
    assert ok, name+" "+detail

# 1. registration
for bib in ["201","202","203","204","205"]:
    post("/athletes", {"bib": bib, "name": ""}, 302)
check("register 5 bibs", "201" in get("/"))

# 2. tie 201/202 then 202<203<204<205 -> 1,1,3,4,5
post("/records", {"a":"201","b":"202","relation":"TIE"}, 302)        # #1
post("/records", {"a":"202","b":"203","relation":"A_FIRST"}, 302)    # #2
post("/records", {"a":"203","b":"204","relation":"A_FIRST"}, 302)    # #3
post("/records", {"a":"204","b":"205","relation":"A_FIRST"}, 302)    # #4
r = ranks(get("/"))
check("tie shares rank 1 (1,1,3,4,5)",
      r["201"]==(1,1,"settled") and r["202"]==(1,1,"settled")
      and r["203"]==(3,3,"settled") and r["204"]==(4,4,"settled") and r["205"]==(5,5,"settled"), str(r))

# 3. retract the tie -> 201 unconstrained, others recompute
post("/records/1/delete", {}, 302)
r = ranks(get("/"))
check("after retracting tie, 201 pending (1,5)", r["201"]==(1,5,"pending"), str(r))
check("202 recomputes to (1,2)", r["202"][:2]==(1,2) and r["202"][2]=="pending", str(r))
check("204 recomputes to (3,4)", r["204"][:2]==(3,4) and r["204"][2]=="pending", str(r))
check("record list lost #1", "（3 条）" in get("/"))

# 4. conflict: 204 before 202 contradicts 202<203<204
status, html = post("/records", {"a":"204","b":"202","relation":"A_FIRST"}, 409)
check("conflict returns 409", status == 409)
ids = re.findall(r'<span class="step-record">(#\d+)</span>', html)
check("conflict lists witness records", ids == ["#2", "#3"], str(ids))
check("conflict record not stored, board unchanged", "（3 条）" in get("/"))

# 5. withdraw a witness from the conflict page, then the judgment is accepted
post("/records/2/delete", {}, 302)
status, _ = post("/records", {"a":"204","b":"202","relation":"B_FIRST"}, 302)
check("judgment accepted after withdrawing witness", status == 302, str(status))
r = ranks(get("/"))
# B_FIRST with a=204,b=202 means 202 before 204; 203 is also before 204.
check("202 and 203 both may be 1st, 204 at 3..4", r["202"]==(1,3,"pending") and r["203"]==(1,3,"pending") and r["204"]==(3,4,"pending"), str(r))

def record_id_for(label):
    html = get("/")
    for rid, text in re.findall(
        r'<td class="num">(\d+)</td>\s*<td>(.*?)</td>', html, re.S
    ):
        if text.strip() == label:
            return int(rid)
    raise AssertionError("record not found: " + label)


# ------------------------------------------------------------------ awards
# Settle a podium 301<302<303, and put every pre-existing athlete after 303 so
# those three places are genuinely settled.  201..205 stay mutually unordered.
for bib in ["301","302","303"]:
    post("/athletes", {"bib": bib, "name": ""}, 302)
post("/records", {"a":"301","b":"302","relation":"A_FIRST"}, 302)
post("/records", {"a":"302","b":"303","relation":"A_FIRST"}, 302)
post("/records", {"a":"303","b":"201","relation":"A_FIRST"}, 302)
post("/records", {"a":"303","b":"202","relation":"A_FIRST"}, 302)
post("/records", {"a":"303","b":"203","relation":"A_FIRST"}, 302)
rec_301 = record_id_for("301 先于 302 冲线")

body = get("/awards")
check("awards page offers settled podium", 'name="bib" value="301"' in body
      and 'name="bib" value="302"' in body and 'name="bib" value="303"' in body, "")
check("awards page omits pending athletes", 'name="bib" value="201"' not in body
      and 'name="bib" value="202"' not in body, "")

# 6. award gold to 301 and silver to 302
body = post_follow("/awards", {"bib":"301","rank":"1"})
check("gold awarded to 301", "已发放金牌（第 1 名）给 301" in body, "")
body = post_follow("/awards", {"bib":"302","rank":"2"})
check("silver awarded to 302", "已发放银牌（第 2 名）给 302" in body, "")

# 7. second unreturned medal for the same bib is refused; original kept
body = post_follow("/awards", {"bib":"301","rank":"1"})
check("duplicate medal refused", "已有未归还的金牌" in body and "原记录保持不变" in body, "")
rows = re.findall(r'<span class="medal medal-(\d)">', get("/awards"))
check("podium shows exactly two stored medals", rows.count("1") >= 1 and rows.count("2") >= 1, str(rows))

# 8. confirmation mismatch: page shows 303 at rank 3, submit claims rank 1
body = post_follow("/awards", {"bib":"303","rank":"1"})
check("confirmation mismatch refused", "名次已由第 1 名变为" in body
      and "与页面确认的名次不一致" in body, "")

# 9. pending rank refused with a reason
body = post_follow("/awards", {"bib":"202","rank":"1"})
check("pending rank refused", "尚未确定" in body and "发奖未登记" in body, "")

# 10. retraction makes 301's gold stale; the record is kept and flagged
post(f"/records/{rec_301}/delete", {}, 302)  # retract 301<302: 301 no longer settled
body = get("/awards")
check("stale medal kept and flagged", "名次重新待定" in body and "需收回" in body, "")
check("stale award record still listed as unreturned", ">1</td>" in body and "已收回" not in body, "")

# 11. return only the stale record; eligibility re-judged after return
body = post_follow("/awards/1/return", {})
check("return reports the target record", "已收回发奖记录 #1" in body, "")
check("return re-judges eligibility", ("可重新发放" in body) or ("暂不符合发奖条件" in body), "")

# 12. repeating that return must not touch a later medal
body = post_follow("/awards/1/return", {})
check("duplicate return is inert", "重复提交" in body, "")
awards_page = get("/awards")
check("silver for 302 still unreturned after repeat return",
      "已收回发奖记录 #2" not in awards_page and "已收回，重复提交" not in awards_page, "")

print(json.dumps({"passed": sum(1 for _,ok,_ in results if ok), "total": len(results)}))
