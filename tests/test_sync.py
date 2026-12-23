import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
import quickjs
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from server.api import app, database
from server.sheets import COLUMNS, InvalidSheet, Sheet
from server.worker import sync_once


class FakeValues:
    def __init__(self):
        self.grid = [list(COLUMNS)]
        self.timeout = False
        self.writes = 0

    def get(self, **kwargs):
        assert kwargs["range"] == "'users'!A:F"
        return Mock(execute=lambda: {"values": deepcopy(self.grid)})

    def batchUpdate(self, *, spreadsheetId, body):
        def apply():
            assert body["valueInputOption"] == "RAW"
            self.writes += 1
            for write in body["data"]:
                number = int(write["range"].split("!A")[1].split(":")[0])
                while len(self.grid) < number:
                    self.grid.append([])
                self.grid[number - 1] = write["values"][0]
            if self.timeout:
                raise TimeoutError("Response lost after write")

        return Mock(execute=apply)


@pytest.fixture
def sheet():
    return Sheet(FakeValues(), "test")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SYNC_TOKEN", "test-secret")
    with TestClient(app, headers={"X-Sync-Token": "test-secret"}) as http:
        yield http


def edit(**updates):
    return dict(
        {
            "event_id": str(uuid4()),
            "user_id": str(uuid4()),
            "version": 0,
            "op": "UPSERT",
            "row": {"name": "Ada", "email": "", "role": "dev"},
        },
        **updates,
    )


def test_mapping_and_replay(sheet):
    sheet.values.grid = [
        ["role", "__delete", "email", "__version", "name", "__id"],
        ["draft"],
    ]
    row = {"__id": "a", "name": "=data", "email": "", "role": "dev", "__version": 1}
    sheet.publish({"a": row})
    sheet.publish({"a": row})
    assert sheet.values.grid[1:] == [["draft"], ["dev", False, "", 1, "=data", "a"]]
    sheet.publish({"a": None})
    sheet.publish({"a": None})
    assert sheet.values.grid[2] == [""] * 6


@pytest.mark.parametrize(
    "grid",
    [[], [["__id"]], [list(COLUMNS[:-1]) + ["name"]], [list(COLUMNS), ["a"], ["a"]]],
)
def test_invalid_layout(sheet, grid):
    sheet.values.grid = grid
    with pytest.raises(InvalidSheet):
        sheet.publish({"a": None})
    assert sheet.values.writes == 0


def test_uses_first_empty_checkbox_row_without_overwriting_draft(sheet):
    sheet.values.grid.extend([["", 0], [""] * 5 + [False], [""] * 5 + [False]])
    sheet.publish(
        {"a": {"__id": "a", "name": "A", "email": "", "role": "", "__version": 1}}
    )
    assert sheet.values.grid[1] == ["", 0]
    assert sheet.values.grid[2][0] == "a"


def test_reject_invalid_requests(client):
    app.dependency_overrides[database] = lambda: None
    try:
        assert (
            client.post(
                "/edits", json=edit(), headers={"X-Sync-Token": "wrong"}
            ).status_code
            == 401
        )
        for body in [
            edit(table="other"),
            edit(row={"name": "x"}),
            edit(version=-1),
            edit(user_id="bad"),
            edit(op="DROP"),
            edit(version="2"),
        ]:
            assert client.post("/edits", json=body).status_code == 422
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def api(db, client):
    app.dependency_overrides[database] = lambda: db
    try:
        yield client
    finally:
        app.dependency_overrides.clear()


def test_sheet_edits_and_replay(api, db, sheet):
    body = edit()
    uid = body["user_id"]
    for _ in range(2):
        assert api.post("/edits", json=body).json() == {"version": 1}
    assert api.post("/edits", json={**body, "op": "DELETE"}).status_code == 409
    updated = edit(user_id=uid, version=1)
    updated["row"]["name"] = "Grace"
    assert api.post("/edits", json=updated).json() == {"version": 2}
    assert api.post("/edits", json=edit(user_id=uid, version=1)).status_code == 409
    with db.connect() as conn:
        assert conn.execute(text("SELECT name, __version FROM users")).one() == (
            "Grace",
            2,
        )
    deletion = edit(user_id=uid, version=2, op="DELETE", row=None)
    for _ in range(2):
        assert api.post("/edits", json=deletion).json() == {"version": 3}
    assert api.post("/edits", json=edit(user_id=uid)).status_code == 409
    assert sync_once(db, sheet) == 0
    with db.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM users")) == 0
        assert conn.scalar(text("SELECT COUNT(*) FROM sheet_receipts")) == 3
        assert (
            conn.scalar(text("SELECT COUNT(*) FROM change_log WHERE source='sheet'"))
            == 3
        )


