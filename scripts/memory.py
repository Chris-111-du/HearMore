"""Private, per-profile SQLite storage. No recordings, transcripts or project paths."""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
import stat
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

_TTL = 90 * 86400
_BIND_TTL = 30 * 60
_CONTEXTS = ("review", "planning", "implementation")
_RANGES = {"duration_ms": (1, 20000), "pace_cps": (0, 50), "pitch_hz": (50, 550),
           "energy_dbfs": (-120, 0), "pause_ratio": (0, 1)}

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS scope (
    project_key TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_turn (
    turn_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, context TEXT NOT NULL, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS acoustic_sample (
    turn_id TEXT PRIMARY KEY, device TEXT NOT NULL, recorded REAL NOT NULL,
    duration_ms INTEGER NOT NULL, pace_cps REAL, pitch_hz REAL, energy_dbfs REAL, pause_ratio REAL
);
CREATE INDEX IF NOT EXISTS samples ON acoustic_sample(device,recorded);
CREATE TABLE IF NOT EXISTS preference (
    preference_id TEXT PRIMARY KEY, scope TEXT NOT NULL, scope_id TEXT NOT NULL,
    context TEXT NOT NULL, trigger TEXT NOT NULL, normalized TEXT NOT NULL,
    preferred_action TEXT NOT NULL, focus TEXT NOT NULL, origin TEXT NOT NULL,
    evidence_turn_id TEXT UNIQUE NOT NULL, confirmed REAL NOT NULL,
    UNIQUE(scope_id,context,normalized)
);
CREATE TABLE IF NOT EXISTS feedback_event (
    turn_id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
    preference_id TEXT NOT NULL REFERENCES preference(preference_id) ON DELETE CASCADE
);
PRAGMA user_version=1;
COMMIT;
"""


class StoreError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _require(valid, code="invalid_input"):
    if not valid:
        raise StoreError(code)


def _check_turn(turn):
    _require(isinstance(turn, str) and re.fullmatch(r"t_[a-z0-9]{8,40}", turn))


def _check_device(device):
    _require(isinstance(device, str) and re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", device))


def _check_metrics(values):
    _require(isinstance(values, dict) and values.keys() == _RANGES.keys())
    _require(type(values["duration_ms"]) is int)
    for key, (lo, hi) in _RANGES.items():
        x = values[key]
        _require(x is None or (type(x) in (int, float) and lo <= x <= hi))


def _norm(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())


# A general change review is the only supported paraphrase category.
# Match the full expression so a domain-specific rule cannot leak into it.
_REVIEW = re.compile(
    r"(?:在)?(?:评审|审查|验收)?(?:中|时)?(?:询问|反问|质疑|核对)?"
    r"(?:这次|本次|当前|刚才)?(?:你|这|那)?(?:就|才|只)?(?:算|是)?"
    r"(?:(?:是否|有没有)?(?:改|修改|做|写|调)(?:完|好)|"
    r"(?:修改|改动|变更)(?:是否仅限于此|的?范围|了哪些|清单)|"
    r"(?:看一下|看看|检查)?(?:差异|改动)|(?:改了)?这些|这么改)"
    r"(?:了|吗|啊|呢|呀|嘛|么|吧)*"
)


def match_strength(query, rule):
    """1 means exact; 0.8 is a bounded paraphrase. Lower scores are for review only."""
    query, rule = _norm(query), _norm(rule)
    if query and query == rule:
        return 1.0
    if min(len(query), len(rule)) <= 2:
        return 0.0
    if _REVIEW.fullmatch(query) and _REVIEW.fullmatch(rule):
        return 0.8
    a, b = set(zip(query, query[1:])), set(zip(rule, rule[1:]))
    common = len(a & b)
    score = common / len(a | b)
    return min(score, 0.75) if common >= 2 and score >= 0.4 else 0.0


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _output(row):
    pref = dict(row)
    del pref["normalized"]
    ts = pref.pop("confirmed")
    return dict(pref, version="0.1", confirmed_at=_iso(ts), expires_at=_iso(ts + _TTL))


def _private(path, is_dir=False):
    st = path.lstat()
    valid = stat.S_ISDIR(st.st_mode) if is_dir else stat.S_ISREG(st.st_mode) and st.st_nlink == 1
    _require(valid and st.st_uid == os.getuid() and not st.st_mode & 0o077, "storage_unavailable")


class Store:
    """Use one short transaction per operation. Close the connection when leaving with."""
    def __init__(self, home: Path, project: Path):
        self.home = Path(home)
        self.key = hashlib.sha256(os.fsencode(Path(project).resolve())).hexdigest()

    def __enter__(self):
        db = None
        try:
            self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
            _private(self.home, is_dir=True)
            path = self.home / "readbetween.sqlite3"
            try:
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
            except FileExistsError:
                pass
            _private(path)
            for suffix in ("-journal", "-shm", "-wal"):
                sibling = path.with_name(path.name + suffix)
                if sibling.is_symlink():
                    raise StoreError("storage_unavailable")
            db = sqlite3.connect(path, isolation_level=None, timeout=0.6)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA secure_delete=ON")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript(_SCHEMA)
            _require(version in (0, 1), "storage_unavailable")
            self.db = db
            return self
        except (OSError, sqlite3.Error, StoreError):
            if db is not None:
                db.close()
            raise StoreError("storage_unavailable") from None

    def __exit__(self, *args):
        self.db.close()

    @contextmanager
    def _tx(self):
        # Acquire before reading so simultaneous correction retries see the winner.
        try:
            with self.db as db:
                db.execute("BEGIN IMMEDIATE")
                now = time.time()
                db.execute("DELETE FROM pending_turn WHERE created <= ?", (now - _BIND_TTL,))
                db.execute("DELETE FROM acoustic_sample WHERE recorded <= ?", (now - _TTL,))
                db.execute("DELETE FROM preference WHERE confirmed <= ?", (now - _TTL,))
                yield db, now
        except sqlite3.Error:
            raise StoreError("storage_unavailable") from None

    def _scope(self, personal=False, create=False):
        key = "personal" if personal else self.key
        if create:
            self.db.execute("INSERT OR IGNORE INTO scope VALUES(?,?)", (key, "s_" + secrets.token_hex(12)))
        row = self.db.execute("SELECT id FROM scope WHERE project_key=?", (key,)).fetchone()
        return row[0] if row else None

    def track(self, turn_id: str, context: str, device: str | None = None, metrics: dict | None = None):
        _check_turn(turn_id)
        _require(context in _CONTEXTS)
        if metrics is not None or device is not None:
            _check_device(device)
            _check_metrics(metrics)
        with self._tx() as (db, now):
            project = self._scope(create=True)
            row = db.execute("SELECT * FROM pending_turn WHERE turn_id=?", (turn_id,)).fetchone()
            if row:
                _require(row["project_id"] == project and row["context"] == context, "turn_conflict")
                return
            seen = db.execute("SELECT 1 FROM feedback_event WHERE turn_id=? UNION ALL "
                              "SELECT 1 FROM acoustic_sample WHERE turn_id=?", (turn_id, turn_id)).fetchone()
            _require(not seen, "turn_conflict")
            db.execute("INSERT INTO pending_turn VALUES(?,?,?,?)", (turn_id, project, context, now))
            if metrics is not None:
                db.execute("INSERT INTO acoustic_sample VALUES(?,?,?,?,?,?,?,?)",
                           (turn_id, device, now, *(metrics[k] for k in _RANGES)))
                db.execute("DELETE FROM acoustic_sample WHERE rowid IN "
                           "(SELECT rowid FROM acoustic_sample WHERE device=? "
                           "ORDER BY recorded DESC,rowid DESC LIMIT -1 OFFSET 60)", (device,))

    def history(self, device: str) -> list[dict]:
        _check_device(device)
        with self._tx() as (db, _):
            rows = db.execute("SELECT duration_ms,pace_cps,pitch_hz,energy_dbfs,pause_ratio "
                              "FROM acoustic_sample WHERE device=? ORDER BY recorded,rowid", (device,))
            return [dict(r) for r in rows]

    def profile(self) -> dict:
        with self._tx() as (db, _):
            groups = []
            for row in db.execute("SELECT device, count(*) AS n, count(pace_cps) AS pace_cps, "
                                  "count(pitch_hz) AS pitch_hz, count(energy_dbfs) AS energy_dbfs, "
                                  "count(pause_ratio) AS pause_ratio FROM acoustic_sample GROUP BY device"):
                counts = dict(row)
                groups.append(dict(device_id=counts.pop("device"), samples=counts.pop("n"), valid_counts=counts))
            return {"devices": groups, "samples": sum(g["samples"] for g in groups),
                    "preferences": len(self._visible())}

    def remember(self, turn_id: str, trigger: str, action: str, focus: str, scope: str = "project",
                 origin: str = "explicit_preference") -> dict:
        """A turn can authorize only one rule. Replays never update or revive it."""
        _check_turn(turn_id)
        _require(scope in ("project", "personal") and action in ("explain", "clarify"))
        _require(origin in ("explicit_preference", "confirmed_correction"))
        _require(focus in ("scope", "method", "target", "attribute", "unspecified"))
        _require(isinstance(trigger, str) and 1 <= len(trigger) <= 100 and trigger.isprintable())
        trigger = trigger.strip()
        key = _norm(trigger)
        _require(key and not re.search(r"://|[<>\x60]|sk-[a-zA-Z0-9_-]{10,}", trigger))
        with self._tx() as (db, now):
            project = self._scope()
            prior = db.execute("SELECT p.* FROM preference p JOIN feedback_event e USING(preference_id) "
                               "WHERE e.turn_id=? AND e.project_id=?", (turn_id, project)).fetchone()
            if prior:
                _require((prior["scope"],prior["trigger"],prior["preferred_action"],prior["focus"],prior["origin"])
                         == (scope,trigger,action,focus,origin), "turn_conflict")
                return _output(prior)
            row = db.execute("SELECT context FROM pending_turn WHERE turn_id=? AND project_id=?",
                             (turn_id, project)).fetchone()
            _require(row, "turn_unavailable")
            scope_id = self._scope(personal=True, create=True) if scope == "personal" else project
            # Only replace an exact pattern within its original scope and context.
            db.execute("DELETE FROM preference WHERE scope_id=? AND context=? AND normalized=?",
                       (scope_id, row["context"], key))
            pid = "p_" + secrets.token_hex(12)
            db.execute("INSERT INTO preference VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (pid,scope,scope_id,row["context"],trigger,key,action,focus,origin,turn_id,now))
            db.execute("INSERT INTO feedback_event VALUES(?,?,?)", (turn_id, project, pid))
            db.execute("DELETE FROM pending_turn WHERE turn_id=?", (turn_id,))
            return _output(db.execute("SELECT * FROM preference WHERE preference_id=?", (pid,)).fetchone())

    def _visible(self):
        return self.db.execute("SELECT * FROM preference WHERE scope_id IN (?,?) "
                               "ORDER BY confirmed DESC,rowid DESC", (self._scope(),self._scope(True))).fetchall()

    def list_preferences(self) -> list[dict]:
        with self._tx():
            return [_output(r) for r in self._visible()]

    def recall(self, text: str, context: str) -> list[dict]:
        _require(isinstance(text, str) and context in _CONTEXTS)
        query = _norm(text)
        if not query:
            return []
        with self._tx():
            rows = [r for r in self._visible() if r["context"] == context]
        # Reserve a slot only for a genuinely relevant project rule.
        project = {r["normalized"] for r in rows if r["scope"] == "project"}
        ranked = []
        for r in rows:
            k = r["normalized"]
            local = r["scope"] == "project"
            if not local and k in project:
                continue
            score = match_strength(query, k)
            if score:
                ranked.append((score, local, r))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        best = next((r for _,local,r in ranked if local), None)
        top = [r for _,_,r in ranked[:3]]
        if best is not None and best not in top:
            top[-1] = best
        return [_output(r) for r in top]

    def forget(self, preference_id: str) -> bool:
        _require(isinstance(preference_id, str) and re.fullmatch(r"p_[a-z0-9]{8,40}", preference_id))
        with self._tx() as (db, _):
            return db.execute("DELETE FROM preference WHERE preference_id=? AND scope_id IN (?,?)",
                              (preference_id, self._scope(), self._scope(True))).rowcount == 1

    def reset(self, confirm: bool = False) -> dict:
        _require(type(confirm) is bool)
        tables = {"preferences":"preference", "samples":"acoustic_sample",
                  "pending":"pending_turn", "feedback":"feedback_event"}
        with self._tx() as (db, _):
            counts = {key:db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for key, table in tables.items()}
            if confirm:
                for table in (*tables.values(), "scope"):
                    db.execute(f"DELETE FROM {table}")
            return counts
