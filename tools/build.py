#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Builds the factory library from its recipes: python3 tools/build.py [--revision <commit>] [--no-pack]

Fetches the packages release.json pins (build/cache), makes the samples, sets each plugin as its recipe says and saves
its real CLAP state, plays every Sound and Performance and refuses a silent, broken or clipping one, then packs dist/:
the Format 4 package, its tree as a zip, oscairn-release.json and licenses.tar.gz. Needs the programs tools/get-tools.sh
builds. Standard library only."""
import argparse
import array
import base64
import ctypes
import gzip
import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import wave
import zipfile
from pathlib import Path

import clap_host as host
import sample_catalog as samples

ROOT = Path(__file__).resolve().parent.parent
RELEASE = json.loads((ROOT / "release.json").read_text())
CACHE, TREE, DIST = ROOT / "build/cache", ROOT / "build/tree", ROOT / "dist"
TOOLS = CACHE / "bin"
SAMPLE, WAVEFORM = "Items/org.oscairn.sample-types.sample", "Items/org.oscairn.sample-types.waveform"
PIANO_MODEL = "Items/org.oscairn.piano.model"
PIANO_MODEL_TYPE = "org.oscairn.piano.model"
EP_MODEL = "Items/org.oscairn.ep.model"
EP_MODEL_TYPE = "org.oscairn.ep.model"
ORGAN_VOICING = "Items/org.oscairn.organ.voicing"
ORGAN_VOICING_TYPE = "org.oscairn.organ.voicing"
MODEL_SPECS = (
    ("piano", "*.opiano-model", PIANO_MODEL, PIANO_MODEL_TYPE, "model.json"),
    ("ep", "*.oep-model", EP_MODEL, EP_MODEL_TYPE, "model.json"),
    ("organ", "*.ovoicing", ORGAN_VOICING, ORGAN_VOICING_TYPE, "voicing.json"),
)
MAKER_MODEL = re.compile(rb"org\.oscairn\.[\w.-]*(?:yamaha|roland|korg|hammond|leslie|nord|moog|fender)[\w.-]*", re.I)
CREDIT = "Oscairn Factory Library: synthesised, CC0-1.0"
QUIET, LOUD = 1e-4, 1.0
# Two-handed chords an electric piano, or a recipe with "two_handed", has to play at full velocity under the pedal with some
# headroom left: 8 and 10 keys, with one in every zone of the splits. Of about 50 chords tried, the last two together came nearest to every Sound's loudest.
EP_CATEGORIES, EP_LOUD = ("Electric Piano", "Clavinet"), 0.95
TWO_HANDED = ((36, 43, 48, 55, 60, 64, 67, 72), (36, 43, 48, 52, 55, 60, 64, 67, 72, 76),
              (41, 48, 51, 57, 62, 65, 67, 69, 74, 79), (41, 43, 44, 48, 53, 69, 72, 73, 77, 78))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def an_id(*parts):
    return sha256("\0".join(("factory-library", *parts)).encode())[:16]


def recipes(kind):
    found = {}
    for path in sorted((ROOT / "recipes" / kind).glob("**/*.json")):
        recipe = json.loads(path.read_text(encoding="utf-8"))
        if recipe["name"] in found:
            raise SystemExit(f"{path}: there is already a recipe named {recipe['name']}")
        found[recipe["name"]] = recipe
    return found


# ---- the pinned packages ----

def this_platform():
    machine = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64"}[platform.machine()]
    return {"Darwin": "macos", "Linux": "linux"}[platform.system()] + "-" + machine


def fetch(package):
    """The folder of a pinned package's build for this machine and its library files, downloaded once."""
    pin = RELEASE["packages"]["archives"][package]
    olib, folder = CACHE / f"{package}-{pin['version']}.olib", CACHE / f"{package}-{pin['version']}-{pin['sha256'][:12]}"
    if folder.is_dir():
        return folder
    if not olib.exists() or sha256(olib.read_bytes()) != pin["sha256"]:
        url = f"https://raw.githubusercontent.com/oscairn/packages/{RELEASE['packages']['commit']}/packages/{package}/{pin['version']}.olib"
        print(f"fetching {url}")
        for attempt in range(6):
            try:
                with urllib.request.urlopen(url, timeout=120) as answer:
                    data = answer.read()
                break
            except (urllib.error.HTTPError, urllib.error.URLError) as err:
                if isinstance(err, urllib.error.HTTPError) and err.code < 500 or attempt == 5:
                    raise
                time.sleep(2 ** attempt)
        if sha256(data) != pin["sha256"]:
            raise SystemExit(f"{url}: SHA-256 {sha256(data)}, not the {pin['sha256']} release.json pins")
        CACHE.mkdir(parents=True, exist_ok=True)
        olib.write_bytes(data)
    partial = folder.with_suffix(".partial")
    shutil.rmtree(partial, ignore_errors=True)
    with zipfile.ZipFile(olib) as z:
        def blob(digest):
            return z.read(f"blobs/{digest[:2]}/{digest}")
        for part in json.loads(z.read("library.json"))["parts"]:
            if part["kind"] not in ("build", "library") or part.get("platform", "") not in ("", this_platform()):
                continue
            listing = json.loads(blob(part["listing"]["sha256"]))
            for f in listing["files"]:
                if "pack" in f:
                    with zipfile.ZipFile(io.BytesIO(blob(listing["packs"][f["pack"]]["sha256"]))) as pack:
                        data = pack.read(f["path"])
                elif "chunks" in f:
                    data = b"".join(blob(h if isinstance(h, str) else h["sha256"]) for h in f["chunks"])
                else:
                    data = blob(f["sha256"])
                out = (partial / part["kind"] / f["path"]).resolve()
                if not out.is_relative_to(partial.resolve()):
                    raise SystemExit(f"{olib}: {f['path']} leaves its folder")
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(data)
    partial.rename(folder)
    return folder


def plugin_file(plugin):
    """(the .clap holding the plugin, the package's short name)"""
    package = "org.oscairn.effects" if plugin.startswith("org.oscairn.effects.") or plugin in ("org.oscairn.delay", "org.oscairn.rotary") else plugin
    if package not in RELEASE["packages"]["archives"]:
        raise SystemExit(f"{plugin} is in none of the pinned packages")
    builds = list((fetch(package) / "build").glob("*.clap"))
    if len(builds) != 1:
        raise SystemExit(f"{package} has {len(builds)} builds for {this_platform()}")
    return builds[0], package.rsplit(".", 1)[1]


# ---- the samples ----

def crc32c(data):
    c = 0xFFFFFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
    return c ^ 0xFFFFFFFF


def samplepack(*args):
    return subprocess.run([TOOLS / "samplepack", *args], capture_output=True, text=True, check=True).stdout


def make_waveform(zones, work):
    """Writes the zones' samples and the waveform naming them into the tree; the waveform's id."""
    banks, order = [], []
    for zone in zones:
        wav, osp = work / "zone.wav", work / "zone.osp"
        osp.unlink(missing_ok=True)
        with wave.open(str(wav), "wb") as w:
            w.setparams((2 if zone["right"] is not None else 1, 2, samples.RATE, 0, "NONE", ""))
            w.writeframes(samples.pcm16_interleaved(zone))
        credit = zone.get("credit", CREDIT)
        sample = samplepack("pack", "-o", osp, "--credit", credit, wav).split()[0]
        dst = TREE / SAMPLE / f"{sample}.osp"
        if not dst.exists():
            shutil.copyfile(osp, dst)
        loop = bool(zone.get("loop"))
        loop_start = zone.get("loop_start", 0) if loop else 0
        loop_end = (zone.get("loop_end") or len(zone["left"])) if loop else 0
        # keys, velocities, root, transpose, loop, 0; then after the sample: 0, tune, level, pan, 0, start, end, loop start and end
        bank = (
            (zone["low"], zone["high"], zone.get("vel_lo", 1), zone.get("vel_hi", 127), zone["root"], zone.get("transpose", 0), int(loop), 0),
            (0, 0, 0, 0, 0, 0, 0, loop_start, loop_end),
        )
        banks.append((bank, bytes.fromhex(sample)))
    banks.sort(key=lambda b: struct.pack("<5BbBB", *b[0][0]) + b[1])
    for _, sample in banks:
        if sample not in order:
            order.append(sample)
    body = struct.pack("<HH", len(order), len(banks)) + b"".join(order)
    for (head, tail), sample in banks:
        body += struct.pack("<5BbBBHHiihHIIII", *head, order.index(sample), *tail)
    waveform = sha256(b"oscairn-waveform-1\0" + body)
    owf = TREE / WAVEFORM / f"{waveform}.owf"
    owf.write_bytes(b"OPWF" + struct.pack("<HHII", 1, 0, 16 + len(body), crc32c(body)) + body)
    samplepack("waveform", "check", owf)
    if f"id {waveform}\n" not in samplepack("waveform", "show", owf):
        raise SystemExit(f"samplepack reads another id from the waveform {waveform}")
    return waveform


