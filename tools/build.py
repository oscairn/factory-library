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
import urllib.request
import wave
import zipfile
from pathlib import Path

import clap_host as host
import samples

ROOT = Path(__file__).resolve().parent.parent
RELEASE = json.loads((ROOT / "release.json").read_text())
CACHE, TREE, DIST = ROOT / "build/cache", ROOT / "build/tree", ROOT / "dist"
TOOLS = CACHE / "bin"
SAMPLE, WAVEFORM = "Items/org.oscairn.sample-types.sample", "Items/org.oscairn.sample-types.waveform"
MAKER_MODEL = re.compile(rb"org\.oscairn\.[\w.-]*(?:yamaha|roland|korg|hammond|leslie|nord|moog|fender)[\w.-]*", re.I)
CREDIT = "Oscairn Factory Library: synthesised, CC0-1.0"
QUIET, LOUD = 1e-4, 1.0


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
        with urllib.request.urlopen(url, timeout=120) as answer:
            data = answer.read()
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
            data = samples.pcm(zone)
            w.setparams((2 if zone["right"] else 1, 2, samples.RATE, 0, "NONE", ""))
            w.writeframes(struct.pack(f"<{len(data)}h", *data))
        sample = samplepack("pack", "-o", osp, "--credit", CREDIT, wav).split()[0]
        shutil.copyfile(osp, TREE / SAMPLE / f"{sample}.osp")
        end = len(zone["left"]) if zone["loop"] else 0
        # keys, velocities, root, transpose, loop, 0; then after the sample: 0, tune, level, pan, 0, start, end, loop start and end
        bank = (zone["low"], zone["high"], 1, 127, zone["root"], 0, int(zone["loop"]), 0), (0, 0, 0, 0, 0, 0, 0, 0, end)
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


def sampler_sound(instrument, patch, work):
    """The Sampler's text form of a sound on one of samples.INSTRUMENTS."""
    zones = samples.INSTRUMENTS[instrument]()
    lines, elements = [], []
    if instrument == "drums":  # a waveform and an element a key
        lines.append("part drum_kit=1")
        for i, zone in enumerate(zones, 1):
            lines.append(f"waveform {make_waveform([{**zone, 'low': 0, 'high': 127}], work)}")
            cut = f" alternate_group={zone['group']}" if zone["group"] else ""
            elements.append(f"element waveform={i} key_lo={zone['low']} key_hi={zone['high']}{cut}")
    else:
        lines.append(f"waveform {make_waveform(zones, work)}")
        elements.append("element waveform=1")
    values = "".join(f" {k}={v}" for k, v in patch.items())
    return "\n".join(["oscairn-sampler-sound/1", *lines, *(e + values for e in elements)]) + "\n"


# The host's oscairn.assets/draft-5: where the Sampler finds the tree's samples and waveforms.
AssetRef = host.struct("AssetRef", ("library", ctypes.c_char * 64), ("path", ctypes.c_char * 1024), ("sha256", ctypes.c_char * 65))
Location = host.struct("Location", ("offset", ctypes.c_uint64), ("length", ctypes.c_uint64), ("preload", ctypes.c_uint64))
_P, _U, _B = host.P, host.U32, host.BOOL
Assets = host.struct("Assets", ("resolve", host.fn(_B, _P, _P, _P, _U, _P, _U)), ("library_root", host.fn(_B, _P, host.STR, host.STR, _P, _U)),
                     ("create", host.fn(_B, _P, host.STR, _P, _P, _U)), ("resolve_sample", host.fn(_B, _P, _P, _P, _U, _P, _P, _U)),
                     ("item_count", host.fn(_U, _P, host.STR, _U)), ("item_get", host.fn(_B, _P, _U, _P)))


