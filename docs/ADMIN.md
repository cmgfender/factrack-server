# Look after Factrack Server

[Factrack Server](../README.md) / Administration · [Installation](INSTALL.md) · [Troubleshooting](TROUBLESHOOTING.md)

## Back up and restore

1. Open **Settings → Advanced settings → Backup → Download backup**. Store the ZIP privately, away from the server it protects. It contains settings, your facts, title status and records of subtitle files the server manages. Back up actual media and subtitle files separately.
2. For a move, decide whether to **Include sign-ins and keys**. It requires the current server password. The default leaves out sign-ins, API keys and paired devices. A ZIP that includes them can grant access to your services. The password check authorizes the export. Do not assume the ZIP is encrypted.
3. For a new instance, mount the same media and choose **Restore a backup** on the welcome screen. On an existing server, download a fresh backup of the destination first, then use **Settings → Advanced settings → Backup → Restore a backup**.
4. Select the ZIP and review the replacement warning. Restoring replaces settings, facts and history. Factrack keeps the previous state as `before-restore.zip` in its settings folder. The destination’s web password stays in place.
5. Reconnect accounts and check paired devices as needed. Check folder paths, run **Settings → Check setup → Check now**, and play a known title. When moving machines, avoid having two instances writing to the same media share.

For one title, use **More → Backups** on its page instead of restoring a whole server.

## Update Factrack

Back up first. Confirm `/config` is persistent and record the current image tag, ports, mounts and user IDs. Choose a time when nobody is watching.

- **Unraid.** Under **Docker**, check for updates and update **Factrack**. Keep the existing configuration and media mounts.
- **Docker Compose.** In the project directory, check the image tag in `compose.yaml`, then run the commands below. An exact tag such as `:0.8.1` stays at that version until you change it.

```bash
docker compose pull factrack
docker compose up -d factrack
docker compose ps
```

- **Docker run.** Pull the chosen image, then recreate the container with the same port, configuration folder, media mounts and environment. Keep the old configuration and backup until the new installation is verified. Restarting an existing container alone keeps its old image.

Reload open pages, verify the version in the footer and check a familiar title. **Upgrading from 0.6.1 or earlier** refreshes managed subtitle files once and changes the Jellyfin and Emby filenames. This refresh uses no generation. Edited files are left alone. Older releases can show duplicate labels if you roll back. See the [release notes](releases/v0.7.0.md) before reverting.

## New titles and webhooks

Open **Settings → Advanced settings → Schedule**. The initial schedule is daily at 3 a.m. by the server clock. Check the container’s time zone if that is not your local time.

| Control | What it does |
| --- | --- |
| **Look for new titles** | Looks for new items on the chosen schedule. Set the interval and start hour here. |
| **Bring in new community facts** | Refreshes community facts for existing titles during the scheduled check. |
| **Pick up new titles as they arrive** | Checks Plex, Jellyfin or Emby about every ten minutes and responds to configured new-item webhooks. |

For a manual check choose **Library → Library actions → Find new titles**. Folders use the scheduled scan or an event from Radarr or Sonarr. An event can arrive before the library match or subtitle file is ready.

### Connect a sender

Copy the full webhook URL from **Settings → Where your media is** for your current source. Open Factrack using a name or LAN address the sending service can reach. Preserve any path prefix and secret key. Treat every webhook URL as private.

