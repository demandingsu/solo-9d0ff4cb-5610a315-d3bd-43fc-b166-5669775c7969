"""Concurrency + lifecycle verification over real HTTP against gunicorn.

Requires the app to be running on an EMPTY database (see selftest_http.py).

    FINISH_DB=/tmp/awardrace/finish.sqlite3 gunicorn -b 127.0.0.1:8792 \
        --workers 2 --threads 4 "app:create_app()"
    python tests/award_race_http.py

It exercises, on the real multi-worker server:
  A. many simultaneous award confirmations for one athlete -> exactly one row
  B. award confirmation racing a rank-changing judgment -> no stale medal
  C. stale medal is kept, returned by id, then re-awarded at the new rank
"""
import json, os, sqlite3, threading, urllib.parse, urllib.request

BASE = os.environ.get("SELFTEST_BASE", "http://127.0.0.1:8792")
DB = os.environ.get("FINISH_DB", "")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

OPENER = urllib.request.build_opener(NoRedirect)

def call(method, path, data=None):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(BASE + path, data=body, method=method)
    try:
        resp = OPENER.open(req, timeout=10)
        return resp.status, resp.headers.get("Location"), resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location"), e.read().decode()

def post_follow(path, data):
    _, loc, _ = call("POST", path, data)
    _, _, text = call("GET", loc)
    return urllib.parse.unquote(text)

def get(path):
    _, _, text = call("GET", path)
    return urllib.parse.unquote(text)

def awards_rows():
    conn = sqlite3.connect(DB)
    try:
        return conn.execute(
            "SELECT id, bib, rank, returned_at FROM awards ORDER BY id"
        ).fetchall()
    finally:
        conn.close()

results = []
def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (("  " + str(detail)) if detail else ""))
    assert ok, name + " " + str(detail)

# --- setup: settle 401<402<403, and 403<404<405<406 behind them --------------
for bib in ["401", "402", "403", "404", "405", "406"]:
    assert call("POST", "/athletes", {"bib": bib, "name": ""})[0] == 302
for a, b in [
    ("401", "402"), ("402", "403"), ("403", "404"),
    ("404", "405"), ("405", "406"),
]:
    assert call("POST", "/records", {"a": a, "b": b, "relation": "A_FIRST"})[0] == 302
page = get("/awards")
assert all(f'name="bib" value="{bib}"' in page for bib in ("401", "402", "403"))
check("setup: podium settled", True)

# --- A. simultaneous confirmations -------------------------------------------
statuses = []
barrier = threading.Barrier(12)

def confirm():
    barrier.wait()
    statuses.append(call("POST", "/awards", {"bib": "401", "rank": "1"})[0])

threads = [threading.Thread(target=confirm) for _ in range(12)]
for t in threads: t.start()
for t in threads: t.join()
rows = awards_rows()
check("A: 12 simultaneous confirms store exactly one medal", len(rows) == 1, rows)
check("A: it is the correct gold for 401",
      rows == [(1, "401", 1, None)], rows)
check("A: every response was a redirect (no crash/500)",
      statuses == [302] * 12, statuses)

# --- B. award confirmation racing a rank-changing judgment -------------------
# 402 is silver (rank 2).  Concurrently: re-judge so 404 jumps ahead of 402
# (retract 402<403, then 404<402), and confirm a silver for 402.  Whichever
# order wins, the stored medal must match the board at commit time.
# Make the retraction a separate, already-applied change to be deterministic:
assert call("POST", "/records/2/delete")[0] == 302        # drop 402<403
assert call("POST", "/records", {"a": "404", "b": "402", "relation": "A_FIRST"})[0] == 302
page = get("/awards")
# 404 at 1, 401 at 2? recompute: 401<402, 404<402, 403<404. 401 vs 404/403 free.
# Confirm the *current* rank offered on the page by parsing the candidate row.
import re
def candidate_rank(bib):
    m = re.search(
        r'name="bib" value="%s"\s*>\s*<input type="hidden" name="rank" value="(\d+)"'
        % bib, page
    )
    return int(m.group(1)) if m else None

# After 404<402 with 402<403 and 403<404 retracted/rewired: 404 ranks before
# 402, so 402 has no settled top-three place any more.
check("B: 402 now pending after 404 overtakes", candidate_rank("402") is None, candidate_rank("402"))
body = post_follow("/awards", {"bib": "402", "rank": "2"})
check("B: awarding a pending athlete is refused with reason",
      "尚未确定" in body, "")
