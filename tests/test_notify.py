"""conflux-notify: loading, messages, each channel's payload, routing, mentions, failures and the settings pages."""

import hashlib
import hmac
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from conftest import PLUGIN_DIR, REPO


# ==================== Helpers ====================

class Receiver:
    """A local HTTP server standing in for Slack/Discord/Teams: records posts, answers with status/text."""

    def __init__(self):
        self.posts = []
        self.status, self.text = 200, "ok"
        self.answers = {}  # path -> text, for paths that answer differently
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                receiver.posts.append({"path": self.path, "headers": dict(self.headers), "raw": body,
                                       "json": json.loads(body or b"{}")})
                self.send_response(receiver.status)
                self.end_headers()
                self.wfile.write(receiver.answers.get(self.path, receiver.text).encode())

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, path):
        return f"http://127.0.0.1:{self.server.server_port}/{path}"

    def last(self, path=None):
        posts = [p for p in self.posts if path is None or p["path"] == "/" + path]
        return posts[-1] if posts else None

    def close(self):
        self.server.shutdown()


@pytest.fixture
def receiver():
    r = Receiver()
    yield r
    r.close()


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    """This machine can read (and write) a secrets file, like the sender."""
    from core import secret_store
    monkeypatch.setenv(secret_store.PATH_ENV, str(tmp_path / "secrets.yaml"))

    def put(key, value):
        secret_store.put("notify", key, value)
    return put


@pytest.fixture
def manager(studio):
    """The plugin loaded from this repository, like the sender (dcc "service")."""
    from core.plugin_manager import LOADED, PluginManager
    manager = PluginManager(plugin_dir=REPO, dcc_name="service", user_manager=studio.user_manager)
    manager.load_plugins()
    info = manager.plugins["notify"]
    assert info.state == LOADED, info.error
    return manager


def _channels_on(db, *names):
    from core import settings
    db.set_studio_settings({"notifications": {"channels": list(names)}})
    settings.reload()


def _version(setup):
    from tests.test_media import publish
    from tests.test_publisher import frames
    record = publish(setup, frames(setup["tmp"] / "a", "beauty", 1001, 1004))[0]["record"]
    manager = setup["studio"].project_manager
    return {v["id"]: v for v in manager.get_media(setup["project"])}[record["version_id"]]


def _rules(**channels):
    from core.plugin_api import PluginSettings
    from database import db_manager
    db_manager.set_plugin_setting("notify", "channels", channels, project_id=0)


# ==================== Loading ====================

def test_loads_in_the_sender_with_four_channels_and_no_pages(manager):
    from core import notifications
    assert {"slack", "discord", "teams", "webhook"} <= set(notifications.channels())
    assert manager.settings_pages() == []  # the sender has no windows
    manifest = json.load(open(os.path.join(PLUGIN_DIR, "plugin.json")))
    assert manifest["license"] == "MIT" and "service" in manifest["dccs"]


def test_loads_standalone_with_settings_pages(studio, login):
    from core.plugin_manager import PluginManager
    from tests.test_plugins import TabHost
    manager = PluginManager(plugin_dir=REPO, main_window=TabHost(), dcc_name="standalone",
                            user_manager=login("boss"))
    manager.load_plugins()
    assert [page.title for _info, page in manager.settings_pages()] == ["Notify", "My chat accounts"]


def test_channels_wait_without_a_webhook(manager, studio):
    from core import notifications
    slack = notifications.channels()["slack"]
    assert slack.missing_secrets() == ["slack_webhook"] and not slack.can_send()


# ==================== Messages and payloads ====================

