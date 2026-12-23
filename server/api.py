import hashlib
import secrets
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError, OperationalError

from .config import database, required

app = FastAPI(title="Google Sheets ↔ MySQL")


class UserData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=200)
    email: str = Field(max_length=200)
    role: str = Field(max_length=100)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    user_id: UUID
    version: int = Field(ge=0, le=4294967295, strict=True)
    op: Literal["UPSERT", "DELETE"]
    row: UserData | None = None


def authenticate(x_sync_token: Annotated[str, Header()] = ""):
    if not secrets.compare_digest(
        x_sync_token.encode(), required("SYNC_TOKEN").encode()
    ):
        raise HTTPException(401, "Invalid sync token")


def apply_edit(conn, edit: Edit) -> int:
    # Reserve this event inside the same transaction as the row mutation.
    # A concurrent retry waits for the first commit, then returns its receipt.
    args = {
        "event": str(edit.event_id),
        "uid": str(edit.user_id),
        "fingerprint": hashlib.sha256(edit.model_dump_json().encode()).hexdigest(),
    }
    conn.execute(
        text("""
        INSERT INTO sheet_receipts (event_id, fingerprint, version)
        VALUES (:event, :fingerprint, 0)
        ON DUPLICATE KEY UPDATE event_id = event_id
    """),
        args,
    )
    receipt = conn.execute(
        text("""
        SELECT fingerprint, version FROM sheet_receipts WHERE event_id=:event FOR UPDATE
    """),
        args,
    ).one()
    if receipt.fingerprint != args["fingerprint"]:
        raise HTTPException(409, "Event ID already used with different data")
    if receipt.version:
        return receipt.version

    current = conn.scalar(
        text("""
        SELECT __version FROM users WHERE __id=:uid FOR UPDATE
    """),
        args,
    )
    if (current or 0) != edit.version or (current is None and edit.op == "DELETE"):
        raise HTTPException(409, "Stale version or deleted user")

    if edit.op == "DELETE":
        conn.execute(text("DELETE FROM users WHERE __id=:uid"), args)
    else:
        if edit.row is None:
            raise HTTPException(422, "UPSERT requires a full row")
        args.update(edit.row.model_dump())
        if current is None:
            if conn.scalar(
                text("SELECT 1 FROM change_log WHERE user_id=:uid LIMIT 1"), args
            ):
                raise HTTPException(409, "Use a new ID for a new user")
            conn.execute(
                text("""
                INSERT INTO users (__id, name, email, role)
                VALUES (:uid, :name, :email, :role)
            """),
                args,
            )
        else:
            conn.execute(
                text("""
                UPDATE users SET name=:name, email=:email, role=:role WHERE __id=:uid
            """),
                args,
            )

    # The trigger generated this notification. Apps Script applies the response
    # itself, so the worker must not echo it back into the spreadsheet.
    conn.execute(
        text("""
        UPDATE change_log SET source='sheet', processed_at=CURRENT_TIMESTAMP(6)
        WHERE user_id=:uid AND processed_at IS NULL ORDER BY id DESC LIMIT 1
    """),
        args,
    )
    version = edit.version + 1
    conn.execute(
        text("""
        UPDATE sheet_receipts SET version=:version WHERE event_id=:event
    """),
        {"event": args["event"], "version": version},
    )
    return version


@app.post("/edits", dependencies=[Depends(authenticate)])
def receive(edit: Edit, engine: Annotated[Engine, Depends(database)]):
    try:
        with engine.begin() as conn:
            return {"version": apply_edit(conn, edit)}
    except IntegrityError as exc:
        if exc.orig is not None and exc.orig.args and exc.orig.args[0] == 1062:
            raise HTTPException(409, "User already exists") from exc
        raise
    except OperationalError as exc:
        raise HTTPException(503, "Database unavailable, retry the same event") from exc
