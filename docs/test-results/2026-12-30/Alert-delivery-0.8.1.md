# Notification delivery for Factrack Server 0.8.1

Base `948c6e6a` (0.8.0). Each failure was observed with an in-memory receiver. No external notification was sent.

| Symptom | Reproduction and change |
| --- | --- |
| A problem message still listed a recovered film. | Complete an earlier HTTP post slowly and correct a film in the next group. Keep every group reachable while sending, then build its title list, count and first error from the remaining rows under the queue lock. |
| A second retry could still report a resolved problem. | Fail two posts and clear both problems during the first retry. Register all due batches before leaving the lock. Skip empty retries and release each group even if the destination changes. |
| A title correction left an old warning in the queue. | Change a film's display name between attempts or finish the correction manually. Match pending alerts by library key when available and keep the display label separately. Two items with the same name stay distinct. |
| A new server error was hidden or an obsolete one was retried. | Replace a restart message with a sign-in error during a failing post. Confirm the new reason on a second observation and check the active reason both before sending and before scheduling another attempt. |

## Verification

Six of seven new tests failed on 0.8.0. The seventh checks that changing destinations releases pending batches. All seven new and seven previous notification recovery tests passed after the fixes.

Run `python -m pytest -q tests/test_alert_delivery.py tests/test_notify.py tests/test_server_recovery.py`.

Two additional local runs each queued 6,000 problems and recovered 3,000 under corrected names from four threads during a blocked post. Both the initial delivery and the retry reported the other 3,000 problems and the next batch contained 3,000 recoveries. A message already accepted by a remote service cannot be withdrawn.