def test_a_client_note_reaches_slack_with_context_mentions_and_a_link(shot_setup, login, manager, receiver, secrets):
    from core import notifications
    studio = shot_setup["studio"]
    version = _version(shot_setup)  # before channels are on: its publish.done goes nowhere
    db = studio.db
    _channels_on(db, "slack")
    secrets("slack_webhook", receiver.url("slack"))
    artie = {u["username"]: u["id"] for u in db.get_all_users()}["artie"]
    db.set_user_preference(artie, "plugin.notify.slack_id", "U0ARTIE")
    login("leah")
    studio.project_manager.add_review_note(version, "Sky too bright", 1001, 1002, tag="client",
                                           client_name="Studio X")
    assert notifications.dispatch()["sent"] == 1
    payload = receiver.last("slack")["json"]
    attachment = payload["attachments"][0]
    text = json.dumps(attachment)
    assert payload["text"].startswith("leah added a note (client) on beauty v001")
    assert attachment["color"] == "#e0709f"  # client rose
    assert "ALPHA" in text and "SEQ_010 / SH010" in text and "beauty v001" in text
    assert "> Sky too bright" in text and "1001-1002" in text and "Studio X" in text
    assert "<@U0ARTIE>" in text
    button = attachment["blocks"][-1]["elements"][0]
    assert button["url"].startswith("https://pixelempire.github.io/conflux-exchange/open/#version/")
    assert "?note=" in button["url"]


def test_discord_embed_and_allowed_mentions(shot_setup, login, manager, receiver, secrets):
    from core import notifications
    studio = shot_setup["studio"]
    version = _version(shot_setup)  # before channels are on: its publish.done goes nowhere
    db = studio.db
    _channels_on(db, "discord")
    secrets("discord_webhook", receiver.url("discord"))
    artie = {u["username"]: u["id"] for u in db.get_all_users()}["artie"]
    db.set_user_preference(artie, "plugin.notify.discord_id", "123456")
    login("leah")
    studio.project_manager.set_version_status(version, "approved")
    assert notifications.dispatch()["sent"] == 1
    payload = receiver.last("discord")["json"]
    embed = payload["embeds"][0]
    assert embed["title"] == "beauty v001 set to Approved" and embed["color"] == 0x5fb85f
    assert payload["content"] == "<@123456>" and payload["allowed_mentions"] == {"parse": [], "users": ["123456"]}
    assert embed["url"].startswith("https://") and "ALPHA" in embed["footer"]["text"]


def test_teams_adaptive_card_without_an_open_page(shot_setup, login, manager, receiver, secrets):
    from core import notifications
    from database import db_manager
    studio = shot_setup["studio"]
    version = _version(shot_setup)  # before channels are on: its publish.done goes nowhere
    db = studio.db
    _channels_on(db, "teams")
    secrets("teams_webhook", receiver.url("teams"))
    db_manager.set_plugin_setting("notify", "open_page", "", project_id=0)  # links shown as text
    artie = {u["username"]: u["id"] for u in db.get_all_users()}["artie"]
    db.set_user_preference(artie, "plugin.notify.teams_email", "artie@studio.example")
    login("leah")
    studio.project_manager.add_review_note(version, "Needs more grain")
    assert notifications.dispatch()["sent"] == 1
    payload = receiver.last("teams")["json"]
    card = payload["attachments"][0]["content"]
    assert payload["type"] == "message" and card["type"] == "AdaptiveCard" and "actions" not in card
    text = json.dumps(card)
    assert "Needs more grain" in text and "conflux://version/" in text
    assert card["msteams"]["entities"][0]["mentioned"] == {"id": "artie@studio.example", "name": "artie"}


def test_plain_webhook_is_signed(shot_setup, login, manager, receiver, secrets):
    from core import notifications
    studio = shot_setup["studio"]
    version = _version(shot_setup)  # before channels are on: its publish.done goes nowhere
    _channels_on(studio.db, "webhook")
    secrets("webhook_url", receiver.url("hook"))
    secrets("webhook_signing_key", "s3cret")
    login("leah")
    studio.project_manager.add_review_note(version, "Hello")
    assert notifications.dispatch()["sent"] == 1
    post = receiver.last("hook")
    expected = "sha256=" + hmac.new(b"s3cret", post["raw"], hashlib.sha256).hexdigest()
    assert post["headers"]["X-Conflux-Signature"] == expected
    assert post["headers"]["X-Conflux-Event"] == "note.added"
    body = post["json"]
    assert body["kind"] == "note.added" and body["body"] == "Hello" and body["project"]["name"] == "ALPHA"
    assert body["conflux_url"].startswith("conflux://version/") and body["recipients"][0]["username"] == "artie"


# ==================== Routing ====================

