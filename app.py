"""Finish-line judgment web app.

Judges register bibs, then record pairwise decisions (who crossed the line
first, or a tie).  Any judgment can be retracted.  Standings are recomputed
from the remaining judgments; tied athletes share a rank and the next rank
skips by the tie-group size (1, 1, 3...).

Run locally:   python app.py
Run in Docker: docker compose up --build
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

from flask import (
    Flask,
    current_app,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from ranking import (
    A_FIRST,
    B_FIRST,
    RELATIONS,
    TIE,
    InconsistentRecords,
    Record,
    Standings,
    compute_standings,
    find_conflict,
    tie_is_implied,
)

DATABASE = os.environ.get("FINISH_DB", "/data/finish.sqlite3")
MAX_BIB_LEN = 32
MAX_NAME_LEN = 64
# A medal is only ever handed out for a settled place in the top three.
TOP_AWARD_RANK = 3
MEDALS = {1: "金牌", 2: "银牌", 3: "铜牌"}


def create_app(database: str | None = None) -> Flask:
    app = Flask(__name__)
    app.config["DATABASE"] = database or DATABASE
    app.config["SECRET_KEY"] = os.environ.get(
        "FINISH_SECRET", "finish-line-local-dev-key"
    )

    app.teardown_appcontext(close_db)
    app.register_error_handler(InconsistentRecords, _stored_records_broken)

    ensure_db(app.config["DATABASE"])

    @app.context_processor
    def _inject_notice():
        return {"notice": _notice_from_args()}

    register_routes(app)
    return app


# --------------------------------------------------------------------------- DB


def _connect(database: str) -> sqlite3.Connection:
    directory = os.path.dirname(os.path.abspath(database))
    os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(database, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS athletes (
            bib TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            a TEXT NOT NULL REFERENCES athletes(bib),
            b TEXT NOT NULL REFERENCES athletes(bib),
            relation TEXT NOT NULL
                CHECK (relation IN ('A_FIRST', 'B_FIRST', 'TIE')),
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS awards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bib TEXT NOT NULL REFERENCES athletes(bib),
            rank INTEGER NOT NULL CHECK (rank BETWEEN 1 AND 3),
            medal TEXT NOT NULL,
            awarded_at TEXT NOT NULL,
            returned_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS awards_one_unreturned_per_bib
            ON awards(bib) WHERE returned_at IS NULL;
        """
    )
    conn.commit()


def ensure_db(database: str) -> None:
    """Create the schema if missing (idempotent, safe for multiple workers)."""
    conn = _connect(database)
    try:
        _init_db(conn)
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = _connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exception=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def _stored_records_broken(error: InconsistentRecords):
    return (
        render_template(
            "error.html",
            title="无法计算名次",
            message=str(error),
            detail="存储的判定记录互相矛盾，请撤回造成矛盾的判定后重试。",
        ),
        500,
    )


# -------------------------------------------------------------------- helpers


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_bib(value: str | None) -> str | None:
    if value is None:
        return None
    bib = value.strip()
    if not bib or len(bib) > MAX_BIB_LEN or any(ch.isspace() for ch in bib):
        return None
    return bib.upper()


def _normalize_name(value: str | None) -> str:
    return (value or "").strip()[:MAX_NAME_LEN]


