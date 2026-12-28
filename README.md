# Oscairn Factory Library (`org.oscairn.factory-library`)

The official starter sound pack for [Oscairn](https://oscairn.org): 148 effects-dressed **Sounds**, 175 **Performances**
(148 standalone Sound Performances, 26 multi-part splits, layers and arpeggios with reverb and delay sends, and
**Chapel Hymn Organ** with its eight Scenes), 5 acoustic **Piano Models** (`.opiano-model`), 5 **Electric Piano Models** (`.oep-model`), 4 **Tonewheel Organ Models** (`.ovoicing`), and the
**Factory Showcase** Setlist, for all nine official Oscairn plugins.

## How it works
- **Recipes, not blobs**: each Sound, Performance and Setlist is a JSON file under `recipes/`, with the plugins'
  parameters by name; arpeggio phrases are `recipes/phrases/*.ophr`. Sampled instruments are fetched from pinned
  CC0-1.0 upstream repositories listed in [`tools/sample-sources.json`](tools/sample-sources.json) (with SHA-256
  verification) and packed to 48 kHz `.osp`/`.owf` waveforms by `tools/sample_catalog.py`.
- **Real plugins**: `tools/build.py` downloads the official signed packages that `release.json` pins by commit and
  SHA-256 (from the [oscairn/packages](https://github.com/oscairn/packages) repository), loads each plugin, sets it as
  the recipe says and saves its own CLAP state. It then plays every Sound and Performance from those states and refuses
  one that is silent, not finite or over full scale. A Performance with an electric piano or clavinet, or with a recipe that says
  `"two_handed": true`, also gets two-handed chords at full velocity under the sustain pedal, and has to stay under 0.95 of
  full scale.
- **Self-contained**: every plugin uses either its built-in Oscairn model or an official Oscairn model item shipped in
  this library (`recipes/models/piano/*.opiano-model`, `recipes/models/ep/*.oep-model`, `recipes/models/organ/*.ovoicing`), and the build refuses a state naming a maker's model.

## Building
Needs Python 3 (CI uses 3.13), git and a Rust toolchain, on macOS or Linux.

```sh
tools/get-tools.sh       # builds oscairn-sign and samplepack at the pinned commits, once
python3 tools/build.py   # build/tree and dist/ (--no-pack: only the tree)
python3 tools/check.py   # the Performance schema and the package importer's checks (needs jsonschema)
```

`dist/` gets `oscairn-factory-library.olib` (an unsigned Format 4 package), its tree as
`oscairn-factory-library.zip`, `oscairn-release.json` and `licenses.tar.gz`. A `v*` tag matching `release.json`'s
version publishes them as a GitHub release.

## Writing a recipe
- A parameter is `"Name"`, `"Module/Name"` where several modules have that name, or `"id Name"`. A choice is its label
  (`"Type": "Hall"`), any other value the plugin's own number. An unknown name or a value out of range stops the build.
- `patch` holds what a plugin's parameters do not reach: Oscairn VA's patch values, or the Sampler's element parameters.
- A Sampler recipe's `layers` sound together on every key, each with its own `patch` over the recipe's (`amp_pan`, `fine`...)
  and, if it names one, its own `instrument`; drum kits cannot be layers.
- `wheel` gives a Sound's Mod Wheel its own targets in place of the usual ones: each parameter with where it ends, 0.5 being
  no change and 0.6 a tenth of its range up. `"two_handed": true` asks for the two-handed chords.
- Up to two insertion `effects` follow the instrument. A Performance's `buses` are effects its parts send to; a part's
  `keys` are its zone and its `arpeggio` names a phrase.
- A Performance's `knobs` come first on its six knobs, each a `name` and a `param` of the Sound of one `part` (1 is the first);
  part levels, Brightness and the sends take the rest. They need more than one part, or a bus.
- A Performance of one part can have `scenes`, each a `name` and the switches (an organ's stops and couplers) that are `on` in
  it; a switch another scene names is off. The first must be the Sound as it loads. Knobs keep their place across scenes.

## Sample Sources & Credits

Audio samples and piano onset residuals packaged in the Oscairn Factory Library come from **CC0-1.0 Universal**,
**The Unlicense**, and **CC-BY-3.0** upstream sources. Full license text and attribution notices are in
[`LICENSE-SAMPLES`](LICENSE-SAMPLES).

| Source | Upstream Repository | License | Instruments |
| --- | --- | --- | --- |
| **Salamander Grand Piano V3** (Alexander Holm) | [sfzinstruments/SalamanderGrandPiano](https://sfzinstruments.github.io/pianos/salamander/) | [CC-BY-3.0](https://creativecommons.org/licenses/by/3.0/) | Concert Grand piano model (48 ms onset residuals) |
| **Versilian Studios Chamber Orchestra 2 CE (VSCO 2 CE)** | [sgossner/VSCO-2-CE](https://github.com/sgossner/VSCO-2-CE) | [CC0-1.0](https://github.com/sgossner/VSCO-2-CE/blob/440300901dfe9275fd84e0b7763af1f8443ae62e/LICENSE) | Orchestral Strings, Concert Harp, Acoustic Upright Bass, Orchestral Brass, Solo Flute, Concert Marimba, Xylophone, Glockenspiel |
| **Versilian Community Sample Library (VCSL)** | [sgossner/VCSL](https://github.com/sgossner/VCSL) | [CC0-1.0](https://github.com/sgossner/VCSL/blob/c1ea7bcc3c7309650ab0da9d15c9cd1fbc4a4c7e/LICENSE) | Vibraphone, Studio Upright piano model (43 ms onset residuals) |
| **Versilian Studios & Karoryfer Virtuosity Drums** | [sfzinstruments/virtuosity_drums](https://github.com/sfzinstruments/virtuosity_drums) | [CC0-1.0](https://github.com/sfzinstruments/virtuosity_drums/blob/9f04cf9a734527edfbb0a4eee1f674e45bbf71bc/LICENSE) | Acoustic Drum Kit, Jazz Drum Kit |
| **FreePats Electric Bass YR** | [freepats/electric-bass-YR](https://github.com/freepats/electric-bass-YR) | [CC0-1.0](https://github.com/freepats/electric-bass-YR/blob/8dcb7ea9116f417273ef8c030d15e7b3aa654301/LICENSE.txt) | Fingered Electric Bass, Picked Electric Bass |
| **FreePats Spanish Classical Guitar** | [freepats/spanish-classical-guitar](https://github.com/freepats/spanish-classical-guitar) | [CC0-1.0](https://github.com/freepats/spanish-classical-guitar/blob/6f4eb1b092acc88f5448cea1a0001bd07b971af8/LICENSE) | Nylon Classical Guitar |
| **FreePats Electric Guitar FSBS Clean** | [freepats/electric-guitar-FSBS-clean](https://github.com/freepats/electric-guitar-FSBS-clean) | [CC0-1.0](https://github.com/freepats/electric-guitar-FSBS-clean/blob/192cf0d9bf2c4ba6ead8e3524ba3f78818e4fe91/LICENSE.txt) | Clean Electric Guitar, Overdriven Rock Guitar |
| **FreePats Synthesizer Percussion** | [freepats/synthesizer-percussion](https://github.com/freepats/synthesizer-percussion) | [CC0-1.0](https://github.com/freepats/synthesizer-percussion/blob/39bbabce8e0e10aa259d5d94fca329f668733185/LICENSE) | Electronic 808 Kit, Acoustic Drum Kit (clap) |
| **FreePats Synth Pad Choir** | [freepats/synth-pad-choir](https://github.com/freepats/synth-pad-choir) | [CC0-1.0](https://github.com/freepats/synth-pad-choir/blob/b801f7fc3eee44f575cd480750aea4f6a16a07a9/LICENSE.txt) | Synth Choir |
| **FreePats Timpani** | [freepats/timpani](https://github.com/freepats/timpani) | [CC0-1.0](https://github.com/freepats/timpani/blob/21e505407fc6c43bdaa801ce57ff6a3a16dbe8b0/LICENSE.txt) | Concert Timpani |
| **FreePats Tubular Bells** | [freepats/tubular-bells1](https://github.com/freepats/tubular-bells1) | [CC0-1.0](https://github.com/freepats/tubular-bells1/blob/7809b71545dab785a424280c67642a4b8c7b1cdd/LICENSE.txt) | Tubular Bells |
| **Jeff Learman jSteelDrum** | [sfzinstruments/jlearman.SteelDrum](https://github.com/sfzinstruments/jlearman.SteelDrum) | [Unlicense](https://github.com/sfzinstruments/jlearman.SteelDrum/blob/dc15a36ad69a43b0d240fcbd0cc78fbc61b2b47e/LICENSE) | Steel Drums |
| **Oscairn Procedural Drum Synthesis** | [`tools/sample_catalog.py`](tools/sample_catalog.py) | [CC0-1.0](LICENSE-SAMPLES) | Electronic 909 Kit, 808 Cowbell |

## License
The recipes, phrases and tools: MIT ([LICENSE](LICENSE)). The packaged samples and onset residuals: CC0-1.0, CC-BY-3.0 & Unlicense ([LICENSE-SAMPLES](LICENSE-SAMPLES)).