_SAMPLER_CACHE = {}


def sampler_parts(instrument, work):
    """(waveform lines, element lines) of one of samples.INSTRUMENTS, made once."""
    if instrument not in _SAMPLER_CACHE:
        zones = samples.INSTRUMENTS[instrument]()
        lines, elements = [], []
        if samples.is_drum_instrument(instrument):  # a waveform (with any velocity layers) and an element per MIDI key
            lines.append("part drum_kit=1")
            by_key = {}
            for zone in zones:
                by_key.setdefault(zone["low"], []).append(zone)
            for i, (key, key_zones) in enumerate(by_key.items(), 1):
                wf = make_waveform([{**z, "low": 0, "high": 127} for z in key_zones], work)
                lines.append(f"waveform {wf}")
                group = next((z.get("group", 0) for z in key_zones if z.get("group")), 0)
                cut = f" alternate_group={group}" if group else ""
                elements.append(f"element waveform={i} key_lo={key} key_hi={key}{cut}")
        else:
            lines.append(f"waveform {make_waveform(zones, work)}")
            elements.append("element waveform=1")
        _SAMPLER_CACHE[instrument] = (lines, elements)
    return _SAMPLER_CACHE[instrument]


def sampler_sound(recipe, work):
    """The Sampler's text form of a recipe's sound: its instrument's elements, or one element for each of its layers."""
    def values(patch):
        return "".join(f" {k}={v}" for k, v in patch.items())
    patch = recipe.get("patch", {})
    if "layers" in recipe:
        names = [layer.get("instrument", recipe["instrument"]) for layer in recipe["layers"]]
        drums = [n for n in names if samples.is_drum_instrument(n)]
        if drums:
            raise SystemExit(f"{recipe['name']}: {drums} cannot be a layer: a drum kit has an element per key")
        order = list(dict.fromkeys(names))
        lines = [sampler_parts(n, work)[0][0] for n in order]
        elements = [f"element waveform={order.index(n) + 1}" + values({**patch, **layer.get("patch", {})}) for n, layer in zip(names, recipe["layers"])]
    else:
        lines, elements = sampler_parts(recipe["instrument"], work)
        elements = [e + values(patch) for e in elements]
    return "\n".join(["oscairn-sampler-sound/1", *lines, *elements]) + "\n"


# The host's oscairn.assets/draft-5: where the Sampler finds samples/waveforms and Piano finds .opiano-model items.
AssetRef = host.struct("AssetRef", ("library", ctypes.c_char * 64), ("path", ctypes.c_char * 1024), ("sha256", ctypes.c_char * 65))
Location = host.struct("Location", ("offset", ctypes.c_uint64), ("length", ctypes.c_uint64), ("preload", ctypes.c_uint64))
ItemStruct = host.struct(
    "ItemStruct",
    ("type_", ctypes.c_char * 129),
    ("id", ctypes.c_char * 65),
    ("name", ctypes.c_char * 257),
    ("sha256", ctypes.c_char * 65),
    ("library", ctypes.c_char * 65),
    ("path", ctypes.c_char * 1024),
    ("version", host.U32),
)
_P, _U, _B = host.P, host.U32, host.BOOL
ItemChoice = host.struct(
    "ItemChoice",
    ("set_item", host.fn(_B, _P, host.STR, host.STR, _P, _P, _U)),
    ("get_item", host.fn(_B, _P, host.STR, _P, _P)),
)
Assets = host.struct("Assets", ("resolve", host.fn(_B, _P, _P, _P, _U, _P, _U)), ("library_root", host.fn(_B, _P, host.STR, host.STR, _P, _U)),
                     ("create", host.fn(_B, _P, host.STR, _P, _P, _U)), ("resolve_sample", host.fn(_B, _P, _P, _P, _U, _P, _P, _U)),
                     ("item_count", host.fn(_U, _P, host.STR, _U)), ("item_get", host.fn(_B, _P, _U, _P)))

_MODELS = {}


def info_span(text, file_path):
    """Exact port of oscairn's info.rs info_span: locates the {...} of ,\"info\":{ outside strings."""
    key = b'"info"'
    ws = b" \t\r\n"
    n = len(text)
    pos = 0
    start = None
    while True:
        idx = text.find(key, pos)
        if idx < 0:
            break
        pos = idx + 1
        j = idx - 1
        while j >= 0 and text[j] in ws:
            j -= 1
        if j < 0 or text[j] != ord(","):
            continue
        k = idx + len(key)
        while k < n and text[k] in ws:
            k += 1
        if k >= n or text[k] != ord(":"):
            continue
        k += 1
        while k < n and text[k] in ws:
            k += 1
        if k < n and text[k] == ord("{"):
            start = k
            break
    if start is None:
        raise SystemExit(f"no info block in {file_path}")
    depth = 0
    quoted = False
    escaped = False
    for at in range(start, n):
        ch = text[at]
        if quoted:
            if escaped:
                escaped = False
            elif ch == ord("\\"):
                escaped = True
            elif ch == ord('"'):
                quoted = False
            continue
        if ch == ord('"'):
            quoted = True
        elif ch == ord("{"):
            depth += 1
        elif ch == ord("}"):
            depth -= 1
            if depth == 0:
                return start, at + 1
    raise SystemExit(f"an unfinished info block in {file_path}")


def managed_item_sha256(doc_path):
    """Exact port of oscairn's info.rs managed_content_hash_file (RFC 0052)."""
    text = doc_path.read_bytes()
    start, end = info_span(text, doc_path)
    summary = bytearray(text[:start] + text[end:] + b"\n")
    parent = doc_path.parent
    files = sorted(p for p in parent.rglob("*") if p.is_file() and p != doc_path)
    for f in files:
        rel = f.relative_to(parent).as_posix()
        summary.extend(f"{rel} {sha256(f.read_bytes())}\n".encode())
    return sha256(bytes(summary))


def load_models():
    """Copies recipes/models/<kind>/* into TREE/Items/<type>/ and indexes them."""
    _MODELS.clear()
    for subdir, pattern, tree_sub, model_type, doc_name in MODEL_SPECS:
        src_dir = ROOT / "recipes/models" / subdir
        if not src_dir.is_dir():
            continue
        dst_dir = TREE / tree_sub
        dst_dir.mkdir(parents=True, exist_ok=True)
        for folder in sorted(src_dir.glob(pattern)):
            if not folder.is_dir():
                continue
            dst = dst_dir / folder.name
            shutil.copytree(folder, dst)
            doc_path = dst / doc_name
            doc = json.loads(doc_path.read_text(encoding="utf-8"))
            if doc.get("format") != model_type:
                raise SystemExit(f"{doc_path}: format is {doc.get('format')!r}, not {model_type!r}")
            info = doc.get("info", {})
            mid = info.get("id", "")
            if not mid or mid in _MODELS:
                raise SystemExit(f"{doc_path}: missing or duplicate model id {mid!r}")
            if MAKER_MODEL.search(mid.encode()):
                raise SystemExit(f"{doc_path}: model id {mid!r} contains a maker name")
            _MODELS[mid] = {
                "type": model_type,
                "id": mid,
                "name": info.get("name", mid),
                "version": int(doc.get("version", 1)),
                "path": str(doc_path.resolve()),
                "sha256": managed_item_sha256(doc_path),
            }


def fill_item_struct(m):
    item = ItemStruct()
    item.type_ = m["type"].encode()
    item.id = m["id"].encode()
    item.name = m["name"].encode()
    item.sha256 = m["sha256"].encode()
    item.library = b""
    item.path = os.fsencode(m["path"])
    item.version = m["version"]
    return item


