r"""Build the MHW Monster Viewer's data from the converted game files.

    python ..\tools\convert.py                  # em\*.mod3 -> ..\conv\monster\<emNNN_VV>\
    python scripts/build_viewer.py              # conv -> docs/
    python scripts/build_viewer.py --only em001_00,em002_00
    python scripts/build_viewer.py --max 2048   # texture size cap (default 1024: the published site's 1 GB Pages cap)

Reads  ..\conv\monster\<key>\  model.glb, <part>.glb, tex\*.png, manifest.json (tools\convert.py)
       ..\raw\common\text\em_names_eng.gmd   the game's English monster names
       ..\raw\common\note\em_note.emi, ..\raw\em\*\*\data\*.dtt_bsc, cm_note_eng.gmd   species (tools\emnote.py)
Writes docs/:
  models/monsters/<key>[_<part>].glb   the model, its textures taken out (they ship once, as WebP);
                                       the default scene is the one WITH the damage-overlay meshes,
                                       which the page shows and hides itself
  tex/<md5[:16]>.webp                  each unique texture once: albedo lossy q90 (exact), normal lossless
  monsters.json                        the monster list (see `_about` inside for what is read and what is not)

What is READ and what is INFERRED is the converter's (MHW-Extract\CLAUDE.md); this script only repackages.
"""
import argparse, datetime, hashlib, io, json, os, re, sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
EXTRACT = os.path.dirname(REPO)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(EXTRACT, 'tools'))
from glbtools import glb_read, glb_write, joints_of, bone_nodes
import emnote
import gmd
import mod3
import mpi

CONV = os.path.join(EXTRACT, 'conv', 'monster')
NAMES_GMD = os.path.join(EXTRACT, 'raw', 'common', 'text', 'em_names_eng.gmd')
DOCS = os.path.join(REPO, 'docs')
MODELS = os.path.join(DOCS, 'models', 'monsters')
TEX = os.path.join(DOCS, 'tex')
KEY_RE = re.compile(r'^(ems?)(\d{3})_(\d{2})$')
# em numbers whose folders are not monsters (Raven, 2026-12-05: "ems62 are non-monsters, they are structures or
# barrels"); the game text names none of them. LEFT OUT of the viewer (Raven, 2026-12-05: "Remove objects, this is a
# monster viewer not a model viewer"): not built, and dropped from monsters.json. Their converted models stay in conv\.
OBJECTS = {'ems062'}


# ATTACHED MODELS (2026-12-07). A model folder's other .mod3 files are loose pieces -- a cut tail, a thrown rock --
# and the page keeps them out of sight (`parts`). These are not: they are worn by the body, drawn with it and moved
# by its bones (monsters.json part `attach`, with the part's `joints` renumbered to the body's bones: attach_joints).
#   em106_00 kazan  Zorah Magdaros' volcano shell (kazan = volcano). READ: 157 of its 162 bone ids are the body's;
#                   every drawn vertex hangs on bones 190-194, whose bind matrices are the body's to the last digit;
#                   the collision file's hurt groups damage_shell_all / _kakouLeft / _kakouRight (the shell and its
#                   two vents) hang on those same body bones, where the shell's meshes are. INFERRED: that the game
#                   draws it on the body at all times (the code that mounts it is not read; it is two thirds of the
#                   monster's vertices and the body has no back under it).
ATTACHED = {('em106_00', 'kazan'): 'the volcano shell: its vertices hang on the body’s own bones 190-194 (same bone '
                                   'ids and bind matrices), where the collision file puts the shell’s hit zones'}


def attach_joints(man, part):
    """An attached piece's skin joints as the page's joint table, addressed by the BODY's bone index (the body's
    nodes are "<index>:<index>", so that index is its global id): a piece bone takes the body bone with the same
    MOD3 bone id where their bind-pose world matrices agree (0.01 cm); any other is left undriven (gid None) and
    rides its parent. Returns (joints, n matched, n of the piece's bones)."""
    raw = os.path.join(EXTRACT, 'raw')
    body = mod3.Mod3(os.path.join(raw, man['models']['model']['source']['mod3'].replace('/', os.sep)))
    piece = mod3.Mod3(os.path.join(raw, man['models'][part]['source']['mod3'].replace('/', os.sep)))
    bw, pw = np.asarray(body.world()), np.asarray(piece.world())
    by_id = {b['id']: i for i, b in enumerate(body.bones)}
    out, hit = [], 0
    for i, b in enumerate(piece.bones):
        j = by_id.get(b['id'])
        ok = j is not None and float(np.abs(pw[i] - bw[j]).max()) < 0.01
        hit += ok
        out.append({'gid': j if ok else None, 'leaf': True})
    return out, hit, len(piece.bones)