def tree_assets():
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
    kinds = dict(Assets._fields_)
    return Assets(kinds["resolve"](lambda _, ref, path, room, *__: bool(find(ref, path, room))),
                  kinds["library_root"](lambda *_: False), kinds["create"](lambda *_: False), kinds["resolve_sample"](resolve_sample),
                  kinds["item_count"](lambda *_: 0), kinds["item_get"](lambda *_: False))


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
    with open_plugin(plugin) as p:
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
        state = p.save()
        inputs, outputs = p.ports(True), p.ports(False)
        facts = {"version": p.version, "inputs": inputs, "outputs": outputs, "instrument": bool(outputs) and not inputs,
                 "contexts": p.contexts() is not None}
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
        self.plugin, self.name, self.role = recipe["plugin"], name, role
        self.state, self.facts = make_state(recipe, **extra)

    def document(self, key):
        node = {"key": key, "name": self.name,
                "plugin": {"format": "clap", "id": self.plugin, "version": self.facts["version"], "pathHint": plugin_file(self.plugin)[1] + ".clap"},
                "engine": key, "inputs": self.facts["inputs"], "outputs": self.facts["outputs"],
                "noteInputs": 0 if self.facts["inputs"] else 1, "noteOutputs": 0 if self.facts["outputs"] else 1,
                "assets": [], "enabled": True, "sound": None}
        return {**node, "role": self.role} if self.role else node

    def files(self, key):
        """An instrument without sound contexts is a pool of prepared instances with one in it."""
        pool = self.facts["instrument"] and not self.facts["contexts"]
        at = f"{key}/0/" if pool else f"{key}/"
        files = {f"{at}snapshot": b"state 1\n", f"{at}state/plugin.id": self.plugin.encode(), f"{at}state/state.clap": self.state}
        if pool:
            files[f"{key}/snapshot"] = f'pool 1\n1 "{self.name}"\n'.encode() + b"0\n" * 7 + b"0 " * 16 + b"\n"
        return files

    def play(self, frames, notes=(), audio=None, tempo=120.0):
        with open_plugin(self.plugin) as p:
            p.load(self.state)
            return p.render(frames, notes, audio, tempo)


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


def judge(name, audio):
    """Prints how loud it is and what is wrong with it, if anything; false then."""
    rms, peak, finite = host.measure(audio)
    wrong = "NOT FINITE" if not finite else "SILENT" if rms <= QUIET else "CLIPS" if peak > LOUD else ""
    print(f"  {name:32} rms {rms:.4f}  peak {peak:.3f}  {wrong}".rstrip())
    return not wrong


