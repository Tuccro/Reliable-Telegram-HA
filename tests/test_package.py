"""Local checks for files read by HACS and the action editor."""

import json
from pathlib import Path

import yaml
from custom_components.reliable_telegram.const import DEFAULTS, DOMAIN

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / DOMAIN


def test_package_metadata():
    manifest = json.loads((COMPONENT / "manifest.json").read_text())
    hacs = json.loads((ROOT / "hacs.json").read_text())
    assert manifest["domain"] == DOMAIN
    assert manifest["name"] == hacs["name"]
    assert all(manifest.get(k) for k in ("version", "documentation", "issue_tracker", "codeowners"))
    assert (COMPONENT / "brand/icon.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_ui_translations():
    services = yaml.safe_load((COMPONENT / "services.yaml").read_text())
    strings = json.loads((COMPONENT / "strings.json").read_text())
    for language in ("en", "uk"):
        ui = json.loads((COMPONENT / "translations" / f"{language}.json").read_text())
        if language == "en":
            assert ui == strings
        assert ui["options"]["step"]["init"]["data"].keys() == DEFAULTS.keys()
        assert ui["entity"]["sensor"].keys() == strings["entity"]["sensor"].keys()
        assert ui["services"].keys() == services.keys()
        for op, config in services.items():
            assert ui["services"][op].get("fields", {}).keys() == config.get("fields", {}).keys()
