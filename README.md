# Event Relay Forwarder

This Home Assistant custom integration selects and forwards a small, explicit
set of Home Assistant event fields to a configured Event Relay source. It is a
producer-only integration: it does not expose a Home Assistant API, issue
commands, run event text, or make approval decisions. Treat event values as
untrusted data.

## Availability

The Forwarder was tested with Event Relay App 0.2.3 and Home Assistant Core 2026.12.2. It installs separately from the App. The distribution repository's default branch intentionally contains only an introduction. Use the approved regular GitHub release when available; the development branch, a bare tag, or a draft or prerelease is not the supported route for a fresh custom-repository setup. This is not a listing in the HACS default catalog.

## Install with HACS or Marketplace

1. Prepare a dedicated receiver source following the [Event Relay App receiver guide](https://github.com/jkrenzer/mcp-event-relay/blob/relay-app-test/ha-addon/DOCS.md#signed-inbound-source-and-manual-canary). Keep any existing working sources. The App is not installed by HACS.
2. In HACS, open the three-dot menu → **Custom repositories**. Add `https://github.com/jkrenzer/mcp-event-relay-ha-integration` as type **Integration**. Do not use a branch or archive URL. In Home Assistant's built-in Marketplace, use **Custom repositories** as an administrator with GitHub connected. See the [HACS instructions](https://www.hacs.xyz/docs/faq/custom_repositories/).
3. Select **Event Relay Forwarder**, download the approved release and restart Home Assistant. If no compatible release appears, stop rather than removing an existing installation.
4. Under **Settings → Devices & services**, open the matching discovered App card and verify the private target. Enter the matching source key. If discovery is unavailable, choose **Add integration → Event Relay Forwarder**, enter the exact receiver URL, source name, and matching key. Do not add a second entry for the same source.
5. Start with one narrow rule and one synthetic event. Confirm exactly one receipt with the selected fields before enabling operational rules.

### Move an existing manual installation to HACS

Back up Home Assistant and the current component files; note the version and event rules. Do not copy the signing key into a ticket or chat. Leave the existing integration entry in place. Download the same approved or a newer compatible version through HACS and restart Home Assistant. HACS manages the same component directory; it does not require a second entry. If HACS does not take over the files, stop and retain the working manual copy until a backed-up file-only replacement can be arranged.

After restart, verify the existing entry loads with the same target and rules. Ignore any discovery card for that same source and confirm one synthetic event produces one receipt. If the upgrade fails, restore the previous component files or backup and restart without deleting the original config entry.

## Configure

Open the existing Forwarder entry and select **Configure** to edit event rules. Select only the fields needed by the recipient. Use a separate config entry for a genuinely different Relay source.

In the integration options, add one rule per event using this form:

```text
state_changed: entity_id,new_state.state
relay_test: value
```

Each event name must be exact; wildcard and regular-expression matching are
not supported. Only selected dot-separated fields are forwarded. Maximums are
16 event rules, 16 fields per event, 4 levels per field, queue capacity 128,
and a 1024-byte signed producer body, leaving room for Relay's outer
producer envelope under its 1536-byte cap. Secret-named fields and unsupported or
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
authorized MCP subscriber. Its fixed event type is `ha.event`; the original HA
event name is preserved in `payload.event_type` and selected values are under
`payload.data`.

## Remove or migrate

To stop delivery, clear the event rules in the integration options. To remove
the integration, use its **Delete** action; it unsubscribes its event
listeners and cancels its bounded worker. Removing this integration does not
remove the Relay App or its subscriptions. When replacing the separate App-side HA WebSocket listener, follow the [receiver migration steps](https://github.com/jkrenzer/mcp-event-relay/blob/relay-app-test/ha-addon/DOCS.md#signed-inbound-source-and-manual-canary) and stop legacy forwarding before enabling equivalent Forwarder rules. Preserve the existing callback configuration and unrelated sources.

## Troubleshooting

- **No events appear:** confirm the rule uses an exact HA event name, includes
  fields present in that event, and is saved in integration options.
- **Pairing, authorization or connectivity fails:** check the [App receiver guide](https://github.com/jkrenzer/mcp-event-relay/blob/relay-app-test/ha-addon/DOCS.md#signed-inbound-source-and-manual-canary) for the exact source, matching key and subscriber grant. Do not widen access to work around a failed test.
- **Queue full or repeated delivery failure:** check the Relay App is healthy;
  queue pressure drops newest events rather than growing without a bound.
- Enable Home Assistant debug logging for
  `custom_components.event_relay_forwarder` when diagnosing a local issue.
  Logs do not include event payload values or signing keys.

## License and support

This integration is distributed under GNU GPL version 3; see the included
`LICENSE`. Report bugs in the dedicated integration repository's issue
tracker. Keep event data and credentials out of issue reports.