def test_competing_edits(api):
    first = edit()
    api.post("/edits", json=first).raise_for_status()

    def send(_):
        return api.post(
            "/edits", json=edit(user_id=first["user_id"], version=1)
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as threads:
        assert sorted(threads.map(send, range(2))) == [200, 409]


def test_apps_script_to_mysql(api, db, sheet):
    requests = []

    def post(payload, token):
        requests.append(payload)
        response = api.post(
            "/edits", json=json.loads(payload), headers={"X-Sync-Token": token}
        )
        return json.dumps([response.status_code, response.text])

    js = quickjs.Context()
    js.add_callable("uuid", lambda: str(uuid4()))
    js.add_callable("post", post)
    folder = Path(__file__).parent
    js.eval((folder / "apps_script_mock.js").read_text())
    js.eval((folder.parent / "apps_script/Sync.gs").read_text())
    js.eval("syncEdit(event)")
    assert len(requests) == 2 and requests[0] == requests[1]
    assert js.eval("data[1][4]") == 1
    js.eval("data[1][5] = 'Grace'; syncEdit(event)")
    assert js.eval("data[1][4]") == 2
    with db.connect() as conn:
        assert conn.execute(text("SELECT name, email FROM users")).one() == (
            "Grace",
            "ada@example.test",
        )
    js.eval("data[1][3] = true; syncEdit(event)")
    assert js.eval("data[1].every(cell => cell === '')")
    with db.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM users")) == 0
    assert sync_once(db, sheet) == 0


def test_db_changes(db, sheet):
    uid = str(uuid4())
    with db.begin() as conn:
        conn.execute(
            text("INSERT INTO users (__id, name) VALUES (:uid, 'Ada')"), {"uid": uid}
        )
    assert sync_once(db, sheet) == 1
    assert sheet.values.grid[1] == [uid, "Ada", "", "", 1, False]
    with db.begin() as conn:
        conn.execute(text("UPDATE users SET name='Lily'"))
        conn.execute(text("UPDATE users SET name='Grace'"))
    assert sync_once(db, sheet) == 2
    assert sheet.values.grid[1:] == [[uid, "Grace", "", "", 3, False]]
    with db.begin() as conn:
        conn.execute(text("DELETE FROM users"))
    assert sync_once(db, sheet) == 1
    assert sheet.values.grid[1] == [""] * 6
    assert sync_once(db, sheet) == 0


def test_retry_after_lost_ack(db, sheet):
    with db.begin() as conn:
        conn.execute(text("INSERT INTO users (__id, name) VALUES (UUID(), 'Ada')"))
    sheet.values.timeout = True
    with pytest.raises(TimeoutError):
        sync_once(db, sheet)
    sheet.values.timeout = False
    with db.begin() as conn:
        assert conn.execute(
            text("""
            SELECT attempts, last_error, processed_at, retry_at > created_at FROM change_log
        """)
        ).one() == (1, "TimeoutError", None, 1)
        conn.execute(text("UPDATE change_log SET retry_at=CURRENT_TIMESTAMP(6)"))
        conn.execute(text("UPDATE users SET role='lead'"))
    assert sync_once(db, sheet) == 2
    assert len(sheet.values.grid) == 2
    assert sheet.values.grid[1][3:5] == ["lead", 2]


def test_batch(db, sheet):
    with db.begin() as conn:
        conn.execute(
            text("INSERT INTO users (__id, name) VALUES (UUID(), :name)"),
            [{"name": str(i)} for i in range(100)],
        )
    assert [sync_once(db, sheet) for _ in range(3)] == [50, 50, 0]
    assert sheet.values.writes == 2
    assert len({row[0] for row in sheet.values.grid[1:]}) == 100


def test_rollback_and_immutable_ids(db):
    with db.connect() as conn:
        conn.execute(text("INSERT INTO users (__id) VALUES (UUID())"))
        conn.rollback()
        assert conn.scalar(text("SELECT count(*) FROM change_log")) == 0
        conn.execute(text("INSERT INTO users (__id) VALUES (UUID())"))
        with pytest.raises(OperationalError):
            conn.execute(text("UPDATE users SET __id=UUID()"))
        uid = conn.scalar(text("SELECT __id FROM users"))
        conn.execute(text("DELETE FROM users"))
        for invalid in (uid, "not-a-uuid"):
            with pytest.raises(OperationalError):
                conn.execute(
                    text("INSERT INTO users (__id) VALUES (:uid)"), {"uid": invalid}
                )
