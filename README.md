# Event Relay Forwarder

This Home Assistant custom integration selects and forwards a small, explicit
set of Home Assistant event fields to a configured Event Relay source. It is a
producer-only integration: it does not expose a Home Assistant API, issue
commands, run event text, or make approval decisions. Treat event values as
untrusted data.

## Status

This is an early, locally tested development slice. The integration source and
the matching Relay App ingress are being developed in the private
[`mcp-event-relay`](https://github.com/jkrenzer/mcp-event-relay) checkout. The
Marketplace repository [`mcp-event-relay-ha-integration`](https://github.com/jkrenzer/mcp-event-relay-ha-integration)
is a separate distribution target. A local export is not a published release:
the target repository, a tagged release, HACS validation, and an installation
on a disposable Home Assistant instance still need review and authorization.

## Development-only installation

Until a reviewed release is available, copy
`custom_components/event_relay_forwarder` into the Home Assistant
`custom_components` directory and restart Home Assistant. For production use,
wait for a versioned release and install it through the documented HACS or
manual release path. Do not copy code from an unreviewed working tree into a
live instance.

## Configure

In **Settings → Devices & services → Add integration**, choose **Event Relay
Forwarder**. If the matching Relay App has sent Supervisor discovery, confirm
the displayed local destination. Otherwise provide the exact webhook URL,
source name, and the same 32–64 character signing key configured for that
source in Relay. Enter secrets in the password field; they are stored with the
Home Assistant config entry. The discovery message itself contains only the
Relay host, port, and source name.

In the integration options, add one rule per event using this form:

```text
state_changed: entity_id,new_state.state
relay_test: value
```

Each event name must be exact; wildcard and regular-expression matching are
not supported. Only selected dot-separated fields are forwarded. Maximums are
16 event rules, 16 fields per event, 4 levels per field, queue capacity 128,
and a 1536-byte projected payload. Secret-named fields and unsupported or
oversized values are dropped. Leave the rules empty to pause forwarding.

The local Relay App target is its Supervisor app hostname on port 8766. For a
manually configured remote Relay, use HTTPS on port 443 with a DNS name; its
destination must pass the Relay's address policy. Redirects are refused.

## Delivery behavior

The integration listens only for configured event types. It projects the
allowlisted fields, creates a stable event identifier from event type, HA
context, timestamp, and projected payload, and sends a signed JSON POST to the
source-specific Relay path. A bounded in-memory queue retries transient I/O
failures up to three times. If delivery still fails, the event is dropped and
the next Home Assistant event continues normally. Recent event IDs are
deduplicated in memory; no event queue or dedup state survives restart. The
Relay performs source authentication, owner/source authorization, bounded
validation and its own deduplication before making the event available to an
authorized MCP subscriber.

## Remove or migrate

To stop delivery, clear the event rules in the integration options. To remove
the integration, use its **Delete** action; it unsubscribes its event
listeners and cancels its bounded worker. Removing this integration does not
remove the Relay App or its subscriptions. During migration from the App's
legacy HA WebSocket input, disable that input before enabling this integration
to avoid duplicate event forwarding. Keep the same Relay source name, owner,
and secret, and verify an authorized synthetic event before deleting the
legacy configuration. Rollback by disabling/removing this integration and
re-enabling the prior source only after confirming its authorization remains
valid.

## Troubleshooting

- **No events appear:** confirm the rule uses an exact HA event name, includes
  fields present in that event, and is saved in integration options.
- **Relay returns unauthorized:** confirm source names match and the HA/App
  signing key is identical and at least 32 characters.
- **Local App cannot be reached:** confirm the Relay App is running with the
  matching `webhook_inputs` entry and that its event grant permits
  `relay.source.v1` for the configured owner and source.
- **Queue full or repeated delivery failure:** check the Relay App is healthy;
  queue pressure drops newest events rather than growing without a bound.
- Enable Home Assistant debug logging for
  `custom_components.event_relay_forwarder` when diagnosing a local issue.
  Logs do not include event payload values or signing keys.

## License and support

This integration is distributed under GNU GPL version 3; see the included
`LICENSE`. Report bugs in the dedicated integration repository's issue
tracker. Keep event data and credentials out of issue reports.