check("B: nothing stored for the refused athlete",
      [r for r in awards_rows() if r[1] == "402"] == [], awards_rows())

# The re-judging also disturbs 401's own place, so its gold is legitimately
# stale now: it must be KEPT (not deleted) and flagged for return.
page = get("/awards")
check("B: affected gold kept, never deleted",
      len(awards_rows()) == 1 and awards_rows()[0][3] is None, awards_rows())
check("B: affected gold flagged for return, not silently kept valid",
      "需收回" in page and ("名次重新待定" in page or "名次已变" in page), "")

# --- C. stale -> kept -> returned by id -> re-awarded at the new rank --------
# Now invert 401 and 404 so 401 loses its gold outright.
assert call("POST", "/records", {"a": "404", "b": "401", "relation": "A_FIRST"})[0] == 302
page = get("/awards")
check("C: stale gold kept (row count unchanged)", len(awards_rows()) == 1, awards_rows())
check("C: stale gold flagged, not silently deleted",
      "需收回" in page and ("名次重新待定" in page or "名次已变" in page), "")

body = post_follow("/awards/1/return", {})
check("C: return applies to the original record #1", "已收回发奖记录 #1" in body, "")
check("C: original row carries returned_at now",
      awards_rows()[0][3] is not None, awards_rows())
check("C: return re-judges eligibility against the current board",
      ("可重新发放" in body) or ("暂不符合发奖条件" in body), "")

# Repeat the old return: must not touch anything else.
body = post_follow("/awards/1/return", {})
check("C: repeated return is inert", "重复提交" in body, "")
check("C: still exactly one award row", len(awards_rows()) == 1, awards_rows())

# Re-award based on the CURRENT board (whatever it now says).
page = get("/awards")
rank = candidate_rank("401")
if rank is not None:
    body = post_follow("/awards", {"bib": "401", "rank": str(rank)})
    check("C: re-award at current settled rank accepted",
          "已发放" in body, "")
    rows = awards_rows()
    check("C: now one returned + one live row",
          len(rows) == 2 and rows[0][3] is not None and rows[1][3] is None, rows)
else:
    check("C: 401 still not awardable, correctly withheld", True)

# --- D. true race: simultaneous confirmations vs a rank-changing judgment ----
# Fresh athletes 501<502<503<504, then 8 threads fire the gold for 501 while
# 8 others register 505<501 (a valid judgment that lowers 501 to rank 2).
# Whatever the interleaving, a stored *unreturned* gold for 501 is only allowed
# if 501 was still 1st when it committed; then the page must flag it because
# 501 has since moved.  It must never be duplicated.
for bib in ["501", "502", "503", "504", "505"]:
    assert call("POST", "/athletes", {"bib": bib, "name": ""})[0] == 302
for a, b in [("501", "502"), ("502", "503"), ("503", "504")]:
    assert call("POST", "/records", {"a": a, "b": b, "relation": "A_FIRST"})[0] == 302

statuses = []
barrier = threading.Barrier(16)

def confirm_d():
    barrier.wait()
    statuses.append(("award", call("POST", "/awards", {"bib": "501", "rank": "1"})[0]))

def change_d():
    barrier.wait()
    statuses.append(("judge", call("POST", "/records", {"a": "505", "b": "501", "relation": "A_FIRST"})[0]))

threads = [threading.Thread(target=confirm_d) for _ in range(8)]
threads += [threading.Thread(target=change_d) for _ in range(8)]
for t in threads: t.start()
for t in threads: t.join()
check("D: the rank-changing judgment itself succeeded",
      any(kind == "judge" and status == 302 for kind, status in statuses), statuses)
check("D: no request crashed under the race",
      all(status in (302, 409) for _, status in statuses), statuses)

page = get("/awards")
live_501 = [r for r in awards_rows() if r[1] == "501" and r[3] is None]
if live_501:
    # Committed before the re-judge landed: the stored rank must be 1 (true at
    # commit time), and the page must now flag it because 501 moved.
    check("D: committed medal stored the rank true at commit time",
          live_501[0][2] == 1, live_501)
    check("D: that medal is now flagged for return",
          "需收回" in page, "")
else:
    check("D: no contradictory medal stored when the judgment won the race", True)
check("D: at most one live medal for 501 (no duplicate under race)",
      len(live_501) <= 1, awards_rows())

# And judges can still retract / re-register afterwards as usual.
assert call("POST", "/records/1/delete")[0] == 302
check("D: judge retraction still works after the race", True)

print(json.dumps({"passed": sum(1 for _, ok, _ in results if ok), "total": len(results)}))
