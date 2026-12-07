"""Hit zones for the MHW Monster Viewer: docs\\hitzones.json + docs\\hitzones\\<id>.bin (Raven, 2026-12-05: "look into
monster hit zones so we can populate a Hit Zone Panel", "I would like to replicate the Hit Zone panel functionalities
like heat mapping", "base the work on MHGU's app since that is the most developed").

The contract is the MHGU Monster Viewer's hitzones.json (MHGU-Extract\\build-hitzones.py), so its panel code reads it:
  tables[t][slot] = {cut, impact, shot, fire, water, ice, thunder, dragon, stun, exhaust}
  capsules = [slot, part, shape, boneA, boneB, radius, ax, ay, az, bx, by, bz] (game cm; bones = glb joint indices)
  bin: u32 n_prims, n x u32 vertex count, one slot byte per vertex (255 = none), then one part byte per vertex.

Sources (all READ from the game files unless marked):
  data\\<em>.dtt_epg (tools\\epg.py): parts (flinch, extract code, sub-parts -> hit-zone row per state) and the rows.
  collision\\<em>.col (tools\\col.py): the hurt shapes, each group linked to a dtt_epg part and sub-part.
  mod\\<id>.mod3 (tools\\mod3.py): COL bone ids -> the model's bone indices (= the glb's joint order).
A SLOT is one (part, sub-part) pair that a hurt shape points at, in part order. A TABLE is one state column of the
sub-parts' row indices: set 1 states 1..5, then set 2 states 1..5 (which game states these are is not read), listed
when any slot has its own row there; a slot without one keeps its set-1 row for that state, else its state-1 row
(INFERRED). Columns: cut / impact / shot = the game's Sever / Blunt / Ranged; elements in the file's order fire,
water, ice, thunder, dragon (checked: Kirin's 0 sits in the thunder column, Legiana's in ice -- see CLAUDE.md);
stun (100 on head rows only, INFERRED) and exhaust (INFERRED).
The heat-map bake is MHGU's rule, in the bind pose: per vertex, the smallest shape that contains it and hangs off
its dominant-weight bone, else the smallest containing shape, else the nearest shape surface.

usage: python build_hitzones.py [id ...]
"""
import json
import os
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DOCS = os.path.join(os.path.dirname(HERE), 'docs')
EXTRACT = os.path.dirname(os.path.dirname(HERE))
RAW = os.path.join(EXTRACT, 'raw', 'em')
sys.path.insert(0, os.path.join(EXTRACT, 'tools'))
import col  # noqa: E402
import epg  # noqa: E402
import mod3  # noqa: E402

TYPES = ['cut', 'impact', 'shot', 'fire', 'water', 'ice', 'thunder', 'dragon', 'stun', 'exhaust']
SCALE = 0.01                      # game cm -> glb units (tools\convert.py SCALE)
# the extract code of a dtt_epg part -> colour (INFERRED: code 0 is on every head part, and heads give red in the
# series; 1 / 2 / 3 follow the wing / body-leg / tail pattern of Rathian's parts)
EXTRACT_COLOUR = {0: 'red', 1: 'white', 2: 'orange', 3: 'green'}
NONE = 255


# ---- glb -------------------------------------------------------------------------------------------
def glb_read(path):
    d = open(path, 'rb').read()
    n = struct.unpack_from('<I', d, 12)[0]
    js = json.loads(d[20:20 + n])
    o = 20 + n
    bl = struct.unpack_from('<I', d, o)[0]
    return js, d[o + 8:o + 8 + bl]


CT = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
NC = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT4': 16}


def acc(js, bin_, i):
    a = js['accessors'][i]
    bv = js['bufferViews'][a['bufferView']]
    dt = np.dtype(CT[a['componentType']])
    nc = NC[a['type']]
    off = bv.get('byteOffset', 0) + a.get('byteOffset', 0)
    stride = bv.get('byteStride', 0) or dt.itemsize * nc
    raw = np.frombuffer(bin_, dtype=np.uint8, count=stride * (a['count'] - 1) + dt.itemsize * nc, offset=off)
    out = np.lib.stride_tricks.as_strided(raw, shape=(a['count'], dt.itemsize * nc), strides=(stride, 1))
    v = np.ascontiguousarray(out).view(dt).reshape(a['count'], nc)
    if a.get('normalized'):
        v = v.astype(np.float32) / np.iinfo(dt).max
    return v


