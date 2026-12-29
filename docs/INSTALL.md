# Install Factrack Server

[Factrack Server](../README.md) / Installation · [First movie](FIRST-RUN.md) · [Upgrades](ADMIN.md#update-factrack)

Pick **one** installation method. The container includes the web interface and FFmpeg. It runs on amd64 and arm64 and needs no separate database. For manual subtitles without a server, see the [Jellyfin 12 plugin](../integrations/jellyfin/README.md).

## Before you install

- **Media** is the folder that contains the real video files. Factrack needs to read subtitles and create small `.srt` files beside the videos. Give it access only to the libraries you intend to use.
- **Config** is a dedicated persistent folder for this server’s settings, private credentials, edits and history. Never point it at your media, a whole appdata share or another app’s configuration. The container can change the owner of files inside this folder at startup.
- **Port 8642** serves the web interface and player API. Keep it on a trusted network. Do not forward it from your router.

## Unraid

1. In **Apps**, search for **Factrack** and click **Install** on the [Community Apps listing](https://ca.unraid.net/apps/factrack-1cw3r1v1aerls7).
2. Set **Media** to the share containing the movies and shows, for example `/mnt/user/media`. Keep the mapping read/write.
3. Check **Config** in the advanced view. The template default is `/mnt/user/appdata/factrack`. Leave **Web UI port** at `8642` unless another service uses it.
4. Select **Apply**. In **Docker**, open Factrack’s **WebUI**. If you changed the host port, use that port in the browser and any integration.
5. [Connect your first library](FIRST-RUN.md#connect-one-library). If setup reports a permission issue, read [Permissions](#permissions) before changing a share.

## Docker Compose

Create a new folder for the Compose project. Save the example below as `compose.yaml`. Create the dedicated configuration folder on the host and replace the two example paths with existing absolute paths. These mappings deliberately fail if you mistype a source directory.

```yaml
services:
  factrack:
    image: ghcr.io/cmgfender/factrack-server:latest
    restart: unless-stopped
    ports:
      - "8642:8642"
    environment:
      PUID: "1000"
      PGID: "1000"
      TZ: "Etc/UTC"
    volumes:
      - type: bind
        source: /srv/media
        target: /media
        bind:
          create_host_path: false
      - type: bind
        source: /srv/appdata/factrack
        target: /config
        bind:
          create_host_path: false
```

Replace `1000` with the IDs that can write to your media. Change `Etc/UTC` to your time zone if you want scheduled checks to follow local time. On the host, run these commands from the folder containing `compose.yaml`.

```bash
docker compose config --quiet
docker compose up -d
docker compose ps
docker compose logs --tail 50 factrack
```

**Check the result.** Open `http://YOUR-SERVER:8642` and look for **Welcome to Factrack**. For an isolated port conflict, change the mapping to something like `"8643:8642"` and open port `8643`. [Docker bind mount reference](https://docs.docker.com/engine/storage/bind-mounts/)

## Docker run

If you prefer one command, use the [Docker example](../README.md#run-it-on-unraid-or-any-docker-host). That example uses Unraid paths and IDs. On another Linux host, change the source paths and add `-e PUID=1000 -e PGID=1000` before the image name, substituting the correct IDs. Use `docker logs --tail 50 factrack` to check startup.

## Lock the container down (optional)

Factrack needs no administrator rights. If your settings folder already belongs to the user you run it as, you can start it as that user, with everything else taken away. Add this to the service in `compose.yaml` and remove `PUID` and `PGID`:

```yaml
    user: "1000:1000"
    read_only: true
    tmpfs:
      - /tmp
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
```

Only `/config` and your media folders can then be written to.

## Map the same files

Imagine the file on disk is `/mnt/user/media/Movies/Arrival (2016)/Arrival (2016).mkv`. Two containers can give that file different names.

| Place | Folder in that place |
| --- | --- |
| Unraid host | `/mnt/user/media/Movies` |
| Plex, Jellyfin or Emby with the share mounted at `/data` | `/data/Movies` |
| Factrack with the share mounted at `/media` | `/media/Movies` |

On **Pick libraries**, match `/data/Movies` on the left to `/media/Movies` on the right. Keep the spelling and capitalization exact. If the host share contains separate movie and TV folders, check both rows. When using separate shares, mount them at distinct paths such as `/media/Movies` and `/media/TV`.

**Already installed?** Go to **Settings → Where your media is → Libraries**, correct the paths and select **Save libraries**. For plain folders use **Change folders**. A green indicator means the path exists. Open **Settings → Check setup → Check now** to check writing and subtitle access.

## Permissions

The image defaults to user `99` and group `100` on Unraid. For a Linux account with the right media access, `id -u` and `id -g` show its numeric IDs when run as that account. Use **PUID** and **PGID** to run Factrack under those IDs. **UMASK** controls permissions on newly created files. Use `002` only if other members of the group should also be able to edit them.

If setup suggests IDs, check that they match the intended account. Adjust the mapping or container IDs, apply the change and run **Check now** again. The wizard can resume after a restart. Avoid granting write access to everyone just to clear an error.

## Choose an image

| Image suffix | What you get when you pull |
| --- | --- |
| `:latest` | Latest published release |
| `:0.7` | Most recent 0.7 update |
| `:0.8.0` | The exact 0.8.0 release |
| `:main` | A development build from merged changes |

A tag selects the image to pull. [Update the running container](ADMIN.md#update-factrack) to use it.

## Password and proxy settings

Set a password in the wizard or **Settings → Password**. Without one, anyone who can reach the pages can change settings. The password covers the web pages. Player endpoints under `/api/v1` have their own access rules. Keep the service private. See [SECURITY.md](../SECURITY.md).

- Without a password, use a LAN IP, a bare hostname such as `tower`, or a supported home-network name ending in `.local`, `.lan`, `.home.arpa` or `.ts.net`. Set a password locally before using a custom domain. `FACTRACK_ALLOWED_HOSTS` can allow a specific hostname and does not authenticate visitors.
- With a password and your own domain, set `FACTRACK_ALLOWED_HOSTS` to that domain too. Other domains pointed at your server are then refused.
- To show Factrack inside a dashboard such as Organizr or Homarr, set `FACTRACK_ALLOWED_FRAMES` to the dashboard's address, for example `https://dash.example.com` or `http://192.168.1.9:7575`. Separate several with commas. Other sites can't show Factrack's pages inside theirs. If Factrack has a password and the dashboard has a different domain or IP address, browsers don't keep the sign-in there: use a normal link in the dashboard, or put both under one domain.
- To serve the UI under `https://media.example.com/factrack`, set `FACTRACK_BASE_PATH=/factrack`. Include that prefix in phone links and plugin addresses. The proxy can keep or strip the prefix.
- If pages load but edits fail, preserve the original host, port and protocol at the proxy. For nginx, pass `proxy_set_header Host $http_host;` and the correct `X-Forwarded-Proto`. Check the result by saving one setting.
- Ten failed passwords in ten minutes pause sign-in for ten minutes. If you own the server and lost access, stop the container, back up `/config/settings.json` privately, remove only the `ui_password_hash` property with a JSON editor and restart on a trusted LAN. Set a new password immediately.

[Next, prepare your first movie](FIRST-RUN.md) · [Jellyfin setup](JELLYFIN.md) · [Troubleshooting](TROUBLESHOOTING.md)