def tree_assets():
    listed = []

    def find(ref, path, room):
        kind, _, name = AssetRef.from_address(ref).path.decode().partition(":")
        at = TREE / (SAMPLE if kind == "sample" else WAVEFORM) / (name + (".osp" if kind == "sample" else ".owf"))
        if not re.fullmatch("[0-9a-f]{64}", name) or not at.is_file() or len(os.fsencode(at)) >= room:
            return None
        ctypes.memmove(path, os.fsencode(at) + b"\0", len(os.fsencode(at)) + 1)
        return at

    def resolve_sample(_, ref, path, room, location, _message, _size):
        at = find(ref, path, room)
        if not at:
            return False
        head = at.read_bytes()[4096:4096 + 64]  # the pack's one record: magic, versions, length, checked, CRC, head, window
        length, head_size, window = struct.unpack_from("<8xQ8xII", head)
        where = Location.from_address(location)
        where.offset, where.length, where.preload = 4096, length, head_size + window
        return True

    def item_count(_, type_ptr, max_version):
        nonlocal listed
        wanted = type_ptr.decode() if type_ptr else ""
        listed = [m for m in _MODELS.values() if m["type"] == wanted and m["version"] <= max_version]
        return len(listed)

    def item_get(_, index, out_ptr):
        if index >= len(listed) or not out_ptr:
            return False
        item = fill_item_struct(listed[index])
        ctypes.memmove(out_ptr, ctypes.byref(item), ctypes.sizeof(ItemStruct))
        return True

    kinds = dict(Assets._fields_)
    return Assets(kinds["resolve"](lambda _, ref, path, room, *__: bool(find(ref, path, room))),
                  kinds["library_root"](lambda *_: False), kinds["create"](lambda *_: False), kinds["resolve_sample"](resolve_sample),
                  kinds["item_count"](item_count), kinds["item_get"](item_get))


# ---- plugins, set as the recipes say ----

def open_plugin(plugin):
    path, _ = plugin_file(plugin)
    return host.Instance(path, plugin, {"oscairn.assets/draft-5": tree_assets()})


def find_param(params, key, plugin):
    """The id a recipe means: "Module/Name", "Name" where only one module has it, or "id Name" where a name is no help."""
    names = {i: (p.module.decode(), p.name.decode()) for i, p in params.items()}
    hits = [i for i, (module, name) in names.items() if key in (name, f"{module}/{name}", f"{i} {name}")]
    if len(hits) != 1:
        raise SystemExit(f"{plugin}: {len(hits)} parameters are called {key!r}")
    return hits[0]


def set_params(p, wanted):
    params, values = p.params(), {}
    for key, value in wanted.items():
        i = find_param(params, key, p.id)
        info = params[i]
        if isinstance(value, str):  # a choice, by its label
            labels = {p.text(i, v): v for v in range(int(info.min), int(info.max) + 1)} if info.flags & 1 else {}
            if value not in labels:
                raise SystemExit(f"{p.id}: {key} has no choice {value!r}, only {sorted(labels)}")
            value = labels[value]
        if not info.min <= value <= info.max:
            raise SystemExit(f"{p.id}: {key} = {value} is outside {info.min}..{info.max}")
        values[i] = value
    if "Type" in wanted:  # an effect's Type first: it brings the type's own values
        first = find_param(params, "Type", p.id)
        p.set({first: values.pop(first)})
    p.set(values)
    for i, value in values.items():
        if abs(p.value(i) - value) > 1e-4 * max(1, abs(value)):
            raise SystemExit(f"{p.id}: {params[i].name.decode()} is {p.value(i)} after being set to {value}")


def make_state(recipe, phrase=None, sound_text=None):
    """(state, node facts) of a plugin with the recipe's values, read back into a new instance and saved again."""
    plugin = recipe["plugin"]
    node_assets = []
    with open_plugin(plugin) as p:
        if plugin == "org.oscairn.piano" and recipe.get("model") and recipe["model"] != "Oscairn":
            model_id = recipe["model"]
            if model_id not in _MODELS:
                raise SystemExit(f"{recipe['name']}: unknown piano model {model_id!r}")
            m = _MODELS[model_id]
            ext = p.ext("oscairn.item-choice/draft-1", ItemChoice)
            if not ext or not ext.set_item:
                raise SystemExit(f"{plugin}: does not expose oscairn.item-choice/draft-1")
            item = fill_item_struct(m)
            err = ctypes.create_string_buffer(256)
            if not ext.set_item(p.p, b"model", m["type"].encode(), ctypes.byref(item), err, 256):
                raise SystemExit(f"{plugin}: set_item({model_id}) failed: {err.value.decode()}")
            node_assets.append({"library": "", "path": f"{m['type']}:{m['id']}", "sha256": m["sha256"], "optional": True})
        if plugin == "org.oscairn.organ" and recipe.get("model") and recipe["model"] != "Oscairn":
            model_id = recipe["model"]
            if model_id not in _MODELS:
                raise SystemExit(f"{recipe['name']}: unknown organ voicing {model_id!r}")
            m = _MODELS[model_id]
            ext = p.ext("oscairn.item-choice/draft-1", ItemChoice)
            if not ext or not ext.set_item:
                raise SystemExit(f"{plugin}: does not expose oscairn.item-choice/draft-1")
            item = fill_item_struct(m)
            err = ctypes.create_string_buffer(256)
            if not ext.set_item(p.p, b"voicing", m["type"].encode(), ctypes.byref(item), err, 256):
                raise SystemExit(f"{plugin}: set_item({model_id}) failed: {err.value.decode()}")
            p.load(p.save())
            node_assets.append({"library": "", "path": f"{m['type']}:{m['id']}", "sha256": m["sha256"], "optional": True})
        if sound_text:
            text = p.save(plain=True).decode()
            if not text.endswith(' "" "" -\n'):
                raise SystemExit(f"{plugin}: its empty state has another form")
            p.load((text[:-2] + base64.b64encode(sound_text.encode()).decode() + "\n").encode(), plain=True)
        elif recipe.get("patch"):  # Oscairn VA: values its parameters do not reach, by their names in its patch text
            text = p.save(plain=True).decode()
            patch = "vcore-patch/1 " + " ".join(f"{k}={v}" for k, v in recipe["patch"].items())
            p.load(re.sub('"vcore-patch/1[^"]*"', f'"{patch}"', text).encode(), plain=True)
            for key, value in recipe["patch"].items():
                if f"{key}={value}" not in p.save().decode():
                    raise SystemExit(f"{plugin}: the patch value {key}={value} is not in the state it saves")
        if phrase:
            body = (ROOT / "recipes/phrases" / f"{phrase}.ophr").read_bytes()
            p.load(p.save() + f"slot 0 {len(body)}\n".encode() + body + b"\n")
        set_params(p, recipe.get("params", {}))
        if plugin == "org.oscairn.ep" and recipe.get("model") and recipe["model"] != "Oscairn":
            model_id = recipe["model"]
            if model_id not in _MODELS:
                raise SystemExit(f"{recipe['name']}: unknown ep model {model_id!r}")
            m = _MODELS[model_id]
            ext = p.ext("oscairn.item-choice/draft-1", ItemChoice)
            if not ext or not ext.set_item:
                raise SystemExit(f"{plugin}: does not expose oscairn.item-choice/draft-1")
            item = fill_item_struct(m)
            err = ctypes.create_string_buffer(256)
            if not ext.set_item(p.p, b"model", m["type"].encode(), ctypes.byref(item), err, 256):
                raise SystemExit(f"{plugin}: set_item({model_id}) failed: {err.value.decode()}")
            node_assets.append({"library": "", "path": f"{m['type']}:{m['id']}", "sha256": m["sha256"], "optional": True})
        state = p.save()
        inputs, outputs = p.ports(True), p.ports(False)
        param_meta = {}
        for i, info in p.params().items():
            param_meta[i] = {
                "id": i,
                "module": info.module.decode(),
                "name": info.name.decode(),
                "min": float(info.min),
                "max": float(info.max),
                "value": float(p.value(i)),
                "stepped": bool(info.flags & 1),
            }
        facts = {"version": p.version, "inputs": inputs, "outputs": outputs, "instrument": bool(outputs) and not inputs,
                 "contexts": p.contexts() is not None, "params": param_meta, "assets": node_assets}
    maker = MAKER_MODEL.search(state)
    if maker:
        raise SystemExit(f"{plugin}: its model is {maker[0].decode()}: choose a type whose built-in model is Oscairn's own")
    with open_plugin(plugin) as p:
        p.load(state)
        if p.save() != state:
            raise SystemExit(f"{plugin}: its state changes when loaded and saved again")
    return state, facts


