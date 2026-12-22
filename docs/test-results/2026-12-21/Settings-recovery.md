# Settings and first setup

December 21, 2026 · Factrack server

## What went wrong and how it changed

- Clearing a daily or monthly limit could save zero and remove the limit. The server also rounded fractions down. Both fields now reject blank, negative and fractional entries. An explicit zero still means unlimited.
- A blank new password could turn **Change password** into removal. The change button requires a new password. Removing the password has its own confirmation. An incomplete request without a new value is rejected.
- A failed save could leave the wrong amount, spoiler setting, timing policy or categories selected. Some errors appeared only at the bottom of a long page. Saves now run in order, related controls wait together and each setting shows its own status. An interrupted response triggers a fresh read of the stored value. If that read also fails, the page says it could not confirm the change.
- Revisiting setup with Maximalist selected left the amount blank. Setup now offers all four choices, keeps the saved one and explains which controls apply.
- Form labels now identify their inputs and step navigation puts keyboard focus on the new heading.

## Checks

- Before the fixes, blank daily and monthly limits both returned success. Afterward, 16 focused server tests passed. The limit checks exercise 13 invalid entries per field and valid positive values and zero.
- The local page simulation reproduced 13 failed checks out of 17. All 17 passed twice after the fixes.
- The browser suite exercises control labels, delayed and interrupted saves, error recovery, cancelling password removal and a second trip through setup. Password and provider changes use isolated test data.
