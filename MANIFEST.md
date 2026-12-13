# MANIFEST

One row per file, updated in the same commit as any file addition,
deletion or move (enforced by the harness).

| File | Role |
| ---- | ---- |
| `.agents/skills/remote_homeassistant/SKILL.md` | Working conventions for agents and contributors. |
| `.github/ISSUE_TEMPLATE/bug_report.yml` | Bug report form, contract header, diagnostics guidance. |
| `.github/ISSUE_TEMPLATE/config.yml` | Issue-template chooser and contact links. |
| `.github/ISSUE_TEMPLATE/feature_request.yml` | Feature request form, contract header. |
| `.github/dependabot.yml` | Dependabot configuration. |
| `.github/pull_request_template.md` | Pull request template carrying the reporting contract. |
| `.github/workflows/ai-analysis.yml` | AI analysis followup on issues and pull requests. |
| `.github/workflows/ci.yaml` | CI: ruff, hassfest, HACS, structural harness, tests matrix. |
| `.github/workflows/release.yaml` | Version check, notes from CHANGELOG.md, tag and publish. |
| `.github/workflows/weekly.yaml` | Weekly early warning on the newest Home Assistant. |
| `.gitignore` | Ignored test and cache artifacts. |
| `.vscode/settings.json` | Editor file associations. |
| `CHANGELOG.md` | Release notes, one section per version. |
| `LICENSE.md` | License text. |
| `MANIFEST.md` | This file manifest, one row per file. |
| `PLAN.md` | Phasing, one Done paragraph per delivered item. |
| `README.md` | User documentation: installation, configuration, use. |
| `TODO.md` | Steps in progress only. |
| `custom_components/remote_homeassistant/__init__.py` | Integration core: link, relay, events, service forwarding. |
| `custom_components/remote_homeassistant/brand/icon.png` | Brand icon for HACS. |
| `custom_components/remote_homeassistant/brand/icon@2x.png` | Brand icon, 2x, for HACS. |
| `custom_components/remote_homeassistant/camera.py` | Camera platform: relayed camera entities. |
| `custom_components/remote_homeassistant/config_flow.py` | Config and options flows. |
| `custom_components/remote_homeassistant/const.py` | Constants. |
| `custom_components/remote_homeassistant/diagnostics.py` | Diagnostics download, redacted. |
| `custom_components/remote_homeassistant/manifest.json` | Integration manifest: domain, version, metadata. |
| `custom_components/remote_homeassistant/proxy_services.py` | Proxy services for component-handled actions. |
| `custom_components/remote_homeassistant/quality_scale.yaml` | Quality-scale claims, tested by the suite. |
| `custom_components/remote_homeassistant/rest_api.py` | Authenticated REST calls to the remote instance. |
| `custom_components/remote_homeassistant/sensor.py` | Sensor platform: relayed states. |
| `custom_components/remote_homeassistant/services.yaml` | Service descriptions (reload). |
| `custom_components/remote_homeassistant/translations/ar.json` | Arabic strings. |
| `custom_components/remote_homeassistant/translations/de.json` | German strings. |
| `custom_components/remote_homeassistant/translations/en.json` | English strings, the basis of the others. |
| `custom_components/remote_homeassistant/translations/es.json` | Spanish strings. |
| `custom_components/remote_homeassistant/translations/fr.json` | French strings. |
| `custom_components/remote_homeassistant/translations/it.json` | Italian strings. |
| `custom_components/remote_homeassistant/translations/nl.json` | Dutch strings. |
| `custom_components/remote_homeassistant/translations/pl.json` | Polish strings. |
| `custom_components/remote_homeassistant/translations/pt-BR.json` | Brazilian Portuguese strings. |
| `custom_components/remote_homeassistant/translations/sk.json` | Slovak strings. |
| `custom_components/remote_homeassistant/views.py` | HTTP views for camera stills. |
| `docs/SPECIFICATION.md` | Single source of truth: roles, FR, NFR, scope. |
| `docs/troubleshooting.md` | User troubleshooting guide. |
| `hacs.json` | HACS metadata: name, oldest Home Assistant. |
| `icons/icon.png` | Repository icon. |
| `icons/icon.svg` | Vector repository icon. |
| `icons/icon@2x.png` | Repository icon, 2x. |
| `img/device.png` | Setup screenshot: connection details. |
| `img/options.png` | Setup screenshot: options screen. |
| `img/setup.png` | Setup screenshot: integration entry. |
| `img/step1.png` | Setup screenshot: prefix step. |
| `img/step2.png` | Setup screenshot: filters step. |
| `pyproject.toml` | pytest, coverage and ruff configuration. |
| `requirements_test.txt` | Test requirements, current Home Assistant. |
| `requirements_test_min.txt` | Test requirements, oldest Home Assistant. |
| `scripts/run-tests.sh` | Local mirror of the CI run, staged. |
| `tests/__init__.py` | Test package marker. |
| `tests/conftest.py` | Shared fixtures: Home Assistant test instance. |
| `tests/test_cameras.py` | Camera relay tests. |
| `tests/test_config_flow.py` | Config flow tests. |
| `tests/test_diagnostics.py` | Diagnostics redaction tests. |
| `tests/test_link.py` | Connection lifecycle tests. |
| `tests/test_options_flow.py` | Options flow tests. |
| `tests/test_quality_scale.py` | Quality-scale claims tests. |
| `tests/test_services.py` | Service forwarding and proxy services tests. |
| `tests/test_states.py` | State relay and filtering tests. |
| `tests/test_translations.py` | Translation completeness tests. |
| `tools/remote_homeassistant_check/harness.py` | Structural harness: manifest coverage, structure checks. |
