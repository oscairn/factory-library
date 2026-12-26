# SPDX-License-Identifier: MIT
"""A small CLAP host in ctypes: enough to set a plugin's parameters, save its state and hear it. Standard library only."""
import array
import ctypes as c
import math
import os

P, U32, I32, BOOL, STR, F64 = c.c_void_p, c.c_uint32, c.c_int32, c.c_bool, c.c_char_p, c.c_double
RATE, BLOCK = 48000, 256


def struct(name, *fields):
    return type(name, (c.Structure,), {"_fields_": list(fields)})


def fn(result, *args):
    return c.CFUNCTYPE(result, *args)


Version = struct("Version", ("major", U32), ("minor", U32), ("revision", U32))
Entry = struct("Entry", ("version", Version), ("init", fn(BOOL, STR)), ("deinit", fn(None)), ("get_factory", fn(P, STR)))
Factory = struct("Factory", ("count", fn(U32, P)), ("descriptor", fn(P, P, U32)), ("create", fn(P, P, P, STR)))
Descriptor = struct("Descriptor", ("clap", Version), *((n, STR) for n in (
    "id", "name", "vendor", "url", "manual_url", "support_url", "version", "description")))
Plugin = struct("Plugin", ("desc", c.POINTER(Descriptor)), ("data", P), ("init", fn(BOOL, P)), ("destroy", fn(None, P)),
                ("activate", fn(BOOL, P, F64, U32, U32)), ("deactivate", fn(None, P)), ("start", fn(BOOL, P)),
                ("stop", fn(None, P)), ("reset", fn(None, P)), ("process", fn(I32, P, P)),
                ("get_extension", fn(P, P, STR)), ("on_main_thread", fn(None, P)))
Host = struct("Host", ("version", Version), ("data", P), ("name", STR), ("vendor", STR), ("url", STR), ("host_version", STR),
              ("get_extension", fn(P, P, STR)), ("request_restart", fn(None, P)), ("request_process", fn(None, P)),
              ("request_callback", fn(None, P)))
ParamInfo = struct("ParamInfo", ("id", U32), ("flags", U32), ("cookie", P), ("name", c.c_char * 256), ("module", c.c_char * 1024),
                   ("min", F64), ("max", F64), ("default", F64))
Params = struct("Params", ("count", fn(U32, P)), ("info", fn(BOOL, P, U32, P)), ("value", fn(BOOL, P, U32, P)),
                ("to_text", fn(BOOL, P, U32, F64, P, U32)), ("from_text", fn(BOOL, P, U32, STR, P)), ("flush", fn(None, P, P, P)))
PortInfo = struct("PortInfo", ("id", U32), ("name", c.c_char * 256), ("flags", U32), ("channels", U32), ("type", STR), ("pair", U32))
Ports = struct("Ports", ("count", fn(U32, P, BOOL)), ("get", fn(BOOL, P, U32, BOOL, P)))
State = struct("State", ("save", fn(BOOL, P, P)), ("load", fn(BOOL, P, P)))
Render = struct("Render", ("has_hard_realtime_requirement", fn(BOOL, P)), ("set", fn(BOOL, P, I32)))
CLAP_RENDER_OFFLINE = 1
Contexts = struct("Contexts", *((n, P) for n in ("capacity", "get", "prepare", "select", "discard")), ("state", c.POINTER(State)),
                  ("prepare_preset", P))  # oscairn.sound-contexts/draft-5
Stream = struct("Stream", ("ctx", P), ("call", fn(c.c_int64, P, P, c.c_uint64)))  # clap_istream_t and clap_ostream_t
Header = struct("Header", ("size", U32), ("time", U32), ("space", c.c_uint16), ("type", c.c_uint16), ("flags", U32))
NoteEvent = struct("NoteEvent", ("header", Header), ("note_id", I32), ("port", c.c_int16), ("channel", c.c_int16),
                   ("key", c.c_int16), ("velocity", F64))
ParamEvent = struct("ParamEvent", ("header", Header), ("param", U32), ("cookie", P), ("note_id", I32), ("port", c.c_int16),
                    ("channel", c.c_int16), ("key", c.c_int16), ("value", F64))
MidiEvent = struct("MidiEvent", ("header", Header), ("port", c.c_uint16), ("data", c.c_uint8 * 3))
InEvents = struct("InEvents", ("ctx", P), ("size", fn(U32, P)), ("get", fn(P, P, U32)))
OutEvents = struct("OutEvents", ("ctx", P), ("push", fn(BOOL, P, P)))
Transport = struct("Transport", ("header", Header), ("flags", U32), ("beats", c.c_int64), ("seconds", c.c_int64), ("tempo", F64),
                   ("tempo_inc", F64), ("loop", c.c_int64 * 4), ("bar_start", c.c_int64), ("bar", I32),
                   ("num", c.c_uint16), ("denom", c.c_uint16))
