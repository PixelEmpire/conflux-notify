# Changelog

## 1.0.0

First release, through the Conflux Exchange.

- Slack, Discord, Microsoft Teams (Workflows webhooks) and plain JSON webhook channels for Conflux's notification hub.
- A studio channel per app, plus optional per-project channels.
- Slack and Discord direct messages (bot tokens): each kind goes to the channel, directly to the people it's for,
  both, or nowhere.
- Per channel: which kinds it sends, client notes on or off, @mentions, only projects with their own channel.
- Preferences > Plugins > Notify (administrators) with Send Test, and My chat accounts (everyone).
- Open in Conflux buttons through an https open page; the plain webhook can be signed (HMAC-SHA256).
