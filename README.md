# Oscairn Factory Library (`org.oscairn.factory-library`)

The official starter sound pack for [Oscairn](https://oscairn.org): curated, effects-dressed bread-and-butter **Sounds**, gig-ready **Performances** (splits & layers), and a starter **Setlist** covering all official Oscairn instruments and effects.

## How it works
- **Recipe-driven**: every Sound and Performance lives in git as a human-readable recipe (named parameters, effect chains, splits/layers, arpeggiator phrases) — no opaque binary blobs.
- **Built against real published plugins**: CI downloads the pinned official `.clap` builds from `packages.oscairn.org`, generates authentic binary CLAP states, runs audio sanity checks (non-silent, finite, no clipping), and packs the Format 4 `.olib` library archive.
- **Self-contained & open**: uses only built-in neutral `Oscairn` models and open-licensed samples so anyone can install and play with zero proprietary downloads.

## License

MIT License — see [LICENSE](LICENSE).
