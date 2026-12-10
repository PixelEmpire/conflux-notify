# Conflux Notify

Sends Conflux notifications to your studio's chat: review notes and replies, client notes, version approvals,
publishes, failed review media, and anything other plugins raise with `conflux.notify(...)`.

| Channel | Posts to |
| --- | --- |
| **Slack** | An incoming webhook (Apps > Incoming Webhooks, or your own Slack app) |
| **Discord** | A channel webhook (channel Settings > Integrations > Webhooks) |
| **Microsoft Teams** | A Workflows webhook ("Post to a channel when a webhook request is received"). Office 365 connector webhooks are being retired by Microsoft and aren't supported. |
| **Webhook** | Any https endpoint, as JSON (trackers, in-house bots, Zapier, n8n), optionally signed |

Slack and Discord can also **message people directly**: for each kind of notification you pick **Channel**,
**Direct**, **Both** or **Off**. Notes, replies, status changes and failed jobs default to Both; publishes and
other plugins' kinds to Channel.

Free, MIT licensed. Needs Conflux 1.0 (notification hub, DB v16+) and the Conflux sender.

## Install

1. An administrator gets **Conflux Notify** from the **Exchange** in the Plugin Manager (or **Install from File...**
   with a `.cfxp` from this repository's releases).
2. Make sure the **sender** runs on one always-on computer (`python -m core.sender setup ... --install`, see
   Conflux's `Documentation/SENDER.md`). It loads plugins built for `service`, so it picks Notify up on its next
   start.
3. **Preferences > Plugins > Notify**: paste each webhook URL, choose what each channel sends, press **Send Test**.
4. **Preferences > Notifications > Outside channels**: switch the channels on.
5. Everyone can add their Slack / Discord / Teams ids in **Preferences > Plugins > My chat accounts** to be
   @mentioned when a notification is for them.

## Secrets

Webhook URLs are secrets: they're saved in the studio's secrets file, never in the database, and only the sender
and administrators' computers can read them. Without the file on your computer, set them on the sender computer:

```
python -m core.sender secret set notify slack_webhook https://hooks.slack.com/services/...
python -m core.sender secret set notify discord_webhook https://discord.com/api/webhooks/...
python -m core.sender secret set notify teams_webhook https://...
python -m core.sender secret set notify webhook_url https://tracker.example.com/conflux
python -m core.sender secret set notify webhook_signing_key <long random text>      # optional
python -m core.sender secret set notify slack_bot_token xoxb-...                    # Slack direct messages
python -m core.sender secret set notify discord_bot_token <bot token>               # Discord direct messages
python -m core.sender secret set notify slack_webhook.12 https://...                # project 12's own channel
```

## Routing

Each channel has its own rules (studio settings, Preferences > Plugins > Notify):

- **What it sends**: each notification kind, Conflux's and other plugins', goes to the **Channel**, **Direct** to
  the people it's for, **Both**, or is **Off**. Teams and the plain webhook have Channel and Off only.
- **Client notes**: off keeps client feedback out of that app.
- **Mentions**: @mentions the people a notification is for (Slack member ID, Discord user ID, Teams sign-in; Teams
  falls back to the Conflux account's email).
- **Project channels**: a project with its own webhook posts there instead of the studio channel; **Only projects
  with their own channel** stops everything else.

## Direct messages

- **Slack**: create a Slack app with the `chat:write` scope, install it to the workspace and paste its Bot User
  OAuth Token (`xoxb-...`) as the Slack bot token. Messages arrive in the app's direct messages.
- **Discord**: create a bot in the Developer Portal, add it to your server and paste its token. It can only message
  people who share a server with it.
- Everyone adds their Slack member ID / Discord user ID in **My chat accounts**; people without one get no direct
  message. **Test DM** sends one to your own id.
- When the channel post and some direct messages went out, a failed direct message is only logged, so a retry never
  posts the rest twice. When nothing went out, the delivery is retried as usual.

## Links back to Conflux

Chat apps only make `https` links clickable, so **Open in Conflux** points at a small page that opens the
`conflux://` link on the reader's computer (`https://pixelempire.github.io/conflux-exchange/open/#version/42`). The
part after `#` never reaches the page's server, and the page only opens Conflux's own link kinds. Studios can host
their own copy and change **Open page**, or leave it empty to show the `conflux://` link as text.

## The plain webhook

Each post is the whole notification:

```json
{"conflux": 1, "id": 81, "kind": "note.added", "title": "leah added a note on beauty v001", "body": "Sky too bright",
 "project": {"id": 1, "name": "ALPHA"}, "facts": {"Project": "ALPHA", "Shot": "SEQ_010 / SH010",
 "Version": "beauty v001", "Frames": "1001-1002"}, "actor": "leah", "recipients": [{"id": 3, "username": "artie",
 "full_name": "", "email": ""}], "link": {"version_id": 42, "note_id": 9}, "conflux_url": "conflux://version/42?note=9",
 "open_url": "https://...#version/42?note=9", "client": false, "source": "core", "data": {...}}
```

Headers: `X-Conflux-Event: <kind>` and, with a signing key, `X-Conflux-Signature: sha256=<HMAC-SHA256 of the body>`.

## Development

The plugin is the `notify/` folder; `exchange/` holds its Exchange icon and screenshots (never packaged).

- Try it: add this repository's folder to `plugin_paths:` in Conflux's `config/global_config.yaml` (or
  `CONFLUX_PLUGIN_PATH`), then **Reload Plugins**.
- Tests run inside a Conflux checkout: `pip install pytest pytest-qt`, then
  `CONFLUX_ROOT=../Conflux python -m pytest` (default: a `Conflux` folder next to this one).
- Release: bump `version` in `notify/plugin.json` and `CHANGELOG.md`, then `git tag -a v1.0.1 -m "What's new"` and
  push the tag. `.github/workflows/release.yml` builds and signs the package in the `release` environment, attaches
  it to a GitHub release and adds it to the Conflux Exchange.
