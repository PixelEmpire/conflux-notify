"""
The channels conflux-notify adds to Conflux's notification hub: Slack, Discord, Microsoft Teams and a plain webhook.

Each one posts to an incoming-webhook URL. The URLs are secrets (core/secret_store.py): they live in the studio's
secrets file, never in the database, and only the sender (and administrators' computers) can read them.

    notify:
      slack_webhook: https://hooks.slack.com/services/...       # the studio's channel
      slack_webhook.12: https://hooks.slack.com/services/...    # project 12's own channel (optional)
      discord_webhook: https://discord.com/api/webhooks/...
      teams_webhook: https://....logic.azure.com/workflows/...   # a Teams "Workflows" webhook
      webhook_url: https://tracker.example.com/conflux-hook
      webhook_signing_key: a-long-random-text                   # optional: signs the plain webhook's posts

Slack and Discord can also send direct messages to the people a notification is for, with a bot token:

      slack_bot_token: xoxb-...        # a Slack app with the chat:write scope, installed in the workspace
      discord_bot_token: ...           # a Discord bot that shares a server with the people it messages

People give their Slack member ID / Discord user ID in Preferences > Plugins > My chat accounts.

Routing rules are studio settings of the plugin, key "channels":
    {"slack": {"routes": {"note.added": "both", "publish.done": "channel", ...}, "client_notes": true,
               "mentions": true, "projects": "all"}}
A route is "channel" (the channel's webhook), "direct" (a direct message to each person it's for), "both" or "off".
Kinds without a route use DEFAULT_ROUTE (older "skip_kinds" lists still mean "off").
"""

import hashlib
import hmac
import json
import logging
import urllib.error
import urllib.request

from core.notifications import NotificationChannel

from conflux_notify import messages

logger = logging.getLogger("Conflux.notify")

PLUGIN_ID = "notify"
VERSION = "1.0.0"
TIMEOUT = 10
TEST_KIND = "notify.test"

DEFAULT_RULES = {"routes": {}, "client_notes": True, "mentions": True, "projects": "all"}
CHANNEL, DIRECT, BOTH, OFF = "channel", "direct", "both", "off"
ROUTES = (CHANNEL, DIRECT, BOTH, OFF)
# Notifications that are about someone (their version, their note): by default to the channel and to them directly,
# where the channel can send direct messages. Everything else (publishes, plugins' kinds) to the channel only.
PERSONAL_KINDS = ("note.added", "note.reply", "note.addressed", "note.closed", "version.status", "job.failed")

SLACK_API = "https://slack.com/api"
DISCORD_API = "https://discord.com/api/v10"
# projects: "all" (the studio webhook, or a project's own), "own" (only projects with their own webhook)

# Per-user ids for mentions (Preferences > Plugins > My chat accounts): user preference plugin.notify.<key>
MENTION_KEYS = {"slack": "slack_id", "discord": "discord_id", "teams": "teams_email"}


class SendError(RuntimeError):
    pass


def post_bytes(url, data, headers=None, timeout=TIMEOUT):
    """POSTs a JSON body (bytes). :return: (status, response text) :raises SendError: on any HTTP or network failure"""
    request = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": f"conflux-notify/{VERSION}", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read(300).decode("utf-8", "replace").strip()
        except Exception:
            pass
        if e.code == 429:
            raise SendError(f"Rate limited (HTTP 429), will retry. {detail}".strip()) from None
        if e.code in (401, 403, 404, 410):
            raise SendError(f"HTTP {e.code}: the webhook URL was refused. Check it in Preferences > Plugins > "
                            f"Notify. {detail}".strip()) from None
        raise SendError(f"HTTP {e.code}: {detail or e.reason}") from None
    except urllib.error.URLError as e:
        raise SendError(f"Couldn't reach the webhook: {e.reason}") from None
    except (TimeoutError, OSError) as e:
        raise SendError(f"Couldn't reach the webhook: {e}") from None


def post_json(url, payload, headers=None, timeout=TIMEOUT):
    return post_bytes(url, json.dumps(payload).encode("utf-8"), headers=headers, timeout=timeout)


