"""Integration constants."""
DOMAIN = "event_relay_forwarder"
NAME = "Event Relay Forwarder"
MAX_EVENTS = 16
MAX_FIELDS = 16
MAX_QUEUE = 128
# Leave room for Relay's outer producer envelope under its 1536-byte cap.
MAX_BODY = 1024
