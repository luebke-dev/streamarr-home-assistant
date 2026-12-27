"""Shared integration identifiers."""

from datetime import timedelta

from homeassistant.const import Platform

DOMAIN = "streamarr"
CONF_FINGERPRINT = "certificate_sha256"
CONF_OWNER = "user_guid"
CONF_EXPIRES = "expires_at"
CONF_REFRESH_TOKEN = "refresh_token"  # noqa: S105 - Home Assistant storage field name
PLATFORMS = (Platform.MEDIA_PLAYER, Platform.SENSOR)
UPDATE_INTERVAL = timedelta(minutes=5)
FALLBACK_INTERVAL = timedelta(seconds=30)
PAGE_SIZE = 25
SERVICE_TRANSFER = "transfer_playback"
SERVICE_START_GAME = "start_game"
SERVICE_END_GAME = "end_game"
ATTR_DESTINATION = "destination"
ACTIVITY = "activity"
CONTROL = "control"
GAME_STATUS = "game_status"
GAME_START = "game_start"
GAME_END = "game_end"