Buffer = struct("Buffer", ("data32", P), ("data64", P), ("channels", U32), ("latency", U32), ("constant", c.c_uint64))
Process = struct("Process", ("steady", c.c_int64), ("frames", U32), ("transport", P), ("inputs", P), ("outputs", P),
                 ("n_in", U32), ("n_out", U32), ("in_events", P), ("out_events", P))
NOTE_ON, NOTE_OFF, PARAM_VALUE, MIDI = 0, 1, 5, 10


def header(kind, event, time=0):
    return Header(c.sizeof(event), time, 0, kind, 0)


class Library:
    """A loaded .clap file. Kept for the life of the process: some plugins do not survive being unloaded."""
    loaded = {}

    def __new__(cls, path):
        path = os.path.abspath(path)
        if path not in cls.loaded:
            self = super().__new__(cls)
            self.lib = c.CDLL(path, mode=c.RTLD_LOCAL)
            self.entry = Entry.in_dll(self.lib, "clap_entry")
            if not self.entry.init(path.encode()):
                raise RuntimeError(f"{path}: clap_entry.init failed")
            self.factory = self.entry.get_factory(b"clap.plugin-factory")
            cls.loaded[path] = self
        return cls.loaded[path]

    def ids(self):
        f = Factory.from_address(self.factory)
        return [Descriptor.from_address(f.descriptor(self.factory, i)).id.decode() for i in range(f.count(self.factory))]