def test_routing_rules_and_project_channels(shot_setup, login, manager, receiver, secrets):
    from core import notifications
    studio = shot_setup["studio"]
    version = _version(shot_setup)  # before channels are on: its publish.done goes nowhere
    db, project = studio.db, shot_setup["project"]
    _channels_on(db, "slack")
    secrets("slack_webhook", receiver.url("studio"))
    login("leah")

    _rules(slack={"skip_kinds": ["note.added"]})
    studio.project_manager.add_review_note(version, "Skipped kind")
    assert notifications.dispatch() == {"sent": 0, "failed": 0, "skipped": 1}

    _rules(slack={"client_notes": False})
    studio.project_manager.add_review_note(version, "Client", tag="client", client_name="X")
    assert notifications.dispatch()["skipped"] == 1

    secrets(f"slack_webhook.{project.id}", receiver.url("project"))
    _rules(slack={})
    studio.project_manager.add_review_note(version, "To the project's channel")
    assert notifications.dispatch()["sent"] == 1
    assert receiver.last("project") and receiver.last("studio") is None

    _rules(slack={"projects": "own"})
    notifications.send("studio.backup", "Backup failed")  # no project: the studio channel is off for it
    assert notifications.dispatch()["skipped"] == 1


def test_a_project_webhook_alone_is_enough_to_send(manager, studio, secrets):
    from core import notifications
    slack = notifications.channels()["slack"]
    secrets(f"slack_webhook.{studio.project.id}", "https://hooks.example/p")
    assert slack.can_send() and slack.project_ids_with_webhook() == [studio.project.id]


# ==================== Failures ====================

def test_refused_webhooks_fail_and_are_retried(shot_setup, login, manager, receiver, secrets):
    from core import notifications
    studio = shot_setup["studio"]
    version = _version(shot_setup)  # before channels are on: its publish.done goes nowhere
    db = studio.db
    _channels_on(db, "slack")
    secrets("slack_webhook", receiver.url("slack"))
    login("leah")
    receiver.status, receiver.text = 404, "no_service"
    note = studio.project_manager.add_review_note(version, "Lost")
    assert notifications.dispatch()["failed"] == 1
    delivery = [d for n in db.get_user_notifications({u["username"]: u["id"] for u in db.get_all_users()}["artie"])
                for d in db.get_notification_deliveries(n["id"])][0]
    assert delivery["state"] == "failed" and "refused" in delivery["error"]

    receiver.status, receiver.text = 200, "invalid_payload"
    from conflux_notify import channels
    with pytest.raises(channels.SendError, match="invalid_payload"):
        channels.send_test(notifications.channels()["slack"])


def test_send_test_and_queue_test(manager, studio, receiver, secrets):
    from core import notifications
    from conflux_notify import channels
    discord = notifications.channels()["discord"]
    channels.send_test(discord, url=receiver.url("typed"))
    assert receiver.last("typed")["json"]["embeds"][0]["title"] == "Conflux test message"
    assert channels.queue_test(discord) is None  # not switched on
    _channels_on(studio.db, "discord", "slack")
    secrets("discord_webhook", receiver.url("discord"))
    secrets("slack_webhook", receiver.url("slack"))
    assert channels.queue_test(discord)
    counts = notifications.dispatch()
    assert counts["sent"] == 1 and counts["skipped"] == 1  # only Discord posts the test
    assert receiver.last("slack") is None


# ==================== Settings pages ====================

