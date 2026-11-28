"""Self-test: tie, retraction, conflict over real HTTP.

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

print(json.dumps({"passed": sum(1 for _,ok,_ in results if ok), "total": len(results)}))