def drop_objects(mons):
    """monsters.json's entries less the OBJECTS folders."""
    out = [m for m in mons if m['em'] not in OBJECTS]
    for m in out:
        m.pop('object', None)
    gone = [m['id'] for m in mons if m['em'] in OBJECTS]
    if gone:
        print('objects left out: %s' % ', '.join(gone))
    return out
# SPAWN PARTS (Raven, 2026-12-05: "ensure the parts that are on by default are the default state for the monster").
# Which mesh groups a monster shows at spawn is its mesh-part file's state 0 (tools\mpi.py, READ); a set that state
# leaves alone starts hidden unless it holds the body (INFERRED, see mpi.py). One override, INFERRED: Tobi-Kadachi's
# membrane comes in three stages, groups 1, 2, 3 (no shared vertices; 1938, 2533, 2419 vertices: whole, then torn),
# and no state of em109_00 sets them; Viper Tobi-Kadachi's own reset state (em109_01 state 101) shows 1 and hides 2
# and 3, so both start with 1.
SPAWN_SHOW = {'em109_00': {1: 'the whole membrane (Viper Tobi-Kadachi’s reset state shows it, and hides its torn '
                                'stages 2 and 3)'},
              'em109_01': {1: 'the whole membrane (this model’s reset state, 101, shows it, and hides its torn '
                                'stages 2 and 3)'}}


def spawn_parts(m):
    """Mark the mesh groups the monster's spawn state hides (`spawnOff`, with `spawnWhy`) on its monsters.json entry.
    Group 90 keeps the eyelid test's verdict (eyelid_group): where it is not the eye cover it stays on."""
    em, vv = m['id'].split('_')
    path = os.path.join(EXTRACT, 'raw', 'em', em, vv, 'mod', m['id'] + '.mpi')
    m['spawnSource'] = None
    if not os.path.exists(path):
        return
    r = mpi.spawn(path)
    if r is None:
        return
    shown, hidden, how = r
    force = SPAWN_SHOW.get(m['id'], {})
    m['spawnSource'] = 'raw\\em\\%s\\%s\\mod\\%s.mpi state 0' % (em, vv, m['id'])
    for g in m.get('meshGroups') or []:
        gid = g['id']
        if gid in force:
            g.pop('spawnOff', None)
            g['spawnWhy'] = 'on at spawn: ' + force[gid] + ' (INFERRED)'
        elif gid == 90:
            if g.get('spawnOff'):
                g['spawnWhy'] = 'off at spawn: it covers the eyes (taken as the closed eyelids)'
        elif gid in hidden:
            g['spawnOff'] = True
            g['spawnWhy'] = ('off at spawn: the spawn state hides it (mesh-part file)' if how.get(gid) == 'read' else
                             'off at spawn: the spawn state leaves it to the game’s code, taken as off (INFERRED)')
        elif gid in shown:
            g.pop('spawnOff', None)
            g['spawnWhy'] = 'on at spawn: the spawn state shows it (mesh-part file)' if how.get(gid) == 'read' else \
                            'on at spawn: the body'


def id_text_index(mid):
    """The em_names_eng.gmd string index of internal monster id `mid`'s name (its description follows it), or None.
    INFERRED by fit, 2026-12-05: on every one of the 89 folders the text names by label, the name's string index is
    2 x id for ids 0-56 and 2 x id + 4 from id 61 (four filler strings sit between: DUMMY000003-08, EMXXX and an
    unlabelled one). No id -> text table was found in the exe (searched as u16 / u32 at every stride to 128); ids
    57-60 fall in the filler and get none."""
    if mid is None:
        return None
    if 0 <= mid <= 56:
        return 2 * mid
    if mid >= 61:
        return 2 * mid + 4
    return None


NO_NAME = {'Unavailable', 'Unknown', 'Invalid Message', ''}


