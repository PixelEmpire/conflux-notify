"""
Turns a Conflux notification (a row of core.notifications) into a Message: the pieces every channel lays out its own
way (title, where it happened, the note text, frames, colour, who it's for and a link back into Conflux).

The notification only holds ids, so the project, shot, asset and version names are looked up here, on the machine
that sends (the sender, which has the database). A lookup that fails just leaves that piece out.
"""

import logging
from dataclasses import dataclass, field

logger = logging.getLogger("Conflux.notify")

# The colours of Conflux's bell (themes/conflux_dark.yaml), so a message looks the same as in the app
COLOURS = {"accent": "#20a5b7", "client": "#e0709f", "success": "#5fb85f", "warning": "#e0b040",
           "error": "#e05a4f", "info": "#4a9eff"}

BODY_LIMIT = 1500  # characters of note text in a message (Discord embeds take 4096, Slack sections 3000)

# Studio setting "open_page": an https page that opens conflux:// links (chat apps only make http(s) links
# clickable). The page gets the link after a '#', which browsers never send to the server.
DEFAULT_OPEN_PAGE = "https://pixelempire.github.io/conflux-exchange/open/"


@dataclass
class Message:
    kind: str
    title: str
    body: str = ""
    tone: str = "accent"                            # accent, client, success, warning, error, info
    colour: str = COLOURS["accent"]
    facts: list = field(default_factory=list)       # [(label, value)]: Project, Shot, Version, Frames, ...
    conflux_url: str = ""                           # conflux://version/42?note=9
    open_url: str = ""                              # https page that opens it, when the studio has one
    actor: str = ""
    recipients: list = field(default_factory=list)  # [{"id", "username", "full_name", "email"}]
    client: bool = False
    project: dict = field(default_factory=dict)     # {"id", "name"}
    notification: dict = field(default_factory=dict)

    @property
    def context(self):
        """One line of where it happened: "ShowA · sh010 · comp v003"."""
        wanted = ("Project", "Shot", "Asset", "Version")
        return " · ".join(value for label, value in self.facts if label in wanted and value)


def tone(notification):
    """Same rules as the bell (ui/notification_bell._tone)."""
    kind = notification.get("kind") or ""
    data = notification.get("data") or {}
    if data.get("tag") == "client":
        return "client"
    if kind == "job.failed":
        return "error"
    if kind == "version.status":
        status = str(data.get("status") or "").lower()
        if "approv" in status:
            return "success"
        if any(word in status for word in ("change", "omit", "broken", "reject")):
            return "warning"
        return "info"
    if kind == "publish.done":
        return "info"
    return "accent"


def _db():
    from database import db_manager
    return db_manager


def _safe(function, *args):
    try:
        return function(*args)
    except Exception as e:
        logger.debug(f"conflux-notify: lookup failed: {e}")
        return None


def _name_of_row(row, index=2):
    """get_sequence/get_asset give tuples (id, project_id, name, ...)."""
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get("name")
    return row[index] if len(row) > index else None


def _user(user_id):
    user = _safe(_db().get_user_by_id, user_id) if user_id is not None else None
    if not user:
        return None
    return {"id": user.get("id"), "username": user.get("username"), "full_name": user.get("full_name") or "",
            "email": user.get("email") or ""}


def _frames(data):
    start, end = data.get("frame_start"), data.get("frame_end")
    if start is None:
        return ""
    return f"{start}" if end in (None, start) else f"{start}-{end}"


def shorten(text, limit=BODY_LIMIT):
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def open_url_for(conflux_url, open_page):
    """The https link chat apps can show: open_page#version/42?note=9 (empty without a page or a link)."""
    if not conflux_url or not open_page:
        return ""
    target = conflux_url.split("://", 1)[-1]
    page = open_page if open_page.endswith(("/", ".html")) else open_page + "/"
    return f"{page}#{target}"


def build(notification, open_page=DEFAULT_OPEN_PAGE):
    """A Message for a notification dict (core.notifications.get_notification)."""
    from core import links
    data = notification.get("data") or {}
    link = notification.get("link") or {}
    db = _db()

    project = None
    if notification.get("project_id"):
        row = _safe(db.get_project, notification["project_id"])
        if row:
            project = {"id": row.get("id"), "name": row.get("name")}

    version = _safe(db.get_product_version, link["version_id"]) if link.get("version_id") else None
    shot_id = data.get("shot_id") or (version or {}).get("shot_id") or link.get("shot_id")
    asset_id = data.get("asset_id") or (version or {}).get("asset_id") or link.get("asset_id")
    shot = _safe(db.get_shot, shot_id) if shot_id else None
    sequence_name = None
    if shot and shot.get("sequence_id"):
        sequence_name = _name_of_row(_safe(db.get_sequence, shot["sequence_id"]))
    asset_name = _name_of_row(_safe(db.get_asset, asset_id)) if asset_id else None

    facts = []
    if project:
        facts.append(("Project", project["name"]))
    if shot:
        facts.append(("Shot", f"{sequence_name} / {shot['name']}" if sequence_name else shot["name"]))
    elif asset_name:
        facts.append(("Asset", asset_name))
    product = (version or {}).get("product") or data.get("product")
    number = (version or {}).get("version") or data.get("version")
    if product and number is not None:
        try:
            facts.append(("Version", f"{product} v{int(number):03}"))
        except (TypeError, ValueError):
            facts.append(("Version", f"{product} {number}"))
    if version and version.get("task"):
        facts.append(("Task", version["task"]))
    if _frames(data):
        facts.append(("Frames", _frames(data)))
    if data.get("tag") == "client" and data.get("client_name"):
        facts.append(("Client", data["client_name"]))

    actor = _user(notification.get("actor_id")) if notification.get("actor_id") is not None else None
    recipients = [user for user in (_user(u) for u in notification.get("recipients") or []) if user]
    conflux_url = links.link_for(link) or ""
    return Message(kind=notification.get("kind") or "", title=notification.get("title") or "",
                   body=shorten(notification.get("body")), tone=tone(notification),
                   colour=COLOURS[tone(notification)], facts=facts,
                   conflux_url=conflux_url, open_url=open_url_for(conflux_url, open_page),
                   actor=(actor or {}).get("full_name") or (actor or {}).get("username") or "",
                   recipients=recipients, client=data.get("tag") == "client", project=project or {},
                   notification=notification)
