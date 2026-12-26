"""Shared integration identifiers."""

from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "streamarr"
CONF_FINGERPRINT = "certificate_sha256"
PLATFORMS = (Platform.MEDIA_PLAYER, Platform.SENSOR)
UPDATE_INTERVAL = timedelta(seconds=15)
PAGE_SIZE = 25
SERVICE_TRANSFER = "transfer_playback"
ATTR_DESTINATION = "destination"
