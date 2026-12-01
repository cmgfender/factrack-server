# Security

Please report security problems privately through
[GitHub's private reporting](https://github.com/cmgfender/factrack-server/security/advisories/new), not in a public
issue. Say what an attacker could do and how to reproduce it. You'll get an answer within a week.

Only the newest release gets fixes.

## What the server protects

- Your Plex token, AI keys and GitHub token stay in `settings.json` in the settings folder. Pages never show them,
  and diagnostics leave them out.
- Without a password (Settings > Password), anyone who can reach port 8642 can use the pages. Set one if your
  network isn't only yours, and don't expose the port to the internet.
- The server refuses changes sent from other web sites, and other sites can read only the public `/api/v1` API.
- The GitHub token is sent only to GitHub hosts over HTTPS.