class WebhookChannelBase(NotificationChannel):
    """What every conflux-notify channel shares: its webhook secret, routing rules, mentions and the test kind."""

    secret_key = ""
    bot_secret = None  # set by channels that can send direct messages

    def __init__(self, settings=None):
        super().__init__(settings=settings)
        self.required_secrets = (self.secret_key,)

    # ---------- secrets ----------

    def project_secret_key(self, project_id):
        return f"{self.secret_key}.{int(project_id)}"

    def _secret_names(self):
        from core import secret_store
        return set(secret_store.keys(PLUGIN_ID))

    def project_ids_with_webhook(self):
        prefix = self.secret_key + "."
        found = []
        for key in self._secret_names():
            if key.startswith(prefix) and key[len(prefix):].isdigit():
                found.append(int(key[len(prefix):]))
        return sorted(found)

    @property
    def supports_direct(self):
        return bool(self.bot_secret)

    def has_bot(self):
        return self.supports_direct and self.settings is not None and bool(self.settings.has_secret(self.bot_secret))

    def missing_secrets(self):
        """
        Can send with the studio webhook, any project's own one (then only for those projects), or a bot token
        (then only direct messages).
        """
        if self.settings is None:
            return [self.secret_key]
        if self.settings.has_secret(self.secret_key) or self.project_ids_with_webhook() or self.has_bot():
            return []
        return [self.secret_key]

    def webhook_for(self, project_id):
        """A project's own webhook, else the studio's (unless rules say only projects with their own)."""
        if project_id:
            own = self.settings.secret(self.project_secret_key(project_id))
            if own:
                return own
            if self.rules().get("projects") == "own":
                return None
        elif self.rules().get("projects") == "own":
            return None
        return self.settings.secret(self.secret_key)

    # ---------- rules ----------

    def rules(self):
        stored = {}
        try:
            stored = (self.settings.studio.get("channels") or {}).get(self.name) or {}
        except Exception as e:
            logger.debug(f"conflux-notify: couldn't read the routing rules: {e}")
        return {**DEFAULT_RULES, **stored}

    def open_page(self):
        try:
            value = self.settings.studio.get("open_page")
        except Exception:
            value = None
        return messages.DEFAULT_OPEN_PAGE if value is None else value

    def default_route(self, kind):
        return BOTH if self.supports_direct and kind in PERSONAL_KINDS else CHANNEL

    def route(self, kind, rules=None):
        """Where a kind goes: channel, direct, both or off (direct and both become channel where DMs can't be sent)."""
        rules = rules or self.rules()
        value = (rules.get("routes") or {}).get(kind)
        if value not in ROUTES:
            value = OFF if kind in (rules.get("skip_kinds") or []) else self.default_route(kind)
        if not self.supports_direct:
            value = {DIRECT: OFF, BOTH: CHANNEL}.get(value, value)
        return value

    def targets(self, notification):
        """(webhook URL or None, send direct messages?) for a notification, following the rules."""
        data = notification.get("data") or {}
        if notification.get("kind") == TEST_KIND:
            if data.get("channel") != self.name:
                return None, False
            return self.webhook_for(notification.get("project_id")), False
        rules = self.rules()
        route = self.route(notification.get("kind"), rules)
        if route == OFF or (data.get("tag") == "client" and not rules.get("client_notes", True)):
            return None, False
        url = self.webhook_for(notification.get("project_id")) if route in (CHANNEL, BOTH) else None
        direct = route in (DIRECT, BOTH) and self.has_bot() and bool(notification.get("recipients"))
        return url, direct

    def wants(self, notification):
        url, direct = self.targets(notification)
        return bool(url or direct)

    # ---------- mentions ----------

    def mention_ids(self, message):
        """[(user, id)] for the recipients who gave their id for this channel (when the rules mention people)."""
        if not self.rules().get("mentions", True):
            return []
        return self.account_ids(message)

    def account_ids(self, message):
        """[(user, id)] for the recipients who gave their id for this channel in My chat accounts."""
        if self.name not in MENTION_KEYS:
            return []
        from database import db_manager
        key = f"plugin.{PLUGIN_ID}.{MENTION_KEYS[self.name]}"
        found = []
        for user in message.recipients:
            try:
                value = db_manager.get_user_preference(user["id"], key)
            except Exception:
                value = None
            value = (value or "").strip()
            if not value and self.name == "teams":
                value = user.get("email") or ""
            if value and value != "None":
                found.append((user, value))
        return found

    # ---------- sending ----------

    def deliver(self, notification):
        """
        Posts to the channel and/or messages each person directly. When some of it went out, failures are only
        logged (a retry would post the rest twice); when nothing did, it raises so the hub retries.
        """
        url, direct = self.targets(notification)
        if not url and not direct:
            raise SendError(f"No {self.label} webhook for this project")
        message = messages.build(notification, open_page=self.open_page())
        sent, errors = 0, []
        if url:
            try:
                self.post(url, message)
                sent += 1
            except Exception as e:
                errors.append(f"channel: {e}")
        if direct:
            for user, account in self.account_ids(message):
                try:
                    self.send_direct(account, message)
                    sent += 1
                except Exception as e:
                    errors.append(f"{user.get('username')}: {e}")
        if errors and not sent:
            raise SendError("; ".join(errors))
        for error in errors:
            logger.warning(f"{self.label}: couldn't send '{message.title}' ({error})")

    def send_direct(self, account, message):
        """Sends a direct message to one person (their id from My chat accounts)."""
        raise SendError(f"{self.label} can't send direct messages")

    def post(self, url, message):
        status, text = post_json(url, self.payload(message))
        self.check_response(status, text)

    def check_response(self, status, text):
        pass

    def payload(self, message, direct=False):
        raise NotImplementedError


