# Get more from your library

[Factrack Server](../README.md) / Library · [First movie](FIRST-RUN.md) · [Watch in your player](WATCHING.md)

## Find a free match

Open **Library → Available to add**, pick a title and choose **Get facts** beside the **Free** label. This action requests community facts. When it says **Ready**, open the title for the first fact time.

![Library with poster art, filters and title actions](screenshots/library.png)

| View | What it means |
| --- | --- |
| **All titles** | Includes movies and individual episodes. Searching or choosing a library changes the totals. |
| **Community matches** | A collection lists this title. It may already be ready or still need subtitles. |
| **Available to add** | Community matches you can request now. Timing still has to fit your copy. |
| **Ready to watch** | Titles with prepared facts. Open one to see which facts were selected. |

The counts overlap. For example, an episode you just prepared can count as both a community match and a ready title. **Clear filters** restores the whole library. On a phone, open **Filters** for the extra choices.

## Add a show or a library

1. To check a show, pick its library and expand the show. Confirm the episodes belong to the right series. Choose **Get facts for this show**. A search can display a single episode while this action covers the full show in that library.
2. To check all eligible titles instead, use **Library actions → Get facts for every title**. Treat this as a library-wide request even if you filtered the screen first.
3. Read **Before you start**. Check the title count, library, enabled sources and any possible provider usage. Cancel if you only wanted one title. If the selection or limits changed, request another preview.
4. Confirm the work. Follow **In progress**. If a batch could use paid generation, **Stop the AI** lets the current title finish and continues the remaining work with community facts.

The server can resume interrupted work after a restart. If a request is interrupted, check progress before submitting it again. **Find new titles** refreshes the inventory. It is a different action from requesting facts for every title.

## Choose which facts to show

Open **Settings → Which facts you see**. Changes can rewrite the generated subtitle files for the whole library. Start with one change and check the playback preview on a title you know.

| Setting | Start here |
| --- | --- |
| **Amount** | Light spaces facts at least 12 minutes apart. Medium aims for about five minutes. Heavy shows all that fit. The number of available facts still matters. |
| **Maximalist** | Includes unchecked facts that fit. With generation enabled, filling long stretches can use your provider and counts toward its limits. The default gap is two minutes. |
| **Which facts** | Choose **Ranked if available** to use a collection’s ranking when present. Check the evidence on unreviewed material. |
| **Kinds of facts** | Try **Details** for visual references or **Goofs** for continuity errors. Include **Trivia** for casting and production stories. |
| **Show spoilers** | Leave off for a first watch to exclude facts marked as revealing later events. |
| **Fact language** | Facts without that translation are skipped. Changing this is different from changing the subtitle file’s language code. |

### Three choices that sound alike

- **Community facts only** in the setup wizard leaves generation off. You can still add facts by hand.
- **Listed by** in the Library is a browsing filter. If Film Society lists a movie and Cinema Club has facts for it too, **Get facts** can use both enabled collections.
- **Where facts come from** in playback settings controls which facts viewers see. **Community and yours** includes local corrections. **Community only** leaves local edits out of playback and stops automatic generation. **This server only** excludes community facts and can use a configured provider even on a title with a community match.

### Add another collection

1. Go to **Settings → Advanced settings → Community facts**. Check **Use community facts** and run **Test community connection**.
2. The default is `cmgfender/factrack`. Under **More fact collections**, select **Add a repository**. Enter a GitHub `owner/name` or a mirror’s files URL. Use a fine-grained token with read-only Contents access only for a private GitHub repository.
3. Factrack reads the default first and adds missing facts from enabled collections in order. Choose **Make default** only if you also want the new repository to receive future sharing drafts.
4. Return to the Library. Check a known title and its collection names. Clear the filter to see everything again.

## Edit a fact and check its proof

![A title page showing a fact, the quoted evidence and its source](screenshots/title.png)

1. Open a prepared title and expand a fact. Compare the claim with its **Proof** and the linked page. Use **Shows at** to adjust the timing against your copy.
2. Edit the wording, or select **Add a fact** to write your own. Include a source name, link and the exact supporting passage. Use **Hide** for an unwanted community fact or **Delete** for a local entry.
3. Select **Save changes**. Check the playback preview before sending the updated subtitles to your player. If you saved a correction but still see the original, check **Where facts come from**.
4. For a title awaiting review, verify each draft, select **This is right** where appropriate, save, then choose **Send to Plex**, **Send to Jellyfin**, **Send to Emby** or **Update subtitles**, depending on your source.

Local changes can apply to the same matched title in more than one library. Your edits and hidden facts live under `tracks/` in the configuration directory. Collection updates preserve that local layer. Use **More → Backups** to restore a saved version when available.

## Import facts

1. On the title page, choose **Import facts**. Copy the blank template for new entries or copy the template with current facts to make corrections. Keep the IDs for entries you intend to update.
2. Supply a time or dialogue line, your fact, a source link and a quote that supports it. Paste the JSON and select **Check facts**.
3. Review additions, updates, duplicates and errors. Check the totals on the **Add** or **Update** button, then use it to save the valid entries. You can fix the other entries later.

**Replacing a whole set** affects every local fact for this title, including checked facts. Fix all errors first. Open **Replace all local facts instead → Review replacement** and compare the totals. **Keep current facts** cancels. Confirming saves a backup of the previous set. Community facts stay in place.

## Share with the community

Use **Share on GitHub** for one eligible fact or **Review & share** for a group. Opening a draft sends its text, timing and first eligible proof to GitHub. Check the destination repository and remove anything private before opening a draft.

Use a short supporting quote of up to 400 characters. Check possible duplicates. If a draft is too long, copy the supplied text into the **Notes** box. Sign in, review the license and submit only when ready. Each part may create a public issue. [Report an incorrect community fact](https://github.com/cmgfender/factrack/issues/new?template=wrong-note.yml)

## Try optional generation

Community facts are free. A hosted provider can charge for both drafting and verification. A single title you start by hand can bypass the automatic title limits. Set a provider-side spending limit if you need a hard budget.

1. Open **Settings → AI facts**. Pick Claude, Gemini, an OpenAI-compatible endpoint or Ollama. Enter the requested connection details, select **Only when I ask** under **When the AI writes facts**, and wait for Settings to confirm the change.
2. Set daily and monthly title limits. **Zero means unlimited**. Turn off **Let apps ask for facts** if you want to control requests from this page. Leave **Show new AI facts automatically** off for manual review.
3. Use **Test AI connection**. Open one title with English text subtitles. Check that playback includes local facts. Select **Get facts** and read the confirmation. Check usage in Settings afterward.
4. Read the draft against the quotation, edit or reject unsupported claims and publish the facts you approved.

**Research on the web too** adds articles cited by Wikipedia and, with supported providers, web search results. This can cost more. Factrack checks quotations against source text and can use a second verification pass. A matching quotation can still be taken out of context.

**More → Find more** keeps existing facts. **Replace unchecked drafts** can replace older unchecked corrections. Back up first. [Provider options](COMMAND-LINE.md#providers) · [Data sent outside the server](ADMIN.md#what-leaves-your-server)
