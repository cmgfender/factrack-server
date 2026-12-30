# Pending writes at server shutdown for 0.8.1

A successful browser walkthrough still logged a failed state write at Python exit. The temporary settings directory had already been removed. On the 0.8.0 base (`948c6e6a`) a second store opened before the deferred writer ran could read neither the latest title status nor the last match.

## Change

At web application shutdown, ask the existing state and lookup writers to save pending changes before returning. Attempt the second save even if the first fails. Keep the existing error log, retry state, normal batching and process exit fallback. A clean store needs no writes.

## Checks

- Local lifecycle harness with the actual store, temporary files and delayed writes. Reopen immediately after closing, with a 60-second batching interval. The status and last match were both readable. With no pending changes neither file was created.
- Simulated failed writes to each file in turn. The unaffected file was readable, and retrying the failed writer after restoring disk access persisted the missing change.
- Run `python -m pytest -q tests/test_shutdown_writes.py tests/test_server_recovery.py tests/test_restore_recovery.py` for the FastAPI context and storage checks. The branch carries the same recovery-test flush boundary as #154.

This covers writes pending at orderly shutdown. It cannot guarantee persistence after a forced kill, loss of power, or a disk that stays full.
