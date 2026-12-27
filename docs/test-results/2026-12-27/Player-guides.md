# Plex and Emby guide checks

27 December 2026 · [Plex](../../PLEX.md) · [Emby](../../EMBY.md) · [Server guides](Server-guides.md)

## What changed and why

- The README sent Plex and Emby viewers to a shared summary. Both now have full guides beside Jellyfin, with links from first run, player selection, troubleshooting and webhook setup. The opening pitch, demonstration and install links remain above the tutorial index.
- Plex help treated **Use local assets** as a prerequisite. The current [movie](https://support.plex.tv/articles/advanced-settings-plex-movie-agent/) and [series](https://support.plex.tv/articles/advanced-setting-plex-tv-series-agent/) agents read external subtitles either way. Direct viewers to the file, the specific title’s refresh action and the correct playback copy. Only the help text in the Unraid template’s **Requires** field changed.
- Emby help assumed the first of two identical SRT labels always meant trivia. Use a known fact time and the next line of dialogue to distinguish them. Explain the difference between the player’s short label and the file on disk.
- The Emby webhook instructions pointed to the wrong menu. Include the [Premiere requirement](https://www.emby.media/support/articles/Webhooks.html), the Webhooks plugin and [user notification settings](https://emby.media/support/solutions/articles/44001159719-notifications/). Explain how to check delivery separately from finding a community match.
- The server’s **How to watch** page now links to the guide for the connected player. The existing shortcut to ready titles still works through a reverse proxy. No credentials, server addresses or item IDs go in the guide link.

## Checks run locally

- Rendered the Markdown, verified file and section targets, checked that the README uses absolute links and compared the Unraid template to main. The overview, gallery, ports and install settings were unchanged.
- Rendered **How to watch** and **Settings** for Plex, Jellyfin, Emby, folders and no source. Checked the inline scripts with Node. Verified the three player links and the absence of an unrelated link for folders or no source. [Regression test](../../../tests/test_player_guides.py)
- Checked the menu labels with the combined track both enabled and disabled for each of the three servers.
- Processed a short generated MKV, English SRT and one saved fact in separate Plex and Emby test folders. Both filename pairs matched the guides. Only the combined track contained the second dialogue line. Original video and English SRT bytes were unchanged.
- Simulated Plex track selection, combined captions, subtitles off, two ready episodes and one missing episode, a pending refresh and protection of the English track. Simulated Emby identification, local sign-in, folder mapping and an individual refresh.

## Checks for a real TV

Use a test library and your own playback profile. Start ten seconds before the first fact time, confirm the fact appears and compare both tracks at the next dialogue line. Switch back to the original captions. If using a webhook, add one matched title and check for a real library event. No live account, real TV client, paid webhook delivery or production library was used in the local checks.