class Node:
    def __init__(self, recipe, name, role=None, **extra):
        self.recipe, self.plugin, self.name, self.role = recipe, recipe["plugin"], name, role
        self.state, self.facts = make_state(recipe, **extra)

    def param_info(self, key):
        """(param_id, normalized_value, meta) for a parameter key matching Name, Module/Name, or 'id Name'."""
        params = self.facts["params"]
        hits = [i for i, m in params.items() if key in (m["name"], f"{m['module']}/{m['name']}", f"{i} {m['name']}")]
        if len(hits) != 1:
            raise SystemExit(f"{self.plugin}: {len(hits)} parameters match control key {key!r}")
        m = params[hits[0]]
        span = m["max"] - m["min"]
        norm = max(0.0, min(1.0, (m["value"] - m["min"]) / span)) if span > 0 else 0.0
        return hits[0], round(norm, 6), m

    def has_param(self, key):
        params = self.facts["params"]
        return sum(1 for i, m in params.items() if key in (m["name"], f"{m['module']}/{m['name']}", f"{i} {m['name']}")) == 1

    def document(self, key):
        node = {"key": key, "name": self.name,
                "plugin": {"format": "clap", "id": self.plugin, "version": self.facts["version"], "pathHint": plugin_file(self.plugin)[1] + ".clap"},
                "engine": key, "inputs": self.facts["inputs"], "outputs": self.facts["outputs"],
                "noteInputs": 0 if self.facts["inputs"] else 1, "noteOutputs": 0 if self.facts["outputs"] else 1,
                "assets": list(self.facts.get("assets", [])), "enabled": True, "sound": None}
        return {**node, "role": self.role} if self.role else node

    def files(self, key):
        """An instrument without sound contexts is a pool of prepared instances with one in it."""
        pool = self.facts["instrument"] and not self.facts["contexts"]
        at = f"{key}/0/" if pool else f"{key}/"
        files = {f"{at}snapshot": b"state 1\n", f"{at}state/plugin.id": self.plugin.encode(), f"{at}state/state.clap": self.state}
        if pool:
            files[f"{key}/snapshot"] = f'pool 1\n1 "{self.name}"\n'.encode() + b"0\n" * 7 + b"0 " * 16 + b"\n"
        return files

    def play(self, frames, notes=(), audio=None, tempo=120.0, pedal=False):
        with open_plugin(self.plugin) as p:
            p.load(self.state)
            return p.render(frames, notes, audio, tempo, pedal)


def write_item(folder, suffix, document, info, files):
    """Writes an item's folder with its info block: its hash covers the document without that block, then every file."""
    text = compact({**document, "info": None}).replace(',"info":null', ',"info":', 1) + "\n\n"
    text += "".join(f"{path} {sha256(data)}\n" for path, data in sorted(files.items()))
    info["hash"] = sha256(text.encode())
    info["revision"] = sha256(f"{info['id']}\0{info['hash']}".encode())[:16]
    at = TREE / folder / (re.sub("[^A-Za-z0-9 _-]", "_", info["name"]) + f" {info['id']}{suffix}")  # as the library names one
    for path, data in files.items():
        (at / "nodes" / path).parent.mkdir(parents=True, exist_ok=True)
        (at / "nodes" / path).write_bytes(data)
    at.mkdir(parents=True, exist_ok=True)
    name = {".osound": "sound.json", ".oscairn": "performance.json", ".osetlist": "setlist.json"}[suffix]
    (at / name).write_text(compact({**document, "info": info}) + "\n", encoding="utf-8")


def new_info(kind, recipe, tags):
    return {"id": an_id(kind, recipe["name"]), "name": recipe["name"], "description": recipe["description"], "tags": tags,
            "color": "", "revision": "", "parent": "", "hash": "", "origin": None}


# ---- hearing it ----

def chord(keys, seconds, velocity=0.8, held=0.6):
    return [e for k in keys for e in ((0, True, k, velocity), (int(seconds * held * host.RATE), False, k, 0.0))]