def prims_in_viewer_order(js):
    """[(mesh index, primitive index, node index)] in the order the viewer numbers them: three.js traverses the default
    scene depth-first, a node's primitive meshes before its child nodes (render\\monster.js loadMonster)."""
    out = []

    def visit(ni):
        nd = js['nodes'][ni]
        if 'mesh' in nd:
            for pi in range(len(js['meshes'][nd['mesh']]['primitives'])):
                out.append((nd['mesh'], pi, ni))
        for c in nd.get('children', []):
            visit(c)
    for ni in js['scenes'][js.get('scene', 0)]['nodes']:
        visit(ni)
    return out


# ---- geometry --------------------------------------------------------------------------------------
def seg_dist(P, A, B):
    """distance from each point of P (n x 3) to segment AB"""
    ab = B - A
    L = float(ab @ ab)
    if L < 1e-12:
        return np.linalg.norm(P - A, axis=1)
    t = np.clip((P - A) @ ab / L, 0.0, 1.0)
    return np.linalg.norm(P - (A + t[:, None] * ab), axis=1)


def find(em, vv, sub, name):
    for v in (vv, '00'):
        p = os.path.join(RAW, em, v, sub, name)
        if os.path.exists(p):
            return p
    return None


# ---- one monster -----------------------------------------------------------------------------------
def build(m):
    mid = m['id']
    em, vv = mid.split('_')
    pe, pc = find(em, vv, 'data', em + '.dtt_epg'), find(em, vv, 'collision', em + '.col')
    pm = os.path.join(RAW, em, vv, 'mod', mid + '.mod3')
    if not (pe and pc and os.path.exists(pm)):
        return None, 'no dtt_epg / col / mod3'
    e, c = epg.read(pe), col.read(pc)
    remap = {b['id']: b['index'] for b in mod3.Mod3(pm).bones}
    rows = e['rows']
    hurt = col.hurt_groups(c)
    # slots: the (part, sub) pairs a hurt group points at, in part order
    keys = sorted({(g['part'], g['sub']) for _, g in hurt
                   if g['part'] < len(e['parts']) and g['sub'] < len(e['parts'][g['part']]['subs'])})
    slot_of = {k: i for i, k in enumerate(keys)}
    internal = {i: sorted({n for n, g in hurt if (g['part'], g['sub']) == k and n}) for k, i in slot_of.items()}

    # tables: (set, state) columns with any row of their own
    def row_at(part, sub, s, k):
        sb = e['parts'][part]['subs'][sub]
        r = (sb['hz'], sb['hz2'])[s][k]
        return r if 0 <= r < len(rows) else None
    cols = []
    for s in (0, 1):
        for k in range(5):
            own = [row_at(p, q, s, k) for p, q in keys]
            if (s, k) == (0, 0) or any(r is not None for r in own):
                cols.append((s, k))
    tables, froms, names, notes = [], [], [], []
    for t, (s, k) in enumerate(cols):
        tab, frm = [], []
        for p, q in keys:
            r = row_at(p, q, s, k)
            if r is None: r = row_at(p, q, 0, k)
            if r is None: r = row_at(p, q, 0, 0)
            frm.append(r)
            tab.append({ty: (rows[r][ty] if r is not None else None) for ty in TYPES})
        if t and frm == froms[0]:
            continue                       # a column that changes nothing is not a table of its own
        tables.append(tab); froms.append(frm)
        names.append('Table %d' % (len(tables)))
        notes.append('Stored as set %d, state %d of each part\'s hit-zone rows (which game state this is is not '
                     'read). A part with no row of its own here keeps its set-1 row, else its state-1 row (INFERRED).'
                     % (s + 1, k + 1))

    # capsules, in game cm on glb joint indices
    caps, capflags, skipped = [], [], 0
    for _, g in hurt:
        k = (g['part'], g['sub'])
        if k not in slot_of:
            continue
        for sh in g['shapes']:
            a = remap.get(sh['a']); b = remap.get(sh['b']) if sh['b'] != 0xffff else None
            if a is None or sh['kind'] not in (0, 1) or (sh['b'] != 0xffff and b is None):
                skipped += 1
                continue
            shape = 0 if sh['kind'] == 0 else (2 if b is not None else 1)
            caps.append([slot_of[k], g['part'], shape, a, b if b is not None else 65535, round(sh['r'], 3)]
                        + [round(v, 3) for v in sh['pa']] + [round(v, 3) for v in sh['pb']])
            capflags.append(sh['on'])

    # the bake
    glb = os.path.join(DOCS, m['glb'].replace('/', os.sep))
    js, bin_ = glb_read(glb)
    skin = js['skins'][0]
    ibm = acc(js, bin_, skin['inverseBindMatrices']).reshape(-1, 4, 4).transpose(0, 2, 1)   # column-major
    W = np.linalg.inv(ibm)                         # each joint's bind-pose world matrix
    def pt(j, p):
        return (W[j] @ np.array([p[0] * SCALE, p[1] * SCALE, p[2] * SCALE, 1.0]))[:3]
    shapes = []
    for cp in caps:
        sl, part, shape, a, b, r = cp[:6]
        A = pt(a, cp[6:9])
        B = A if shape == 0 else pt(b if shape == 2 else a, cp[9:12])
        shapes.append((sl, part, A, B, r * SCALE, {a, b} if shape == 2 else {a}))
    # THE MODELS BAKED: the body, then each model it wears (monsters.json part `attach`: Zorah Magdaros' volcano
    # shell), whose primitives number on from the body's. An attached model is in the body's bind space and its
    # part record's `joints` give the body bone each of its skin joints is (None: not a body bone).
    models = [(js, bin_, None)]
    for part in m.get('parts') or []:
        if part.get('attach'):
            pjs, pbin = glb_read(os.path.join(DOCS, part['glb'].replace('/', os.sep)))
            models.append((pjs, pbin, np.array([-1 if j['gid'] is None else j['gid'] for j in part['joints']])))
    todo = [(mjs, mbin, jmap, mi, pi) for mjs, mbin, jmap in models for mi, pi, ni in prims_in_viewer_order(mjs)]
    prims = todo
    counts, slot_bytes, part_bytes, used = [], [], [], set()
    vol = np.array([np.pi * r * r * (4 / 3 * r + np.linalg.norm(B - A)) for _, _, A, B, r, _ in shapes]) if shapes else []
    for js, bin_, jmap, mi, pi in todo:
        pr = js['meshes'][mi]['primitives'][pi]
        P = acc(js, bin_, pr['attributes']['POSITION']).astype(np.float64)
        n = len(P)
        counts.append(n)
        if not shapes:
            slot_bytes.append(np.full(n, NONE, np.uint8)); part_bytes.append(np.full(n, NONE, np.uint8)); continue
        Jn = acc(js, bin_, pr['attributes']['JOINTS_0']) if 'JOINTS_0' in pr['attributes'] else np.zeros((n, 4), int)
        Wt = acc(js, bin_, pr['attributes']['WEIGHTS_0']) if 'WEIGHTS_0' in pr['attributes'] else np.ones((n, 4))
        dom = Jn[np.arange(n), np.argmax(Wt, axis=1)]
        if jmap is not None:
            dom = jmap[dom]                # the attached model's joint -> the body's
        D = np.stack([seg_dist(P, A, B) - r for _, _, A, B, r, _ in shapes], axis=1)      # n x shapes
        inside = D <= 0
        on_dom = np.stack([np.isin(dom, list(bs)) for *_, bs in shapes], axis=1)
        big = np.where(inside & on_dom, vol[None, :], np.inf)
        pick = np.argmin(big, axis=1)
        ok = np.isfinite(big[np.arange(n), pick])
        big2 = np.where(inside, vol[None, :], np.inf)
        pick2 = np.argmin(big2, axis=1)
        ok2 = np.isfinite(big2[np.arange(n), pick2])
        near = np.argmin(D, axis=1)
        choice = np.where(ok, pick, np.where(ok2, pick2, near))
        sl = np.array([s[0] for s in shapes], np.uint8)[choice]
        pa = np.array([s[1] for s in shapes], np.uint8)[choice]
        slot_bytes.append(sl); part_bytes.append(pa)
        used.update(int(x) for x in np.unique(sl))
    os.makedirs(os.path.join(DOCS, 'hitzones'), exist_ok=True)
    with open(os.path.join(DOCS, 'hitzones', mid + '.bin'), 'wb') as f:
        f.write(struct.pack('<I', len(counts)) + struct.pack('<%dI' % len(counts), *counts))
        for a in slot_bytes: f.write(a.tobytes())
        for a in part_bytes: f.write(a.tobytes())
    rec = {
        'bin': 'hitzones/%s.bin' % mid, 'prims': list(range(len(prims))),
        'tables': tables, 'tableNames': names, 'tableNotes': notes, 'tableRows': froms,
        'slotsUsed': sorted(used), 'slotsDefined': list(range(len(keys))),
        'slotParts': [[p, q] for p, q in keys], 'internal': {str(i): v for i, v in internal.items()},
        'parts': [{'stagger': p['flinch'], 'break': None, 'extract': EXTRACT_COLOUR.get(p['extract'])} for p in e['parts']],
        'partsUsed': sorted({p for p, _ in keys}),
        'capsules': caps, 'capsuleFlags': capflags,
        'source': {'epg': os.path.relpath(pe, EXTRACT), 'col': os.path.relpath(pc, EXTRACT)},
    }
    return rec, '%d slots, %d tables, %d shapes (%d skipped), %d prims, %d painted' % (
        len(keys), len(tables), len(caps), skipped, len(prims), len(used))


