# Google Sheets ↔ MySQL two-way sync

A local Python service keeps one Google Sheets tab named `users` in sync with a MySQL table. Edit a name in Sheets and FastAPI updates MySQL. Run an SQL update and the worker finds the same row by UUID, even after a sort.

```text
Sheet edit → Apps Script → POST /edits → FastAPI → MySQL users
                                                      ↓ triggers
Google Sheets API ← Python worker ← pending DB entries in change_log
```

## Run locally

Use Python 3.11+ and MySQL 8.4. The commands below use PowerShell from the repository root.

### 1. Install Python dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Save the generated value as `SYNC_TOKEN` in `.env`. Keep that file private. The runtime alone needs only `requirements.txt`.

### 2. Initialize an empty database

Run the following in the MySQL client as a schema owner from the project root. Choose a new password. The SQL file is a fresh schema. It will not migrate an older Node.js database.

```sql
CREATE DATABASE sheets_sync CHARACTER SET utf8mb4;
USE sheets_sync;
SOURCE create_tables.sql
CREATE USER 'sync_app'@'localhost' IDENTIFIED BY 'replace-this-password';
GRANT SELECT, INSERT, UPDATE, DELETE ON sheets_sync.* TO 'sync_app'@'localhost';
```

Set `DB_PASSWORD` in `.env` and check the other `DB_*` settings. Use one database for both processes.

### 3. Prepare the sheet

1. Enable the Google Sheets API for a Google Cloud project and create a service account. Keep its JSON key outside version control. Set `GOOGLE_APPLICATION_CREDENTIALS` to its path.
2. Create an empty spreadsheet and share it with the service account email as **Editor**. Put the ID between `/d/` and `/edit` in its URL into `SPREADSHEET_ID`.
3. Name the tab `users`. Paste the tab-separated line below into A1. Put standard checkboxes in F2:F and use plain text for names, email addresses and roles.

```text
__id	name	email	role	__version	__delete
```

The six headers can move within A:F. Keep them unique and unchanged. The script owns `__id` and `__version`. Check `__delete` to delete a record. The script sends the ID and clears the cells after confirmation. Removing a physical row bypasses this flow. Keep enough blank rows for new database records.

### 4. Start the API and worker

Run each command in a separate terminal.

```powershell
.\.venv\Scripts\python.exe -m uvicorn server.api:app --host 127.0.0.1 --port 8000
```

```powershell
.\.venv\Scripts\python.exe -m server.worker
```

Run only **one worker**. It checks for pending events every two seconds when idle. Interactive API documentation is available at http://127.0.0.1:8000/docs.

### 5. Connect Apps Script

Google runs Apps Script remotely. For a local demo, provide an HTTPS tunnel to port 8000, for example with `ngrok http 8000`. Only start a tunnel while you need it. The tunnel makes the API reachable from outside your computer. Keep the token private and use a test spreadsheet with trusted editors.

1. Open **Extensions → Apps Script** in the spreadsheet. Copy [Sync.gs](apps_script/Sync.gs) into the bound project.
2. In **Project Settings → Script Properties**, set `SYNC_URL` to the HTTPS tunnel address followed by `/edits`. Set `SYNC_TOKEN` to the same value as in `.env`.
3. Add one installable **From spreadsheet → On edit** trigger for `syncEdit`. Authorize it. Test by editing cells in the spreadsheet. Running the function directly does not supply an edit event.

The service account is used only by the Python worker. Keep its private key out of Apps Script. No cloud deployment is required.

## Verify both directions

1. Enter `Ada` in B2. Wait for the UUID and version 1. Check MySQL with `SELECT * FROM users;`.
2. Replace the placeholder below with that UUID. The role should change on the same sheet row and the version should advance to 2.
3. Tick the row's delete checkbox. Verify the cells clear and the MySQL record disappears.

```sql
UPDATE users SET role = 'lead' WHERE __id = 'paste-uuid-here';
SELECT id, user_id, op, source, processed_at, attempts, last_error
FROM change_log ORDER BY id DESC LIMIT 10;
```

To test an insert from MySQL, run `INSERT INTO users (__id, name) VALUES (UUID(), 'Grace');`. Use fresh lowercase UUIDs. IDs cannot be edited or reused after deletion.

## How it handles failures

- **Sheet edits** carry a unique event ID, the expected row version and a full row. Version 0 means create. The API checks the shared token and validates the fields. A row lock serializes competing writes. A stale version returns HTTP 409. Check the current MySQL row and reapply the intended change after refreshing the sheet.
- **Duplicate delivery** uses a receipt in the same transaction as the mutation. The same event returns its original version. Reusing its ID with different data returns 409. Apps Script makes up to three attempts on transient failures. After a persistent failure, inspect the failed row and any remaining rows of a paste. There is no durable offline queue for sheet edits.
- **Loop prevention** uses MySQL triggers for inserts, updates and deletes. FastAPI marks its own trigger entry as processed with source `sheet` inside the transaction. The worker consumes only pending `db` entries.
- **Database retries** use the latest record for each ID in a batch of up to 50 events. A missing record clears the matching row. The worker rereads IDs on retry, so a lost response after a successful write does not cause a blind append. Failed batches retry with exponential backoff capped at five minutes. Check `last_error` and `retry_at` for pending entries.
- **Limitations** include a full A:F read per batch and MySQL locks held during the Sheets call. Sheets and MySQL have no shared transaction. Simultaneous manual edits or sorting during an outbound write can still race. Pause the worker for structural changes. Use individual SQL mutations, since `TRUNCATE` bypasses delete triggers. The service syncs new changes only and retains the change log and receipts.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The default run skips MySQL cases. For full coverage set `TEST_MYSQL_URL` to a dedicated local test account with permission to create and drop temporary databases. URL-encode special characters in credentials.

```powershell
$env:TEST_MYSQL_URL = 'mysql+pymysql://test_user:password@127.0.0.1:3306/mysql'
.\.venv\Scripts\python.exe -m pytest -q
```

The fixture creates a random `sync_test_*` database and drops only that database afterward. The suite executes the Apps Script handler with simulated Google services, routes webhook requests through FastAPI and uses real MySQL triggers. The worker tests use an in-memory Sheets API substitute. The batching check processes 100 inserted rows in two simulated write requests. This measures request count, not live API speed.