# ==================== Slack ====================

def _slack_escape(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackChannel(WebhookChannelBase):
    """Slack incoming webhook (api.slack.com/messaging/webhooks): a coloured attachment with Block Kit blocks."""

    name = "slack"
    label = "Slack"
    secret_key = "slack_webhook"
    bot_secret = "slack_bot_token"

    def payload(self, message, direct=False):
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"*{_slack_escape(message.title)}*"}}]
        if message.context:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn",
                                                            "text": _slack_escape(message.context)}]})
        if message.body:
            quoted = "\n".join("> " + line for line in _slack_escape(message.body).splitlines() or [""])
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": quoted}})
        extra = [f"*{label}:* {_slack_escape(value)}" for label, value in message.facts
                 if label in ("Frames", "Client", "Task")]
        mentions = [] if direct else [f"<@{value}>" for _user, value in self.mention_ids(message)]
        if mentions:
            extra.append("For " + " ".join(mentions))
        if extra:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "   ".join(extra)}]})
        if message.open_url:
            blocks.append({"type": "actions", "elements": [{"type": "button", "text": {
                "type": "plain_text", "text": "Open in Conflux"}, "url": message.open_url}]})
        elif message.conflux_url:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"`{message.conflux_url}`"}]})
        fallback = message.title + (f" ({message.context})" if message.context else "")
        return {"text": fallback, "attachments": [{"color": message.colour, "blocks": blocks}]}

    def check_response(self, status, text):
        if text and text.strip() not in ("ok", ""):
            raise SendError(f"Slack answered: {text.strip()[:200]}")

    def send_direct(self, account, message):
        """chat.postMessage to a member ID: the message arrives in the Conflux app's direct messages."""
        payload = dict(self.payload(message, direct=True), channel=account)
        _status, text = post_json(f"{SLACK_API}/chat.postMessage", payload,
                                  headers={"Authorization": f"Bearer {self.settings.secret(self.bot_secret)}"})
        try:
            answer = json.loads(text or "{}")
        except ValueError:
            raise SendError(f"Slack answered: {text[:200]}") from None
        if not answer.get("ok"):
            error = answer.get("error") or "unknown error"
            hints = {"invalid_auth": "check the bot token", "not_authed": "check the bot token",
                     "missing_scope": "the Slack app needs the chat:write scope",
                     "channel_not_found": "check the member ID in My chat accounts",
                     "user_not_found": "check the member ID in My chat accounts"}
            raise SendError(f"Slack: {error}" + (f" ({hints[error]})" if error in hints else ""))


