"""Notifications: the channels they go to, and how they are made and sent."""

import logging

# Apprise logs the addresses it reads and the answers it gets, and an address is a secret. Its
# records stop here, whatever the hub's own logging is set to.
_apprise_log = logging.getLogger("apprise")
_apprise_log.addHandler(logging.NullHandler())
_apprise_log.propagate = False
_apprise_log.setLevel(logging.CRITICAL + 1)
