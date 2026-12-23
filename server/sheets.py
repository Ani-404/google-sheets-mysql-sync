from collections import deque
from dataclasses import dataclass

import google_auth_httplib2
import httplib2
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

from .config import required

COLUMNS = ("__id", "name", "email", "role", "__version", "__delete")


class InvalidSheet(ValueError):
    pass


@dataclass
class Sheet:
    values: object
    spreadsheet_id: str

    @classmethod
    def connect(cls):
        credentials = Credentials.from_service_account_file(
            required("GOOGLE_APPLICATION_CREDENTIALS"),
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )
        http = google_auth_httplib2.AuthorizedHttp(
            credentials, http=httplib2.Http(timeout=10)
        )
        service = build("sheets", "v4", http=http)
        return cls(service.spreadsheets().values(), required("SPREADSHEET_ID"))

    def publish(self, changes):
        grid = (
            self.values.get(
                spreadsheetId=self.spreadsheet_id,
                range="'users'!A:F",
                valueRenderOption="UNFORMATTED_VALUE",
            )
            .execute()
            .get("values", [])
        )
        if not grid or sorted(grid[0], key=str) != sorted(COLUMNS):
            raise InvalidSheet(f"Expected one of each of {COLUMNS} in A1:F1")
        header = grid[0]
        id_column = header.index("__id")
        positions = {}
        free = deque()
        for number, cells in enumerate(grid[1:], start=2):
            uid = cells[id_column] if len(cells) > id_column else ""
            if uid:
                if uid in positions:
                    raise InvalidSheet(f"Duplicate ID at row {number}")
                positions[uid] = number
            elif all(
                value in ("", None) or (key == "__delete" and value is False)
                for key, value in zip(header, cells, strict=False)
            ):
                free.append(number)

        writes = []
        next_row = len(grid) + 1
        for uid, row in changes.items():
            number = positions.get(uid)
            if row is None:
                if number is None:
                    continue
                values = [""] * len(header)
            else:
                if number is None:
                    if free:
                        number = free.popleft()
                    else:
                        number = next_row
                        next_row += 1
                values = [False if key == "__delete" else row[key] for key in header]
            writes.append({"range": f"'users'!A{number}:F{number}", "values": [values]})

        if writes:
            self.values.batchUpdate(
                spreadsheetId=self.spreadsheet_id,
                body={"valueInputOption": "RAW", "data": writes},
            ).execute()
