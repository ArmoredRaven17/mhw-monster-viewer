# Notices and attribution

## Game content

Monster Hunter: World, Monster Hunter World: Iceborne, and all of their models, textures, animations and data are
© CAPCOM CO., LTD. All rights reserved.

This is an unofficial, non-commercial fan project. It is not affiliated with, endorsed by, or supported by Capcom.
All game assets were extracted from a personally owned copy of the game (the PC release) and are shown for reference
only. The MIT license in [LICENSE](LICENSE) covers this project's own code, not the game's content.

## Where the data comes from

The extraction and conversion tools (`MHW-Extract\tools`: the chunk unpacker and its Oodle Kraken decoder, and the
PKG, MOD3, MRL3, TEX, LMT, GMD, dtt_epg and .col readers) are this project's own code, written from the game's own
files. None of the game's files, keys or decrypted program code are in this repository.

## Hosting

The page, models and textures are served from this repository. The motions are served from the companion
repositories `mhw-monster-viewer-motions-1` .. `-5` (see `docs/motion-sites.json` and `scripts/publish_split.py`),
because a GitHub Pages site may hold at most 1 GB.

## Tools used to build this

- **three.js** — rendering, `GLTFLoader`, `OrbitControls`, `SkeletonUtils`. https://threejs.org
- **Pillow**, **NumPy** — texture conversion and model processing.

## Assets

The monster icons are the game's own Hunter's Notes icons. The font and the UI textures are shared with the sibling
MHGU, MH3U, MH4U and MHFU fan apps.

## Code

The viewer is a fork of the **MHFU Monster Viewer**, itself from the MH4U, MH3U and MHGU Monster Viewers, by the same
author; its render modules began as copies of those projects' files and are maintained here independently.

## AI Use

Anthropic's [Claude Code](https://claude.com/claude-code) was used for decoding the game files, extracting assets,
code generation and code assistance. However, this app was manually reviewed, tested, validated and revised by me.