ABOUT = {
    'source': 'MHW game files: data\\<em>.dtt_epg (parts, hit-zone rows; tools\\epg.py), collision\\<em>.col (hurt '
              'shapes; tools\\col.py), mod\\<id>.mod3 (bone ids). Built by scripts\\build_hitzones.py; the contract is '
              'the MHGU Monster Viewer\'s hitzones.json.',
    'types': TYPES,
    'columns': 'cut / impact / shot are the game\'s Sever / Blunt / Ranged; the elements are in the file\'s order '
               '(fire, water, ice, thunder, dragon; checked on Kirin and Legiana); stun and exhaust are INFERRED.',
    'slots': 'one per (dtt_epg part, sub-part) a hurt shape points at, in part order (slotParts); internal = the '
             'collision file\'s own group names for it (game data, shown as a hint only).',
    'tables': 'one per stored state column (tableNotes); tableRows[t][slot] = the dtt_epg row used.',
    'parts': 'dtt_epg parts: stagger = the flinch value, break = not decoded (null), extract = the part\'s extract '
             'code as a colour (INFERRED mapping).',
    'capsules': '[slot, part, shape (0 sphere, 1 capsule on one bone, 2 capsule between two bones), boneA, boneB '
                '(65535 none), radius, A xyz, B xyz] in game cm, bones as glb joint indices.',
    'capsuleFlags': 'the shape\'s first byte (1 on 96% of shapes; 0 unexplained); every shape is drawn.',
    'never': 0, 'special': 0,
    'bin': 'u32 n_prims, n x u32 vertex count, slot byte per vertex (255 none), then part byte per vertex. Prim i = '
           'the viewer\'s mesh ordinal i.',
}


def main(only):
    mons = json.load(open(os.path.join(DOCS, 'monsters.json'), encoding='utf-8'))['monsters']
    out_path = os.path.join(DOCS, 'hitzones.json')
    out = {'_about': ABOUT, 'monsters': {}}
    if only and os.path.exists(out_path):
        out['monsters'] = json.load(open(out_path, encoding='utf-8')).get('monsters', {})
    for m in mons:
        if only and m['id'] not in only:
            continue
        try:
            rec, msg = build(m)
        except Exception as ex:                         # noqa: BLE001
            rec, msg = None, 'FAILED %r' % ex
        print('%-10s %-22s %s' % (m['id'], (m.get('name') or '')[:22], msg), flush=True)
        if rec:
            out['monsters'][m['id']] = rec
        else:
            out['monsters'].pop(m['id'], None)
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
    print('wrote', out_path, len(out['monsters']), 'monsters')


if __name__ == '__main__':
    main(sys.argv[1:])
