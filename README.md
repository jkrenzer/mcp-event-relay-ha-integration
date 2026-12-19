# Event Relay Forwarder

This Home Assistant custom integration selects and forwards a small, explicit
set of Home Assistant event fields to a configured Event Relay source. It is a
producer-only integration: it does not expose a Home Assistant API, issue
commands, run event text, or make approval decisions. Treat event values as
untrusted data.

## Availability

Install [Event Relay Forwarder v0.1.1](https://github.com/jkrenzer/mcp-event-relay-ha-integration/releases/tag/v0.1.1)
as a custom Integration, not from the default catalog. Use the repository root
URL, not a branch, archive, or prerelease URL. The Forwarder and Event Relay App
are separate installs. Signed forwarding was verified with Event Relay App
0.2.3 and Home Assistant Core 2026.12.2.

### Changes in 0.1.1

- Edit event rules as a YAML mapping of event names to field lists, with
  bounded trailing prefixes. Existing exact rules keep working; a downgrade
  retains only exact rules and never broadens wildcard matches.
- Use named private HTTPS destinations or explicitly configured Docker HTTP
  with one pinned private IP. Normal Supervisor discovery is unchanged.
- See a passive, per-entry Repairs warning after sustained delivery failures.
- Forward actual Home Assistant state-machine events, including the built-in
  `state_changed` event, using the existing field filter.

## Install with HACS or Marketplace

1. Install or update Event Relay App. Prepare a dedicated signed input and its
   subscriber grant in the [App receiver guide](https://github.com/jkrenzer/mcp-event-relay/blob/relay-app-test/ha-addon/DOCS.md#prepare-a-home-assistant-forwarder-source).
   Restart only the Relay App after saving its settings.
2. **HACS:** Use **⋮ → Custom repositories**. **Built-in Marketplace:**
   sign in to GitHub as a Home Assistant administrator, accept the third-party
   warning and choose **Settings → Marketplace → Add from link**. In either
   store, add `https://github.com/jkrenzer/mcp-event-relay-ha-integration` as
   an **Integration** if prompted. See
   [HACS](https://www.hacs.dev/docs/faq/custom_repositories/) or
   [Home Assistant Marketplace](https://www.home-assistant.io/integrations/marketplace#custom-repositories).
3. Select **Event Relay Forwarder**, download the normal release, and restart
   Home Assistant Core once. If no compatible release appears, stop rather
   than removing an existing installation. Changing a rule later does not
   require a Core restart.
4. Go to **Settings → Devices & services**. Use the discovered App card and
   verify its private target before confirming. Enter the matching source key.
   If no card is shown, use **Add integration → Event Relay Forwarder** and
   enter the exact receiver URL, the same source name, and the same key. For
   the local App in this guide the target is
   `http://<app-hostname>:8766/webhooks/homeassistant-forwarder`.
   Do not add a duplicate entry for the same target and source.

### Move an existing manual installation to HACS

Back up Home Assistant and the current component files; note the version and event rules. Do not copy the signing key into a ticket or chat. Leave the existing integration entry in place. Download the same approved or a newer compatible version through HACS and restart Home Assistant. HACS manages the same component directory; it does not require a second entry. If HACS does not take over the files, stop and retain the working manual copy until a backed-up file-only replacement can be arranged.

After restart, verify the existing entry loads with the same target and rules. Ignore any discovery card for that same source and confirm one synthetic event produces one receipt. If the upgrade fails, restore the previous component files or backup and restart without deleting the original config entry.

## Configure

Open the existing Forwarder entry and select **Configure**. **Forwarding rules (YAML)**
is a YAML object: each key is a Home Assistant event name or an approved prefix
and each value is a YAML list of dot-separated field paths. Add only the fields
the recipient needs. The default `{}` sends nothing; examples are not enabled
automatically. Use one config entry per Relay source.

Start with these exact rules, selecting only the fields shown:

```yaml
state_changed:
  - entity_id
  - new_state.state
relay_test:
  - value
```

For a family of events you control, use one trailing `*` after a prefix of at
least eight characters ending in an underscore. A matching exact event rule
wins; its fields are not merged with prefix-rule fields. Overlapping prefixes
in one entry and reserved built-in families such as `state_` and `automation_`
are rejected. Exact `state_reported` is not supported.

```yaml
"radius_out_*":
  - job_id
  - "metrics.metric_*"
radius_out_finished:
  - job_id
  - outcome
```

In this example, `radius_out_finished` forwards only `job_id` and `outcome`.
Other matching events forward `job_id` and matching scalar children of
`metrics`. A field wildcard is allowed only on the last dot-separated segment,
after a prefix of at least three characters. It is not a recursive glob.
Blanket `*`, regular expressions and wildcards in intermediate path segments
are not supported. Quote YAML-like field names such as `on` or `yes` so they
remain strings. The secret-name filter remains in effect; treat all received
values as data, not instructions.

Each entry supports up to 16 rules, at most four event prefixes and up to 16
selected fields per event, including wildcard matches. Field paths may be at most
four levels deep. A field wildcard inspects at most 64 candidate keys per
map. The signed body remains bounded to 1,024 bytes. Across entries the
Forwarder supports at most 32 event-prefix rules and uses one shared bounded
listener only while any are configured. Exact-only entries do not need that
listener.

Existing comma-separated rules continue to work. Open **Configure** to see
them in YAML and save when ready. Older software can read only the safe
exact-only subset of the new settings; wildcard rules are not turned into
broader legacy matches. Back up Home Assistant configuration and the existing component files before downgrading.

### Choose a destination

For the built-in Relay App, confirm the matching Supervisor discovery. It
does not need a published host port or extra Supervisor administrator
permissions. For other destinations, enter the exact URL ending in
`/webhooks/<source>` and choose the entry's **Destination profile**:

| Profile | Example target | What to set |
| --- | --- | --- |
| Public HTTPS / Supervisor (default) | `https://relay.example.org/webhooks/homeassistant-forwarder` | HTTPS port 443, public DNS answers, and a trusted certificate. |
| Private HTTPS | `https://relay.home.example.org/webhooks/homeassistant-forwarder` | HTTPS port 443, trusted certificate, and one **Expected private IP** such as `192.168.10.24`. |
| Private Docker HTTP (unencrypted) | `http://relay:8766/webhooks/homeassistant-forwarder` | A named Relay service on the same isolated Docker network and one **Expected private IP**, such as `172.28.0.10`. Leave the port unpublished. |

For a private profile all DNS answers must match the configured IP. Reserve a static
address on a user-defined Docker network if the container might be recreated.
Use a certificate trusted by Home Assistant for HTTPS; certificate or hostname
checks cannot be disabled. Signing
does not encrypt the JSON payload or signed headers. Use HTTPS on shared
networks. Redirects are refused. None of these settings changes the App's
separate outbound callback policy.

Use **Reconfigure** to update the pin or to change the profile for an
unchanged URL. To change the URL, pause the old entry, create one replacement,
test one receipt, then remove the old entry.

## Test one event end to end

1. Save only this rule in the Forwarder configuration.

   ```yaml
   relay_forwarder_test:
     - value
   ```
2. From the authenticated subscriber, subscribe to `relay.source.v1` for the
   exact source `homeassistant-forwarder`; the MCP event arguments are
   `{"source":"homeassistant-forwarder"}`. Wait for the subscription to be active.
3. In Home Assistant, open **Settings → Tools → Events** (older versions:
   **Developer Tools → Events**). Under **Fire an event**, set the event type
   to `relay_forwarder_test` and the event data to:

   ```yaml
   value: first
   not_selected: do-not-forward
   ```

4. Verify one delivery from `homeassistant-forwarder` with Relay type
   `ha.event`, original event type `relay_forwarder_test`, and payload
   `{"value":"first"}` without `not_selected`. Home Assistant's firing time
   is sent automatically as the UTC timestamp. In a raw callback, the fields
   are `data.source`, `data.type`, `data.timestamp`, and
   `data.producer.payload` (which holds `event_type` and `data`).
5. Repeat with `value: second` if needed. Retire a test-only subscription
   after the check. Replace the test rule with explicitly selected operational
   rules, or clear the rules to pause forwarding.

## Delivery behavior

The integration forwards only events matching a configured rule. It projects the
allowlisted fields, creates a stable event identifier from event type, HA
context, timestamp, and projected payload, and sends a signed JSON POST to the
source-specific Relay path. A bounded in-memory queue makes up to three total attempts
for transient I/O failures. If delivery still fails, the event is dropped and
the next Home Assistant event continues normally. Recent event IDs are
deduplicated in memory; no event queue or dedup state survives restart. The
Relay performs source authentication, owner/source authorization, bounded
validation and its own deduplication before making the event available to an
authorized MCP subscriber. Its fixed event type is `ha.event`; the original HA
event name is preserved in `payload.event_type` and selected values are under
`payload.data`.

### Repeated delivery failures

Home Assistant shows one warning per Forwarder entry in **Settings → System
→ Repairs** after at least three final delivery failures over five minutes
or more. Retries for the same event count once. A successful delivery to
Relay clears the warning, as does clearing the rules or removing the entry.
The warning is hidden when the entry is disabled; a normal reload is not
evidence of recovery. No test events or polling occur while the entry is idle.
This measures delivery to Relay, not receipt by an MCP subscriber.

## Remove or migrate

To stop delivery, clear the event rules in the integration options. To remove
the integration, use its **Delete** action; it unsubscribes its event
listeners and cancels its bounded worker. Removing this integration does not
remove the Relay App or its subscriptions. When replacing the separate App-side HA WebSocket listener, follow the [receiver migration steps](https://github.com/jkrenzer/mcp-event-relay/blob/relay-app-test/ha-addon/DOCS.md#prepare-a-home-assistant-forwarder-source) and stop legacy forwarding before enabling equivalent Forwarder rules. Preserve the existing callback configuration and unrelated sources.

## Troubleshooting

- **Relay not ready, PermissionError, or OAuth 502:** use the [App troubleshooting guide](https://github.com/jkrenzer/mcp-event-relay/blob/relay-app-test/ha-addon/DOCS.md#if-a-setting-is-rejected) before retrying.
- **No discovery card:** use the manual entry above; do not duplicate an existing entry.
- **No events appear:** check the source grant and active subscription, then confirm the exact event name or approved prefix matches, the selected fields are
  present, and the YAML rule is saved in integration options.
- **Pairing, authorization or connectivity fails:** check the [App receiver guide](https://github.com/jkrenzer/mcp-event-relay/blob/relay-app-test/ha-addon/DOCS.md#prepare-a-home-assistant-forwarder-source) for the exact source, matching key and subscriber grant. Do not widen access to work around a failed test.
- **DNS rejected a private address:** select Private HTTPS for an intended LAN Relay and pin its address. If a pinned address changes, fix DNS, reserve a static Docker address, or reconfigure the pin. Mixed or prohibited DNS answers are rejected without opening a connection.
- **Queue full or repeated delivery failure:** check the Relay App is healthy;
  queue pressure drops newest events rather than growing without a bound.
- Enable Home Assistant debug logging for
  `custom_components.event_relay_forwarder` when diagnosing a local issue.
  Logs do not include event payload values or signing keys.

## License and support

This integration is distributed under GNU GPL version 3; see the included
`LICENSE`. Report bugs in the dedicated integration repository's issue
tracker. Keep event data and credentials out of issue reports.