def apply_id_names(mons, labels):
    """Names for the folders whose own label is not in the game text (em120_00 is filed as EM107_01, em121_00 as
    EM121_01, ems005_01 as EMS005, em032_01 / em043_05 as EM_TEST_00002 / EM_TEST_00001): the text entry of the
    folder's internal id (dtt_bsc, READ) by id_text_index (INFERRED). Filler text ('Unavailable') names nothing."""
    by_index = {v: k for k, v in gmd.label_index(NAMES_GMD).items()}
    got = []
    for m in mons:
        if m.get('name'):
            continue
        mid = emnote.monster_id(m['id'])
        lab = by_index.get(id_text_index(mid))
        name = labels.get(lab) if lab else None
        if not name or name in NO_NAME:
            continue
        m.update(name=name, nameRom=name, nameLabel=lab,
                 nameSource='em_names_eng.gmd %s, by the folder’s internal id %d (dtt_bsc; the id -> text rule is '
                            'INFERRED)' % (lab, mid))
        got.append('%s %s' % (m['id'], name))
    print('names by internal id: %s' % (', '.join(got) or 'none'))


def about_names(ab):
    """monsters.json _about, with the name-by-id rule stated."""
    ab['not_read'] = ab['not_read'].replace('motion names, part breaks, hit zones.', 'motion names, part breaks '
                                            '(hit zones: hitzones.json).')
    ab['not_read'] = ab['not_read'].replace(' Folders whose label is not in the game text carry name null and show '
                                            'their id.', '')
    ab['not_read'] = ab['not_read'].replace(' The ems062 objects carry name null and show their id.', '')
    ab['not_read'] = ab['not_read'].replace('(ems062: Raven’s word, listed under Objects)',
                                            '(ems062, structures and barrels: Raven’s word; left out of the viewer)')
    note = (' Folders whose own label is not in the text take the text entry of their internal id (dtt_bsc): string '
            '2 x id, 2 x id + 4 from id 61 (fits all 89 folders named by label; no table found in the exe).')
    if note not in ab['inferred']:
        ab['inferred'] += note
    return ab


def name_label(key, labels):
    """The game text's label for a model folder: EMnnn_vv where the text has it (EM001_01, EMS063_00), else EMnnn
    for variant 00 (EM001 for em001_00). EMS alike. READ from em_names_eng.gmd's own labels: every name label there
    is EM/EMS + id, some with _VV (always on a variant, sometimes on _00 too)."""
    kind, num, sub = KEY_RE.match(key).groups()
    base = kind.upper() + num
    full = base + '_' + sub
    return full if full in labels or sub != '00' else base


def webp(job):
    """(png path, kind, max side) -> (pooled name, w, h, bytes). Albedo lossy q90 with exact=True (the RGB under
    alpha 0 is kept), normal lossless: the GU viewers' rule. A texture over `max` is downsized (Lanczos)."""
    src, kind, cap = job
    raw = open(src, 'rb').read()
    h = hashlib.md5(raw + ('|%s|%d' % (kind, cap)).encode()).hexdigest()[:16]
    name = 'tex/%s.webp' % h
    out = os.path.join(DOCS, name)
    im = Image.open(io.BytesIO(raw))
    w0, h0 = im.size
    if not os.path.exists(out):
        if max(w0, h0) > cap:
            k = cap / max(w0, h0)
            im = im.resize((max(1, round(w0 * k)), max(1, round(h0 * k))), Image.LANCZOS)
        if kind == 'normal':
            im.convert('RGB').save(out, 'WEBP', lossless=True, method=4)
        else:
            im.save(out, 'WEBP', quality=90, exact=True, method=4)
    return name, w0, h0, os.path.getsize(out)


def _acc(js, bin_, i):
    """Accessor i as a numpy array (float32 VEC3 or an index scalar)."""
    a = js['accessors'][i]
    bv = js['bufferViews'][a['bufferView']]
    dt = {5126: np.float32, 5125: np.uint32, 5123: np.uint16, 5121: np.uint8}[a['componentType']]
    nc = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}[a['type']]
    isz = np.dtype(dt).itemsize
    off = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    return np.array(np.ndarray((a['count'], nc), dt, bin_, off, (bv.get('byteStride', isz * nc), isz)))


