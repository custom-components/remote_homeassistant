# Specification: Remote Home-Assistant

Single source of truth. Nothing is built that is not in this file; when
the scope changes, this file changes in the same commit as the code,
with the FR number in the commit message. This revision captures the
integration as built (4.7 line); it was written down after the fact on
the setup branch and is the baseline for every later change.

## Purpose and context

Remote Home-Assistant is a Home Assistant custom integration (domain
`remote_homeassistant`) that links a main instance to one or more remote
instances. The main instance connects to each remote's websocket API,
populates the remote states into its own state registry, forwards
service calls on relayed entities to the originating remote, and
removes the relayed states when the connection drops.

Hard constraints:

- Custom integration only: all code lives under
  `custom_components/remote_homeassistant`; Home Assistant core is never
  modified.
- Oldest supported Home Assistant: 2024.12.0, declared in `hacs.json`;
  the CI tests the oldest and the current version, the weekly workflow
  the newest one.
- Python 3.12 (oldest leg) to 3.14 (current leg).
- Distribution through HACS as a custom integration.

## Roles

- Main-instance owner: sets up one config entry per remote, edits the
  options, uses the relayed entities.
- Remote-instance owner: installs the integration there with the
  `remote_homeassistant: instances:` YAML stub and creates a long-lived
  access token.
- Maintainer (human or agent): works per this specification, the plan,
  the project skill and the reporting contract.

## Functional requirements

- FR-1 Remote-node mode. The integration loads on the remote instance
  from the YAML stub alone. Acceptance: a remote instance with only the
  stub answers websocket connections; the CI suite is green.
- FR-2 Config flow. UI entry with host, port, secure, verify_ssl,
  access_token, entity_prefix, entity_friendly_name_prefix,
  max_message_size; zeroconf discovery of `_home-assistant._tcp.local.`.
  Acceptance: `tests/test_config_flow.py` green.
- FR-3 Options flow. Prefix, filters, subscribed events, components to
  load and proxy service choices editable after setup. Acceptance:
  `tests/test_options_flow.py` green.
- FR-4 Connection lifecycle. Websocket connect, reconnect on loss,
  clean teardown; relayed states removed on disconnect. Acceptance:
  `tests/test_link.py` green.
- FR-5 State relay. Remote states appear on the main instance, with the
  optional entity prefix and friendly-name prefix. Acceptance:
  `tests/test_states.py` green.
- FR-6 Filtering. include/exclude by domain and entity (exclude wins),
  threshold filters by entity_id pattern, unit_of_measurement, above
  and below. Acceptance: `tests/test_states.py` green.
- FR-7 Service forwarding. A service call on a relayed entity is
  forwarded to the originating remote; `load_components` registers
  domains absent on the main. Acceptance: `tests/test_services.py`
  green.
- FR-8 Proxy services. `service_prefix` (default `remote_`) plus a
  services list register proxy services on the main instance; errors
  propagate back. Acceptance: `tests/test_services.py` green.
- FR-9 Event subscription. `subscribe_events` (default
  `state_changed`, `service_registered`) forwards the chosen remote
  events. Acceptance: `tests/test_link.py` green.
- FR-10 Camera relay. Camera and picture entities relay; stills are
  fetched through the authenticated REST calls of the remote.
  Acceptance: `tests/test_cameras.py` green.
- FR-11 Diagnostics. The diagnostics download carries versions, link
  history and filters, and leaves out tokens, addresses and instance
  IDs. Acceptance: `tests/test_diagnostics.py` green.
- FR-12 Translations. en.json is the basis; ar, de, es, fr, it, nl, pl,
  pt-BR and sk ship with the integration. Acceptance:
  `tests/test_translations.py` and hassfest green.
- FR-13 Quality scale. The claims in `quality_scale.yaml` are tested,
  not asserted. Acceptance: `tests/test_quality_scale.py` green.
- FR-14 Reload action. `remote_homeassistant.reload` re-reads the YAML
  configuration and applies it to the YAML-configured remotes only; UI
  entries are untouched.
- FR-15 YAML configuration. The full per-remote configuration is
  available in YAML next to the UI flow.

## Data model

Per-remote config entry. Data: host, port, secure, verify_ssl,
access_token, entity_prefix, entity_friendly_name_prefix,
max_message_size. Options: include, exclude, filter, subscribe_events,
load_components, service_prefix, services. Runtime: one websocket link
per entry, the relayed-entity-to-remote mapping, the proxy service
registrations.

## Non-functional requirements

- NFR-1 Support window. Oldest Home Assistant per `hacs.json`
  (2024.12.0), current per the CI matrix, newest tracked weekly.
- NFR-2 Coverage floor 90 percent, `fail_under` in `pyproject.toml`;
  raised as the xfail tests get fixed, never lowered.
- NFR-3 Lint: ruff rules E9 and F only. Errors first; a style pass on
  old code hides them.
- NFR-4 CI actions pinned to commit SHAs, the version in a trailing
  comment; minimal permissions per workflow.
- NFR-5 Secrets never in code, logs, diagnostics or tracker templates;
  the issue forms warn against pasting them. The analysis API key lives
  only in the repository secrets.
- NFR-6 File manifest: `MANIFEST.md` carries one row per file, updated
  in the same commit as any file addition, deletion or move; the
  structural harness enforces the coverage in CI.
- NFR-7 Reporting contract on the tracker: telegraphic, reproduction
  first, no speculation, proposals pinned to commit permalinks; the AI
  analysis workflow judges reports against it, updates its comment in
  place, and never interpolates event data into a run script.
- NFR-8 Push discipline: work done outside a developer clone lands
  through the repository hosting API, byte-exact, verified by blob SHA
  after every push.
- NFR-9 Local mirror: `scripts/run-tests.sh` runs in stages what the
  CI runs, from any host, with the same pins.

## Acceptance criteria summary

CI green end to end on every run: ruff, hassfest, HACS validation,
structural harness (selftest then real run), and the pytest matrix at
coverage 90 or above. Every FR above is covered by the named test
file or, for FR-1, FR-14 and FR-15, by the CI suite as a whole.

## Out of scope

- Home Assistant core changes, and core pull requests on its behalf.
- Transports other than the Home Assistant websocket API.
- Multi-hop or mesh chains of instances.
- Managing the upstream tracker of the project this repository derives
  from.
- Automatic synchronization from that upstream; a sync is a deliberate,
  reviewed change.
- Replacing the existing issue forms: they carry the reporting contract
  as their header, their domain-specific fields stay.
