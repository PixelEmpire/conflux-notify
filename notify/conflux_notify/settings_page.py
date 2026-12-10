"""
conflux-notify's pages under Preferences > Plugins.

- Notify (studio, administrators): each channel's webhook (a secret, saved in the studio's secrets file, never in the
  database), its projects' own webhooks, what it sends (kinds, client notes, mentions) and a Send Test button; plus
  the page that makes conflux:// links clickable in chat apps.
- My chat accounts (everyone): the ids chat apps use to @mention you.

Switching a channel on or off for the studio stays in Preferences > Notifications, with every other channel.
"""

import logging

from qtpy.QtCore import Qt
from qtpy.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTabWidget,
                            QToolButton, QVBoxLayout, QWidget)

from components.toggle import ToggleSwitch
from ui.settings_widgets import Callout, Section
from ui.theme import set_role

from conflux_notify import channels as notify_channels

logger = logging.getLogger("Conflux.notify")

ROUTE_LABELS = [(notify_channels.CHANNEL, "Channel"), (notify_channels.DIRECT, "Direct"),
                (notify_channels.BOTH, "Both"), (notify_channels.OFF, "Off")]
BOT_HELP = {
    "slack": "Direct messages need a Slack app with the <b>chat:write</b> scope, installed to the workspace: copy its "
             "<b>Bot User OAuth Token</b> (xoxb-...). Messages arrive in the app's direct messages.",
    "discord": "Direct messages need a Discord bot (Developer Portal &gt; Applications &gt; Bot &gt; Reset Token) "
               "added to your server; it can only message people who share a server with it.",
}
HELP = {
    "slack": "In Slack: <b>Apps &gt; Incoming Webhooks</b> (or your own Slack app), pick the channel, copy the "
             "webhook URL.",
    "discord": "In Discord: channel <b>Settings &gt; Integrations &gt; Webhooks &gt; New Webhook</b>, then "
               "<b>Copy Webhook URL</b>.",
    "teams": "In Teams: the channel's <b>Workflows</b>, template <b>Post to a channel when a webhook request is "
             "received</b>, then copy its URL. (Old Office 365 connector webhooks are being retired by Microsoft.)",
    "webhook": "Any https endpoint: a tracker, an in-house bot, Zapier, n8n... It gets the whole notification as "
               "JSON. With a signing key each post carries <code>X-Conflux-Signature: sha256=&lt;HMAC&gt;</code>.",
}


def _secrets_state():
    from core import secret_store
    return secret_store.status()


def _hint(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.RichText)
    set_role(label, "hint")
    return label


def _chip(text, ok):
    chip = QLabel(text)
    chip.setObjectName("NotifyChip")
    tone = "#5fb85f" if ok else "#8a8a8a"
    chip.setStyleSheet(f"QLabel#NotifyChip {{ color: {tone}; border: 1px solid {tone}; border-radius: 9px; "
                       f"padding: 1px 8px; font-size: 11px; }}")
    return chip


def _url_field(placeholder):
    field = QLineEdit()
    field.setEchoMode(QLineEdit.Password)
    field.setPlaceholderText(placeholder)
    field.setClearButtonEnabled(True)
    return field


def _projects():
    try:
        from database import db_manager
        return [(p["id"], p["name"]) for p in db_manager.get_all_projects()]
    except Exception:
        return []