# ==================== Discord ====================

class DiscordChannel(WebhookChannelBase):
    """Discord webhook (discord.com/developers/docs/resources/webhook): one embed in the kind's colour."""

    name = "discord"
    label = "Discord"
    secret_key = "discord_webhook"
    bot_secret = "discord_bot_token"

    def __init__(self, settings=None):
        super().__init__(settings=settings)
        self._dm_channels = {}  # user id -> DM channel id

    def payload(self, message, direct=False):
        embed = {"title": message.title[:256], "color": int(message.colour.lstrip("#"), 16),
                 "footer": {"text": "Conflux" + (f" · {message.context}" if message.context else "")}}
        if message.open_url:
            embed["url"] = message.open_url
        description = message.body
        if not message.open_url and message.conflux_url:
            description = (description + "\n\n" if description else "") + f"`{message.conflux_url}`"
        if description:
            embed["description"] = description[:4000]
        fields = [{"name": label, "value": str(value)[:1024], "inline": True} for label, value in message.facts
                  if label != "Project"]
        if fields:
            embed["fields"] = fields[:25]
        if message.actor:
            embed["author"] = {"name": message.actor[:256]}
        created = (message.notification or {}).get("created_at")
        if created:
            embed["timestamp"] = str(created).replace(" ", "T") + ("" if "+" in str(created) or
                                                                     str(created).endswith("Z") else "Z")
        if direct:
            return {"embeds": [embed], "allowed_mentions": {"parse": []}}
        mentions = self.mention_ids(message)
        payload = {"username": "Conflux", "embeds": [embed],
                   "allowed_mentions": {"parse": [], "users": [value for _user, value in mentions][:100]}}
        if mentions:
            payload["content"] = " ".join(f"<@{value}>" for _user, value in mentions)
        return payload

    def send_direct(self, account, message):
        """Opens (once) the bot's DM channel with the person, then posts the embed there."""
        headers = {"Authorization": f"Bot {self.settings.secret(self.bot_secret)}"}
        channel_id = self._dm_channels.get(account)
        if channel_id is None:
            _status, text = post_json(f"{DISCORD_API}/users/@me/channels", {"recipient_id": str(account)},
                                      headers=headers)
            try:
                channel_id = json.loads(text)["id"]
            except (ValueError, KeyError, TypeError):
                raise SendError(f"Discord didn't open a direct message: {text[:200]}") from None
            self._dm_channels[account] = channel_id
        post_json(f"{DISCORD_API}/channels/{channel_id}/messages", self.payload(message, direct=True),
                  headers=headers)


# ==================== Microsoft Teams ====================

class TeamsChannel(WebhookChannelBase):
    """
    Microsoft Teams through a Workflows webhook ("Post to a channel when a webhook request is received"): an
    Adaptive Card. The old Office 365 connector webhooks are being retired by Microsoft, so they aren't supported.
    """

    name = "teams"
    label = "Microsoft Teams"
    secret_key = "teams_webhook"

    def payload(self, message, direct=False):
        body = [{"type": "TextBlock", "text": message.title, "weight": "Bolder", "size": "Medium", "wrap": True}]
        if message.actor:
            body.append({"type": "TextBlock", "text": message.actor, "isSubtle": True, "spacing": "None",
                         "wrap": True})
        if message.body:
            body.append({"type": "TextBlock", "text": message.body, "wrap": True})
        if message.facts:
            body.append({"type": "FactSet", "facts": [{"title": label, "value": str(value)}
                                                      for label, value in message.facts]})
        entities = []
        mentions = self.mention_ids(message)
        if mentions:
            tags = []
            for user, value in mentions:
                name = user.get("full_name") or user.get("username") or value
                tags.append(f"<at>{name}</at>")
                entities.append({"type": "mention", "text": f"<at>{name}</at>",
                                 "mentioned": {"id": value, "name": name}})
            body.append({"type": "TextBlock", "text": "For " + ", ".join(tags), "wrap": True, "isSubtle": True})
        if not message.open_url and message.conflux_url:
            body.append({"type": "TextBlock", "text": message.conflux_url, "isSubtle": True, "wrap": True,
                         "fontType": "Monospace"})
        card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
                "version": "1.4", "body": [{"type": "Container", "style": TEAMS_STYLES.get(message.tone, "accent"),
                                            "bleed": True, "items": body[:1]}] + body[1:],
                "msteams": {"width": "Full"}}
        if entities:
            card["msteams"]["entities"] = entities
        if message.open_url:
            card["actions"] = [{"type": "Action.OpenUrl", "title": "Open in Conflux", "url": message.open_url}]
        return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                                    "contentUrl": None, "content": card}]}