def pedal_chords(keys, seconds, strikes=4, velocity=1.0):
    """The chord struck again and again, each time let go before the next: the pedal has to hold it."""
    every = int(seconds / (strikes + 1) * host.RATE)
    return [e for i in range(strikes) for k in keys for e in ((i * every, True, k, velocity), (i * every + every // 2, False, k, 0.0))]


def judge(name, audio, loud=LOUD):
    """Prints how loud it is and what is wrong with it, if anything; false then."""
    rms, peak, finite = host.measure(audio)
    wrong = "NOT FINITE" if not finite else "SILENT" if rms <= QUIET else "CLIPS" if peak > loud else ""
    print(f"  {name:32} rms {rms:.4f}  peak {peak:.3f}  {wrong}".rstrip())
    return not wrong


# ---- controls, mod wheel and pitch bend ----

def param_target(node_key, node, param_key, relative=False, start=0.0, end=1.0, curve="linear"):
    param_id, norm, _ = node.param_info(param_key)
    return {"kind": "parameter", "node": node_key, "param": param_id, "start": float(start), "end": float(end),
            "curve": curve, "relative": bool(relative), "base": norm, "offIn": []}, norm


def find_effect(nodes, *plugins):
    for idx in range(1, len(nodes)):
        if nodes[idx].plugin in plugins:
            return idx, nodes[idx]
    return None, None


def reverb_params(node):
    kind = node.recipe.get("params", {}).get("Type", "Hall")
    if kind == "Room":
        return "Reverb 1/Size", "Reverb 1/Mix"
    return "Reverb 2/Room Size", "Reverb 2/Mix"


def mod_effect_control(nodes):
    for idx in range(1, len(nodes)):
        n = nodes[idx]
        if n.plugin == "org.oscairn.delay":
            return ("Delay", idx, "Wet")
        if n.plugin == "org.oscairn.effects.delay":
            return ("Delay", idx, "Analog Delay/Mix")
        if n.plugin == "org.oscairn.effects.chorus":
            t = n.recipe.get("params", {}).get("Type", "")
            if t == "Synth Chorus":
                return ("Chorus", idx, "Synth Chorus/Balance")
            if t == "Dimension":
                return ("Chorus", idx, "Dimension/Effect Level")
            if t == "Phaser":
                return ("Phaser", idx, "2306 Depth")
            if t == "Ensemble Tremolo" and n.recipe["params"].get("Ensemble Tremolo/Tremolo", "Off") == "Off":
                return ("Ensemble", idx, "Ensemble Tremolo/Ensemble Mix")
            if t == "Ensemble Tremolo":
                return ("Tremolo", idx, "Ensemble Tremolo/Tremolo Depth")
        if n.plugin == "org.oscairn.effects.eq":
            t = n.recipe.get("params", {}).get("Type", "")
            if t == "Touch Wah":
                return ("Wah Sens", idx, "Touch Wah/Sensitivity")
            if t == "Auto Wah":
                return ("Wah Speed", idx, "Auto Wah/Speed")
    return None


def plays_two_handed(recipe):
    """Whether a Sound or Performance has to stay under EP_LOUD with TWO_HANDED: the electric pianos, and a recipe that says so."""
    return recipe["category"] in EP_CATEGORIES or recipe.get("two_handed", False)


def node_with(nodes, param_key, name):
    """The place in a Sound's chain of the one plugin with that parameter."""
    hits = [i for i, node in enumerate(nodes) if node.has_param(param_key)]
    if len(hits) != 1:
        raise SystemExit(f"{name}: {len(hits)} of its plugins have a parameter called {param_key!r}")
    return hits[0]


def is_drum_recipe(recipe):
    return recipe.get("category") in ("Drums", "Percussion") or (
        "instrument" in recipe and samples.is_drum_instrument(recipe["instrument"])
    )


def sound_receive(recipe):
    if "receive" in recipe:
        return dict(recipe["receive"])
    if recipe["plugin"] == "org.oscairn.classical-organ":
        return {"pitchBend": "none"}
    if is_drum_recipe(recipe):
        return {"pitchBend": "none"}
    return {}


def sound_brightness_target(sound, node_keys):
    """Primary tone/brightness target for multi-part Performance Brightness macro, or None (e.g. drums)."""
    inst = sound.nodes[0]
    p = inst.plugin
    if is_drum_recipe(sound.recipe):
        return None
    if p == "org.oscairn.piano":
        return param_target(node_keys[0], inst, "Tone/Tone", relative=True, start=0.25, end=0.75)[0]
    if p == "org.oscairn.ep":
        return param_target(node_keys[0], inst, "Preamp/Treble", relative=True, start=0.25, end=0.75)[0]
    if p == "org.oscairn.organ":
        return param_target(node_keys[0], inst, "Key Click", relative=True, start=0.25, end=0.75)[0]
    if p == "org.oscairn.classical-organ":
        return param_target(node_keys[0], inst, "Expression/Swell", relative=True, start=0.25, end=0.75)[0]
    if p == "org.oscairn.va":
        return param_target(node_keys[0], inst, "Cutoff", relative=True, start=0.20, end=0.80)[0]
    if p == "org.oscairn.fm":
        return param_target(node_keys[0], inst, "Common/macro_depth", relative=True, start=0.25, end=0.75)[0]
    if p == "org.oscairn.sampler":
        return param_target(node_keys[0], inst, "Part Cutoff", relative=True, start=0.20, end=0.80)[0]
    if p == "org.oscairn.matriarch":
        return param_target(node_keys[0], inst, "Filter/Cutoff", relative=True, start=0.20, end=0.80)[0]
    if p == "org.oscairn.la":
        struct_val = sound.recipe.get("params", {}).get("Upper Structure", "1: S+S")
        cutoff_key = "Upper P2/TVF/Upper P2 TVF Cutoff" if struct_val in ("3: P+S", "4: P+S Ring") else "Upper P1/TVF/Upper P1 TVF Cutoff"
        return param_target(node_keys[0], inst, cutoff_key, relative=True, start=0.20, end=0.80)[0]
    return None


def build_sound_controls(sound, node_keys, start_id=1, knob_part=1, wheel_part=1, include_part_on_assign=True):
    """Returns (controls, assignments, next_id) for a Sound's 4-6 knobs and Mod Wheel (wheel:2)."""
    nodes = sound.nodes
    inst = nodes[0]
    p = inst.plugin
    cat = sound.recipe.get("category", "")
    rev_idx, rev_node = find_effect(nodes, "org.oscairn.effects.reverb")
    rot_idx, rot_node = find_effect(nodes, "org.oscairn.rotary")
    amp_idx, amp_node = find_effect(nodes, "org.oscairn.effects.amp-chain")
    mod_fx = mod_effect_control(nodes)

    knob_specs = []
    wheel_spec = None  # (name, passes, [(node_idx, param_key, start, end), ...])

    if p == "org.oscairn.piano":
        knob_specs = [
            ("Tone", 0, "Tone/Tone"),
            ("Hammer", 0, "Hammer/Hammer Hardness"),
            ("Resonance", 0, "Strings/String Resonance"),
            ("Lid", 0, "Soundboard/Lid"),
            ("Width", 0, "Soundboard/Stereo Width"),
        ]
        if rev_node:
            knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
        wheel_spec = ("Mod Wheel", True, [(0, "Tone/Tone", 0.5, 0.65)])

    elif p == "org.oscairn.ep":
        ep_type = sound.recipe.get("params", {}).get("Type", "Tine")
        if ep_type == "Clavinet":
            knob_specs = [
                ("Hardness", 0, "Tone/Hardness"),
                ("Damper", 0, "Damper/Damper"),
                ("Drive", 0, "Preamp/Drive"),
            ]
            if mod_fx:
                knob_specs.append(mod_fx)
            if amp_node:
                amp_t = amp_node.recipe.get("params", {}).get("Type", "")
                if amp_t == "Clean Combo":
                    knob_specs.append(("Amp Drive", amp_idx, "Clean Combo/Volume"))
                elif amp_t == "Two-Channel Combo":
                    knob_specs.append(("Amp Drive", amp_idx, "Two-Channel Combo/Normal"))
            if rev_node:
                knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
            if mod_fx:
                wheel_spec = ("Mod Wheel", False, [(mod_fx[1], mod_fx[2], 0.5, 1.0)])
            else:
                wheel_spec = ("Mod Wheel", True, [(0, "Preamp/Treble", 0.5, 0.8)])
        else:
            knob_specs = [
                ("Tremolo", 0, "Tremolo/Tremolo Depth"),
                ("Trem Rate", 0, "Tremolo/Tremolo Rate"),
                ("Drive", 0, "Preamp/Drive"),
                ("Bell" if ep_type == "Tine" else "Hardness", 0, "Tone/Bell" if ep_type == "Tine" else "Tone/Hardness"),
            ]
            if mod_fx:
                knob_specs.append(mod_fx)
            if rev_node:
                knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
            wheel_spec = ("Mod Wheel", False, [(0, "Tremolo/Tremolo Depth", 0.5, 1.0)])

    elif p == "org.oscairn.organ":
        if rot_node:
            knob_specs.append(("Rotary Speed", rot_idx, "Speed/Speed"))
            knob_specs.append(("Drive", rot_idx, "Drive/Drive"))
        knob_specs.append(("Key Click", 0, "Key Click"))
        knob_specs.append(("Percussion", 0, "Percussion"))
        if rev_node:
            knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
        if rot_node:
            _, rot_norm, _ = rot_node.param_info("Speed/Speed")
            end = -0.5 if rot_norm >= 0.5 else 1.5
            wheel_spec = ("Mod Wheel", False, [(rot_idx, "Speed/Speed", 0.5, end)])

    elif p == "org.oscairn.classical-organ":
        knob_specs = [
            ("Swell", 0, "Expression/Swell"),
            ("Chiff", 0, "Wind/Chiff"),
        ]
        if rev_node:
            size_p, mix_p = reverb_params(rev_node)
            knob_specs.append(("Room Size", rev_idx, size_p))
            knob_specs.append(("Reverb", rev_idx, mix_p))
        knob_specs.append(("Tremulant", 0, "Tremulants/Swell Tremulant"))
        knob_specs.append(("Bass Coupler", 0, "Main/Bass Coupler"))
        _, sw_norm, _ = inst.param_info("Expression/Swell")
        sw_end = 0.0 if sw_norm >= 0.9 else 1.0
        wheel_spec = ("Mod Wheel", False, [(0, "Expression/Swell", 0.5, sw_end)])

    elif p == "org.oscairn.va":
        knob_specs = [
            ("Cutoff", 0, "Cutoff"),
            ("Resonance", 0, "Resonance"),
            ("Attack", 0, "Amp EG Attack"),
            ("Release", 0, "Amp EG Release"),
        ]
        if mod_fx:
            knob_specs.append(mod_fx)
        else:
            knob_specs.append(("Filter Env", 0, "Filter EG Depth"))
        if rev_node:
            knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
        else:
            knob_specs.append(("Drive", 0, "Filter 1 Saturator Drive"))
        if cat in ("Bass", "Synth"):
            wheel_spec = ("Mod Wheel", True, [(0, "Cutoff", 0.5, 0.80)])
        else:
            wheel_spec = ("Mod Wheel", True, [
                (0, "Osc 1 Pitch LFO Depth", 0.5, 0.62),
                (0, "Osc 2 Pitch LFO Depth", 0.5, 0.62),
                (0, "Osc 3 Pitch LFO Depth", 0.5, 0.62),
            ])

    elif p == "org.oscairn.fm":
        knob_specs = [
            ("Brightness", 0, "Common/macro_depth"),
            ("Feedback", 0, "Common/feedback"),
            ("Attack", 0, "Common/macro_attack"),
            ("Release", 0, "Common/macro_release"),
        ]
        if mod_fx:
            knob_specs.append(mod_fx)
        else:
            knob_specs.append(("Texture", 0, "Common/macro_texture"))
        if rev_node:
            knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
        if cat in ("Bass", "Pluck"):
            wheel_spec = ("Mod Wheel", True, [(0, "Common/macro_depth", 0.5, 0.75)])
        elif mod_fx and mod_fx[0] == "Tremolo":
            wheel_spec = ("Mod Wheel", False, [(mod_fx[1], mod_fx[2], 0.5, 1.0)])
        else:
            wheel_spec = ("Mod Wheel", True, [(0, "Common/lfo_pitch_depth", 0.5, 0.85)])

    elif p == "org.oscairn.sampler":
        if is_drum_recipe(sound.recipe):
            knob_specs = [
                ("Tone", 0, "Part Cutoff"),
                ("Decay", 0, "Part AEG Decay"),
                ("Release", 0, "Part AEG Release"),
            ]
            if rev_node:
                knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
            wheel_spec = None  # intentionally unmapped on drums
        else:
            knob_specs = [
                ("Cutoff", 0, "Part Cutoff"),
                ("Attack", 0, "Part AEG Attack"),
                ("Release", 0, "Part AEG Release"),
            ]
            if amp_node:
                amp_t = amp_node.recipe.get("params", {}).get("Type", "")
                amp_param = {
                    "Clean Combo": "Clean Combo/Volume",
                    "Two-Channel Combo": "Two-Channel Combo/Normal",
                    "Lead Stack": "Lead Stack/Preamp",
                    "High-Gain Head": "High-Gain Head/Gain",
                }.get(amp_t)
                if amp_param:
                    knob_specs.append(("Amp Drive", amp_idx, amp_param))
            if mod_fx:
                knob_specs.append(mod_fx)
            if rev_node:
                knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
                if "layers" in sound.recipe:
                    knob_specs.append(("Room Size", rev_idx, reverb_params(rev_node)[0]))
            if cat == "Bass":
                wheel_spec = ("Mod Wheel", True, [(0, "Part Cutoff", 0.5, 0.80)])
            elif mod_fx and mod_fx[0] == "Tremolo":
                wheel_spec = ("Mod Wheel", False, [(mod_fx[1], mod_fx[2], 0.5, 1.0)])
            else:
                wheel_spec = ("Mod Wheel", True, [(0, "Element LFO Pitch Depth", 0.5, 0.65)])

    elif p == "org.oscairn.matriarch":
        knob_specs = [
            ("Cutoff", 0, "Filter/Cutoff"),
            ("Resonance", 0, "Filter/Resonance 1"),
            ("CP3 Drive", 0, "Mixer/CP3 Drive"),
            ("Filter Env", 0, "Filter/Filter Env Amt"),
            ("Delay Mix", 0, "Delay/Delay Mix"),
        ]
        if rev_node:
            knob_specs.append(("Reverb", rev_idx, reverb_params(rev_node)[1]))
        else:
            knob_specs.append(("Delay Time", 0, "60 Delay Time"))
        if cat in ("Bass", "Synth"):
            wheel_spec = ("Mod Wheel", True, [(0, "Filter/Cutoff", 0.5, 0.80)])
        else:
            wheel_spec = ("Mod Wheel", True, [
                (0, "LFO/LFO Pitch Mod", 0.5, 0.65),
                (0, "LFO/LFO Cutoff Mod", 0.5, 0.70),
            ])

    elif p == "org.oscairn.la":
        la_params = sound.recipe.get("params", {})
        struct_val = la_params.get("Upper Structure", "1: S+S")
        key_mode = la_params.get("Key Mode", "Whole")
        use_p2 = struct_val in ("3: P+S", "4: P+S Ring")
        p_prefix = "Upper P2" if use_p2 else "Upper P1"
        knob_specs = [
            ("Cutoff", 0, f"{p_prefix}/TVF/{p_prefix} TVF Cutoff"),
            ("Resonance", 0, f"{p_prefix}/TVF/{p_prefix} TVF Resonance"),
            ("Tone Balance" if key_mode == "Dual" else "Partial Bal", 0,
             "Patch/Tone Balance" if key_mode == "Dual" else "Upper/Common/Upper Partial Balance"),
            ("Chorus", 0, "Upper/Common/Upper Chorus Balance"),
            ("Reverb", rev_idx, reverb_params(rev_node)[1]) if rev_node else ("Reverb", 0, "Patch/Reverb Balance"),
            ("Release", 0, f"{p_prefix}/TVA/{p_prefix} TVA ENV T5"),
        ]
        if key_mode == "Dual":
            wheel_spec = ("Mod Wheel", True, [
                (0, "Upper/Common/Upper Pitch LFO Depth", 0.5, 0.70),
                (0, "Lower/Common/Lower Pitch LFO Depth", 0.5, 0.70),
            ])
        else:
            wheel_spec = ("Mod Wheel", True, [(0, "Upper/Common/Upper Pitch LFO Depth", 0.5, 0.70)])

    if "wheel" in sound.recipe:
        wheel_spec = ("Mod Wheel", True, [(node_with(nodes, key, sound.name), key, 0.5, end) for key, end in sound.recipe["wheel"].items()])

    controls, assignments = [], []
    cid = start_id
    for k_idx, (label, n_idx, p_key) in enumerate(knob_specs[:6], 1):
        tgt, norm = param_target(node_keys[n_idx], nodes[n_idx], p_key, relative=False, start=0.0, end=1.0)
        controls.append({"id": cid, "part": knob_part, "name": label, "value": norm, "targets": [tgt]})
        a = {"control": f"knob:{k_idx}", "kind": "control", "id": cid}
        if include_part_on_assign:
            a["part"] = knob_part
        assignments.append(a)
        cid += 1

    if wheel_spec:
        w_name, passes, w_targets = wheel_spec
        tgts = [param_target(node_keys[ni], nodes[ni], pk, relative=True, start=st, end=en)[0] for ni, pk, st, en in w_targets]
        controls.append({"id": cid, "part": wheel_part, "name": w_name, "value": 0.0, "targets": tgts})
        a = {"control": "wheel:2", "kind": "control", "id": cid}
        if include_part_on_assign:
            a["part"] = wheel_part
        if passes:
            a["passes"] = True
        assignments.append(a)
        cid += 1

    return controls, assignments, cid


def item_dependencies(node_docs):
    """RFC 0052 dependencies.items: deduplicated, sorted by (type, id, sha256) from nodes[].assets."""
    seen = set()
    for node in node_docs:
        for asset in node.get("assets", []):
            kind, sep, item_id = asset.get("path", "").partition(":")
            if sep and "." in kind and item_id:
                seen.add((kind, item_id, asset["sha256"]))
    return [{"type": t, "id": i, "sha256": h} for t, i, h in sorted(seen)]


class Sound:
    ROLES = ("insertion-a", "insertion-b")

    def __init__(self, recipe, work):
        if recipe["model"] != "Oscairn" and recipe["model"] not in _MODELS:
            raise SystemExit(f"{recipe['name']}: the model is {recipe['model']}; this library uses only Oscairn's own")
        self.recipe, self.name = recipe, recipe["name"]
        text = sampler_sound(recipe, work) if "instrument" in recipe else None
        effects = recipe.get("effects", [])
        if len(effects) > len(self.ROLES):
            raise SystemExit(f"{self.name}: more than {len(self.ROLES)} insertion effects")
        self.nodes = [Node(recipe, self.name, sound_text=text)]
        self.nodes += [Node(e, e["name"], role) for e, role in zip(effects, self.ROLES)]
        self.receive = sound_receive(recipe)
        self.info = new_info("sound", recipe, [recipe["category"], self.nodes[0].plugin])

    def play(self, frames, notes, tempo=120.0, pedal=False):
        audio = self.nodes[0].play(frames, notes, tempo=tempo, pedal=pedal)
        for effect in self.nodes[1:]:
            audio = effect.play(frames, audio=audio, tempo=tempo)
        return audio

    def write(self):
        keys = [f"node-{i}" for i in range(1, len(self.nodes) + 1)]
        node_docs = [n.document(k) for n, k in zip(self.nodes, keys)]
        controls, assignments, _ = build_sound_controls(self, keys, start_id=1, knob_part=1, wheel_part=1, include_part_on_assign=False)
        document = {"format": "oscairn.sound", "version": 9, "info": None, "libraries": [], "dependencies": {"items": item_dependencies(node_docs)},
                    "nodes": node_docs, "wires": [], "part": {"chain": keys, "splits": []},
                    "mappings": [], "controls": controls, "assignments": assignments, "lock": {"plugins": []}}
        write_item("Sounds", ".osound", document, self.info, {p: d for n, k in zip(self.nodes, keys) for p, d in n.files(k).items()})


def wire(kind, part, start, end, ports=(0, 0), **extra):
    return {"kind": kind, "owner": "part", "part": part, "from": start, "to": end, "fromPort": ports[0], "toPort": ports[1],
            "channels": [], "level": 1.0, "pan": 0.0, "mute": False, "solo": False, "zones": [], "send": 0, "split": 0, "lane": 0,
            "fader": False, "enabled": True, **extra}


class Performance:
    def __init__(self, recipe, sounds):
        self.recipe, self.name, self.tempo = recipe, recipe["name"], recipe.get("tempo", 120.0)
        self.buses = {name: Node(b, name, b.get("role")) for name, b in recipe.get("buses", {}).items()}
        self.parts = []
        for part in recipe["parts"]:
            arp = part.get("arpeggio")
            node = Node({"plugin": "org.oscairn.arpeggiator", "params": arp.get("params", {})}, arp["phrase"], "arpeggiator",
                        phrase=arp["phrase"]) if arp else None
            self.parts.append((part, sounds[part["sound"]], node))
        self.scenes = recipe.get("scenes", [])
        if self.scenes:  # shortcut: scenes switch one part's instrument; name a part in each when a recipe needs more
            if len(self.parts) != 1 or self.buses:
                raise SystemExit(f"{self.name}: scenes need a Performance of one part, without buses")
            for key, value in self.switches(self.scenes[0]).items():
                if self.parts[0][1].nodes[0].param_info(key)[2]["value"] != (value == "On"):
                    raise SystemExit(f"{self.name}: the first scene is not the Sound as it loads: {key} is not {value}")

    def switches(self, scene):
        """Every switch some scene has on, On or Off in this one."""
        return {key: "On" if key in scene["on"] else "Off" for s in self.scenes for key in s["on"]}

    def play_scenes(self, seconds=2.5):
        """(name, audio) of each scene: the keys on channels 1 and 2 (an organ's manuals), and an octave below them on 3 (its pedals)."""
        frames, keys, sound = int(seconds * host.RATE), self.recipe["test"], self.parts[0][1]
        notes = [(*n, channel) for channel, ks in enumerate((keys, keys, [min(keys) - 12])) for n in chord(ks, seconds)]
        for scene in self.scenes:
            with open_plugin(sound.nodes[0].plugin) as p:
                p.load(sound.nodes[0].state)
                set_params(p, self.switches(scene))
                audio = p.render(frames, notes, tempo=self.tempo)
            for effect in sound.nodes[1:]:
                audio = effect.play(frames, audio=audio, tempo=self.tempo)
            yield scene["name"], audio

    def judge_two_handed(self):
        """Whether TWO_HANDED leaves headroom, if the Performance or the Sound of a part has to."""
        if not any(plays_two_handed(r) for r in (self.recipe, *(sound.recipe for _, sound, _ in self.parts))):
            return True
        return all([judge(f"  pedal chord {i}, {len(keys)} keys", self.play(3.5, keys), EP_LOUD) for i, keys in enumerate(TWO_HANDED, 1)])

    def play(self, seconds=5.0, pedal_keys=None):
        """The parts and buses mixed as the wires say; each part has to sound. `pedal_keys`: a chord struck at full velocity
        under the pedal, in place of the recipe's test."""
        frames = int(seconds * host.RATE)
        mix = [array.array("d", bytes(8 * frames)) for _ in range(2)]
        sends = {name: [array.array("d", bytes(8 * frames)) for _ in range(2)] for name in self.buses}

        def add(to, audio, level):
            for out, channel in zip(to, audio):
                for i, x in enumerate(channel):
                    out[i] += level * x
        for part, sound, arp in self.parts:
            low, high = part.get("keys", (0, 127))
            keys = [k + part.get("transpose", 0) for k in pedal_keys or self.recipe["test"] if low <= k <= high]
            notes = pedal_chords(keys, seconds) if pedal_keys else chord(keys, seconds)
            if arp:
                notes = arp.play(frames, notes, tempo=self.tempo)
            audio = sound.play(frames, notes, self.tempo, pedal=bool(pedal_keys))
            if host.measure(audio)[0] <= QUIET:
                raise SystemExit(f"{self.name}: the part {sound.name} is silent for the keys {keys}")
            add(mix, audio, part.get("level", 1.0))
            for bus, level in part.get("sends", {}).items():
                add(sends[bus], audio, level * part.get("level", 1.0))
        for name, node in self.buses.items():
            add(mix, node.play(frames, audio=[array.array("f", ch) for ch in sends[name]], tempo=self.tempo), 1.0)
        return mix

    def write(self):
        nodes, files, wires, parts = [], {}, [], []
        bus_ids = {name: len(self.parts) + i for i, name in enumerate(self.buses, 1)}

        def add(node):
            key, names = f"node-{len(nodes) + 1}", {n["name"] for n in nodes}
            name = next(n for n in (node.name, *(f"{node.name} {i}" for i in range(2, 999))) if n not in names)  # one of each
            nodes.append({**node.document(key), "name": name})
            files.update(node.files(key))
            return key

        def seat(number, name, kind, chain, level=1.0, pan=0.0, zones=(), sends=(), came_from=None, receive=None):
            inp = {"kind": kind, "port": 0, "zones": list(zones), "devices": [], "maxNotes": 0, "reserve": 0, "priority": 0}
            if receive:
                inp["receive"] = receive
            parts.append({"id": number, "name": name, "input": inp,
                          "chain": chain, "splits": [], "output": 0, "level": level, "pan": pan, "mute": False, "solo": False, "bus": 0,
                          "sends": [{"bus": b, "level": x} for b, x in sends], "midiOut": {"devices": [], "channel": 0}, "key": None, "from": came_from})
        bus_chains = [(bus_ids[name], name, [add(node)]) for name, node in self.buses.items()]
        bus_keys = {number: chain[0] for number, _, chain in bus_chains}
        part_sound_keys = []
        for number, (part, sound, arp) in enumerate(self.parts, 1):
            low, high = part.get("keys", (0, 127))
            zone = {"keys": [low, high], "velocities": [1 / 127, 1.0], "channels": 65535, "transpose": part.get("transpose", 0), "curve": 1.0, "fixedVelocity": 0.0}
            level, pan = part.get("level", 1.0), part.get("pan", 0.0)
            chain = [add(arp)] if arp else []
            sound_keys = [add(n) for n in sound.nodes]
            chain += sound_keys
            part_sound_keys.append((number, part, sound, sound_keys))
            wires.append(wire("notes", number, "input", chain[0], zones=[zone]))
            if arp:
                wires.append(wire("notes", number, chain[0], chain[1]))
            audio = chain[1:] if arp else chain
            wires += [wire("audio", number, a, b) for a, b in zip(audio, audio[1:])]
            wires.append(wire("audio", number, audio[-1], "output", level=level, pan=pan, fader=True))
            sends = [(bus_ids[name], x) for name, x in part.get("sends", {}).items()]
            wires += [wire("audio", number, audio[-1], bus_keys[bus], level=level * x, send=bus) for bus, x in sends]
            recv = part.get("receive", sound.receive)
            seat(number, sound.name, "notes", chain, level, pan, [zone], sends,
                 {"sound": sound.info["id"], "revision": sound.info["revision"], "name": sound.name, "modified": False}, receive=recv)
        for number, name, chain in bus_chains:
            wires.append(wire("audio", number, chain[-1], "output", fader=True))
            seat(number, name, "bus", chain)

        controls, assignments = [], []
        cid = 1
        if len(part_sound_keys) == 1 and not self.buses:
            # 1-to-1 standalone Performance: Performance-screen knobs (part 0) + Sound Mod Wheel (part 1)
            number, _, sound, sound_keys = part_sound_keys[0]
            c, a, cid = build_sound_controls(sound, sound_keys, start_id=cid, knob_part=0, wheel_part=number, include_part_on_assign=True)
            controls.extend(c)
            assignments.extend(a)
        else:
            # Multi-part Performance: Performance-level macros on knob:1..6 (part 0) + each part's Sound controls/wheel
            perf_knobs = []
            # The recipe's own knobs come first, the ones below take what is left of the six
            for knob in self.recipe.get("knobs", []):
                _, _, snd, keys = part_sound_keys[knob["part"] - 1]
                i = node_with(snd.nodes, knob["param"], self.name)
                tgt, norm = param_target(keys[i], snd.nodes[i], knob["param"])
                perf_knobs.append((knob["name"], norm, [tgt]))
            # Part 2 Balance (or Part 1 Level)
            if len(part_sound_keys) >= 2:
                p2_num, p2_cfg, p2_snd, _ = part_sound_keys[1]
                lvl = min(1.0, float(p2_cfg.get("level", 1.0)))
                perf_knobs.append((f"{p2_snd.name} Level", lvl, [{"kind": "partLevel", "part": p2_num, "start": 0.0, "end": 1.0, "curve": "linear", "relative": False, "base": round(lvl, 6), "offIn": []}]))
            # Master Brightness across melodic parts
            bright_tgts = [t for _, _, s, sk in part_sound_keys if (t := sound_brightness_target(s, sk))]
            if bright_tgts:
                perf_knobs.append(("Brightness", 0.5, bright_tgts))
            # Part 3 Level if >=3 parts, else Part 1 Level
            p_pick = part_sound_keys[2] if len(part_sound_keys) >= 3 else part_sound_keys[0]
            p_num, p_cfg, p_snd, _ = p_pick
            lvl = min(1.0, float(p_cfg.get("level", 1.0)))
            perf_knobs.append((f"{p_snd.name} Level", lvl, [{"kind": "partLevel", "part": p_num, "start": 0.0, "end": 1.0, "curve": "linear", "relative": False, "base": round(lvl, 6), "offIn": []}]))
            # Reverb Send (if Reverb bus exists)
            if "Reverb" in bus_ids:
                rb = bus_ids["Reverb"]
                rev_tgts = [{"kind": "sendLevel", "part": num, "bus": rb, "start": 0.2, "end": 0.8, "curve": "linear", "relative": True, "base": round(float(pc["sends"]["Reverb"]), 6), "offIn": []}
                            for num, pc, _, _ in part_sound_keys if "Reverb" in pc.get("sends", {})]
                if rev_tgts:
                    perf_knobs.append(("Reverb", 0.5, rev_tgts))
            # Delay Send (if Delay bus exists)
            if "Delay" in bus_ids:
                db = bus_ids["Delay"]
                del_tgts = [{"kind": "sendLevel", "part": num, "bus": db, "start": 0.2, "end": 0.8, "curve": "linear", "relative": True, "base": round(float(pc["sends"]["Delay"]), 6), "offIn": []}
                            for num, pc, _, _ in part_sound_keys if "Delay" in pc.get("sends", {})]
                if del_tgts:
                    perf_knobs.append(("Delay", 0.5, del_tgts))
            # Rotary Speed if any organ has rotary, else Part 4 Level if 4 parts
            for _, _, s, sk in part_sound_keys:
                r_idx, r_node = find_effect(s.nodes, "org.oscairn.rotary")
                if r_node and len(perf_knobs) < 6:
                    tgt, norm = param_target(sk[r_idx], r_node, "Speed/Speed", relative=False, start=0.0, end=1.0)
                    perf_knobs.append(("Rotary Speed", norm, [tgt]))
                    break
            if len(part_sound_keys) >= 4 and len(perf_knobs) < 6:
                p4_num, p4_cfg, p4_snd, _ = part_sound_keys[3]
                lvl = min(1.0, float(p4_cfg.get("level", 1.0)))
                perf_knobs.append((f"{p4_snd.name} Level", lvl, [{"kind": "partLevel", "part": p4_num, "start": 0.0, "end": 1.0, "curve": "linear", "relative": False, "base": round(lvl, 6), "offIn": []}]))
            for k_idx, (label, val, tgts) in enumerate(perf_knobs[:6], 1):
                controls.append({"id": cid, "part": 0, "name": label, "value": round(val, 6), "targets": tgts})
                assignments.append({"control": f"knob:{k_idx}", "kind": "control", "id": cid, "part": 0})
                cid += 1
            # Each part's own Sound controls & Mod Wheel (part: number)
            for number, _, sound, sound_keys in part_sound_keys:
                c, a, cid = build_sound_controls(sound, sound_keys, start_id=cid, knob_part=number, wheel_part=number, include_part_on_assign=True)
                controls.extend(c)
                assignments.extend(a)

        # A scene sets its switches only, so the knobs stay where the player left them.
        scenes = [{"id": i, "name": scene["name"], "scope": ["parameters"], "off": [], "offWires": [], "parts": [], "wires": [],
                   "values": [{"node": part_sound_keys[0][3][0], "param": self.parts[0][1].nodes[0].param_info(key)[0], "value": float(value == "On")}
                              for key, value in self.switches(scene).items()],
                   "controls": [], "glide": 0, "curve": "linear", "launch": "now", "master": {"level": 1.0, "pan": 0.0}}
                  for i, scene in enumerate(self.scenes, 1)]
        pads = [[{"note": (36 + 16 * b + i) % 128, "channel": -1, "velocity": 0.0, "pressure": "poly"} for i in range(16)] for b in range(8)]
        document = {"format": "oscairn.performance", "version": 14, "info": None, "libraries": [], "dependencies": {"items": item_dependencies(nodes)},
                    "transport": {"tempo": self.tempo, "clockSource": "internal"}, "audioInputs": [],
                    "audioOutputs": [{"id": 0, "channels": 2, "flags": 0}], "nodes": nodes, "wires": wires, "parts": parts, "mappings": [],
                    "pads": {"bank": 0, "banks": pads}, "key": {"root": 0, "scale": [0, 2, 4, 5, 7, 9, 11]}, "master": {"level": 1.0, "pan": 0.0},
                    "scenes": scenes, "sceneUntouched": [], "scene": 1 if scenes else 0, "controls": controls, "assignments": assignments, "lock": {"plugins": []}}
        write_item("Performances", ".oscairn", document, new_info("performance", self.recipe, [self.recipe["category"]]), files)


def write_setlist(recipe, performances):
    pages = []
    for page in recipe["pages"]:
        missing = [n for n in page["performances"] if n not in performances]
        if missing:
            raise SystemExit(f"{recipe['name']}: no Performance is named {missing}")
        pages.append({"name": page["name"], "slots": [{"id": an_id("performance", n), "name": n, "color": "", "label": ""} for n in page["performances"]]})
    document = {"format": "oscairn.setlist", "version": 2, "info": None, "display": recipe["display"], "pages": pages}
    write_item("Setlists", ".osetlist", document, new_info("setlist", recipe, ["showcase"]), {})


# ---- the release ----

def pack(revision):
    shutil.rmtree(DIST, ignore_errors=True)
    DIST.mkdir()
    licenses = {"licenses/LICENSE": (ROOT / "LICENSE").read_bytes(), "licenses/LICENSE-SAMPLES": (ROOT / "LICENSE-SAMPLES").read_bytes()}
    olib, tree_zip = DIST / "oscairn-factory-library.olib", DIST / "oscairn-factory-library.zip"
    command = [TOOLS / "oscairn-sign", "library-package", "--release", RELEASE["version"], "--license", RELEASE["license"]]
    for name in licenses:
        command += ["--license-file", ROOT / Path(name).name]
    command += ["--source", RELEASE["source"], revision]
    for package, pin in RELEASE["packages"]["archives"].items():
        command += ["--package-dependency", package, pin["version"]]
    subprocess.run([*command, olib, RELEASE["id"], RELEASE["name"], TREE], check=True)
    subprocess.run([TOOLS / "oscairn-sign", "verify", olib], check=True)
    with zipfile.ZipFile(tree_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(p for p in TREE.rglob("*") if p.is_file()):
            entry = zipfile.ZipInfo(path.relative_to(TREE).as_posix(), (1980, 1, 1, 0, 0, 0))
            entry.create_system, entry.external_attr = 3, 0o100644 << 16
            z.writestr(entry, path.read_bytes(), zipfile.ZIP_DEFLATED)
    with open(DIST / "licenses.tar.gz", "wb") as f, gzip.GzipFile("", "wb", fileobj=f, mtime=0) as gz, tarfile.open(fileobj=gz, mode="w") as tar:
        for name, data in licenses.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
    # A library release's manifest (oscairn/packages, library-release.schema.json) with a model release's `library` part:
    # that schema has no field yet for a library of Sounds and Performances.
    manifest = {
        "format": "oscairn.library-release", "version": 1, "kind": "library",
        "package": {k: RELEASE[k] for k in ("id", "version", "name", "summary")}, "tags": RELEASE["tags"],
        "library": {"file": tree_zip.name, "sha256": sha256(tree_zip.read_bytes()), "size": tree_zip.stat().st_size},
        "source": {"url": RELEASE["source"], "revision": revision, "tag": f"v{RELEASE['version']}"},
        "license": RELEASE["license"], "licenseFiles": [{"file": n, "sha256": sha256(d)} for n, d in licenses.items()],
        "dependencies": {"packages": [{"id": i, "version": p["version"]} for i, p in RELEASE["packages"]["archives"].items()]},
    }
    (DIST / "oscairn-release.json").write_text(json.dumps(manifest, indent=2) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--revision", help="the commit the release is of (default: HEAD)")
    ap.add_argument("--no-pack", action="store_true", help="stop after build/tree, for work on the recipes")
    args = ap.parse_args()
    revision = args.revision or subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    shutil.rmtree(TREE, ignore_errors=True)
    for folder in (SAMPLE, WAVEFORM):
        (TREE / folder).mkdir(parents=True)
    load_models()
    work = ROOT / "build/work"
    work.mkdir(parents=True, exist_ok=True)
    print("Sounds")
    sounds, good = {}, True
    for name, recipe in recipes("sounds").items():
        sound = sounds[name] = Sound(recipe, work)
        good &= judge(name, sound.play(int(2.5 * host.RATE), chord(recipe.get("test", [48, 60, 64, 67]), 2.5)))
        sound.write()
    print("Performances")
    performances = {}
    for name, recipe in recipes("performances").items():
        performance = performances[name] = Performance(recipe, sounds)
        good &= judge(name, performance.play())
        for scene, audio in performance.play_scenes():
            good &= judge(f"  {scene}", audio)
        good &= performance.judge_two_handed()
        performance.write()
    for name, sound in sounds.items():
        if name in performances:
            raise SystemExit(f"Standalone Performance name {name!r} collides with a recipe in recipes/performances/")
        standalone_recipe = {
            "name": sound.name,
            "category": sound.recipe["category"],
            "description": sound.recipe["description"],
            "tempo": 120.0,
            "parts": [{"sound": sound.name, "level": 1.0}],
            "test": sound.recipe.get("test", [48, 60, 64, 67]),
        }
        performance = performances[name] = Performance(standalone_recipe, sounds)
        if plays_two_handed(sound.recipe):
            print(f"  {name}")
        good &= performance.judge_two_handed()
        performance.write()
    for recipe in recipes("setlists").values():
        write_setlist(recipe, performances)
    print(f"{len(sounds)} Sounds, {len(performances)} Performances ({len(sounds)} standalone + {len(performances) - len(sounds)} of their own recipes)")
    if not good:
        raise SystemExit("not packed: see above")
    if not args.no_pack:
        pack(revision)


if __name__ == "__main__":
    main()