class ChannelCard(Section):
    """One channel: its webhook, projects' own webhooks, what it sends, and Send Test."""

    def __init__(self, conflux, channel, rules, can_edit_secrets, enabled):
        super().__init__(channel.label)
        self.conflux = conflux
        self.channel = channel
        self.can_edit_secrets = can_edit_secrets
        self.new_secrets = {}  # key -> value (None removes)

        state = QHBoxLayout()
        state.setSpacing(6)
        state.addWidget(_chip("On for the studio" if enabled else "Off", enabled))
        if not enabled:
            state.addWidget(_hint("Switch it on in <b>Notifications &gt; Outside channels</b>."), 1)
        else:
            state.addStretch()
        self.addLayout(state)
        self.addWidget(_hint(HELP.get(channel.name, "")))

        # ---------- studio webhook ----------
        row = QHBoxLayout()
        row.setSpacing(8)
        caption = QLabel("Webhook")
        caption.setFixedWidth(92)
        row.addWidget(caption)
        has_url = bool(conflux.settings.has_secret(channel.secret_key))
        self.url_chip = _chip("Set" if has_url else "Not set", has_url)
        row.addWidget(self.url_chip)
        self.url_field = _url_field("Paste a new webhook URL to replace it" if has_url else "Paste the webhook URL")
        self.url_field.setObjectName(f"NotifyUrl_{channel.name}")
        self.url_field.setEnabled(can_edit_secrets)
        row.addWidget(self.url_field, 1)
        self.clear_button = QToolButton()
        self.clear_button.setText("Remove")
        self.clear_button.setEnabled(can_edit_secrets and has_url)
        self.clear_button.clicked.connect(self._remove_studio_url)
        row.addWidget(self.clear_button)
        self.test_button = QPushButton("Send Test")
        self.test_button.setObjectName(f"NotifyTest_{channel.name}")
        self.test_button.clicked.connect(self.send_test)
        row.addWidget(self.test_button)
        self.addLayout(row)

        self.signing_field = None
        if channel.name == "webhook":
            row = QHBoxLayout()
            row.setSpacing(8)
            caption = QLabel("Signing key")
            caption.setFixedWidth(92)
            row.addWidget(caption)
            has_key = bool(conflux.settings.has_secret(channel.signing_key))
            row.addWidget(_chip("Set" if has_key else "Not set", has_key))
            self.signing_field = _url_field("Optional: a long random text the receiver checks posts with")
            self.signing_field.setEnabled(can_edit_secrets)
            row.addWidget(self.signing_field, 1)
            self.addLayout(row)

        self.bot_field = None
        if channel.supports_direct:
            row = QHBoxLayout()
            row.setSpacing(8)
            caption = QLabel("Bot token")
            caption.setFixedWidth(92)
            row.addWidget(caption)
            has_bot = bool(conflux.settings.has_secret(channel.bot_secret))
            self.bot_chip = _chip("Set" if has_bot else "Not set", has_bot)
            row.addWidget(self.bot_chip)
            self.bot_field = _url_field("For direct messages: paste a new bot token" if has_bot else
                                        "Optional, for direct messages: the bot token")
            self.bot_field.setObjectName(f"NotifyBot_{channel.name}")
            self.bot_field.setEnabled(can_edit_secrets)
            row.addWidget(self.bot_field, 1)
            self.bot_clear = QToolButton()
            self.bot_clear.setText("Remove")
            self.bot_clear.setEnabled(can_edit_secrets and has_bot)
            self.bot_clear.clicked.connect(self._remove_bot)
            row.addWidget(self.bot_clear)
            self.dm_button = QPushButton("Test DM")
            self.dm_button.setObjectName(f"NotifyTestDM_{channel.name}")
            self.dm_button.setToolTip("Sends you a direct message, to your id in My chat accounts")
            self.dm_button.clicked.connect(self.send_test_direct)
            row.addWidget(self.dm_button)
            self.addLayout(row)
            self.addWidget(_hint(BOT_HELP[channel.name]))

        self.test_result = _hint("")
        self.test_result.hide()
        self.addWidget(self.test_result)

        # ---------- projects' own webhooks ----------
        self.project_rows = QVBoxLayout()
        self.project_rows.setSpacing(4)
        names = dict(_projects())
        self.project_ids = channel.project_ids_with_webhook() if can_edit_secrets else []
        heading = QLabel("Project channels")
        set_role(heading, "heading")
        self.addWidget(heading)
        self.addWidget(_hint("A project can post to its own channel instead of the studio's."))
        for project_id in self.project_ids:
            self._add_project_row(project_id, names.get(project_id, f"Project {project_id}"))
        self.addLayout(self.project_rows)
        if can_edit_secrets:
            add_row = QHBoxLayout()
            add_row.setSpacing(8)
            self.project_combo = QComboBox()
            for project_id, name in sorted(names.items(), key=lambda item: item[1].lower()):
                self.project_combo.addItem(name, project_id)
            self.project_url = _url_field("Its webhook URL")
            add_button = QPushButton("Add")
            add_button.clicked.connect(self._add_project_url)
            add_row.addWidget(self.project_combo)
            add_row.addWidget(self.project_url, 1)
            add_row.addWidget(add_button)
            self.addLayout(add_row)

        # ---------- what it sends ----------
        heading = QLabel("What it sends")
        set_role(heading, "heading")
        self.addWidget(heading)
        self.only_own = ToggleSwitch("Only projects with their own channel")
        self.only_own.setChecked(rules.get("projects") == "own")
        self.addWidget(self.only_own)
        self.client_notes = ToggleSwitch("Client notes")
        self.client_notes.setChecked(bool(rules.get("client_notes", True)))
        self.addWidget(self.client_notes)
        self.mentions = None
        if channel.name not in ("webhook",):
            self.mentions = ToggleSwitch("Mention the people it's for (their ids are in My chat accounts)")
            self.mentions.setChecked(bool(rules.get("mentions", True)))
            self.addWidget(self.mentions)
        from core import notifications
        if channel.supports_direct:
            self.addWidget(_hint("<b>Channel</b> posts in the channel, <b>Direct</b> messages each person it's for "
                                 "(needs the bot token and their id in My chat accounts), <b>Both</b> does both."))
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(3, 1)
        grid.setColumnMinimumWidth(2, 18)
        self.route_combos = {}
        choices = ROUTE_LABELS if channel.supports_direct else [r for r in ROUTE_LABELS
                                                                if r[0] in (notify_channels.CHANNEL,
                                                                            notify_channels.OFF)]
        kinds = [(k, v) for k, v in notifications.KINDS.items() if k != notify_channels.TEST_KIND]
        for index, (kind, label) in enumerate(kinds):
            combo = QComboBox()
            combo.setObjectName(f"NotifyRoute_{channel.name}_{kind}")
            for value, text in choices:
                combo.addItem(text, value)
            combo.setCurrentIndex(max(0, combo.findData(channel.route(kind, rules))))
            combo.setToolTip(kind)
            caption = QLabel(label)
            caption.setToolTip(kind)
            row, column = index // 2, (index % 2) * 3
            grid.addWidget(caption, row, column)
            grid.addWidget(combo, row, column + 1)
            self.route_combos[kind] = combo
        self.addLayout(grid)

    # ---------- project rows ----------

    def _add_project_row(self, project_id, name):
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        label = QLabel(name)
        row.addWidget(label, 1)
        row.addWidget(_chip("Own webhook", True))
        remove = QToolButton()
        remove.setText("Remove")
        remove.clicked.connect(lambda _c=False: self._remove_project_url(project_id, row_widget))
        row.addWidget(remove)
        self.project_rows.addWidget(row_widget)

    def _add_project_url(self):
        url = self.project_url.text().strip()
        project_id = self.project_combo.currentData()
        if not url or project_id is None:
            return
        self.new_secrets[self.channel.project_secret_key(project_id)] = url
        if project_id not in self.project_ids:
            self.project_ids.append(project_id)
            self._add_project_row(project_id, self.project_combo.currentText() + "  (saved on Save)")
        self.project_url.clear()

    def _remove_project_url(self, project_id, row_widget):
        from ui.theme import discard
        self.new_secrets[self.channel.project_secret_key(project_id)] = None
        if project_id in self.project_ids:
            self.project_ids.remove(project_id)
        discard(row_widget)

    def _remove_studio_url(self):
        self.new_secrets[self.channel.secret_key] = None
        self.url_chip.setText("Removed on Save")
        self.clear_button.setEnabled(False)

    # ---------- values ----------

    def _remove_bot(self):
        self.new_secrets[self.channel.bot_secret] = None
        self.bot_chip.setText("Removed on Save")
        self.bot_clear.setEnabled(False)

    def rules(self):
        rules = {"routes": {kind: combo.currentData() for kind, combo in self.route_combos.items()},
                 "client_notes": self.client_notes.isChecked(),
                 "projects": "own" if self.only_own.isChecked() else "all"}
        if self.mentions is not None:
            rules["mentions"] = self.mentions.isChecked()
        return rules

    def secrets(self):
        changes = dict(self.new_secrets)
        if self.url_field.text().strip():
            changes[self.channel.secret_key] = self.url_field.text().strip()
        if self.signing_field is not None and self.signing_field.text().strip():
            changes[self.channel.signing_key] = self.signing_field.text().strip()
        if self.bot_field is not None and self.bot_field.text().strip():
            changes[self.channel.bot_secret] = self.bot_field.text().strip()
        return changes

    def validate(self):
        for key, value in self.secrets().items():
            not_urls = (getattr(self.channel, "signing_key", None), self.channel.bot_secret)
            if value and key not in not_urls and not value.startswith("https://"):
                return f"{self.channel.label}: webhook URLs start with https://"
        return None

    # ---------- testing ----------

    def _show_result(self, text, ok):
        self.test_result.setText(text)
        set_role(self.test_result, "hint" if ok else "error")
        self.test_result.show()

    def send_test(self):
        """Posts straight from here when this computer can (typed URL or saved one); otherwise queues for the sender."""
        url = self.url_field.text().strip() or None
        if url and not url.startswith("https://"):
            self._show_result("Webhook URLs start with https://", False)
            return
        if url or self.channel.can_send():
            try:
                notify_channels.send_test(self.channel, url=url)
            except Exception as e:
                self._show_result(f"Couldn't post: {e}", False)
                return
            self._show_result(f"Posted a test message to {self.channel.label}.", True)
            return
        try:
            queued = notify_channels.queue_test(self.channel, self.conflux)
        except Exception as e:
            self._show_result(f"Couldn't queue a test: {e}", False)
            return
        if queued:
            self._show_result("This computer can't read the webhook, so the test was handed to the sender. It "
                              "posts within a minute if the sender is running.", True)
        else:
            self._show_result(f"Switch {self.channel.label} on in Notifications first, then test it.", False)


    def send_test_direct(self):
        """A direct message to the signed-in user's own id, with the typed or the saved bot token."""
        from conflux_notify.channels import MENTION_KEYS
        account = str(self.conflux.settings.get(MENTION_KEYS[self.channel.name], "") or "").strip()
        account = "" if account == "None" else account
        typed = self.bot_field.text().strip() if self.bot_field is not None else ""
        channel = self.channel
        if typed:
            channel = type(self.channel)(settings=_TypedSecret(self.conflux.settings, self.channel.bot_secret, typed))
        try:
            notify_channels.send_test_direct(channel, account)
        except Exception as e:
            self._show_result(f"Couldn't send the direct message: {e}", False)
            return
        self._show_result(f"Sent you a direct message on {self.channel.label}.", True)


