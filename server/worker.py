import logging
import time

from google.auth.exceptions import GoogleAuthError
from googleapiclient.errors import HttpError
from httplib2 import HttpLib2Error
from sqlalchemy import bindparam, text
from sqlalchemy.exc import OperationalError

from .config import database
from .sheets import InvalidSheet, Sheet

log = logging.getLogger(__name__)


def by_ids(sql):
    return text(sql).bindparams(bindparam("ids", expanding=True))


def sync_once(engine, sheet):
    with engine.connect() as conn:
        pending = conn.execute(
            text("""
            SELECT id, user_id FROM change_log
            WHERE processed_at IS NULL AND source='db' AND retry_at <= CURRENT_TIMESTAMP(6)
            ORDER BY retry_at, id LIMIT 50
        """)
        ).all()
    if not pending:
        return 0

    ids = [item.id for item in pending]
    users = dict.fromkeys(item.user_id for item in pending)
    try:
        with engine.begin() as conn:
            # Refresh current state, even on retries of old notifications.
            # Keep the selected records locked until the bounded Sheets call returns.
            rows = conn.execute(
                by_ids("""
                SELECT __id, name, email, role, __version FROM users
                WHERE __id IN :ids ORDER BY __id FOR UPDATE
            """),
                {"ids": list(users)},
            ).mappings()
            for row in rows:
                users[row["__id"]] = row
            sheet.publish(users)
            conn.execute(
                by_ids("""
                UPDATE change_log SET processed_at=CURRENT_TIMESTAMP(6), last_error=NULL
                WHERE id IN :ids
            """),
                {"ids": ids},
            )
    except Exception as exc:
        # Save backoff separately after rollback. Never store tokens or row data.
        with engine.begin() as conn:
            conn.execute(
                by_ids("""
                UPDATE change_log SET
                    retry_at=TIMESTAMPADD(SECOND, LEAST(300, POW(2, LEAST(attempts, 9))),
                                           CURRENT_TIMESTAMP(6)),
                    attempts=attempts+1, last_error=:error
                WHERE id IN :ids AND processed_at IS NULL
            """),
                {"ids": ids, "error": type(exc).__name__},
            )
        raise
    return len(ids)


def main():
    logging.basicConfig(level=logging.INFO)
    engine = database()
    sheet = Sheet.connect()
    while True:
        try:
            if sync_once(engine, sheet):
                continue
        except OperationalError:
            log.error("Database operation failed. Retrying in two seconds.")
        except (
            InvalidSheet,
            HttpError,
            GoogleAuthError,
            HttpLib2Error,
            OSError,
        ) as exc:
            log.error(
                "Sync failed (%s). Check change_log and sheet headers.",
                type(exc).__name__,
            )
        time.sleep(2)


if __name__ == "__main__":
    main()