# Adaptive Card container styles closest to the bell's colours
TEAMS_STYLES = {"accent": "accent", "client": "accent", "success": "good", "warning": "warning", "error": "attention",
                "info": "emphasis"}


# ==================== Plain webhook ====================

class WebhookChannel(WebhookChannelBase):
    """
    Any HTTP endpoint (a tracker, an in-house bot, Zapier, n8n...): the whole notification as JSON. With the secret
    webhook_signing_key, each post carries X-Conflux-Signature: sha256=<HMAC-SHA256 of the body>.
    """

    name = "webhook"
    label = "Webhook"
    secret_key = "webhook_url"
    signing_key = "webhook_signing_key"

    def payload(self, message, direct=False):
        notification = message.notification or {}
        return {"conflux": 1, "id": notification.get("id"), "kind": message.kind, "title": message.title,
                "body": notification.get("body") or "", "created_at": notification.get("created_at"),
                "project": message.project or None, "facts": dict(message.facts), "actor": message.actor,
                "actor_id": notification.get("actor_id"), "recipients": message.recipients,
                "link": notification.get("link") or {}, "conflux_url": message.conflux_url,
                "open_url": message.open_url, "client": message.client, "source": notification.get("source"),
                "data": notification.get("data") or {}}

    def post(self, url, message):
        body = json.dumps(self.payload(message))
        headers = {"X-Conflux-Event": message.kind}
        key = self.settings.secret(self.signing_key) if self.settings is not None else None
        if key:
            digest = hmac.new(str(key).encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()
            headers["X-Conflux-Signature"] = f"sha256={digest}"
        post_bytes(url, body.encode("utf-8"), headers)  # the exact bytes that were signed


CHANNELS = (SlackChannel, DiscordChannel, TeamsChannel, WebhookChannel)


def send_test(channel, url=None, project_id=None):
    """
    Posts a test message straight from this computer: to url (e.g. one just typed), else to the saved webhook,
    which this computer must be able to read.

    :raises SendError: with what went wrong
    """
    url = url or (channel.webhook_for(project_id) if project_id else channel.settings.secret(channel.secret_key))
    if not url:
        raise SendError(f"No {channel.label} webhook is set" + (" for this project" if project_id else ""))
    message = messages.Message(kind=TEST_KIND, title="Conflux test message",
                               body=f"If you can read this, Conflux can post to {channel.label}.",
                               facts=[("Channel", channel.label)])
    channel.post(url, message)


def send_test_direct(channel, account):
    """Sends a test direct message to one id (e.g. your own from My chat accounts). :raises SendError:"""
    if not channel.has_bot():
        raise SendError(f"No {channel.label} bot token is set")
    if not account:
        raise SendError(f"Add your {channel.label} id in My chat accounts first")
    message = messages.Message(kind=TEST_KIND, title="Conflux test message",
                               body=f"If you can read this, Conflux can message you on {channel.label}.",
                               facts=[("Channel", channel.label)])
    channel.send_direct(account, message)


def queue_test(channel, conflux=None):
    """
    Hands a test message to the sender (for computers that can't read the webhook). Only goes to this channel.

    :return: The notification id, or None when the channel isn't switched on for the studio
    """
    from core import notifications
    if channel.name not in notifications.enabled_channels():
        return None
    actor = None
    try:
        actor = conflux.user_manager.get_current_user_id() if conflux is not None else None
    except Exception:
        pass
    return notifications.send(TEST_KIND, "Conflux test message",
                              body=f"If you can read this, the sender can post to {channel.label}.",
                              actor_id=actor, source=PLUGIN_ID, data={"channel": channel.name})