| Source | Setup |
| --- | --- |
| Plex | [Add a Plex webhook and check delivery](PLEX.md#pick-up-new-titles). Requires Plex Pass. Replace an old unkeyed URL from 0.3.1 or earlier. |
| Jellyfin | Follow the [Generic destination and JSON template](JELLYFIN.md#tell-factrack-about-new-titles). |
| Emby | [Add a Webhooks notification in Emby](EMBY.md#pick-up-new-titles) for **New Media Added**. Requires Emby Premiere. |

Radarr, Sonarr, Seerr, Tautulli and Bazarr share one address, whatever your media server. Open **Radarr, Sonarr, Seerr… or Bazarr (optional)** under **Where your media is** and copy **Address for other apps**. The older Radarr and Sonarr address keeps working.

| App | Setup |
| --- | --- |
| Radarr and Sonarr | Open **Settings → Connect**, add **Webhook**, paste the address and enable **On File Import**, **On File Upgrade** and **On Rename**. |
| Seerr, Overseerr or Jellyseerr | Open **Settings → Notifications → Webhook**. Turn it on, paste the address, keep the JSON as it is and enable **Request Available**. |
| Tautulli, for Plex | Open **Settings → Notification Agents** and add a **Webhook**. Paste the address, keep the method at **POST** and enable **Playback Start** and **Recently Added**. Paste the **Tautulli JSON data** from Factrack’s Settings under **Data** for both. |
| Bazarr | Open **Settings → Subtitles → Custom Post-Processing**, turn it on and paste the **Bazarr command** from Factrack’s Settings. |

With Plex, Jellyfin or Emby, Factrack looks at the library again after 20 seconds and a few more times over the next 15 minutes, because these apps can report a file before the media server has read it.

**Check it.** Add one item, let the sender finish identifying it, then check for its event under `logs/factrack.log` in the configuration folder. Look for the title in the Library. A 403 usually means the address lost its key. Copy it again from Settings.

## Send notifications

This is the other direction. Factrack tells you when facts are ready, drafts need review or a media server is unavailable.

1. Open **Settings → Advanced settings → Notifications**.
2. Under **Send them to**, choose Discord, Slack, Telegram, Pushover, ntfy, Gotify, Apprise or **Another program (JSON)**. Fill in what the page asks for. The steps for each service appear below the fields. Keep addresses and tokens private.
3. Select **Save and send a test**. Confirm delivery in the destination. Expect one summary per batch. Use **Turn off** to stop delivery.

## Dashboard counts

On your LAN, replace the example host with your server and keep any configured prefix.

```bash
curl -fsS http://tower:8642/healthz
curl -fsS http://tower:8642/api/v1/status
```

`/healthz` checks that the web process responds. `/api/v1/status` includes the version, media type, scan health and counts. A web process can be healthy while `ok` in the status response is false. Check the media connection if that happens.

For [Homepage](https://gethomepage.dev), adapt this service to your `services.yaml` group.

```yaml
- Media:
    - Factrack:
        href: http://tower:8642
        widget:
          type: customapi
          url: http://tower:8642/api/v1/status
          mappings:
            - { field: with_facts, label: Ready titles, format: number }
            - { field: facts, label: Facts, format: number }
            - { field: need_subtitles, label: Need subtitles, format: number }
```

For Home Assistant, the [Factrack integration](../integrations/home-assistant/README.md) adds these counts, what is playing and the fact on screen. For the counts alone, [Home Assistant’s RESTful sensor](https://www.home-assistant.io/integrations/sensor.rest/) also works. Use the status URL and `value_template: "{{ value_json.with_facts }}"`. Counts do not include movie names. Keep the endpoint on your trusted network.

## What leaves your server

- **Community facts.** Requests go to enabled collections and can reveal title identifiers. Private repositories can use a read-only GitHub token. A mirror does not receive that token.
- **Optional generation.** Your selected provider can receive subtitle text and reference passages. Web research contacts external sources. Review the provider and cost settings before enabling it.
- **Matching and playback.** The connected media server supplies library and playback information. Folder lookups can use Wikidata or an optional OpenSubtitles hash lookup. Review which devices can follow playback under **Phones and tablets**.
- **Sharing and notifications.** Opening a sharing draft sends content to GitHub. Notifications go to your selected destination. Review both before enabling them.

Keep the port private. The web password does not cover every player API. [Security guidance](../SECURITY.md) · [Report a problem](TROUBLESHOOTING.md#get-help)