class Sound:
    ROLES = ("insertion-a", "insertion-b")

    def __init__(self, recipe, work):
        if recipe["model"] != "Oscairn":
            raise SystemExit(f"{recipe['name']}: the model is {recipe['model']}; this library uses only Oscairn's own")
        self.recipe, self.name = recipe, recipe["name"]
        text = sampler_sound(recipe["instrument"], recipe.get("patch", {}), work) if "instrument" in recipe else None
        effects = recipe.get("effects", [])
        if len(effects) > len(self.ROLES):
            raise SystemExit(f"{self.name}: more than {len(self.ROLES)} insertion effects")
        self.nodes = [Node(recipe, self.name, sound_text=text)]
        self.nodes += [Node(e, e["name"], role) for e, role in zip(effects, self.ROLES)]
        self.info = new_info("sound", recipe, [recipe["category"], self.nodes[0].plugin])

    def play(self, frames, notes, tempo=120.0):
        audio = self.nodes[0].play(frames, notes, tempo=tempo)
        for effect in self.nodes[1:]:
            audio = effect.play(frames, audio=audio, tempo=tempo)
        return audio

    def write(self):
        keys = [f"node-{i}" for i in range(1, len(self.nodes) + 1)]
        document = {"format": "oscairn.sound", "version": 9, "info": None, "libraries": [], "dependencies": {"items": []},
                    "nodes": [n.document(k) for n, k in zip(self.nodes, keys)], "wires": [], "part": {"chain": keys, "splits": []},
                    "mappings": [], "controls": [], "assignments": [], "lock": {"plugins": []}}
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

    def play(self, seconds=5.0):
        """The parts and buses mixed as the wires say; each part has to sound."""
        frames = int(seconds * host.RATE)
        mix = [array.array("d", bytes(8 * frames)) for _ in range(2)]
        sends = {name: [array.array("d", bytes(8 * frames)) for _ in range(2)] for name in self.buses}

        def add(to, audio, level):
            for out, channel in zip(to, audio):
                for i, x in enumerate(channel):
                    out[i] += level * x
        for part, sound, arp in self.parts:
            low, high = part.get("keys", (0, 127))
            keys = [k + part.get("transpose", 0) for k in self.recipe["test"] if low <= k <= high]
            notes = chord(keys, seconds)
            if arp:
                notes = arp.play(frames, notes, tempo=self.tempo)
            audio = sound.play(frames, notes, self.tempo)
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

        def seat(number, name, kind, chain, level=1.0, pan=0.0, zones=(), sends=(), came_from=None):
            parts.append({"id": number, "name": name,
                          "input": {"kind": kind, "port": 0, "zones": list(zones), "devices": [], "maxNotes": 0, "reserve": 0, "priority": 0},
                          "chain": chain, "splits": [], "output": 0, "level": level, "pan": pan, "mute": False, "solo": False, "bus": 0,
                          "sends": [{"bus": b, "level": x} for b, x in sends], "midiOut": {"devices": [], "channel": 0}, "key": None, "from": came_from})
        bus_chains = [(bus_ids[name], name, [add(node)]) for name, node in self.buses.items()]
        bus_keys = {number: chain[0] for number, _, chain in bus_chains}
        for number, (part, sound, arp) in enumerate(self.parts, 1):
            low, high = part.get("keys", (0, 127))
            zone = {"keys": [low, high], "velocities": [1 / 127, 1.0], "channels": 65535, "transpose": part.get("transpose", 0), "curve": 1.0, "fixedVelocity": 0.0}
            level, pan = part.get("level", 1.0), part.get("pan", 0.0)
            chain = [add(arp)] if arp else []
            chain += [add(n) for n in sound.nodes]
            wires.append(wire("notes", number, "input", chain[0], zones=[zone]))
            if arp:
                wires.append(wire("notes", number, chain[0], chain[1]))
            audio = chain[1:] if arp else chain
            wires += [wire("audio", number, a, b) for a, b in zip(audio, audio[1:])]
            wires.append(wire("audio", number, audio[-1], "output", level=level, pan=pan, fader=True))
            sends = [(bus_ids[name], x) for name, x in part.get("sends", {}).items()]
            wires += [wire("audio", number, audio[-1], bus_keys[bus], level=level * x, send=bus) for bus, x in sends]
            seat(number, sound.name, "notes", chain, level, pan, [zone], sends,
                 {"sound": sound.info["id"], "revision": sound.info["revision"], "name": sound.name, "modified": False})
        for number, name, chain in bus_chains:
            wires.append(wire("audio", number, chain[-1], "output", fader=True))
            seat(number, name, "bus", chain)
        pads = [[{"note": (36 + 16 * b + i) % 128, "channel": -1, "velocity": 0.0, "pressure": "poly"} for i in range(16)] for b in range(8)]
        document = {"format": "oscairn.performance", "version": 14, "info": None, "libraries": [], "dependencies": {"items": []},
                    "transport": {"tempo": self.tempo, "clockSource": "internal"}, "audioInputs": [],
                    "audioOutputs": [{"id": 0, "channels": 2, "flags": 0}], "nodes": nodes, "wires": wires, "parts": parts, "mappings": [],
                    "pads": {"bank": 0, "banks": pads}, "key": {"root": 0, "scale": [0, 2, 4, 5, 7, 9, 11]}, "master": {"level": 1.0, "pan": 0.0},
                    "scenes": [], "sceneUntouched": [], "scene": 0, "controls": [], "assignments": [], "lock": {"plugins": []}}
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
        performance.write()
    for recipe in recipes("setlists").values():
        write_setlist(recipe, performances)
    print(f"{len(sounds)} Sounds, {len(performances)} Performances")
    if not good:
        raise SystemExit("not packed: see above")
    if not args.no_pack:
        pack(revision)


if __name__ == "__main__":
    main()
