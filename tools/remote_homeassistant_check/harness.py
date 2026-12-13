#!/usr/bin/env python3
"""Structural harness for remote_homeassistant.

Checks the committed structure without Home Assistant:

  manifest  MANIFEST.md lists every file of the repository as a
            table (always runs)
  project   integration structure: required files present,
            manifest.json and hacs.json well-formed with the
            expected keys, every translation well-formed JSON,
            the coverage floor reported (skipped cleanly while
            the integration does not exist)

Home Assistant semantics (websocket relay behavior, hassfest, HACS
validation, the test suite) stay with the platform checks in CI.
A tree change without its MANIFEST.md edit fails. Usage:
  python3 tools/remote_homeassistant_check/harness.py [--root DIR] [--selftest]
"""
import argparse
import json
import re
import sys
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", ".venv", ".pytest_cache", "node_modules"}
# Test artifacts covered by .gitignore: a local pytest run leaves them,
# the manifest does not list them by design.
SKIP_FILES = {".coverage", "coverage.json"}
SKIP_SUFFIXES = (".pyc",)
MANIFEST_ROW_RE = re.compile(r"^\|\s*`([^`]+)`")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def walk_files(root: Path) -> list:
    """Every file under root, excluding build and cache directories."""
    out = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if p.name in SKIP_FILES or p.suffix in SKIP_SUFFIXES:
            continue
        out.append(p)
    return out


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def check_manifest(root: Path) -> tuple:
    """MANIFEST.md lists every file of the tree. Runs in every phase."""
    info: list = []
    problems: list = []
    mf = root / "MANIFEST.md"
    if not mf.is_file():
        info.append("manifest: no MANIFEST.md at the root")
        problems.append(
            "manifest: no MANIFEST.md at the root "
            "(one table row per file: backticked path, "
            "short description)")
        return info, problems
    listed = []
    for line in read_text(mf).splitlines():
        m = MANIFEST_ROW_RE.match(line.strip())
        if m:
            listed.append(m.group(1))
    actual = [p.relative_to(root).as_posix() for p in walk_files(root)]
    missing = [a for a in actual if a not in listed]
    ghosts = [l for l in listed if l not in actual]
    for a in missing:
        problems.append(f"manifest: {a} not listed in MANIFEST.md")
    for g in ghosts:
        problems.append(f"manifest: MANIFEST.md lists {g}, which does not exist")
    info.append(f"manifest: {len(actual) - len(missing)}/{len(actual)}"
                f" file(s) listed, {len(ghosts)} ghost entry(ies)")
    return info, problems


def check_project(root: Path) -> tuple:
    """Integration structure; skip cleanly until the integration exists."""
    info: list = []
    problems: list = []
    comp = root / "custom_components" / "remote_homeassistant"
    if not (comp / "manifest.json").is_file():
        info.append("no custom_components/remote_homeassistant/manifest.json:"
                    " project checks skipped")
        return info, problems

    required = [
        "manifest.json", "__init__.py", "const.py", "config_flow.py",
        "services.yaml", "quality_scale.yaml", "translations/en.json",
    ]
    for name in required:
        if not (comp / name).is_file():
            problems.append(f"project: {name} missing from the integration")

    try:
        data = json.loads(read_text(comp / "manifest.json"))
    except ValueError:
        problems.append("project: custom_components/remote_homeassistant/"
                        "manifest.json is not well-formed JSON")
        data = None
    if isinstance(data, dict):
        if data.get("domain") != "remote_homeassistant":
            problems.append("project: manifest.json domain is not "
                            "'remote_homeassistant'")
        if not data.get("version"):
            problems.append("project: manifest.json has no version")
        else:
            info.append(f"integration version: {data.get('version')}")

    hacs = root / "hacs.json"
    if hacs.is_file():
        try:
            data = json.loads(read_text(hacs))
        except ValueError:
            problems.append("project: hacs.json is not well-formed JSON")
            data = None
        if isinstance(data, dict):
            oldest = data.get("homeassistant")
            if not oldest:
                problems.append("project: hacs.json has no 'homeassistant' "
                                "key (the oldest supported version)")
            else:
                info.append(f"oldest Home Assistant declared: {oldest}")

    translations = comp / "translations"
    if translations.is_dir():
        count = 0
        for path in sorted(translations.glob("*.json")):
            count += 1
            try:
                json.loads(read_text(path))
            except ValueError:
                problems.append(f"project: {path.relative_to(root).as_posix()}"
                                " is not well-formed JSON")
        info.append(f"translations: {count} JSON file(s) parsed")

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        found = re.search(r"fail_under\s*=\s*(\d+)", read_text(pyproject))
        if found:
            info.append(f"coverage floor: {found.group(1)}%")

    return info, problems


def run_checks(root: Path) -> tuple:
    info, problems = check_manifest(root)
    i2, p2 = check_project(root)
    return info + i2, problems + p2


def selftest() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "src").mkdir(parents=True)
        (root / "src/a.txt").write_text("a", encoding="utf-8")
        (root / "MANIFEST.md").write_text(
            "# MANIFEST\n\n"
            "| File | Role |\n"
            "| ---- | ---- |\n"
            "| `MANIFEST.md` | manifest. |\n"
            "| `src/a.txt` | file a. |\n", encoding="utf-8")
        _, problems = run_checks(root)
        assert not problems, f"clean fixture must pass, got {problems}"

        (root / "src/b.txt").write_text("b", encoding="utf-8")
        _, problems = run_checks(root)
        assert any("b.txt not listed" in p for p in problems), problems

        (root / "src/b.txt").unlink()
        mf = root / "MANIFEST.md"
        mf.write_text(mf.read_text(encoding="utf-8")
                      + "| `gone.txt` | ghost |\n", encoding="utf-8")
        _, problems = run_checks(root)
        assert any("gone.txt" in p for p in problems), problems

        comp = root / "custom_components" / "remote_homeassistant"
        comp.mkdir(parents=True)
        (comp / "manifest.json").write_text("{ not json", encoding="utf-8")
        _, problems = run_checks(root)
        assert any("not well-formed JSON" in p for p in problems), problems

    print("harness.py: selftest OK")


def main(argv: list) -> int:
    ap = argparse.ArgumentParser(
        description="Structural checks (manifest coverage first).")
    ap.add_argument("--root", default=str(repo_root()),
                    help="repository root (default: auto-detected)")
    ap.add_argument("--selftest", action="store_true",
                    help="run the built-in asserts and exit")
    args = ap.parse_args(argv)
    if args.selftest:
        selftest()
        return 0
    info, problems = run_checks(Path(args.root).resolve())
    for line in info:
        print(f"harness: {line}")
    for p in problems:
        print(f"harness: ERROR: {p}", file=sys.stderr)
    if problems:
        print(f"harness: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print("harness: checks OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