def spawn_geometry(js, bin_):
    """The meshes drawn at spawn (mesh flag bit 1): their area-weighted surface centroid, the viewer's 'bulk'
    point, and each mesh group's z extent. A VIEWER CONSTRUCT measured on the bind pose, not a game value: the
    page puts the bulk point at the grid centre and aims the camera there, so a long tail or wide wings do
    not push the body off the middle of the view (Raven, 2026-12-04: "Move models so the bulk of the model is
    in the center")."""
    cs, ws, gz = [], [], {}
    for nd in js.get('nodes', []):
        x = nd.get('extras') or {}
        if 'mesh' not in nd or not (x.get('flags', 2) & 2):
            continue
        for prim in js['meshes'][nd['mesh']]['primitives']:
            P = _acc(js, bin_, prim['attributes']['POSITION'])
            T = P[_acc(js, bin_, prim['indices']).reshape(-1, 3)]
            cs.append(T.mean(1))
            ws.append(np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1) / 2)
            lo, hi = gz.get(x.get('group', 0), (1e9, -1e9))
            gz[x.get('group', 0)] = (min(lo, float(P[:, 2].min())), max(hi, float(P[:, 2].max())))
    if not cs:
        return None, gz, 0.0
    c, w = np.concatenate(cs), np.concatenate(ws)
    bulk = (c * w[:, None]).sum(0) / max(w.sum(), 1e-12)
    return [round(float(v), 3) for v in bulk], gz, float(w.sum())


ICONS_RAW = os.path.join(EXTRACT, 'raw', 'ui', 'note', 'tex', 'micon')
ICONS = os.path.join(DOCS, 'assets', 'MonsterIcons')


def publish_icons():
    """The Hunter's Notes monster icons (ui\\note\\tex\\micon\\<emNNN[_VV]>_ID.tex, 512 px BC7, READ) ->
    assets/MonsterIcons/MHW-<emNNN[_VV]>_Icon.webp at 144 px, the GU icons' size. Returns the stems written."""
    import tex
    os.makedirs(ICONS, exist_ok=True)
    out = []
    for fn in sorted(os.listdir(ICONS_RAW)) if os.path.isdir(ICONS_RAW) else []:
        if not fn.endswith('_ID.tex'):
            continue
        stem = fn[:-len('_ID.tex')]
        dst = os.path.join(ICONS, 'MHW-%s_Icon.webp' % stem)
        if not os.path.exists(dst):
            im, _ = tex.decode(os.path.join(ICONS_RAW, fn))
            im.convert('RGBA').resize((144, 144), Image.LANCZOS).save(dst, 'WEBP', quality=90, exact=True, method=4)
        out.append(stem)
    return out


def icon_for(key, stems):
    """A model folder's icon: its own (em001_01 -> em001_01), or for variant 00 the bare id (em001_00 -> em001).
    READ: the icon files are named that way. None when the game has no icon for the folder."""
    kind, num, sub = KEY_RE.match(key).groups()
    for s in ('%s%s_%s' % (kind, num, sub),) + (('%s%s' % (kind, num),) if sub == '00' else ()):
        if s in stems:
            return 'assets/MonsterIcons/MHW-%s_Icon.webp' % s
    return None


def eyelid_group(js):
    """Group 90 when it is the closed-eye cover: a mesh in the body material lying on the eye meshes (FakeEye_Mt).
    INFERRED (census 2026-12-05): group 90 is one small mesh on 75 models, centred at the front of the head; on every
    model with FakeEye_Mt meshes its box centre is the eyes' (on 12 it is the eyeball mesh's own vertex count), and
    drawn it hides the eyes behind lid skin. The game's own switch (which state shows it) is not read. Models
    without an eye mesh keep it: there it may be the only eye drawn."""
    def box(mi):
        lo, hi = np.full(3, 1e9), np.full(3, -1e9)
        for p in js['meshes'][mi]['primitives']:
            a = js['accessors'][p['attributes']['POSITION']]
            lo, hi = np.minimum(lo, a['min']), np.maximum(hi, a['max'])
        return lo, hi
    eye, lid = None, None
    for nd in js.get('nodes', []):
        x = nd.get('extras') or {}
        if 'mesh' not in nd or 'group' not in x:
            continue
        mat = js['materials'][js['meshes'][nd['mesh']]['primitives'][0]['material']]
        if ((mat.get('extras') or {}).get('mrl') or {}).get('type') == 'FakeEye_Mt' or 'FakeEye' in mat.get('name', ''):
            lo, hi = box(nd['mesh'])
            eye = (lo, hi) if eye is None else (np.minimum(eye[0], lo), np.maximum(eye[1], hi))
        elif x['group'] == 90:
            lid = box(nd['mesh'])
    if eye is None or lid is None:
        return None
    c, pad = (lid[0] + lid[1]) / 2, (eye[1] - eye[0]) * 0.1
    return 90 if bool(np.all(c >= eye[0] - pad) and np.all(c <= eye[1] + pad)) else None


