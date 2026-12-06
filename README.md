# MHW Monster Viewer

A static web app: the MH World (Iceborne) monsters in 3D, from the game's own models, skeletons and textures, and
their motions. Forked from the MHFU Monster Viewer (`C:\Coding Repos\mhfu-monster-viewer`), itself a cut-down
MHGU Monster Viewer, so the panels, camera bar, Lighting, Camera, Effects, capture, Save / Open and themes are the
MHGU viewers'.

## Build and run

```
python ..\tools\convert.py            # game files (..\raw\em) -> ..\conv\monster\<emNNN_VV>\
python ..\tools\convert_anim.py       # motions (..\raw\em\..\mot) -> ..\conv\monster\<emNNN_VV>\mot\
python scripts\build_viewer.py        # ..\conv\monster -> docs\  (--only em001_00,...  --max 2048; default 1024)
python dev\serve.py                   # http://localhost:5660
```

`docs\` is the whole app: `index.html`, `render\*.js`, `monsters.json`, `models\monsters\*.glb`, `tex\*.webp`,
`poses\monsters\<key>\<list>.glb` (the motions).
The data pipeline and what is READ / INFERRED are in `..\CLAUDE.md` (in the extraction folder, not in this repo).

## Published

https://armoredraven17.github.io/mhw-monster-viewer/ (GitHub Pages, deployed by `.github/workflows/deploy-pages.yml`
on every push to `master`).

A Pages site may be no larger than 1 GB, and the motions alone are 4.4 GB, so they are split off (a test of the setup
for the other new-generation apps). This repo holds the page, models and textures (textures capped at 1024 px, about
0.76 GB). `scripts\publish_split.py` packs the motions by monster into `mhw-monster-viewer-motions-1` .. `-5`, each its
own Pages site under 0.9 GB, and writes `docs\motion-sites.json`. Served from anywhere but this machine, the page reads
each monster's motions from its site (Pages allows any origin); served locally it reads `docs\poses`, which git
ignores.

```
python scripts\build_viewer.py             # rebuild docs\ (motions land in docs\poses)
python scripts\publish_split.py plan       # assign monsters to motion sites, write docs\motion-sites.json
python scripts\publish_split.py push       # stage + commit each motion repo (..\MHW-Motion-Sites), create, push
git add -A; git commit; git push           # then this repo
```

A monster keeps its motion site across runs; a new one goes to the first site with room, else a new site.

See [NOTICE.md](NOTICE.md) for the game-content notice and credits.

## AI Use

Anthropic's [Claude Code](https://claude.com/claude-code) was used for decoding the game files, extracting assets,
code generation and code assistance. However, this app was manually reviewed, tested, validated and revised by me.

## What MHW's data feeds, and what it does not yet

- Monster list: every monster model folder, 96 in all; names from the game text (`em_names_eng.gmd`). Five
  folders the text files under another label (Brute Tigrex, Savage Deviljho, Tzitzi-Ya-Ku, Behemoth, Hornetaur) are
  named through the game's own monster number; how that number picks its entry is inferred. Large / Small is the file prefix (em / ems), not a flag read from the game.
  The game's ems062 folders are structures and barrels, not monsters, and are left out.
- Species Type: each large monster's Hunter's Notes record (`common\note\em_note.emi`, by the internal id in its
  `data\*.dtt_bsc`), named from `cm_note_eng.gmd`; which name goes with which code is INFERRED (`..\tools\emnote.py`).
  World's files give small monsters no species (no notes record, no other field found), so they sit under one
  "All" entry for now.
- Parts: one row per mesh group of the model, by id. The damage-overlay meshes are the effect layers, off at spawn.
  Switching off the tail's group (100) lays the cut tail beside the monster, as GU's Severed option does.
- Parts at spawn: each row opens as the monster spawns in the game, read from the model's mesh-part file
  (`mod\emNNN_VV.mpi`, its state 0): Tobi-Kadachi's torn membranes, spikes and charged fur, for one, open off. A
  part the spawn state leaves to the game's code is taken as off (inferred); every row can still be switched.
- Floor: the grid lies where the skin's lowest point rests through the playing clip, so a tail swing or a leap passes
  below or above it rather than lifting the monster off it.
- Animation: every motion list of the model folder, by file name; clips by slot number, at 60 frames a second.
- The view centres on the body's bulk (a viewer construct), not on the model's origin.
- Icons: the game's Hunter's Notes icons, beside the Monster dropdown and on the theme swatches (the family's
  colours, World monsters on them).
- Eyes: the eye's reflection shell is drawn as an added reflection, and the closed-eyelid mesh (group 90) opens off.
- Slime: Brachydios' and Raging Brachydios' slime, drawn with their own shaders' formulas (read from the game's
  compiled shaders); the Parts panel sets the eight slime weights the game sets in play.
- Hit Zones: the game's own hit zones, as a chart and a heat map on the model (cut, impact, shot, the five elements,
  stun, exhaust), with the kinsect extract colours and each part's stagger value. A row's name draws that zone's
  collision shapes on the monster. Monsters with more than one set of zones list them as Table 1, 2 ...; which
  game state each is has not been read. Rows are numbered until they are named. Stun / exhaust and the extract
  colours are inferred from the values.
- Not decoded yet: part breaks (the Break column reads a dash).
- Shading is not the game's: albedo and normal maps under generic lighting (the slime aside); alpha cut and overlay
  blending from the material record (INFERRED).