def test_studio_page_saves_rules_and_secrets(studio, login, qapp, secrets):
    from core import secret_store
    from core.plugin_manager import PluginManager
    from tests.test_plugins import TabHost
    from database import db_manager
    user_manager = login("boss")
    secrets("discord_webhook", "https://discord.example/old")
    manager = PluginManager(plugin_dir=REPO, main_window=TabHost(), dcc_name="standalone",
                            user_manager=user_manager)
    manager.load_plugins()
    (info, page), = [entry for entry in manager.settings_pages() if entry[1].title == "Notify"]
    widget = page.factory(manager.context(info.id))
    cards = {card.channel.name: card for card in widget.cards}
    assert cards["discord"].url_chip.text() == "Set" and cards["slack"].url_chip.text() == "Not set"

    cards["slack"].url_field.setText("http://not-secure")
    assert "https://" in widget.validate()
    cards["slack"].url_field.setText("https://hooks.slack.com/services/T/B/X")
    cards["slack"].client_notes.setChecked(False)
    combo = cards["slack"].route_combos["publish.done"]
    assert combo.currentData() == "channel" and cards["slack"].route_combos["note.added"].currentData() == "both"
    combo.setCurrentIndex(combo.findData("off"))
    assert [cards["teams"].route_combos["note.added"].itemData(i) for i in range(2)] == ["channel", "off"]
    cards["discord"].bot_field.setText("discord-bot-token")
    cards["discord"]._remove_studio_url()
    cards["teams"].project_combo.setCurrentIndex(0)
    cards["teams"].project_url.setText("https://teams.example/project")
    cards["teams"]._add_project_url()
    assert widget.validate() is None
    widget.save()

    rules = db_manager.get_plugin_setting("notify", "channels", project_id=0)
    assert rules["slack"]["client_notes"] is False and rules["slack"]["routes"]["publish.done"] == "off"
    assert rules["slack"]["routes"]["note.reply"] == "both" and rules["teams"]["routes"]["note.added"] == "channel"
    assert secret_store.get("notify", "discord_bot_token") == "discord-bot-token"
    assert secret_store.get("notify", "slack_webhook") == "https://hooks.slack.com/services/T/B/X"
    assert secret_store.get("notify", "discord_webhook") is None
    assert secret_store.get("notify", f"teams_webhook.{studio.project.id}") == "https://teams.example/project"


def test_studio_page_without_the_secrets_file(studio, login, qapp, monkeypatch):
    from core.plugin_manager import PluginManager
    from tests.test_plugins import TabHost
    from core import secret_store
    monkeypatch.delenv(secret_store.PATH_ENV, raising=False)
    user_manager = login("boss")
    manager = PluginManager(plugin_dir=REPO, main_window=TabHost(), dcc_name="standalone",
                            user_manager=user_manager)
    manager.load_plugins()
    (info, page), = [entry for entry in manager.settings_pages() if entry[1].title == "Notify"]
    widget = page.factory(manager.context(info.id))
    assert not widget.can_edit_secrets
    assert not widget.cards[0].url_field.isEnabled()
    widget.save()  # rules still save


def test_my_chat_accounts(studio, login, qapp):
    from core.plugin_manager import PluginManager
    from tests.test_plugins import TabHost
    user_manager = login("artie")
    manager = PluginManager(plugin_dir=REPO, main_window=TabHost(), dcc_name="standalone",
                            user_manager=user_manager)
    manager.load_plugins()
    (info, page), = [entry for entry in manager.settings_pages() if entry[1].title == "My chat accounts"]
    widget = page.factory(manager.context(info.id))
    widget.fields["slack_id"].setText("@artie")
    assert widget.validate()
    widget.fields["slack_id"].setText("U0ARTIE")
    assert widget.validate() is None
    widget.save()
    assert user_manager.get_preference("plugin.notify.slack_id") == "U0ARTIE"


# ==================== Direct messages ====================

@pytest.fixture
def apis(receiver, monkeypatch):
    """Slack's and Discord's APIs answered by the receiver."""
    from conflux_notify import channels
    monkeypatch.setattr(channels, "SLACK_API", receiver.url("slack-api"))
    monkeypatch.setattr(channels, "DISCORD_API", receiver.url("discord-api"))
    return receiver