def cut_from(gz):
    """The body group a severed TAIL piece comes off: group 100, where the model has it and it reaches into the
    rear quarter of the body. INFERRED from the models, not read from the game's part tables (the dtt_epg files
    are encrypted): in 40 of the 49 models with a tail piece, group 100 holds the body's rearmost vertex, and
    the cut piece's meshes match group 100's in size on Rathian, Rathalos, Diablos, Tigrex and others. Models
    that fail the test (no group 100, or one that is not at the back) get no link and keep the piece debug-only."""
    if 100 not in gz or not gz:
        return None
    zmin = min(v[0] for v in gz.values())
    zmax = max(v[1] for v in gz.values())
    return 100 if gz[100][0] <= zmin + 0.25 * (zmax - zmin) else None


def add_reference(js):
    """Put the skeleton's root bones under a node "reference", identity at rest. The motions' root travel (the
    LMT tracks on bone 0xFFFFFFFF, tools/convert_anim.py) is written onto a node of that name, and the clips bind
    to the model by node name. Model glbs only: a severed piece has its own skeleton and no motions."""
    nodes = js.get('nodes', [])
    bone = [bool(re.match(r'^\d+:\d+$', n.get('name', ''))) for n in nodes]
    if not any(bone) or any(n.get('name') == 'reference' for n in nodes):
        return
    parent = {}
    for i, n in enumerate(nodes):
        for c in n.get('children', []):
            parent[c] = i
    roots = [i for i in range(len(nodes)) if bone[i] and not (i in parent and bone[parent[i]])]
    ref = len(nodes)
    nodes.append({'name': 'reference', 'children': roots})
    for i in roots:                   # a root bone under a plain node: "reference" takes its place there
        if i in parent:
            kids = [c for c in nodes[parent[i]]['children'] if c != i]
            if ref not in kids:
                kids.append(ref)
            nodes[parent[i]]['children'] = kids
    for sc in js.get('scenes', []):
        had = [i for i in sc.get('nodes', []) if i in roots]
        if had:
            sc['nodes'] = [i for i in sc['nodes'] if i not in roots] + [ref]


