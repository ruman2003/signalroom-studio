# Encrypted SQLite pilot recovery

This runbook covers a local pilot that stores application state in `STUDIO_DATA/studio.db`. Its encrypted snapshot includes the capture ledger, retained segments, held windows, original uploads, renders, captions and evidence files under the data root. Configure a separate procedure for provider credentials and environment settings held outside that tree. The Compose deployment with PostgreSQL has its own recovery procedure.

## Prepare the repository

Use a verified restic binary and a password file accessible to the backup operator only. Keep that password outside both the data root and encrypted repository. Place the repository on a separate local volume for protection against a pilot volume failure. Keep the staging filesystem private and provide enough temporary space for one unencrypted copy of the data. The temporary copy is removed when the command exits normally. The tool accepts a local filesystem repository. [Official restic installation and release verification](https://restic.readthedocs.io/en/stable/020_installation.html)

For the measured Windows drill, the official `restic_0.19.1_windows_amd64.zip` archive matched the release's published SHA-256, `da948ad707ed690426473aaba2046cd61f8f90f6f0e7dab6be0d5796531de67d`. The executable ran from a temporary directory. [Release archive and checksums](https://github.com/restic/restic/releases/tag/v0.19.1)

## Take a snapshot

1. Stop the API, renderer, recorder, publisher, creator gateways and any other process writing to the pilot data root. Wait for in-progress work to stop. A cold snapshot prevents media state from changing midway through the copy.
2. Run the backup from the repository checkout. Use your real local paths in place of these illustrative ones. If restic is on PATH, omit `--restic`.

   ```sh
   python -m scripts.backup_pilot --restic /opt/bin/restic --repository /backup/pilot-restic --password-file /private/pilot-backup-key backup --data /srv/pilot-data --writers-stopped
   ```

3. Record the returned snapshot ID. Resume the stopped pilot once the backup completes.

The command reserves SQLite write access, checks recorder and gateway locks, copies both databases through SQLite's backup API including committed WAL, and compares source file stamps and SHA-256 values. It checks SQLite integrity, foreign keys, referenced job inputs, output hashes and retained capture segments before invoking restic. Repository initialization requires a fresh or empty repository directory. Process shutdown remains necessary because an idle media writer can hold no current database lock.

## Restore and validate

1. Select a new directory outside the original pilot tree and repository. The path must not already exist.
2. Restore the desired snapshot. Omitting `--snapshot` selects the newest snapshot tagged for this pilot.

   ```sh
   python -m scripts.backup_pilot --restic /opt/bin/restic --repository /backup/pilot-restic --password-file /private/pilot-backup-key restore --to /srv/pilot-restore-inspection --snapshot SNAPSHOT_ID
   ```

3. Verify the result against the retained snapshot ID and expected file count. The script asks restic to verify the restored data, recomputes every manifest digest, validates both SQLite databases and checks referenced media. A successful result exposes the restored directory in one rename. [Restic restore and verification](https://restic.readthedocs.io/en/stable/050_restore.html)
4. Inspect restored review items and view their video with external credentials absent. Start the inspection instance with `STUDIO_DATA` pointing to the new root, `DATABASE_URL` unset, `APPROVAL_MODE=DRAFT_ONLY` and `PUBLIC_POSTS_ENABLED=false`. Reconcile any outstanding publication intents with the corresponding accounts before operational cutover. Keep the original root intact until that verification is complete.

## Reproduce the drill

Install the application's Python dependencies and FFmpeg. Set `RESTIC_TEST_BINARY` to the verified executable if it is outside PATH. Optionally set `PILOT_DRILL_REPORT` to a new output path for a machine-readable receipt.

```sh
python -m unittest discover -s tests -p test_backup_pilot.py -v
```

The integration case creates a disposable application database, renders the original night-driving fixture to a reviewed-queue draft, captures a real MPEG-TS segment and initializes a new encrypted repository with a random password. It checks the entire repository with `restic check --read-data`, restores into a separate root, decodes the restored video, and compares media hashes. It also exercises wrong-password and occupied/nested destination rejection. Three additional tests cover writer confirmation, a busy application DB, an active recorder, and repository placement. When a restic executable is unavailable, the integration case reports an explicit skip.

The recorded drill verified eight backed-up files, one job input, one render, one retained segment and both SQLite databases. The restored item retained its `REVIEW` state. The machine-readable record is `evidence/pilot-recovery.json`. This exercise used local disposable storage. Off-site retention, secret escrow, a production cutover and a host-loss recovery time remain deployment acceptance tasks.
