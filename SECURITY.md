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
- Without a password, the pages answer only at home-network addresses, so a web page can't reach them by pointing
  its own domain at your server (DNS rebinding). `FACTRACK_ALLOWED_HOSTS` adds a reverse proxy's domain.
  The calls that tell what you own (`/api/v1/match`, your videos and their subtitles) follow the same rule. With a
  password set, your own domain can't be told from a stranger's for those calls unless `FACTRACK_ALLOWED_HOSTS` names
  it, so name it if you use one.
- Ten wrong passwords within 10 minutes pause sign-in for 10 minutes. Every place that asks for the password counts,
  and an IPv6 connection counts as one visitor.
- Pages run only the scripts this server put there, and no other site can show them inside its own page.
  `FACTRACK_ALLOWED_FRAMES` names a dashboard that may.
- A user name and password inside a saved address (`https://name:password@host`) are shown as `***`, and are left out
  of the log and the public API.
- In the container, the server runs as the user you chose with no administrator rights, and can't gain any later.
- The Plex token is sent over a checked HTTPS connection when the address is a `plex.direct` one.
- The Plex webhook address carries a secret key (shown in Settings); calls without it are refused.
- Your saved Plex token is only sent to your own Plex: an address plex.tv lists for your servers, the address already
  saved, or one on your home network. Any other address needs the token pasted with it.
- The sign-in cookie can't be read by page scripts, isn't sent by other sites' requests, and is marked secure when
  you use the pages over HTTPS (directly or behind a proxy that sets `X-Forwarded-Proto`).
- Note repositories are read as untrusted data: a bundle over 16 MB is ignored, and every note is checked before use.