def test_routes_send_to_the_channel_to_people_or_both(shot_setup, login, manager, apis, secrets, monkeypatch):
    from core import notifications
    studio = shot_setup["studio"]
    db = studio.db
    version = _version(shot_setup)
    _channels_on(db, "slack")
    secrets("slack_webhook", apis.url("channel"))
    secrets("slack_bot_token", "xoxb-test")
    artie = {u["username"]: u["id"] for u in db.get_all_users()}["artie"]
    db.set_user_preference(artie, "plugin.notify.slack_id", "U0ARTIE")
    apis.answers["/slack-api/chat.postMessage"] = '{"ok": true}'
    login("leah")

    studio.project_manager.add_review_note(version, "Both by default")  # personal kinds: channel and DM
    from conflux_notify import channels
    warnings = []
    monkeypatch.setattr(channels.logger, "warning", warnings.append)
    assert notifications.dispatch()["sent"] == 1 and warnings == []  # the channel post and the DM both went out
    dm = apis.last("slack-api/chat.postMessage")
    assert dm["headers"]["Authorization"] == "Bearer xoxb-test" and dm["json"]["channel"] == "U0ARTIE"
    assert "<@U0ARTIE>" not in json.dumps(dm["json"])  # no mention inside a DM
    assert apis.last("channel") is not None

    apis.posts.clear()
    _rules(slack={"routes": {"note.added": "direct"}})
    studio.project_manager.add_review_note(version, "Only to artie")
    assert notifications.dispatch()["sent"] == 1
    assert apis.last("channel") is None and apis.last("slack-api/chat.postMessage")

    apis.posts.clear()
    _rules(slack={"routes": {"note.added": "channel"}})
    studio.project_manager.add_review_note(version, "Only the channel")
    notifications.dispatch()
    assert apis.last("channel") and apis.last("slack-api/chat.postMessage") is None

    apis.posts.clear()
    _rules(slack={"routes": {"note.added": "off"}})
    studio.project_manager.add_review_note(version, "Nowhere")
    assert notifications.dispatch()["skipped"] == 1 and apis.posts == []


def test_direct_only_needs_no_webhook_and_publishes_stay_in_the_channel(shot_setup, login, manager, apis, secrets):
    from core import notifications
    studio = shot_setup["studio"]
    db = studio.db
    _channels_on(db, "discord")
    secrets("discord_bot_token", "bot-token")
    assert notifications.channels()["discord"].can_send()  # a bot alone is enough
    version = _version(shot_setup)  # its publish.done is channel-only: no webhook, so skipped
    assert notifications.dispatch()["skipped"] == 1
    artie = {u["username"]: u["id"] for u in db.get_all_users()}["artie"]
    db.set_user_preference(artie, "plugin.notify.discord_id", "999")
    login("leah")
    apis.text = '{"id": "dm-1"}'
    studio.project_manager.set_version_status(version, "approved")
    studio.project_manager.add_review_note(version, "Second")
    assert notifications.dispatch()["sent"] == 2
    opened = [p for p in apis.posts if p["path"] == "/discord-api/users/@me/channels"]
    assert len(opened) == 1 and opened[0]["json"] == {"recipient_id": "999"}  # the DM channel is opened once
    assert opened[0]["headers"]["Authorization"] == "Bot bot-token"
    sent = [p for p in apis.posts if p["path"] == "/discord-api/channels/dm-1/messages"]
    assert [p["json"]["embeds"][0]["title"] for p in sent] == ["beauty v001 set to Approved",
                                                               "leah added a note on beauty v001"]
    assert "content" not in sent[0]["json"]


def test_a_failed_dm_does_not_repost_the_channel(shot_setup, login, manager, apis, secrets, monkeypatch):
    from core import notifications
    from conflux_notify import channels
    studio = shot_setup["studio"]
    db = studio.db
    version = _version(shot_setup)
    _channels_on(db, "slack")
    secrets("slack_webhook", apis.url("channel"))
    secrets("slack_bot_token", "xoxb-test")
    artie = {u["username"]: u["id"] for u in db.get_all_users()}["artie"]
    db.set_user_preference(artie, "plugin.notify.slack_id", "U0ARTIE")
    apis.answers["/slack-api/chat.postMessage"] = '{"ok": false, "error": "missing_scope"}'
    login("leah")
    studio.project_manager.add_review_note(version, "Hi")
    assert notifications.dispatch()["sent"] == 1  # the channel post went out; the DM failure is only logged

    _rules(slack={"routes": {"note.added": "direct"}})
    studio.project_manager.add_review_note(version, "Again")
    assert notifications.dispatch()["failed"] == 1  # nothing went out: retried later
    with pytest.raises(channels.SendError, match="chat:write"):
        channels.send_test_direct(notifications.channels()["slack"], "U0ARTIE")


def test_teams_and_webhook_have_no_direct_route(manager):
    from core import notifications
    teams = notifications.channels()["teams"]
    assert not teams.supports_direct and teams.route("note.added") == "channel"
    assert teams.route("note.added", {"routes": {"note.added": "direct"}}) == "off"
    assert teams.route("note.added", {"routes": {"note.added": "both"}}) == "channel"
