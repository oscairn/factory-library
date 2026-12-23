# Oscairn Factory Library (`org.oscairn.factory-library`)

The official starter sound pack for [Oscairn](https://oscairn.org): 30 effects-dressed **Sounds**, 14 **Performances**
(splits, layers and arpeggios with reverb and delay sends) and the **Factory Showcase** Setlist, for all nine official
Oscairn plugins.

## How it works
- **Recipes, not blobs**: each Sound, Performance and Setlist is a JSON file under `recipes/`, with the plugins'
  parameters by name; arpeggio phrases are `recipes/phrases/*.ophr`. The drum, string, choir and harp samples are
  computed by `tools/samples.py`.
- **Real plugins**: `tools/build.py` downloads the official signed packages that `release.json` pins by commit and
  SHA-256 (from the [oscairn/packages](https://github.com/oscairn/packages) repository), loads each plugin, sets it as
  the recipe says and saves its own CLAP state. It then plays every Sound and Performance from those states and refuses
  one that is silent, not finite or over full scale.
- **Self-contained**: every plugin uses a model it has built in, and the build refuses a state naming a maker's model.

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
- Up to two insertion `effects` follow the instrument. A Performance's `buses` are effects its parts send to; a part's
  `keys` are its zone and its `arpeggio` names a phrase.

## License
The recipes, phrases and tools: MIT ([LICENSE](LICENSE)). The generated samples: CC0 1.0 ([LICENSE-SAMPLES](LICENSE-SAMPLES)).
