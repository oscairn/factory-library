#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Checks dist/ as those who take it do: Oscairn's Performance schema, and the package repository's importer.
Needs the jsonschema package; the schema and the importer come from the commits release.json pins."""
import importlib.util
import json
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parent.parent
RELEASE = json.loads((ROOT / "release.json").read_text())
ZIP, MANIFEST = ROOT / "dist/oscairn-factory-library.zip", ROOT / "dist/oscairn-release.json"


def fetch(repository, commit, path):
    out = ROOT / "build/cache" / f"{repository}-{commit}" / path
    if not out.exists():
        url = f"https://raw.githubusercontent.com/oscairn/{repository}/{commit}/{path}"
        for attempt in range(6):
            try:
                with urllib.request.urlopen(url, timeout=60) as answer:
                    data = answer.read()
                break
            except (urllib.error.HTTPError, urllib.error.URLError) as err:
                if isinstance(err, urllib.error.HTTPError) and err.code < 500 or attempt == 5:
                    raise
                time.sleep(2 ** attempt)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
    return out


def main():
    schema = json.loads(fetch("oscairn", RELEASE["tools"]["oscairn"], "docs/performance.schema.json").read_text())
    checker = jsonschema.Draft202012Validator(schema)
    counts = {}
    models_in_zip = {}
    docs_to_check = []
    with zipfile.ZipFile(ZIP) as z:
        for name in z.namelist():
            counts[Path(name).name] = counts.get(Path(name).name, 0) + 1
            if ((name.startswith("Items/org.oscairn.piano.model/") or name.startswith("Items/org.oscairn.ep.model/")) and name.endswith("/model.json")) or (name.startswith("Items/org.oscairn.organ.voicing/") and name.endswith("/voicing.json")):
                doc = json.loads(z.read(name))
                models_in_zip[doc["info"]["id"]] = name
            if name.endswith("/sound.json"):
                docs_to_check.append((name, json.loads(z.read(name))))
            if name.endswith("/performance.json"):
                doc = json.loads(z.read(name))
                for error in checker.iter_errors(doc):
                    raise SystemExit(f"{name}: {error.json_path}: {error.message}")
                if not doc.get("controls") or not doc.get("assignments"):
                    raise SystemExit(f"{name}: missing Performance-screen controls or assignments")
                docs_to_check.append((name, doc))
    model_recipes = (
        len(list((ROOT / "recipes/models/piano").glob("*.opiano-model")))
        + len(list((ROOT / "recipes/models/ep").glob("*.oep-model")))
        + len(list((ROOT / "recipes/models/organ").glob("*.ovoicing")))
    )
    if len(models_in_zip) != model_recipes:
        raise SystemExit(f"{ZIP.name} has {len(models_in_zip)} models, not {model_recipes}")
    for name, doc in docs_to_check:
        seen = set()
        for node in doc.get("nodes", []):
            for asset in node.get("assets", []):
                kind, sep, item_id = asset.get("path", "").partition(":")
                if sep and "." in kind and item_id:
                    seen.add((kind, item_id, asset["sha256"]))
        want_items = [{"type": t, "id": i, "sha256": h} for t, i, h in sorted(seen)]
        got_items = doc.get("dependencies", {}).get("items", [])
        if got_items != want_items:
            raise SystemExit(f"{name}: dependencies.items {got_items} != node assets {want_items}")
        for dep in got_items:
            if dep["type"] in ("org.oscairn.piano.model", "org.oscairn.ep.model", "org.oscairn.organ.voicing") and dep["id"] not in models_in_zip:
                raise SystemExit(f"{name}: references missing model {dep['id']}")
    sound_recipes = len(list((ROOT / "recipes/sounds").glob("**/*.json")))
    perf_recipes = len(list((ROOT / "recipes/performances").glob("**/*.json")))
    setlist_recipes = len(list((ROOT / "recipes/setlists").glob("**/*.json")))
    expected = {"sound.json": sound_recipes, "performance.json": sound_recipes + perf_recipes, "setlist.json": setlist_recipes}
    for name, want in expected.items():
        if counts.get(name) != want:
            raise SystemExit(f"{ZIP.name} has {counts.get(name)} {name}, not {want}")
    print(f"{counts['performance.json']} Performances, {counts['sound.json']} Sounds, and {len(models_in_zip)} Models are valid by Oscairn's schema (all with controls, assignments & dependencies.items)")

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
    if refusals:
        raise SystemExit(f"{MANIFEST.name}: the importer's schema refused: {refusals}")
    print(f"{MANIFEST.name}: valid by the importer's schema")


if __name__ == "__main__":
    main()