class _TypedSecret:
    """Settings that answer one secret with a value typed on the page (to test before saving)."""

    def __init__(self, settings, key, value):
        self._settings, self._key, self._value = settings, key, value

    def secret(self, key, default=None):
        return self._value if key == self._key else self._settings.secret(key, default)

    def has_secret(self, key):
        return key == self._key or self._settings.has_secret(key)

    def __getattr__(self, name):
        return getattr(self._settings, name)


class StudioPage(QWidget):
    """Preferences > Plugins > Notify."""

    def __init__(self, conflux):
        super().__init__()
        self.conflux = conflux
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        from core import notifications
        state, path = _secrets_state()
        self.can_edit_secrets = state in ("readable", "missing")
        if self.can_edit_secrets:
            layout.addWidget(Callout(f"Webhook URLs are saved in the studio's secrets file (<code>{path}</code>), "
                                     "never in the database. Only administrators and the sender can read it."))
        else:
            layout.addWidget(Callout(
                "This computer can't open the secrets file, so webhook URLs can't be set here. Set its path in "
                "<b>Notifications &gt; Sender</b>, or on the sender computer run "
                "<code>python -m core.sender secret set notify slack_webhook &lt;url&gt;</code> "
                "(discord_webhook, teams_webhook, webhook_url). The rules below can still be changed.",
                kind="warning"))

        stored = conflux.settings.studio.get("channels") or {}
        enabled = set(notifications.enabled_channels())
        registered = notifications.channels()
        self.cards = []
        self.tabs = QTabWidget()
        self.tabs.setObjectName("NotifyChannelTabs")
        for cls in notify_channels.CHANNELS:
            channel = registered.get(cls.name) or cls(settings=conflux.settings)
            rules = {**notify_channels.DEFAULT_RULES, **(stored.get(cls.name) or {})}
            card = ChannelCard(conflux, channel, rules, self.can_edit_secrets, cls.name in enabled)
            self.cards.append(card)
            self.tabs.addTab(card, ("\u25cf  " if cls.name in enabled else "") + channel.label)
        layout.addWidget(self.tabs)

        links = Section("Links back to Conflux")
        links.addWidget(_hint("Chat apps only make https links clickable, so <b>Open in Conflux</b> goes through a "
                              "small page that opens the <code>conflux://</code> link on the reader's computer. "
                              "The link is after a #, so it never reaches the page's server. Leave empty to show "
                              "the conflux:// link as text instead."))
        row = QHBoxLayout()
        row.addWidget(QLabel("Open page"))
        from conflux_notify import messages
        value = conflux.settings.studio.get("open_page")
        self.open_page = QLineEdit(messages.DEFAULT_OPEN_PAGE if value is None else value)
        self.open_page.setObjectName("NotifyOpenPage")
        row.addWidget(self.open_page, 1)
        links.addLayout(row)
        layout.addWidget(links)
        layout.addStretch()

    def validate(self):
        page = self.open_page.text().strip()
        if page and not page.startswith("https://"):
            return "The open page must be an https:// address"
        for card in self.cards:
            error = card.validate()
            if error:
                return error
        return None

    def save(self):
        self.conflux.settings.studio.set("channels", {card.channel.name: card.rules() for card in self.cards})
        self.conflux.settings.studio.set("open_page", self.open_page.text().strip())
        if self.can_edit_secrets:
            for card in self.cards:
                for key, value in card.secrets().items():
                    self.conflux.settings.set_secret(key, value)


