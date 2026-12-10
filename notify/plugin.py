"""
conflux-notify: sends Conflux notifications (notes, replies, approvals, publishes, failed jobs, and any plugin's own)
to Slack, Discord, Microsoft Teams or any webhook.

The channels are sent by the Conflux sender (python -m core.sender), the one process that reads the webhook URLs
from the studio's secrets file. Workstations only show the settings pages:
    Preferences > Plugins > Notify             webhooks, project channels, what each channel sends (administrators)
    Preferences > Plugins > My chat accounts   your Slack / Discord / Teams ids, so messages can @mention you
Switch channels on in Preferences > Notifications > Outside channels.
"""

import sys


def _fresh_modules():
    """Drops this plugin's helper modules from a previous load, so Reload Plugins picks up changed files."""
    for name in list(sys.modules):
        if name == "conflux_notify" or name.startswith("conflux_notify."):
            del sys.modules[name]


def register(conflux):
    _fresh_modules()
    from conflux_notify import channels

    for channel_class in channels.CHANNELS:
        conflux.add_notification_channel(channel_class)

    if conflux.dcc != "service":  # the sender has no windows
        from conflux_notify import settings_page
        conflux.add_settings_page("Notify", settings_page.StudioPage, scope="studio")
        conflux.add_settings_page("My chat accounts", settings_page.AccountsPage, scope="user")