def publish_motions(key):
    """conv/monster/<key>/motions.json + mot/*.glb (tools/convert_anim.py) -> docs/poses/monsters/<key>/<list>.glb
    (hard links where the drive allows, else copies) and the entry's `lists`: one per motion list, labelled with its
    game file name, clips by their slot number."""
    mj = os.path.join(CONV, key, 'motions.json')
    if not os.path.exists(mj):
        return []
    man = json.load(open(mj, encoding='utf-8'))
    out = []
    for l in man['lists']:
        rel = 'poses/monsters/%s/%s.glb' % (key, l['stem'])
        src, dst = os.path.join(CONV, key, l['glb']), os.path.join(DOCS, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            os.remove(dst)
        try:
            os.link(src, dst)
        except OSError:
            import shutil
            shutil.copyfile(src, dst)
        out.append({'id': '%s:%s' % (key, l['stem']), 'stem': l['stem'], 'file': rel, 'shared': False,
                    'label': l['stem'], 'source': l['source'].replace(os.sep, '/'),
                    'clips': [{'clip': c['clip'], 'dur': c['dur'], 'frames': c['frames'], 'loop': c['loop']}
                              for c in l['clips']]})
    return out


def fold_influences(js, bin_):
    """8-influence primitives (JOINTS_1 / WEIGHTS_1) -> 4: three.js skins with 4 influences a vertex and ignores the
    second set, which was harmless in bind pose and is wrong once a clip moves the bones. Each vertex keeps its 4
    largest weights, renormalised to sum 1, written over JOINTS_0 / WEIGHTS_0 in place (u8 joints, f32 weights, as
    convert.py writes them); the second set is dropped. Returns the largest weight any vertex lost."""
    lost = 0.0
    for m in js.get('meshes', []):
        for p in m['primitives']:
            a = p['attributes']
            if 'JOINTS_1' not in a:
                continue
            J = np.concatenate([_acc(js, bin_, a['JOINTS_0']), _acc(js, bin_, a['JOINTS_1'])], axis=1)
            W = np.concatenate([_acc(js, bin_, a['WEIGHTS_0']), _acc(js, bin_, a['WEIGHTS_1'])], axis=1)
            order = np.argsort(-W, axis=1)
            keep, drop = order[:, :4], order[:, 4:]
            lost = max(lost, float(np.take_along_axis(W, drop, 1).max(initial=0.0)))
            j4 = np.take_along_axis(J, keep, 1).astype(np.uint8)
            w4 = np.clip(np.take_along_axis(W, keep, 1), 0, None).astype(np.float32)
            w4 /= np.maximum(w4.sum(1, keepdims=True), 1e-12)
            for name, arr in (('JOINTS_0', j4), ('WEIGHTS_0', w4)):
                acc = js['accessors'][a[name]]
                bv = js['bufferViews'][acc['bufferView']]
                off = bv.get('byteOffset', 0) + acc.get('byteOffset', 0)
                raw = np.ascontiguousarray(arr).tobytes()
                bin_[off:off + len(raw)] = raw
            del a['JOINTS_1'], a['WEIGHTS_1']
    return lost


def repack(key, src_glb, dst_glb, jobs):
    """The converter's glb with its textures out: each material's albedo / normal (and its extras maps) goes into
    `extras` as a pooled WebP (filled in after the pool runs); the converter's `extras.mrl` (the material
    record's type and state bytes) and alphaMode pass through. Returns the record the page needs."""
    js, bin_ = glb_read(src_glb)
    bin_ = bytearray(bin_)
    lost = fold_influences(js, bin_)
    if lost > 0.05:
        print('  %s: folding 8 influences to 4 drops a weight of up to %.3f' % (os.path.basename(src_glb), lost))
    imgs = js.get('images', [])
    texs = js.get('textures', [])
    folder = os.path.dirname(src_glb)
    pending = []
    for mat in js.get('materials', []):
        ex = mat.setdefault('extras', {})
        pbr = mat.get('pbrMetallicRoughness', {})
        for slot, ref, kind in (('albedo', pbr.pop('baseColorTexture', None), 'albedo'),
                                ('normal', mat.pop('normalTexture', None), 'normal')):
            if not ref:
                continue
            uri = imgs[texs[ref['index']]['source']]['uri']
            png = os.path.join(folder, uri.replace('/', os.sep))
            jobs.append((png, kind))
            pending.append((ex, slot, (png, kind)))
        # the converter's maps with no glTF slot, pooled too: the eye shell's sphere map, and a state blend's
        # parts mask / blend albedo / FX / emissive (Brachydios' slime; render/monster.js)
        for slot in ('sphere', 'parts', 'blend', 'fx', 'emissive'):
            if ex.get(slot, '').endswith('.png'):
                png = os.path.join(folder, ex[slot].replace('/', os.sep))
                jobs.append((png, 'albedo'))
                pending.append((ex, slot, (png, 'albedo')))
                if slot == 'parts':
                    # which of the mask's channels (R G B A) mark anything: the page shows a weight for those only
                    im = Image.open(png).convert('RGBA')
                    ex['partsUsed'] = [c for c in range(4) if im.getchannel(c).getextrema()[1] > 127]
        # the Landscape_Mt layers (Zorah Magdaros' shell; convert.py LAND_TYPE, render/monster.js landBlend)
        land = ex.get('land')
        if isinstance(land, dict):
            for slot in list(land):
                png = os.path.join(folder, land[slot].replace('/', os.sep))
                job = (png, 'normal' if slot.startswith('normal') else 'albedo')
                jobs.append(job)
                pending.append((land, slot, job))
    for k in ('images', 'textures', 'samplers'):
        js.pop(k, None)
    # the page shows and hides the damage overlays itself: open on the scene that carries them
    scenes = js.get('scenes', [])
    js['scene'] = len(scenes) - 1 if scenes else 0
    add_reference(js)
    groups = {}
    for nd in js.get('nodes', []):
        x = nd.get('extras') or {}
        if 'group' not in x or 'mesh' not in nd:
            continue
        g = groups.setdefault(x['group'], {'id': x['group'], 'meshes': 0, 'shown': 0})
        g['meshes'] += 1
        g['shown'] += 1 if x['flags'] & 2 else 0
    lid = eyelid_group(js)
    if lid in groups:
        groups[lid]['spawnOff'] = True
    verts = sum(js['accessors'][p['attributes']['POSITION']]['count']
                for m in js.get('meshes', []) for p in m['primitives'])
    tris = sum(js['accessors'][p['indices']]['count'] // 3 for m in js.get('meshes', []) for p in m['primitives'])
    bulk, gz, area = spawn_geometry(js, bin_)
    rec = {'bulk': bulk, '_gz': gz, '_area': area, 'joints': joints_of(js), 'bones': sum(1 for n in js['nodes'] if re.match(r'^\d+:\d+$', n.get('name', ''))),
           'verts': verts, 'tris': tris, 'meshes': len(js.get('meshes', [])), 'materials': len(js.get('materials', [])),
           'meshGroups': [groups[k] for k in sorted(groups)]}
    return js, bin_, pending, rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='', help='comma-separated folder keys; monsters.json keeps the others')
    ap.add_argument('--max', type=int, default=1024, help='largest texture side shipped (default 1024, for the 1 GB Pages cap)')
    ap.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument('--names', action='store_true',
                    help='only redo the names (and drop the OBJECTS folders) in monsters.json, no models')
    a = ap.parse_args()
    _, labels, _ = gmd.read(NAMES_GMD)
    if a.names:
        mon_path = os.path.join(DOCS, 'monsters.json')
        doc = json.load(open(mon_path, encoding='utf-8'))
        doc['monsters'] = drop_objects(doc['monsters'])
        apply_id_names(doc['monsters'], labels)
        doc['_about'] = about_names(doc['_about'])
        with open(mon_path, 'w', encoding='utf-8') as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        return
    os.makedirs(MODELS, exist_ok=True)
    os.makedirs(TEX, exist_ok=True)

    keys = sorted(k for k in os.listdir(CONV)
                  if KEY_RE.match(k) and os.path.exists(os.path.join(CONV, k, 'manifest.json'))
                  and k.split('_')[0] not in OBJECTS)
    only = [k for k in a.only.split(',') if k]
    todo = [k for k in keys if not only or k in only]

    mon_path = os.path.join(DOCS, 'monsters.json')
    old = {}
    if only and os.path.exists(mon_path):
        old = {m['id']: m for m in drop_objects(json.load(open(mon_path, encoding='utf-8'))['monsters'])}

    built, jobs = [], []
    icon_stems = set(publish_icons())
    print('icons: %d from ui/note/tex/micon' % len(icon_stems))
    for key in todo:
        man = json.load(open(os.path.join(CONV, key, 'manifest.json'), encoding='utf-8'))
        kind, num, sub = KEY_RE.match(key).groups()
        lab = name_label(key, labels)
        name = labels.get(lab)
        e = {'id': key, 'em': kind + num, 'sub': sub, 'small': kind == 'ems',
             'name': name, 'nameRom': name, 'nameLabel': lab,
             'nameSource': ('em_names_eng.gmd ' + lab) if name else None,
             'icon': icon_for(key, icon_stems), 'speciesIdx': None, 'sizeBase': 1.0, 'lists': [], 'parts': []}
        for part in sorted(man['models'], key=lambda p: (p != 'model', p)):
            src = os.path.join(CONV, key, man['models'][part]['glb'])
            rel = 'models/monsters/%s.glb' % (key if part == 'model' else key + '_' + part)
            js, bin_, pending, rec = repack(key, src, os.path.join(DOCS, rel), jobs)
            rec['glb'] = rel
            gz, area = rec.pop('_gz'), rec.pop('_area')
            if part == 'model':
                body_gz, body_area = gz, area
                e.update(rec)
                e['boneNodes'] = bone_nodes(js)
            else:
                rec['name'] = part
                cf = cut_from(body_gz) if part == 'tail' else None
                if cf is not None:
                    rec['cutFrom'] = cf
                if (key, part) in ATTACHED:
                    rec['joints'], hit, n = attach_joints(man, part)
                    rec['attach'] = True
                    rec['attachWhy'] = ATTACHED[(key, part)]
                    print('  %s %s: attached, %d of its %d bones are the body’s' % (key, part, hit, n))
                    # the bulk point is the whole monster's: the body's and the piece's centroids by their areas
                    if e.get('bulk') and rec.get('bulk') and body_area + area > 0:
                        e['bulk'] = [round((a * body_area + b * area) / (body_area + area), 3)
                                     for a, b in zip(e['bulk'], rec['bulk'])]
                        body_area += area
                e['parts'].append(rec)
            built.append((js, bin_, pending, os.path.join(DOCS, rel)))
        e['lists'] = publish_motions(key)
        old[key] = e
        print('%s  %-28s %d parts, %d motion lists' % (key, name or '(no name: %s not in the game text)' % lab,
                                                       len(e['parts']), len(e['lists'])))

    uniq = sorted(set((p, k) for p, k in jobs))
    print('textures: %d unique, max side %d' % (len(uniq), a.max))
    with ProcessPoolExecutor(a.jobs) as ex:
        res = dict(zip(uniq, ex.map(webp, [(p, k, a.max) for p, k in uniq], chunksize=2)))
    for js, bin_, pending, dst in built:
        for ex_, slot, job in pending:
            ex_[slot] = res[job][0]
        glb_write(dst, js, bin_)

    mons = sorted(old.values(), key=lambda m: (m['small'], m['id']))
    # species on every monster, rebuilt or kept: the Hunter's Notes record of the folder's internal id
    sp = emnote.species([m['id'] for m in mons])
    for m in mons:
        code, sname, src = sp.get(m['id'], (None, None, None))
        m.update(speciesIdx=code, species=sname, speciesSource=src)
    print('species: %d of %d monsters (small monsters have none in the game files)' % (len(sp), len(mons)))
    apply_id_names(mons, labels)
    for m in mons:
        spawn_parts(m)
    print('spawn parts: %d models from their mesh-part file' % sum(1 for m in mons if m.get('spawnSource')))
    out = {'version': 1, 'generated': datetime.datetime.now().isoformat(timespec='seconds'),
           '_about': {
               'rom': 'Models, skeletons, materials, textures and names are read from the PC game files (MH World, '
                      'Iceborne) by MHW-Extract\\tools: own Oodle Kraken decoder, PKG/MOD3/MRL3/TEX/GMD readers. '
                      'Names are em_names_eng.gmd, label EMnnn / EMnnn_vv per model folder; icons are the Hunter’s Notes '
                      'icons, ui/note/tex/micon/<emNNN[_VV]>_ID.tex. Species: speciesIdx is the species code of the folder’s '
                      'Hunter’s Notes record (common/note/em_note.emi, keyed by the internal id in data/*.dtt_bsc); '
                      'the names are cm_note_eng.gmd NOTE_EM_SPECIES_*.',
               'inferred': 'Units are centimetres (x0.01 to metres); skin weights 1 - sum unclamped; the damage-overlay '
                           'meshes are the ones whose mesh flag bit 1 is clear; the normal map green flip; a tail '
                           'piece cutFrom (group 100 at the back of the body); which species name each code is (the '
                           'monsters’ own descriptions for codes 0-5; codes 8 and 16, Rajang and Leshen, by the series’ '
                           'classes), and a folder with no dtt_bsc (em023_05, em127_01) taking its _00 folder’s species. bulk is a viewer construct: the '
                           'area-weighted centroid of the spawn meshes, put at the grid centre. Motions: the LMT key encodings (checked: '
                           'unit quaternions, key 0 = the track reference), quaternions used as stored, 60 frames a second. See MHW-Extract\\CLAUDE.md.',
               'not_read': 'Small monsters’ species (no notes record or other field in the game files; listed under All), small-monster flag (the em / ems file prefix is used), which folders are not monsters (ems062, structures and barrels: Raven’s word; left out of the viewer), size multipliers, '
                           'motion names, part breaks, hit zones. Folders whose label is not in the game text '
                           'carry name null and show their id.',
               'textures': 'largest side %d (game files up to 4096)' % a.max},
           'monsters': mons}
    out['_about'] = about_names(out['_about'])
    with open(mon_path, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    size = sum(os.path.getsize(os.path.join(TEX, f)) for f in os.listdir(TEX))
    print('monsters.json: %d monsters; tex/ %d files %.1f MB' % (len(mons), len(os.listdir(TEX)), size / 1e6))


if __name__ == '__main__':
    main()