ACCOUNT_FIELDS = (
    ("slack_id", "Slack member ID", "In Slack: your profile, ⋮ More, <b>Copy member ID</b> (like U012AB3CD)."),
    ("discord_id", "Discord user ID", "In Discord: Settings &gt; Advanced &gt; Developer Mode on, then right-click "
                                      "your name and <b>Copy User ID</b>."),
    ("teams_email", "Teams sign-in", "Your Microsoft 365 sign-in (email). Empty: your Conflux account's email."),
)


class AccountsPage(QWidget):
    """Preferences > Plugins > My chat accounts: how Slack, Discord and Teams can @mention you."""

    def __init__(self, conflux):
        super().__init__()
        self.conflux = conflux
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        box = Section("My chat accounts", "When a notification is for you (a note on your version, a reply), "
                                          "Slack, Discord and Teams messages can @mention you. Leave a field "
                                          "empty to not be mentioned there.")
        self.fields = {}
        for key, label, help_text in ACCOUNT_FIELDS:
            row = QHBoxLayout()
            caption = QLabel(label)
            caption.setFixedWidth(120)
            row.addWidget(caption)
            value = conflux.settings.get(key, "") or ""
            field = QLineEdit("" if value == "None" else str(value))
            field.setObjectName(f"NotifyAccount_{key}")
            row.addWidget(field, 1)
            box.addLayout(row)
            box.addWidget(_hint(help_text))
            self.fields[key] = field
        layout.addWidget(box)
        layout.addStretch()

    def validate(self):
        for key in ("slack_id", "discord_id"):
            text = self.fields[key].text().strip()
            if text.startswith("@") or " " in text:
                return "Use the id itself, not the @name"
        return None

    def save(self):
        for key, field in self.fields.items():
            self.conflux.settings.set(key, field.text().strip())
