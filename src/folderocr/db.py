from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .config import Profile, Settings, builtin_profiles
from .naming import context_for, effective_rules, destinations

TERMINAL = {"completed", "failed", "cancelled", "superseded"}
ACTIVE = {"queued", "staging", "processing", "verifying", "publishing", "archiving"}


def profile_changes(saved, selected, prefix=""):
    changes = {}
    for key, value in selected.items():
        previous = saved.get(key)
        name = prefix + key
        if isinstance(value, dict) and isinstance(previous, dict):
            changes.update(profile_changes(previous, value, name + "."))
        elif value != previous:
            changes[name] = {"from": previous, "to": value}
    return changes


class Database:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("""
                CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS profiles(id TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, source_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    state TEXT NOT NULL, destination_key TEXT UNIQUE, created REAL NOT NULL, updated REAL NOT NULL, body TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS jobs_source ON jobs(source_key, fingerprint);
                CREATE INDEX IF NOT EXISTS jobs_queue ON jobs(state, created);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, kind TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS resource_samples(key TEXT PRIMARY KEY, ram_mb REAL NOT NULL, gpu_mb REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS artifact_paths(path TEXT PRIMARY KEY, job_id TEXT NOT NULL);
            """)
            initialized = con.execute(
                "INSERT OR IGNORE INTO settings VALUES(1,?)",
                (Settings().model_dump_json(),),
            ).rowcount
            if initialized:
                con.executemany(
                    "INSERT INTO profiles VALUES(?,?)",
                    [
                        (key, value.model_dump_json())
                        for key, value in builtin_profiles().items()
                    ],
                )

    @contextmanager
    def connection(self, write=False):
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=30000")
        con.execute("PRAGMA synchronous=FULL")
        try:
            if write:
                con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def settings(self):
        with self.connection() as con:
            return self._read_settings(con)

    @staticmethod
    def _read_settings(con):
        return Settings.model_validate_json(
            con.execute("SELECT body FROM settings WHERE id=1").fetchone()[0]
        )

    def save_settings(self, settings: Settings):
        with self.connection(True) as con:
            if not con.execute(
                "SELECT 1 FROM profiles WHERE id=?", (settings.default_profile,)
            ).fetchone():
                raise ValueError("Default profile does not exist")
            if settings.folder_profile is not None and not con.execute(
                "SELECT 1 FROM profiles WHERE id=?", (settings.folder_profile,)
            ).fetchone():
                raise ValueError("Folder OCR profile does not exist")
            con.execute(
                "UPDATE settings SET body=? WHERE id=1", (settings.model_dump_json(),)
            )

    def profiles(self):
        with self.connection() as con:
            return {
                row[0]: Profile.model_validate_json(row[1]).model_dump()
                for row in con.execute("SELECT id,body FROM profiles ORDER BY id")
            }

    def save_profile(self, key: str, profile: Profile):
        with self.connection(True) as con:
            con.execute(
                "INSERT INTO profiles VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (key, profile.model_dump_json()),
            )

    def export_config(self):
        return {
            "version": 1,
            "settings": self.settings().model_dump(),
            "profiles": self.profiles(),
        }

    def delete_profile(self, key: str):
        with self.connection(True) as con:
            keys = [
                row[0] for row in con.execute("SELECT id FROM profiles ORDER BY id")
            ]
            if key not in keys:
                raise KeyError("Profile does not exist")
            if len(keys) == 1:
                raise ValueError("Keep at least one profile")
            settings = self._read_settings(con)
            changed = settings.default_profile == key or settings.folder_profile == key
            if settings.default_profile == key:
                settings.default_profile = next(value for value in keys if value != key)
            if settings.folder_profile == key:
                settings.folder_profile = None
            if changed:
                con.execute(
                    "UPDATE settings SET body=? WHERE id=1",
                    (settings.model_dump_json(),),
                )
            con.execute("DELETE FROM profiles WHERE id=?", (key,))
            return settings.default_profile

    def import_config(self, value):
        if set(value) != {"version", "settings", "profiles"} or value["version"] != 1:
            raise ValueError("Unsupported configuration format")
        settings = Settings.model_validate(value["settings"])
        profiles = {
            str(key): Profile.model_validate(body)
            for key, body in value["profiles"].items()
        }
        if not profiles or settings.default_profile not in profiles:
            raise ValueError("A valid default profile is required")
        if settings.folder_profile not in profiles:
            settings.folder_profile = None
        with self.connection(True) as con:
            con.execute("DELETE FROM profiles")
            con.executemany(
                "INSERT INTO profiles VALUES(?,?)",
                [(k, v.model_dump_json()) for k, v in profiles.items()],
            )
            con.execute(
                "UPDATE settings SET body=? WHERE id=1", (settings.model_dump_json(),)
            )

    def get(self, job_id):
        with self.connection() as con:
            row = con.execute("SELECT body FROM jobs WHERE id=?", (job_id,)).fetchone()
            return json.loads(row[0]) if row else None

    def jobs(self, states=None, limit=200):
        with self.connection() as con:
            if states:
                marks = ",".join("?" * len(states))
                order = (
                    "json_extract(body, '$.finished') DESC, id DESC"
                    if set(states).issubset(TERMINAL)
                    else "created ASC"
                )
                rows = con.execute(
                    f"SELECT body FROM jobs WHERE state IN ({marks}) ORDER BY {order} LIMIT ?",
                    (*states, limit),
                )
            else:
                rows = con.execute(
                    "SELECT body FROM jobs ORDER BY created DESC LIMIT ?", (limit,)
                )
            return [json.loads(row[0]) for row in rows]

    def enqueue(
        self,
        source: Path,
        relative: str,
        signature: str,
        profile_id=None,
        reprocess=False,
        profile_snapshot=None,
        retry=False,
        *,
        folder_drop=False,
    ):
        with self.connection() as con:
            # Read the selection and its profile from the same snapshot. A concurrent
            # deletion clears the folder override before the next drop reads it.
            con.execute("BEGIN")
            settings = self._read_settings(con)
            override = settings.folder_profile if folder_drop else None
            key = profile_id or override or settings.default_profile
            row = con.execute("SELECT body FROM profiles WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("Unknown profile")
        saved = Profile.model_validate_json(row[0]).model_dump()
        selected = (
            saved
            if profile_snapshot is None
            else Profile.model_validate(profile_snapshot).model_dump()
        )
        now = time.time()
        job = {
            "id": uuid.uuid4().hex,
            "source": str(source),
            "relative": relative,
            "fingerprint": signature,
            "state": "queued",
            "stage": "Queued",
            "created": now,
            "updated": now,
            "profile_id": key,
            "profile": selected,
            "profile_changes": profile_changes(saved, selected),
            "resources": settings.resources.model_dump(),
            "execution": None,
            "resource_retries": 0,
            "resource_paused": False,
            "resource_pressure": None,
            "resource_events": [],
            "resource_adjustments": {},
            "retry_at": 0,
            "ram_required_mb": 0,
            "disk_required_mb": 0,
            "image_dpi": selected["image_dpi"] or settings.image_dpi,
            "minimum_free_mb": settings.minimum_free_mb,
            "page": 0,
            "total_pages": 0,
            "elapsed": 0,
            "warnings": [],
            "error": None,
            "actual_device": None,
            "fallback_reason": None,
            "cancel_requested": False,
            "outputs": {},
            "archive": None,
            "source_hash": None,
            "reprocess": reprocess,
            "source_is_7z": reprocess and source.suffix.lower() == ".7z",
            "completed_pages": 0,
            "attempt": 1,
        }
        job["file_rules"] = effective_rules(settings, Profile.model_validate(selected))
        job["naming_context"] = context_for(relative, selected["name"], job["id"])
        with self.connection(True) as con:
            if (
                not reprocess
                and not retry
                and con.execute(
                    "SELECT 1 FROM jobs WHERE source_key=? AND fingerprint=? LIMIT 1",
                    (str(source), signature),
                ).fetchone()
            ):
                return None
            if con.execute(
                "SELECT 1 FROM jobs WHERE source_key=? AND state IN ('queued','staging','processing','verifying','publishing','archiving')",
                (str(source),),
            ).fetchone():
                return None
            con.execute(
                "INSERT INTO jobs(id,source_key,fingerprint,state,created,updated,body) VALUES(?,?,?,?,?,?,?)",
                (
                    job["id"],
                    str(source),
                    signature,
                    "queued",
                    now,
                    now,
                    json.dumps(job),
                ),
            )
            con.execute(
                "INSERT INTO events(job_id,kind,created) VALUES(?,?,?)",
                (job["id"], "job", now),
            )
        return job

    def update(self, job_id, **changes):
        with self.connection(True) as con:
            row = con.execute("SELECT body FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                raise KeyError(job_id)
            job = json.loads(row[0])
            previous_state = job["state"]
            job.update(changes)
            job["updated"] = time.time()
            if job["state"] in TERMINAL and previous_state != job["state"]:
                job["finished"] = changes.get("finished", job["updated"])
            elif job["state"] not in TERMINAL:
                job.pop("finished", None)
            con.execute(
                "UPDATE jobs SET state=?,updated=?,body=? WHERE id=?",
                (job["state"], job["updated"], json.dumps(job), job_id),
            )
            con.execute(
                "INSERT INTO events(job_id,kind,created) VALUES(?,?,?)",
                (job_id, "job", job["updated"]),
            )
        return job

    def resource_sample(self, key):
        with self.connection() as con:
            row = con.execute(
                "SELECT ram_mb,gpu_mb FROM resource_samples WHERE key=?", (key,)
            ).fetchone()
            return dict(row) if row else {"ram_mb": 0, "gpu_mb": 0}

    def observe_resources(self, key, ram_mb, gpu_mb):
        with self.connection(True) as con:
            con.execute(
                "INSERT INTO resource_samples VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET ram_mb=max(ram_mb,excluded.ram_mb),gpu_mb=max(gpu_mb,excluded.gpu_mb)",
                (key, ram_mb, gpu_mb),
            )

    def reserve(self, job_id: str, output: Path, originals: Path):
        with self.connection(True) as con:
            row = con.execute(
                "SELECT body,destination_key FROM jobs WHERE id=?", (job_id,)
            ).fetchone()
            job = json.loads(row[0])
            if row[1]:
                return job
            rules = job["file_rules"]
            context = job["naming_context"]
            for suffix in ("", "__" + job_id[:8], "__" + job_id):
                paths = destinations(
                    rules,
                    context,
                    job["relative"],
                    output,
                    originals,
                    suffix,
                    job["source"] if job["reprocess"] else None,
                )
                claims = [
                    path
                    for kind, path in paths.items()
                    if not (kind == "original" and job["reprocess"])
                ]
                keys = [str(Path(path).absolute()).casefold() for path in claims]
                if any(Path(path).exists() for path in claims) or any(
                    con.execute(
                        "SELECT 1 FROM artifact_paths WHERE path=?", (key,)
                    ).fetchone()
                    for key in keys
                ):
                    continue
                job.update(
                    outputs={
                        key: value for key, value in paths.items() if key != "original"
                    },
                    archive=paths["original"],
                    file_rules=rules,
                    naming_context=context,
                )
                con.executemany(
                    "INSERT INTO artifact_paths VALUES(?,?)",
                    [(key, job_id) for key in keys],
                )
                con.execute(
                    "UPDATE jobs SET destination_key=?,body=? WHERE id=?",
                    ("paths:" + job_id, json.dumps(job), job_id),
                )
                return job
            raise FileExistsError("Cannot reserve a unique output name")

    def delete_job(self, job_id):
        with self.connection(True) as con:
            con.execute("DELETE FROM artifact_paths WHERE job_id=?", (job_id,))
            con.execute("DELETE FROM events WHERE job_id=?", (job_id,))
            con.execute("DELETE FROM jobs WHERE id=?", (job_id,))
            con.execute(
                "INSERT INTO events(kind,created) VALUES('job',?)", (time.time(),)
            )

    def events(self, after: int):
        with self.connection() as con:
            return [
                dict(row)
                for row in con.execute(
                    "SELECT * FROM events WHERE id>? ORDER BY id LIMIT 200", (after,)
                )
            ]

    def event_id(self):
        with self.connection() as con:
            return con.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]
