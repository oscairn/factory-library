#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Checks dist/ as those who take it do: Oscairn's Performance schema, and the package repository's importer.
Needs the jsonschema package; the schema and the importer come from the commits release.json pins."""
import importlib.util
import json
import urllib.request
import zipfile
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parent.parent
RELEASE = json.loads((ROOT / "release.json").read_text())
ZIP, MANIFEST = ROOT / "dist/oscairn-factory-library.zip", ROOT / "dist/oscairn-release.json"
# shortcut: the importer's schema has no place yet for a library of Sounds and Performances, so these two refusals are
# expected and any other fails; empty this list once oscairn/packages takes a `library` part in a library release.
EXPECTED = ["manifest has no `files`", "manifest has `library`, which the schema does not allow"]


def fetch(repository, commit, path):
    out = ROOT / "build/cache" / f"{repository}-{commit}" / path
    if not out.exists():
        with urllib.request.urlopen(f"https://raw.githubusercontent.com/oscairn/{repository}/{commit}/{path}", timeout=60) as answer:
            data = answer.read()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    return out


def main():
    schema = json.loads(fetch("oscairn", RELEASE["tools"]["oscairn"], "docs/performance.schema.json").read_text())
    checker = jsonschema.Draft202012Validator(schema)
    counts = {}
    with zipfile.ZipFile(ZIP) as z:
        for name in z.namelist():
            counts[Path(name).name] = counts.get(Path(name).name, 0) + 1
            if name.endswith("/performance.json"):
                for error in checker.iter_errors(json.loads(z.read(name))):
                    raise SystemExit(f"{name}: {error.json_path}: {error.message}")
    for kind, name in (("sounds", "sound.json"), ("performances", "performance.json"), ("setlists", "setlist.json")):
        recipes = len(list((ROOT / "recipes" / kind).glob("**/*.json")))
        if counts.get(name) != recipes:
            raise SystemExit(f"{ZIP.name} has {counts.get(name)} {name}, not one for each of the {recipes} recipes")
    print(f"{counts['performance.json']} Performances are valid by Oscairn's schema")

    commit = RELEASE["packages"]["commit"]
    for path in ("schemas/library-release.schema.json", "schemas/model-release.schema.json", "schemas/plugin-release.schema.json"):
        fetch("packages", commit, path)
    spec = importlib.util.spec_from_file_location("importer", fetch("packages", commit, "scripts/import-release.py"))
    importer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(importer)
    problems = importer.part_zip_problems(ZIP, "library")
    if problems:
        raise SystemExit(f"{ZIP.name}: {problems}")
    print(f"{ZIP.name}: the importer finds no problem in the zip")
    refusals = importer.validate(json.loads(MANIFEST.read_text()), json.loads(importer.LIBRARY_SCHEMA.read_bytes()))
    if refusals != EXPECTED:
        raise SystemExit(f"{MANIFEST.name}: the importer's schema says {refusals}, not the known {EXPECTED}")
    print(f"{MANIFEST.name}: NOT importable yet, only for the known reasons: {refusals}")


if __name__ == "__main__":
    main()