def load_athletes(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT bib, name FROM athletes ORDER BY bib").fetchall()
    return [dict(row) for row in rows]


def load_records(conn: sqlite3.Connection) -> list[Record]:
    rows = conn.execute(
        "SELECT id, a, b, relation FROM records ORDER BY id"
    ).fetchall()
    return [
        Record(id=row["id"], a=row["a"], b=row["b"], relation=row["relation"])
        for row in rows
    ]


def _format_relation(a: str, b: str, relation: str) -> str:
    if relation == A_FIRST:
        return f"{a} 先于 {b} 冲线"
    if relation == B_FIRST:
        return f"{b} 先于 {a} 冲线"
    return f"{a} 与 {b} 判为并列"


def record_label(record: Record) -> str:
    return _format_relation(record.a, record.b, record.relation)


def build_standings(athletes: list[dict], records: list[Record]) -> Standings:
    return compute_standings([athlete["bib"] for athlete in athletes], records)


def _redirect_with_notice(kind: str, message: str):
    return redirect(url_for("index", notice=kind, message=message))


def _redirect_awards(kind: str, message: str):
    return redirect(url_for("awards", notice=kind, message=message))


# --------------------------------------------------------------------- awards


@dataclass(frozen=True)
class Award:
    id: int
    bib: str
    rank: int
    medal: str
    awarded_at: str
    returned_at: str | None

    @property
    def returned(self) -> bool:
        return self.returned_at is not None


def load_awards(conn: sqlite3.Connection) -> list[Award]:
    rows = conn.execute(
        "SELECT id, bib, rank, medal, awarded_at, returned_at "
        "FROM awards ORDER BY id"
    ).fetchall()
    return [
        Award(
            id=row["id"],
            bib=row["bib"],
            rank=row["rank"],
            medal=row["medal"],
            awarded_at=row["awarded_at"],
            returned_at=row["returned_at"],
        )
        for row in rows
    ]


def award_state(award: Award, standings: Standings, names: dict[str, str]) -> dict:
    """Compare a stored award with the standings computed right now.

    An unreturned medal is only valid while its athlete still holds the same
    settled place (and that place is still a podium place).  Otherwise the
    award record is kept untouched but flagged for return.
    """
    group = standings.by_bib.get(award.bib)
    current = None
    if group is not None and group.settled:
        current = group.best
    if award.returned:
        state, hint = "returned", "奖牌已收回，记录留档。"
    elif group is None:
        state, hint = "stale", "该选手当前不在榜单上，原奖牌需收回。"
    elif not group.settled:
        state, hint = (
            "stale",
            f"名次重新待定（当前第 {group.best}–{group.worst} 名），原奖牌需收回。",
        )
    elif current != award.rank:
        state, hint = (
            "stale",
            f"名次已变（当前已定第 {current} 名，奖牌对应第 {award.rank} 名），原奖牌需收回。",
        )
    else:
        state, hint = "valid", f"与当前第 {award.rank} 名一致。"
    return {
        "award": award,
        "state": state,
        "hint": hint,
        "current_rank": current,
        "name": names.get(award.bib, ""),
    }


def podium_candidates(standings: Standings, names: dict[str, str]) -> list[dict]:
    """Settled top-three athletes, each carrying the place the page confirms."""
    candidates = []
    for group in standings.groups:
        if not group.settled or group.best > TOP_AWARD_RANK:
            continue
        for bib in group.members:
            candidates.append(
                {
                    "bib": bib,
                    "name": names.get(bib, ""),
                    "rank": group.best,
                    "medal": MEDALS[group.best],
                    "tied": len(group.members) > 1,
                }
            )
    return candidates



def _notice_from_args():
    kind = request.args.get("notice")
    message = request.args.get("message")
    if kind in {"ok", "error"} and message:
        return {"kind": kind, "message": message}
    return None


# --------------------------------------------------------------------- routes


def _same_meaning(left: Record, right: Record) -> bool:
    """Two judgments express the same ordering, regardless of a/b order."""
    if (left.relation == TIE) != (right.relation == TIE):
        return False
    if left.relation == TIE:
        return {left.a, left.b} == {right.a, right.b}
    return left.winner_loser() == right.winner_loser()


def register_routes(app: Flask) -> None:
    @app.get("/")
    def index():
        db = get_db()
        athletes = load_athletes(db)
        records = load_records(db)
        standings = build_standings(athletes, records)
        names = {athlete["bib"]: athlete["name"] for athlete in athletes}
        return render_template(
            "index.html",
            athletes=athletes,
            records=records,
            standings=standings,
            names=names,
            record_label=record_label,
            format_relation=_format_relation,
        )

    @app.post("/athletes")
    def add_athlete():
        bib = _normalize_bib(request.form.get("bib"))
        name = _normalize_name(request.form.get("name"))
        if bib is None:
            return _redirect_with_notice(
                "error", "参赛号码无效：不能为空、不能含空格、最长 32 个字符。"
            )
        db = get_db()
        existing = db.execute(
            "SELECT bib, name FROM athletes WHERE bib = ?", (bib,)
        ).fetchone()
        if existing is not None:
            if name and existing["name"] != name:
                db.execute("UPDATE athletes SET name = ? WHERE bib = ?", (name, bib))
                db.commit()
                return _redirect_with_notice("ok", f"选手 {bib} 的姓名已更新。")
            return _redirect_with_notice("error", f"参赛号码 {bib} 已存在。")
        db.execute(
            "INSERT INTO athletes (bib, name, created_at) VALUES (?, ?, ?)",
            (bib, name, _now()),
        )
        db.commit()
        suffix = f"（{name}）" if name else ""
        return _redirect_with_notice("ok", f"已登记参赛号码 {bib}{suffix}。")

    @app.post("/records")
    def add_record():
        bib_a = _normalize_bib(request.form.get("a"))
        bib_b = _normalize_bib(request.form.get("b"))
        relation = request.form.get("relation", "")
        if bib_a is None or bib_b is None:
            return _redirect_with_notice("error", "两端的参赛号码都必须填写。")
        if bib_a == bib_b:
            return _redirect_with_notice("error", "两名选手的参赛号码不能相同。")
        if relation not in RELATIONS:
            return _redirect_with_notice("error", "判定类型无效。")

        db = get_db()
        # Serialize validate-and-insert: two concurrent judgments could each
        # pass validation against the same snapshot and then form a cycle.
        db.execute("BEGIN IMMEDIATE")
        try:
            registered = {
                row["bib"]
                for row in db.execute(
                    "SELECT bib FROM athletes WHERE bib IN (?, ?)", (bib_a, bib_b)
                ).fetchall()
            }
            missing = sorted({bib_a, bib_b} - registered)
            if missing:
                db.rollback()
                return _redirect_with_notice(
                    "error", "尚未登记参赛号码：" + "、".join(missing) + "。"
                )

            existing = load_records(db)
            candidate = Record(id=0, a=bib_a, b=bib_b, relation=relation)
            duplicate = next(
                (record for record in existing if _same_meaning(record, candidate)),
                None,
            )
            if duplicate is not None:
                db.rollback()
                return _redirect_with_notice(
                    "error", f"同样的判定已经存在（#{duplicate.id}），未重复登记。"
                )

            conflict = find_conflict(existing, candidate)
            if conflict is not None:
                db.rollback()
                return render_conflict(conflict)

            if candidate.relation == TIE and tie_is_implied(existing, candidate):
                db.rollback()
                return _redirect_with_notice(
                    "error",
                    f"{bib_a} 与 {bib_b} 已经通过已有并列判定成为同一并列组，无需再登记并列。",
                )

            db.execute(
                "INSERT INTO records (a, b, relation, created_at) VALUES (?, ?, ?, ?)",
                (bib_a, bib_b, relation, _now()),
            )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return _redirect_with_notice(
            "ok", f"已登记判定：{_format_relation(bib_a, bib_b, relation)}。"
        )

    @app.post("/records/<int:record_id>/delete")
    def delete_record(record_id: int):
        db = get_db()
        row = db.execute(
            "SELECT id, a, b, relation FROM records WHERE id = ?", (record_id,)
        ).fetchone()
        if row is None:
            return _redirect_with_notice(
                "error", f"判定 #{record_id} 不存在，可能已被撤回。"
            )
        db.execute("DELETE FROM records WHERE id = ?", (record_id,))
        db.commit()
        label = _format_relation(row["a"], row["b"], row["relation"])
        return _redirect_with_notice(
            "ok", f"已撤回判定 #{record_id}（{label}），名次已按其余判定重排。"
        )

    # ------------------------------------------------------------------ awards

    @app.get("/awards")
    def awards():
        db = get_db()
        athletes = load_athletes(db)
        names = {athlete["bib"]: athlete["name"] for athlete in athletes}
        standings = build_standings(athletes, load_records(db))
        candidates = podium_candidates(standings, names)
        stored = load_awards(db)
        unreturned = {award.bib: award for award in stored if not award.returned}
        rows = [award_state(award, standings, names) for award in stored]
        # Unreturned medals that need taking back come first, then valid ones,
        # then the archived (already returned) history.
        order = {"stale": 0, "valid": 1, "returned": 2}
        rows.sort(key=lambda row: order[row["state"]])
        for candidate in candidates:
            hand_out = unreturned.get(candidate["bib"])
            candidate["blocked_by"] = hand_out
        return render_template(
            "awards.html",
            candidates=candidates,
            award_rows=rows,
        )

    @app.post("/awards")
    def add_award():
        bib = _normalize_bib(request.form.get("bib"))
        raw_rank = request.form.get("rank", "").strip()
        if bib is None:
            return _redirect_awards("error", "参赛号码无效，未发奖。")
        if not raw_rank.isdigit() or not 1 <= int(raw_rank) <= TOP_AWARD_RANK:
            return _redirect_awards("error", "奖牌只发给第 1 至第 3 名，名次无效。")
        confirmed_rank = int(raw_rank)
        medal = MEDALS[confirmed_rank]

        db = get_db()
        # Serialize check-and-insert so two simultaneous confirmations cannot
        # both pass the "no unreturned medal" check and record twice.
        db.execute("BEGIN IMMEDIATE")
        try:
            athlete = db.execute(
                "SELECT bib FROM athletes WHERE bib = ?", (bib,)
            ).fetchone()
            if athlete is None:
                db.rollback()
                return _redirect_awards(
                    "error", f"尚未登记参赛号码 {bib}，未发奖。"
                )

            existing = db.execute(
                "SELECT id, rank, medal FROM awards "
                "WHERE bib = ? AND returned_at IS NULL",
                (bib,),
            ).fetchone()
            if existing is not None:
                db.rollback()
                return _redirect_awards(
                    "error",
                    f"{bib} 已有未归还的{existing['medal']}（第 {existing['rank']} 名，"
                    f"发奖记录 #{existing['id']}），请先收回后再发奖；原记录保持不变。",
                )

            names = {
                row["bib"]: row["name"]
                for row in db.execute("SELECT bib, name FROM athletes").fetchall()
            }
            standings = build_standings(load_athletes(db), load_records(db))
            group = standings.by_bib.get(bib)
            if group is None:
                db.rollback()
                return _redirect_awards(
                    "error", f"{bib} 不在当前榜单上，未发奖。"
                )
            if not group.settled:
                db.rollback()
                return _redirect_awards(
                    "error",
                    f"发奖未登记：{bib} 的名次尚未确定（当前第 {group.best}–{group.worst} 名），"
                    "请待名次已定后再发奖。",
                )
            if group.best > TOP_AWARD_RANK:
                db.rollback()
                return _redirect_awards(
                    "error",
                    f"发奖未登记：{bib} 当前已定第 {group.best} 名，不在前三名，不能发奖。",
                )
            if group.best != confirmed_rank:
                db.rollback()
                return _redirect_awards(
                    "error",
                    f"发奖未登记：{bib} 的榜单名次已由第 {confirmed_rank} 名变为"
                    f"第 {group.best} 名，与页面确认的名次不一致，请刷新榜单后确认当前名次再发奖。",
                )

            db.execute(
                "INSERT INTO awards (bib, rank, medal, awarded_at) VALUES (?, ?, ?, ?)",
                (bib, confirmed_rank, medal, _now()),
            )
            db.commit()
        except sqlite3.IntegrityError:
            # Belt and braces: the partial unique index enforces one
            # unreturned medal per athlete even if the check above is raced.
            db.rollback()
            return _redirect_awards(
                "error",
                f"{bib} 已有未归还的奖牌，本次未重复登记；原发奖记录保持不变。",
            )
        except BaseException:
            db.rollback()
            raise
        suffix = f"（{names[bib]}）" if names.get(bib) else ""
        return _redirect_awards(
            "ok", f"已发放{medal}（第 {confirmed_rank} 名）给 {bib}{suffix}。"
        )

    @app.post("/awards/<int:award_id>/return")
    def return_award(award_id: int):
        db = get_db()
        # Serialize with issuance so a return cannot race a fresh award.
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute(
                "SELECT id, bib, rank, medal, returned_at FROM awards WHERE id = ?",
                (award_id,),
            ).fetchone()
            if row is None:
                db.rollback()
                return _redirect_awards(
                    "error", f"发奖记录 #{award_id} 不存在，未做任何改动。"
                )
            if row["returned_at"] is not None:
                db.rollback()
                return _redirect_awards(
                    "error",
                    f"发奖记录 #{award_id} 已收回，重复提交未改动任何记录。",
                )
            db.execute(
                "UPDATE awards SET returned_at = ? WHERE id = ? AND returned_at IS NULL",
                (_now(), award_id),
            )
            db.commit()
        except BaseException:
            db.rollback()
            raise

        bib, rank, medal = row["bib"], row["rank"], row["medal"]
        # Re-judge eligibility against the board as it stands after the return.
        standings = build_standings(load_athletes(db), load_records(db))
        group = standings.by_bib.get(bib)
        if group is not None and group.settled and group.best <= TOP_AWARD_RANK:
            follow_up = (
                f"按当前榜单 {bib} 已定第 {group.best} 名，可重新发放"
                f"{MEDALS[group.best]}。"
            )
        else:
            follow_up = f"按当前榜单 {bib} 暂不符合发奖条件，不能重新发放。"
        return _redirect_awards(
            "ok",
            f"已收回发奖记录 #{award_id}（{bib} 的第 {rank} 名{medal}）。{follow_up}",
        )


def render_conflict(conflict):
    winner, loser = conflict.new_record.winner_loser() or (None, None)
    return (
        render_template(
            "conflict.html",
            conflict=conflict,
            winner=winner,
            loser=loser,
            format_relation=_format_relation,
            new_label=_format_relation(
                conflict.new_record.a,
                conflict.new_record.b,
                conflict.new_record.relation,
            ),
            is_tie_new=conflict.new_record.relation == TIE,
        ),
        409,
    )


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