class Instance:
    """One plugin of a .clap file, initialised. `extensions`: {name: ctypes structure} the host offers."""

    def __init__(self, path, plugin_id, extensions=None):
        self.id, self.keep, self.active = plugin_id, [], False
        offered = {name.encode(): c.addressof(ext) for name, ext in (extensions or {}).items()}
        self.keep.append(extensions)
        self.wants_main = False

        def request_callback(_):
            self.wants_main = True
        self.host = Host(Version(1, 2, 0), None, b"factory-library", b"", b"", b"1", fn(P, P, STR)(lambda _, name: offered.get(name)),
                         fn(None, P)(lambda _: None), fn(None, P)(lambda _: None), fn(None, P)(request_callback))
        library = Library(path)
        self.p = Factory.from_address(library.factory).create(library.factory, c.addressof(self.host), plugin_id.encode())
        if not self.p:
            raise RuntimeError(f"{path} has no plugin {plugin_id}")
        self.plugin = Plugin.from_address(self.p)
        if not self.plugin.init(self.p):
            raise RuntimeError(f"{plugin_id}: init failed")
        self.version = self.plugin.desc.contents.version.decode()

    def close(self):
        if self.active:
            self.plugin.stop(self.p)
            self.plugin.deactivate(self.p)
        self.plugin.destroy(self.p)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def ext(self, name, kind):
        at = self.plugin.get_extension(self.p, name.encode())
        return kind.from_address(at) if at else None

    def ports(self, is_input):
        ext, out = self.ext("clap.audio-ports", Ports), []
        for i in range(ext.count(self.p, is_input) if ext else 0):
            info = PortInfo()
            if not ext.get(self.p, i, is_input, c.addressof(info)):
                raise RuntimeError(f"{self.id}: audio port {i} cannot be read")
            out.append({"id": info.id, "channels": info.channels, "flags": info.flags})
        return out

    def params(self):
        """{id: ParamInfo} of every parameter."""
        ext, out = self.ext("clap.params", Params), {}
        for i in range(ext.count(self.p) if ext else 0):
            info = ParamInfo()
            if ext.info(self.p, i, c.addressof(info)):
                out[info.id] = info
        return out

    def text(self, param, value):
        buf = c.create_string_buffer(256)
        ok = self.ext("clap.params", Params).to_text(self.p, param, value, c.addressof(buf), 256)
        return buf.value.decode() if ok else str(value)

    def value(self, param):
        v = F64()
        if not self.ext("clap.params", Params).value(self.p, param, c.addressof(v)):
            raise RuntimeError(f"{self.id}: parameter {param} has no value")
        return v.value

    def events(self, items, played=None):
        """(clap_input_events_t, clap_output_events_t) over a list of event structures; the notes the plugin sends
        go into `played` as (time, on, key, velocity)."""
        def push(_, at):
            head = Header.from_address(at)
            if played is not None and head.space == 0 and head.type in (NOTE_ON, NOTE_OFF):
                note = NoteEvent.from_address(at)
                played.append((head.time, head.type == NOTE_ON, note.key, note.velocity))
            return True
        inp = InEvents(None, fn(U32, P)(lambda _: len(items)), fn(P, P, U32)(lambda _, i: c.addressof(items[i])))
        return inp, OutEvents(None, fn(BOOL, P, P)(push))

    def set(self, values):
        """Sets {parameter id: value} as a host does with the audio stopped, and runs what that asks for."""
        events = [ParamEvent(header(PARAM_VALUE, ParamEvent), p, None, -1, -1, -1, -1, v) for p, v in values.items()]
        inp, out = self.events(events)
        self.ext("clap.params", Params).flush(self.p, c.addressof(inp), c.addressof(out))
        self.main()

    def main(self):
        for _ in range(100):
            if not self.wants_main:
                break
            self.wants_main = False
            self.plugin.on_main_thread(self.p)

    def contexts(self):
        """The state facility of a plugin with sound contexts, which Oscairn saves in place of clap.state; or None."""
        ext = self.ext("oscairn.sound-contexts/draft-5", Contexts)
        return ext.state.contents if ext and ext.state else None

    def save(self, plain=False):
        """The plugin's state as Oscairn keeps it; plain: in the form of clap.state."""
        out = bytearray()

        def write(_, buf, size):
            out.extend(c.string_at(buf, size))
            return size
        stream = Stream(None, fn(c.c_int64, P, P, c.c_uint64)(write))
        if not (not plain and self.contexts() or self.ext("clap.state", State)).save(self.p, c.addressof(stream)):
            raise RuntimeError(f"{self.id}: state.save failed")
        return bytes(out)

    def load(self, state, plain=False):
        """Loads a state as save() gives it; plain: one in the form of clap.state."""
        at = 0

        def read(_, buf, size):
            nonlocal at
            part = state[at:at + size]
            c.memmove(buf, part, len(part))
            at += len(part)
            return len(part)
        stream = Stream(None, fn(c.c_int64, P, P, c.c_uint64)(read))
        if not (not plain and self.contexts() or self.ext("clap.state", State)).load(self.p, c.addressof(stream)):
            raise RuntimeError(f"{self.id}: refuses the state")
        self.main()

    def render(self, frames, notes=(), audio=None, tempo=120.0, pedal=False):
        """The main output, (left, right) arrays of `frames` floats; a note effect's: the notes it plays. `notes`:
        [(frame, on, key, velocity)], or with a MIDI channel (0 to 15) after them; `audio`: (left, right) into the main input;
        `pedal`: the sustain pedal is down from the start."""
        if not self.active:
            render = self.ext("clap.render", Render)
            if render and render.set:
                render.set(self.p, CLAP_RENDER_OFFLINE)
            if not (self.plugin.activate(self.p, RATE, 1, BLOCK) and self.plugin.start(self.p)):
                raise RuntimeError(f"{self.id}: cannot be activated")
            self.active = True
        self.main()
        ins, outs = self.ports(True), self.ports(False)

        def buffers(ports):
            store = [[(c.c_float * BLOCK)() for _ in range(p["channels"])] for p in ports]
            pointers = [(P * len(s))(*(c.addressof(x) for x in s)) for s in store]
            return store, pointers, (Buffer * max(1, len(ports)))(
                *(Buffer(c.addressof(q), None, len(s), 0, 0) for q, s in zip(pointers, store)))
        in_store, _keep_in, in_bufs = buffers(ins)
        out_store, _keep_out, out_bufs = buffers(outs)
        left, right, sent = array.array("f"), array.array("f"), []
        notes = sorted(notes, key=lambda n: n[0])
        for start in range(0, frames, BLOCK):
            n = min(BLOCK, frames - start)
            events = [NoteEvent(header(NOTE_ON if on else NOTE_OFF, NoteEvent, at - start), -1, 0, *(channel or [0]), key, velocity)
                      for at, on, key, velocity, *channel in notes if start <= at < start + n]
            if pedal and start == 0:
                events.insert(0, MidiEvent(header(MIDI, MidiEvent), 0, (0xB0, 64, 127)))
            if audio and ins:
                for channel, source in zip(in_store[0], audio):
                    channel[:n] = source[start:start + n]
            played = []
            inp, out = self.events(events, played)
            beats = start / RATE * tempo / 60
            transport = Transport(header(9, Transport), 1 | 2 | 4 | 8 | 16, int(beats * 2**31), int(start / RATE * 2**31), tempo, 0,
                                  (c.c_int64 * 4)(), int(beats // 4 * 4 * 2**31), int(beats // 4), 4, 4)
            block = Process(start, n, c.addressof(transport), c.addressof(in_bufs), c.addressof(out_bufs), len(ins), len(outs),
                            c.addressof(inp), c.addressof(out))
            if self.plugin.process(self.p, c.addressof(block)) == 0:
                raise RuntimeError(f"{self.id}: process failed")
            self.main()
            sent += [(start + time, on, key, velocity) for time, on, key, velocity in played]
            if outs:
                left.extend(out_store[0][0][:n])
                right.extend(out_store[0][-1][:n])
        return (left, right) if outs else sent


def measure(audio):
    """(rms, peak, every sample finite) of (left, right)."""
    total = peak = 0.0
    finite = True
    for channel in audio:
        for x in channel:
            if not math.isfinite(x):
                finite = False
                continue
            total += x * x
            peak = max(peak, abs(x))
    return math.sqrt(total / max(1, sum(len(ch) for ch in audio))), peak, finite
