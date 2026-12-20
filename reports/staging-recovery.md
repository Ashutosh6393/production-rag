# Staging backup and recovery drill

The staging database and its one stored upload were backed up and restored into a fresh local setup. The drill used separate PostgreSQL, Qdrant, Redis, and upload storage. It left the original staging data in place.

## Backup and restore

- The database dump includes the saved accounts, workspace roles, document grants, and job records. Staging had zero active uploads before and after the backup. [Database backup](../.local/backups/staging-20261220-181124/database.dump)
- The file archive contains the uploaded file. Its SHA-256 checksum (a check that the bytes matched) matched the original file, the restored copy, and the saved database value. The manifest records checksums for both backup files. [File archive](../.local/backups/staging-20261220-181124/uploads.zip) · [Checksum manifest](../.local/backups/staging-20261220-181124/manifest.json)
- The fresh search index was rebuilt from the restored file. The rebuilt passage matched the saved passage and passed the app's index check. The restore did not depend on the original search index or queue.

## Permissions and search

The test used the real restored database and search route. It supplied the two saved users through a test sign-in check, with their actual workspace roles and document grants. The staging browser sign-in test is recorded separately. [Staging report](private-staging.md)

| Check | Result |
| --- | --- |
| Admin opens the restored file | Passed |
| Member whose access was removed tries to open or search the file | File hidden. Chat gave no answer or sources. |
| Admin asks which locker stores the workshop labels | Chat gave `PR-4827` and cited `staging-workshop-labels.txt`. |
| Admin grants read access in the restored copy | Member could open the file and get a cited answer. |
| Admin removes read access in the restored copy | The member lost file access. Chat returned no sources. |

## Interrupted upload

1. A real worker claimed `worker-stop-recovery.txt`. The job was running, and the file was still processing when the worker stopped.
2. The file stayed unpublished. A direct search for that document returned HTTP 404.
3. After the worker's claim expired, the sender queued the same job again and recorded `WORKER_LOST`.
4. A normal worker picked it up on attempt two. The job finished successfully and the file reached Ready.
5. Chat answered `BR-6739` from that file and cited `worker-stop-recovery.txt`.

The interrupted worker used a 12-second test claim. The app normally gives a worker a one-hour claim. The sender used its normal 30-second delay before the first retry. No claim or retry settings changed in staging. [Saved drill results](../.local/staging-recovery/logs/drill-results.json)

The recovery copy contained one published version of the retried file. The staging API and screen remained ready. The recovery services were stopped after the check, with their data volumes kept for inspection.
