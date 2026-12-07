// MH World monsters: the model and its materials, read from docs/monsters.json and the glb itself.
// Forked from the MHFU Monster Viewer's render/monster.js; loadMonster and the mesh groups are MHW's own,
// the rest (texture cache trim, release, bind restore, gap detection, the hit-zone drawing) is that file's.
//
// MHW's shading is NOT decoded. Each mesh is a plain three.js MeshStandardMaterial (metalness 0, roughness 1,
// double-sided: what the converter writes) with the material file's tAlbedoMap as its colour and tNormalMap as
// its normal map. The RMT, emissive and the shader's own parameters are not bound, and nothing here stands in
// for the game's shader -- except Brachydios' slime, whose two shaders are read (stateBlend, below). From the material record (`extras.mrl`, MHW-Extract\tools\mrl3.py; INFERRED): a solid
// material cuts its albedo alpha at the record's reference (glTF MASK, set by the converter), the overlay
// layers blend (BLEND), and a blend-2 layer is drawn here (the eye's reflection shell, below).
//
// Every mesh node carries the converter's extras (MHW-Extract\tools\convert.py): `group`, the MOD3 mesh group,
// and `flags`, the mesh record's flags. Flag bit 1 clear marks the damage-overlay meshes (INFERRED: they are the
// `*_damage` material meshes in groups 200-204); they are the Parts panel's effect layers, off at spawn.
import * as THREE from 'three';
import { loadGlb, getTexture, loader, poseCache, bust, texCache } from './assets.js';
import { skeletonClone, gidBonesOf } from './skeleton.js';
import { allMats } from './material.js';

// every material a monster mesh was given (the debug knobs walk this)
export const monsterMats = [];

// Unmounting a monster has to give its materials back: both registries are plain arrays that would
// otherwise only grow, a wireframe toggle would walk materials nobody can see, and the GPU would keep
// every shader program alive. Textures are NOT disposed: the asset cache shares them between monsters.
// THE TEXTURE CACHE, TRIMMED BY A SETTING -- the MHGU Monster Viewer's, copied so the viewers stay consistent
// (Raven, relayed by the MHGU Monster Viewer agent 2026-10-12: "But I want the viewers to be consistent"). GU: Raven,
// 2026-10-11, "Instead of dropping caching, let's have it as a setting. This way users with less RAM or dedicated GPUs,
// can reduce the cache for less resource use", the control "Save Resources <------|------> Faster Loading", its unit
// the MONSTER. assets.js's getTexture keeps every map it ever loaded (texCache) for the page's life. After each mount
// the textures the monster's own meshes use are recorded against it; `keep` is how many recently viewed monsters keep
// theirs (Infinity = all, as before). A map is dropped only when it belongs to no kept monster and no mounted mesh uses
// it, and only if it was ever seen on a monster. A dropped map is disposed (its GPU copy freed) and taken out of the
// cache; viewing that monster again loads it anew. The trim works on the TEXTURE OBJECTS each monster's meshes used,
// not on cache keys (GU found getTexture's lack of in-flight dedupe making extra copies the cache never held).
const texUse = new Map();          // monster id -> Set of Texture objects its meshes used (most recent last)
function texturesOf(roots){
  const out = new Set();
  const add = v => { if (v && v.isTexture) out.add(v); };
  const uniforms = u => { if (u) for (const k in u) add(u[k] && u[k].value); };
  for (const root of roots) if (root) root.traverse(o => {
    if (!(o.isMesh || o.isSkinnedMesh)) return;
    const mats = Array.isArray(o.material) ? o.material : [o.material];
    for (const m of mats){
      if (!m) continue;
      for (const k in m) add(m[k]);                // map, emissiveMap, matcap ...
      uniforms(m.uniforms);
      uniforms((m.userData || {}).u);              // material.js's own uniform block (uEnv, uSpec)
      uniforms(((m.userData || {}).state || {}).u);  // the slime's maps (stateBlend)
      uniforms(((m.userData || {}).land || {}).u);   // the landscape layers (landBlend)
    }
  });
  return out;
}
export function trimTextureCache(roots, monId, keep){
  const used = texturesOf(roots);
  if (monId){ texUse.delete(monId); texUse.set(monId, used); }
  if (!(keep >= 1) || keep === Infinity) return { dropped: 0, cached: texCache.size, monsters: texUse.size };
  // the last `keep` monsters viewed (the mounted one among them) keep their maps; the older ones' are freed
  const ids = [...texUse.keys()];
  const old = ids.slice(0, Math.max(0, ids.length - keep));
  const keepTex = new Set(used);
  for (const id of ids.slice(old.length)) for (const t of texUse.get(id)) keepTex.add(t);
  const free = new Set();
  for (const id of old){ for (const t of texUse.get(id)) if (!keepTex.has(t)) free.add(t); texUse.delete(id); }
  for (const [key, t] of [...texCache]) if (free.has(t)) texCache.delete(key);   // the next view loads it anew
  for (const t of free) t.dispose();
  return { dropped: free.size, cached: texCache.size, monsters: texUse.size };
}
export function releaseMonster(root){
  if (!root) return;
  const mine = new Set(root.userData.mats || []);
  root.traverse(o => {
    if (!(o.isMesh || o.isSkinnedMesh)) return;
    if (o.material) mine.add(o.material);
    if (o.geometry) o.geometry.dispose();
    // its skeleton's bone texture (skeletonClone makes one per mount) was never freed: measured 2026-10-12, one
    // remount of Rathian left 14 more textures alive, exactly her skeletons that own one (GU's fix, its point 3)
    if (o.isSkinnedMesh && o.skeleton) o.skeleton.dispose();
  });
  for (const m of mine){
    let i = monsterMats.indexOf(m); if (i >= 0) monsterMats.splice(i, 1);
    i = allMats.indexOf(m); if (i >= 0) allMats.splice(i, 1);
    m.dispose();
  }
}

// ---- part visibility: MHW's mesh groups ----------------------------------------------------------
// The groups the Parts panel has switched off (a Set of MOD3 group ids), and whether the effect layers -- the
// damage overlays, the meshes not shown at spawn -- draw. A mesh draws when its group is on and it is shown at
// spawn or the layers are on. Which group the game switches for a part break is not read yet; the panel's rows
// are the groups themselves, by id.
export function applyMeshGroups(root, off, effects){
  root.traverse(o => {
    if (!(o.isMesh || o.isSkinnedMesh)) return;
    o.visible = !off.has(o.userData.part) && (o.userData.shownAtSpawn || !!effects);
  });
}
export function groupLabel(g){
  const on = g.filter(e => e[1]).map(e => e[0]), off = g.filter(e => !e[1]).map(e => e[0]);
  return (on.length ? 'on ' + on.join(', ') : '') + (on.length && off.length ? '  /  ' : '') + (off.length ? 'off ' + off.join(', ') : '');
}

// ---- borrowed motion lists -------------------------------------------------------------------
// A monster may play another monster's motion list. The file is converted onto its OWNER's model, so
// its tracks carry the owner's node names, "<localIndex>:<globalBoneId>" -- and three.js STRIPS the
// colon, so "10:6" and "1:06" both arrive as "106" and the id cannot be worked out here. The build
// therefore ships a borrowed list's `remap` (sanitised name -> sanitised name) and each track is
// renamed onto this model; a bone the borrower does not have is dropped, as the game ignores it. A list
// with no `remap` (every MH3U list today, `shared: false`) plays as it is.
export async function clipFor(list, clipName, modelUrl){
  let anim = poseCache.get('anim:' + list.file);
  if (!anim){ anim = await loader.loadAsync(bust(list.file)); poseCache.set('anim:' + list.file, anim); }
  const src = THREE.AnimationClip.findByName(anim.animations, clipName);
  if (!src) return null;
  const remap = list.remap;
  if (!remap || !Object.keys(remap).length) return src;
  const key = 'retarget:' + modelUrl + ':' + list.file + ':' + clipName;
  const cached = poseCache.get(key);
  if (cached) return cached;
  const model = await loadGlb(modelUrl, modelUrl);
  const have = new Set();
  model.scene.traverse(o => { if (o.name) have.add(o.name); });
  const out = src.clone(), keep = [];
  let moved = 0, lost = 0;
  for (const t of out.tracks){
    const dot = t.name.lastIndexOf('.');
    const node = t.name.slice(0, dot), prop = t.name.slice(dot);
    if (have.has(node)){ keep.push(t); continue; }
    let want = remap[node];
    // THE "_s" TWINS: `remap` names the base bones only, and a leaf follows its base bone's local-index
    // change exactly -- so the mapping is the base's with the suffix put back. They carry the joint SCALE
    // tracks, which the pose driver applies.
    if (!want && node.endsWith('_s')){
      const base = remap[node.slice(0, -2)];
      if (base) want = base + '_s';
    }
    if (want && have.has(want)){ t.name = want + prop; moved++; keep.push(t); }
    else lost++;
  }
  out.tracks = keep;
  out.userData = { retargeted: moved, unresolved: lost };
  poseCache.set(key, out);
  return out;
}

// ---- the state blend: Brachydios' slime ------------------------------------------------------
// READ FROM THE GAME'S OWN SHADERS: the pixel shaders of EM063_Mt (Brachydios) and BTK001_Mt (Raging Brachydios)
// in system/shader/ShaderPackage.sdf, disassembled (D3DDisassemble), with their constant buffers named by the
// shaders' reflection data (MHW-Extract\tools\mrl3.py cb_layouts). The slime ("nenkin") is not a mesh of its own
// as in GU: the body material carries it in four more maps -- tPartsMaskMap (four region masks, R G B A),
// tAlbedoBlendMap (the slime colour; its alpha the ORDER in which slime spreads), tEmissiveMap (the slime's glow)
// and tFxMap (blue: a per-texel phase for the glow's pulse) -- and eight weights the game sets at run time,
// fPartsMaskA..D, X..W, all 0 in the material file. The vertex shader picks a weight per mask channel by side:
// model x < 0 takes A C X Z (R G B A), x >= 0 takes B D Y W. Per texel, with m the largest weight x mask:
//   Brachydios (EM063):  cover c = smoothstep of sat((a + k - (k + 1)(1 - m)) / k), a the blend map alpha,
//                        k = fBlendBaseMapFactor.w; albedo = mix(albedo, blend.rgb x fBlendBaseMapFactor.rgb, c);
//                        glow = emissive x c x fEmissiveMapFactor x pulse. m grows the slime from its seeds.
//   Raging (BTK001):     cover c as above with fAlbedoBlend (0.8) in place of m, so the slime is always on;
//                        m instead turns the slime colour toward fBlendBaseMapFactor.rgb (dark red), and the
//                        glow takes the final albedo's colour (bBaseColorEmissive).
//   pulse: 1 + (fAnimEmitMin - 1)(sin(phase) / 2 + 1/2), phase = (fAnimEmitSpeed t + fx.b) fAnimEmitWave.
// Not drawn: the blend's add-normal map and its small UV ripple, and the slime's metal / roughness factors (the
// viewer has no game lighting). The weights the game sets per state are not read: the Parts panel sets them.
export const stateTime = { value: 0 };
export function setStateTime(t){ stateTime.value = t; }
const STATE_KIND = { EM063_Mt: 'grow', BTK001_Mt: 'tint' };
function stateBlend(mat, x, jobs){
  const cb = x.mrl.cb, kind = STATE_KIND[x.mrl.type];
  const v4 = a => new THREE.Vector4(a[0], a[1], a[2], a[3]);
  const u = {
    tParts: { value: null }, tBlend: { value: null }, tFx: { value: null }, tEm: { value: null },
    uNeg: { value: v4([cb.fPartsMaskA, cb.fPartsMaskC, cb.fPartsMaskX, cb.fPartsMaskZ]) },
    uPos: { value: v4([cb.fPartsMaskB, cb.fPartsMaskD, cb.fPartsMaskY, cb.fPartsMaskW]) },
    uBase: { value: v4(cb.fBlendBaseMapFactor) },
    uEmF: { value: new THREE.Vector3(...cb.fEmissiveMapFactor) },
    uCover: { value: cb.fAlbedoBlend },
    uAnim: { value: v4([cb.fAnimEmitMin, cb.fAnimEmitSpeed, cb.fAnimEmitWave, cb.bUseWaveEmit ? 1 : 0]) },
    uBaseEm: { value: cb.bBaseColorEmissive ? 1 : 0 },
    uTime: stateTime,
  };
  // used: the mask channels that mark anything (the build's partsUsed), the Parts panel's rows
  mat.userData.state = { kind, u, used: x.partsUsed || [0, 1, 2, 3] };
  for (const [slot, key, lin] of [['parts', 'tParts', true], ['blend', 'tBlend', false], ['fx', 'tFx', true], ['emissive', 'tEm', false]])
    if (x[slot]) jobs.push(getTexture(x[slot], lin ? { linear: true } : {}).then(t => { u[key].value = t; }));
  mat.customProgramCacheKey = () => 'state-' + kind;
  mat.onBeforeCompile = sh => {
    Object.assign(sh.uniforms, u);
    sh.vertexShader = 'varying float vSide;\n' + sh.vertexShader.replace('#include <begin_vertex>',
      '#include <begin_vertex>\n  vSide = position.x >= 0.0 ? 1.0 : 0.0;');
    sh.fragmentShader = `varying float vSide;
uniform sampler2D tParts, tBlend, tFx, tEm;
uniform vec4 uNeg, uPos, uBase, uAnim;
uniform vec3 uEmF;
uniform float uCover, uBaseEm, uTime;
` + sh.fragmentShader
      .replace('#include <map_fragment>', `#include <map_fragment>
  vec4 sW = mix(uNeg, uPos, vSide) * texture2D(tParts, vMapUv);
  float sM = max(max(sW.x, sW.y), max(sW.z, sW.w));
  vec4 sB = texture2D(tBlend, vMapUv);
  float sK = max(uBase.w, 1e-4);
  float sC = clamp((sB.a + sK - (sK + 1.0) * (1.0 - ${kind === 'tint' ? 'uCover' : 'sM'})) / sK, 0.0, 1.0);
  sC = sC * sC * (3.0 - 2.0 * sC);
  vec3 sCol = ${kind === 'tint' ? 'mix(sB.rgb, uBase.rgb, sM)' : 'sB.rgb * uBase.rgb'};
  diffuseColor.rgb = mix(diffuseColor.rgb, sCol, sC);`)
      .replace('#include <emissivemap_fragment>', `#include <emissivemap_fragment>
  float sPh = uAnim.w > 0.5 ? (uAnim.y * uTime + texture2D(tFx, vMapUv).b) * uAnim.z : uAnim.y * uTime;
  float sPulse = 1.0 + (uAnim.x - 1.0) * (sin(sPh) * 0.5 + 0.5);
  vec3 sEm = texture2D(tEm, vMapUv).rgb * sC * uEmF * sPulse;
  totalEmissiveRadiance += uBaseEm > 0.5 ? sEm * diffuseColor.rgb : sEm;`);
  };
}
// ---- the landscape blend: the rock of Zorah Magdaros' shell ----------------------------------
// READ FROM THE GAME'S OWN SHADER (2026-12-07): the Landscape_Mt pixel shader of system/shader/ShaderPackage.sdf,
// disassembled (MHW-Extract\tools\shdis.py CBMhMaterialLandscapeLocal 4). The material is a base layer (tAlbedoMap,
// tNormalMap, tRMTMap) and three more (tAlbedoBlendMapR/G/B, tNormalBlendMapR/G/B ...), and THE VERTEX COLOUR IS THE
// MIX, not a colour: its red, green and blue are how much of layer R, G and B a vertex takes. Per texel, for a layer
// with albedo L (sampled at uv x fUVTransformC/D/E.zw + .xy) and vertex colour channel v:
//     t = L.a x v
//     h = 1 where fBlendHeightMin and fBlendHeightMax are both 0, else with x = 1 - (base tRMTMap).a and
//         mid = (min + max) / 2:  h = min(smoothstep(min, mid, x), 1 - smoothstep(mid, max, x))
//     w = t x (h + t x (1 - h))
// and the albedo (all four channels) and the tangent-space normal go base -> R -> G -> B, each a mix by its w.
// The shell's two materials have min 0.5, max 1.0. Drawn as three.js draws a vertex colour -- multiplied into the
// albedo -- nine tenths of the rock came out black (the weights are 0 there) and the rest green and blue.
// NOT DRAWN: the layers' RMT and emissive (lava glow) maps, the detail normal, the wet blend (bSpecialBlend), as
// nothing else of the game's lighting is. A mesh of the material with no vertex colours takes the base alone
// (INFERRED: an input the vertex buffer lacks reads 0).
function landBlend(mat, x, jobs){
  const cb = x.mrl.cb, L = x.land;
  const v4 = a => new THREE.Vector4(...(Array.isArray(a) && a.length === 4 ? a : [0, 0, 1, 1]));
  const has = k => (L[k] ? 1 : 0);
  const u = {
    tLandR: { value: null }, tLandG: { value: null }, tLandB: { value: null },
    tLandNR: { value: null }, tLandNG: { value: null }, tLandNB: { value: null }, tLandRmt: { value: null },
    uLandUvR: { value: v4(cb.fUVTransformC) }, uLandUvG: { value: v4(cb.fUVTransformD) }, uLandUvB: { value: v4(cb.fUVTransformE) },
    uLandH: { value: new THREE.Vector2(+cb.fBlendHeightMin || 0, +cb.fBlendHeightMax || 0) },
    uLandOn: { value: new THREE.Vector3(has('albedoR'), has('albedoG'), has('albedoB')) },
    uLandNOn: { value: new THREE.Vector3(has('normalR'), has('normalG'), has('normalB')) },
    uLandRmt: { value: has('rmt') },
  };
  mat.userData.land = { u };
  for (const [slot, key, lin] of [['albedoR', 'tLandR', false], ['albedoG', 'tLandG', false], ['albedoB', 'tLandB', false],
                                  ['normalR', 'tLandNR', true], ['normalG', 'tLandNG', true], ['normalB', 'tLandNB', true],
                                  ['rmt', 'tLandRmt', true]])
    if (L[slot]) jobs.push(getTexture(L[slot], lin ? { linear: true } : {}).then(t => { u[key].value = t; }));
  mat.customProgramCacheKey = () => 'land';
  mat.onBeforeCompile = sh => {
    Object.assign(sh.uniforms, u);
    sh.fragmentShader = `uniform sampler2D tLandR, tLandG, tLandB, tLandNR, tLandNG, tLandNB, tLandRmt;
uniform vec4 uLandUvR, uLandUvG, uLandUvB;
uniform vec2 uLandH;
uniform vec3 uLandOn, uLandNOn;
uniform float uLandRmt;
vec3 landW = vec3(0.0);
` + sh.fragmentShader
      .replace('#include <map_fragment>', `#include <map_fragment>
#if defined( USE_COLOR ) && defined( USE_MAP )
  {
    float lH = 1.0;
    if (uLandH.x != 0.0 || uLandH.y != 0.0){
      float lX = 1.0 - (uLandRmt > 0.5 ? texture2D(tLandRmt, vMapUv).a : 1.0);
      float lMid = uLandH.x + (uLandH.y - uLandH.x) * 0.5;
      lH = min(smoothstep(uLandH.x, lMid, lX), 1.0 - smoothstep(lMid, uLandH.y, lX));
    }
    vec4 lR = texture2D(tLandR, vMapUv * uLandUvR.zw + uLandUvR.xy);
    vec4 lG = texture2D(tLandG, vMapUv * uLandUvG.zw + uLandUvG.xy);
    vec4 lB = texture2D(tLandB, vMapUv * uLandUvB.zw + uLandUvB.xy);
    vec3 lT = vec3(lR.a, lG.a, lB.a) * vColor.rgb * uLandOn;
    landW = lT * (lH + lT * (1.0 - lH));
    diffuseColor = mix(diffuseColor, lR, landW.x);
    diffuseColor = mix(diffuseColor, lG, landW.y);
    diffuseColor = mix(diffuseColor, lB, landW.z);
  }
#endif`)
      // the vertex colour is the mix above, never a tint
      .replace('#include <color_fragment>', '')
      .replace('#include <normal_fragment_maps>', THREE.ShaderChunk.normal_fragment_maps.replace(
        'vec3 mapN = texture2D( normalMap, vNormalMapUv ).xyz * 2.0 - 1.0;',
        `vec3 mapN = texture2D( normalMap, vNormalMapUv ).xyz * 2.0 - 1.0;
	#if defined( USE_COLOR ) && defined( USE_MAP )
	if (uLandNOn.x > 0.5) mapN = mix(mapN, texture2D(tLandNR, vNormalMapUv * uLandUvR.zw + uLandUvR.xy).xyz * 2.0 - 1.0, landW.x);
	if (uLandNOn.y > 0.5) mapN = mix(mapN, texture2D(tLandNG, vNormalMapUv * uLandUvG.zw + uLandUvG.xy).xyz * 2.0 - 1.0, landW.y);
	if (uLandNOn.z > 0.5) mapN = mix(mapN, texture2D(tLandNB, vNormalMapUv * uLandUvB.zw + uLandUvB.xy).xyz * 2.0 - 1.0, landW.z);
	#endif`));
  };
}

// the state-blend materials of a mounted model (the Parts panel's slime weights write their uniforms)
export function stateMaterials(root){
  const out = [];
  if (root) root.traverse(o => { if ((o.isMesh || o.isSkinnedMesh) && o.material && o.material.userData.state && !out.includes(o.material)) out.push(o.material); });
  return out;
}
// weights: [A, B, C, D, X, Y, Z, W] (fPartsMask*), as the game's constant buffer orders them
export function setStateWeights(root, w){
  for (const m of stateMaterials(root)){
    m.userData.state.u.uNeg.value.set(w[0], w[2], w[4], w[6]);
    m.userData.state.u.uPos.value.set(w[1], w[3], w[5], w[7]);
  }
}

// ---- the model ------------------------------------------------------------------------------
// rec: a model record of monsters.json (the monster itself, or one of its `parts`). ctx: { wire }
export async function loadMonster(rec, ctx){
  const gltf = await loadGlb(rec.glb, rec.glb);
  // gltf.scene is the file's default scene, which the build sets to the one carrying the damage overlays
  const root = skeletonClone(gltf.scene);
  let prim = -1;
  const jobs = [], mats = [], made = new Map();
  root.traverse(o => {
    if (!(o.isMesh || o.isSkinnedMesh)) return;
    // the node's extras (GLTFLoader puts them on userData): the MOD3 mesh group and the mesh flags
    const flags = o.userData.flags | 0;
    o.userData.part = o.userData.group | 0;
    o.userData.shownAtSpawn = !!(flags & 2);
    if (!o.userData.shownAtSpawn) o.userData.effect = true;
    o.frustumCulled = false;              // bind-pose bounds, which a skinned clip leaves behind
    o.userData.prim = ++prim;
    // One material per source material per mount: the loader's own (shared through the glb cache) is cloned,
    // so a texture or a wireframe set here never reaches another mount.
    const src = o.material;
    let mat = made.get(src);
    if (!mat){
      const x = src.userData || {};       // the material's extras: the pooled WebP of each bound map, `mrl`
      const mrl = x.mrl || {};
      if (mrl.blend === 2){
        // A LAYER OVER THE BODY (record byte 0x14 = 2; INFERRED). FakeSphere_Mt is the eye's reflection shell: the
        // eye mesh's own vertices again, a grey placeholder albedo and an environment sphere map. Drawn solid it
        // painted every eye grey (Raven, 2026-12-05: "a lot of eye textures are not rendering"). It is drawn here
        // as the sphere map ADDED over the eye, view-space looked up (three.js's matcap); the game's blend and
        // strength are not read. Any other blend-2 material adds its albedo.
        const sphere = mrl.type === 'FakeSphere_Mt' && x.sphere;
        mat = sphere ? new THREE.MeshMatcapMaterial({ name: src.name }) : src.clone();
        Object.assign(mat, { transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
                             side: THREE.FrontSide });
        if (sphere) jobs.push(getTexture(x.sphere, { flipY: true }).then(t => { mat.matcap = t; mat.needsUpdate = true; }));
        mat.userData.layer = sphere ? 'sphere' : 'add';
      } else {
        mat = src.clone();
        // a body material whose type's state blend is read (the slime, above); not on the overlay layers
        if (STATE_KIND[mrl.type] && mrl.cb && !mrl.blend && x.parts && x.blend) stateBlend(mat, x, jobs);
      }
      // A VERTEX COLOUR IS SHADER DATA, NEVER A TINT. GLTFLoader turns vertexColors on wherever a mesh carries
      // COLOR_0 and three.js then multiplies the albedo by it. In MHW it is the landscape material's layer mix
      // (landBlend, READ) and, on the lava's Flow_Dir_Mt, something that shader reads (not decoded); the player
      // models' hair shader reads it as data too (the Armor Viewer). Only the landscape material keeps it.
      if (mrl.type === 'Landscape_Mt' && x.land && mrl.cb && mat.isMeshStandardMaterial) landBlend(mat, x, jobs);
      else mat.vertexColors = false;
      mat.wireframe = !!(ctx && ctx.wire);
      if (x.albedo && mat.userData.layer !== 'sphere') jobs.push(getTexture(x.albedo).then(t => { mat.map = t; mat.needsUpdate = true; }));
      if (x.normal && mat.userData.layer !== 'sphere') jobs.push(getTexture(x.normal, { linear: true }).then(t => { mat.normalMap = t; mat.needsUpdate = true; }));
      made.set(src, mat);
      allMats.push(mat); monsterMats.push(mat); mats.push(mat);
    }
    o.material = mat;
  });
  await Promise.all(jobs);
  root.userData.joints = rec.joints || [];
  root.userData.mats = mats;
  // The pose driver writes bone transforms straight onto these nodes, so once a clip has played
  // nothing remembers the rest pose. Snapshot it here; the Clip select's "Bind pose" restores it.
  root.userData.bind = [];
  // the root itself is left out: its position is the page's placement (the bulk at the grid centre), not a pose
  root.traverse(o => { if (o !== root) root.userData.bind.push([o, o.position.clone(), o.quaternion.clone(), o.scale.clone()]); });
  return root;
}

// The meshes the model's own draw mask holds back (the proxy layer). A looking tool: it says nothing
// about whether they SHOULD draw, only what is being withheld.
export function setProxyVisible(root, on){
  root.traverse(o => { if (o.userData && o.userData.proxy) o.visible = !!on; });
}
export function proxyCount(root){
  let n = 0;
  root.traverse(o => { if (o.userData && o.userData.proxy) n++; });
  return n;
}

// Show or hide the meshes whose material the game's own material file does not define.
export function setUndefinedMaterialVisible(root, on){
  root.traverse(o => { if (o.userData.undefinedMaterial) o.visible = !!on; });
}
// Hide the effect layers (userData.effect). Showing them leaves them as the parts table drew them, so it
// runs AFTER applyParts and only ever turns meshes off.
export function hideEffects(root){
  root.traverse(o => { if (o.userData.effect) o.visible = false; });
}
export function effectCount(root){
  let n = 0;
  root.traverse(o => { if (o.userData && o.userData.effect) n++; });
  return n;
}

// put a mounted monster back exactly as it loaded, so "Bind pose" can actually return to it
export function restoreBind(root){
  for (const [node, p, q, sc] of (root && root.userData.bind) || []){
    node.position.copy(p); node.quaternion.copy(q); node.scale.copy(sc);
  }
}

// ---- hit-zone heat map ---------------------------------------------------------------------
// Every drawn vertex carries a hit-zone slot, baked by the build from the nearest hit-zone capsule; the
// slot indexes the monster's damage table (cut, impact, shot, fire, water, ice, thunder, dragon, stun,
// exhaust). Higher means the zone takes more damage.
const heatSaved = new WeakMap();

// Blue is tough, red is soft. A plain hue sweep reads better here than a perceptual ramp
// because the eye needs to rank regions, not read absolute numbers off them.
export function heatColor(t){
  t = Math.max(0, Math.min(1, t));
  const stops = [[0.05, 0.13, 0.42], [0.13, 0.45, 0.70], [0.35, 0.72, 0.62],
                 [0.85, 0.83, 0.35], [0.90, 0.52, 0.20], [0.75, 0.14, 0.16]];
  const x = t * (stops.length - 1), i = Math.min(stops.length - 2, Math.floor(x)), f = x - i;
  return [stops[i][0] + (stops[i+1][0] - stops[i][0]) * f,
          stops[i][1] + (stops[i+1][1] - stops[i][1]) * f,
          stops[i][2] + (stops[i+1][2] - stops[i][2]) * f];
}

// Gap detection: every mesh flat-shaded in ONE colour, unlit. Against a chroma backdrop a hole in
// the model shows as backdrop-coloured pixels inside the silhouette. It borrows the heat map's own
// save/restore, so clearHeatmap puts the real materials back.
export function applyFlat(root, rgb, THREE){
  root.traverse(o => {
    if (!(o.isMesh || o.isSkinnedMesh)) return;
    // Already flat: just recolour it. The theme and backdrop can change while this is on, and
    // building a new material each time would leak one per change.
    if (o.material && o.material.name === 'flat'){
      o.material.color.setRGB(rgb[0], rgb[1], rgb[2]);
      return;
    }
    if (!heatSaved.has(o)) heatSaved.set(o, { mat: o.material, col: o.geometry.getAttribute('color') || null });
    o.material = new THREE.MeshBasicMaterial({ color: new THREE.Color(rgb[0], rgb[1], rgb[2]),
                                               side: o.material.side, name: 'flat' });
  });
}
// zones: { primOrdinal: Uint8Array of slot per vertex }. value: slot -> number, scaled by max through
// the ramp. colorBySlot: slot -> [r,g,b], used literally and taking precedence. A slot in neither comes
// out at the ramp's floor.
export function applyHeatmap(root, zones, value, max, THREE, colorBySlot){
  root.traverse(o => {
    if (!(o.isMesh || o.isSkinnedMesh)) return;
    const z = zones[o.userData.prim];
    if (!z) return;
    const n = o.geometry.attributes.position.count;
    if (z.length !== n) return;                 // the bake and the file disagree: leave it alone
    if (!heatSaved.has(o)) heatSaved.set(o, { mat: o.material, col: o.geometry.getAttribute('color') || null });
    const col = new Float32Array(n * 3);
    for (let i = 0; i < n; i++){
      const sl = z[i];
      const c = colorBySlot ? (colorBySlot[sl] || [0.10, 0.11, 0.13])
                            : heatColor(value[sl] === undefined ? 0 : value[sl] / (max || 1));
      col[i*3] = c[0]; col[i*3+1] = c[1]; col[i*3+2] = c[2];
    }
    o.geometry.setAttribute('color', new THREE.BufferAttribute(col, 3));
    const m = new THREE.MeshBasicMaterial({ vertexColors: true, side: o.material.side,
                                            name: 'heat:' + (o.material.name || '') });
    o.material = m;
  });
}

export function clearHeatmap(root){
  root.traverse(o => {
    const sv = heatSaved.get(o);
    if (!sv) return;
    if (o.material && /^heat:/.test(o.material.name || '')) o.material.dispose();
    o.material = sv.mat;
    if (sv.col) o.geometry.setAttribute('color', sv.col);
    else o.geometry.deleteAttribute('color');
    heatSaved.delete(o);
  });
}

// <em>.bin: u32 primCount, primCount x u32 vertexCount, then the slot bytes in primitive order: one
// block of damage-table slots, one byte per vertex, and where the bake wrote one a second equal block
// of part-record indices (returned as `parts`, null when the bin has none).
export function parseZones(buf, prims){
  const dv = new DataView(buf);
  const n = dv.getUint32(0, true);
  const counts = [];
  for (let i = 0; i < n; i++) counts.push(dv.getUint32(4 + i*4, true));
  const head = 4 + n*4;
  const total = counts.reduce((a, b) => a + b, 0);
  const hasParts = buf.byteLength >= head + total * 2;
  const slots = {}, parts = {};
  let off = head, poff = head + total;
  for (let i = 0; i < n; i++){
    slots[prims[i]] = new Uint8Array(buf, off, counts[i]);
    if (hasParts) parts[prims[i]] = new Uint8Array(buf, poff, counts[i]);
    off += counts[i]; poff += counts[i];
  }
  return hasParts ? { slots, parts } : { slots, parts: null };
}

// ---- a hit zone as the game defines it ------------------------------------------------------------
// The heat map is a BAKE: every vertex carries ONE capsule's slot, by a rule the build chose, so it can
// show a zone only as the share of the surface it won. What the game defines is the hit-zone record: a
// sphere or a capsule hung off one or two joints, carrying the damage-table row it reports and the part
// record. hitzones.json's `capsules` are those records, unbaked, and this draws them.
//
// A point is its joint's world matrix applied to point / 100, and the radius is radius / 100 in glb
// units --
//     shape 0  a sphere at A on boneA        shape 1  A..B, both in boneA's space
//     shape 2  A in boneA's space, B in boneB's
// The joint matrices are the POSED ones, so a capsule rides its joints through a clip. Any other shape,
// or a bone the model does not carry, is counted and left out, not guessed.
//
// Each capsule is drawn twice off one set of placement uniforms: a faint pass that ignores depth, so a
// zone inside the body still shows, and a stronger depth-tested pass. The shape is made in the vertex
// shader from a unit CapsuleGeometry -- the top cap's vertices go to B, the bottom cap's to A -- so a
// capsule spanning two joints stretches with them and nothing is rebuilt per frame.
const ZONE_VS = `
uniform vec3 uA;
uniform vec3 uB;
uniform float uR;
uniform mat3 uBasis;
varying vec3 vN;
varying vec3 vV;
void main(){
  bool top = position.y > 0.0;
  vec3 local = position - vec3(0.0, top ? 0.5 : -0.5, 0.0);
  vec3 world = (top ? uB : uA) + uBasis * (local * uR);
  vec4 mv = viewMatrix * vec4(world, 1.0);
  vN = normalize(mat3(viewMatrix) * (uBasis * normal));
  vV = projectionMatrix[3][3] == 1.0 ? vec3(0.0, 0.0, 1.0) : -mv.xyz;
  gl_Position = projectionMatrix * mv;
}`;
const ZONE_FS = `
uniform vec3 uColor;
uniform float uAlpha;
varying vec3 vN;
varying vec3 vV;
void main(){
  float edge = 1.0 - abs(dot(normalize(vN), normalize(vV)));
  gl_FragColor = vec4(min(uColor * (0.8 + 0.6 * edge), vec3(1.0)), uAlpha * (0.35 + 0.65 * edge * edge));
}`;
// THE CAPSULE COLOUR IS NOT THE THEME'S, so no theme can put it on a heat-map colour. A fixed list to
// pick from, and Auto, which takes the colour that stands out on the heat map being drawn: magenta over
// the damage ramp, white with no heat map on.
export const ZONE_CAPSULE_COLOURS = [
  { key: 'white',   name: 'White',   rgb: [1.0, 1.0, 1.0] },
  { key: 'magenta', name: 'Magenta', rgb: [1.0, 0.0, 1.0] },
  { key: 'cyan',    name: 'Cyan',    rgb: [0.0, 1.0, 1.0] },
  { key: 'violet',  name: 'Violet',  rgb: [0.733, 0.0, 0.8] },
  { key: 'pink',    name: 'Pink',    rgb: [1.0, 0.2, 0.6] },
  { key: 'lime',    name: 'Lime',    rgb: [0.5, 1.0, 0.0] },
];
export const ZONE_CAPSULE_AUTO = 'auto';
const ZONE_AUTO_BY_MAP = { none: 'white', damage: 'magenta', extract: 'magenta' };
const ZONE_CAPSULE_RGB = ZONE_CAPSULE_COLOURS[0].rgb;
// The four kinsect extract colours (the MHGU viewer's). CATEGORIES, not ranks, so the Extract map paints them
// literally rather than through the 0-100 ramp. White is dimmed off pure so it still reads as shaded geometry.
export const EXTRACT_RGB = {
  red:    [0.78, 0.16, 0.16],
  orange: [0.90, 0.52, 0.13],
  white:  [0.88, 0.88, 0.90],
  green:  [0.30, 0.68, 0.30],
};
// choice: a ZONE_CAPSULE_COLOURS key, or anything else for Auto. heat: the heat map on screen, '' for none.
// Returns { key, rgb } -- the colour drawn.
export function zoneCapsuleColour(choice, heat){
  let c = ZONE_CAPSULE_COLOURS.find(x => x.key === choice);
  if (!c) c = ZONE_CAPSULE_COLOURS.find(x => x.key === ZONE_AUTO_BY_MAP[heat === 'extract' ? 'extract' : heat ? 'damage' : 'none']);
  return { key: c.key, rgb: c.rgb.slice() };
}
// records: hitzones.json capsule rows [slot, part, shape, boneA, boneB, radius, ax, ay, az, bx, by, bz].
// opts.color: [r, g, b] 0..1, written as given. Returns a Group for the scene (not the monster, so no
// traversal of the model meets it), with userData.placed / skipped, readback() and dispose().
export function zoneCapsules(root, records, opts = {}){
  const group = new THREE.Group();
  group.name = 'zone-capsules';
  const bones = new Map();
  for (const b of gidBonesOf(root)) bones.set(b.gid, b.leaf || b.node);
  const geo = new THREE.CapsuleGeometry(1, 1, 6, 24);
  const rgb = opts.color || ZONE_CAPSULE_RGB;
  const color = { value: new THREE.Vector3(rgb[0], rgb[1], rgb[2]) };
  const mats = [], live = [];
  const s = new THREE.Vector3(), y = new THREE.Vector3(), x = new THREE.Vector3(), z = new THREE.Vector3();
  let skipped = 0;
  for (const c of records || []){
    const [slot, part, shape, a, b, r, ax, ay, az, bx, by, bz] = c;
    const ja = bones.get(a), jb = shape === 2 ? bones.get(b) : ja;
    if (!(shape === 0 || shape === 1 || shape === 2) || !ja || !jb){ skipped++; continue; }
    const u = { uA: { value: new THREE.Vector3() }, uB: { value: new THREE.Vector3() }, uR: { value: 0 },
                uBasis: { value: new THREE.Matrix3() }, uColor: color };
    const la = new THREE.Vector3(ax, ay, az).multiplyScalar(0.01);
    const lb = new THREE.Vector3(bx, by, bz).multiplyScalar(0.01);
    const place = () => {
      u.uA.value.copy(la).applyMatrix4(ja.matrixWorld);
      if (shape === 0) u.uB.value.copy(u.uA.value);
      else u.uB.value.copy(lb).applyMatrix4(jb.matrixWorld);
      u.uR.value = r * 0.01 * s.setFromMatrixColumn(root.matrixWorld, 0).length();
      y.subVectors(u.uB.value, u.uA.value);
      const len = y.length();
      if (len < 1e-6) y.set(0, 1, 0); else y.divideScalar(len);
      x.set(Math.abs(y.y) < 0.99 ? 0 : 1, Math.abs(y.y) < 0.99 ? 1 : 0, 0).cross(y).normalize();
      z.crossVectors(x, y);
      u.uBasis.value.set(x.x, y.x, z.x, x.y, y.y, z.y, x.z, y.z, z.z);
    };
    // the faint pass through the body first, then the surface pass over it
    for (const [through, alpha, order] of [[true, 0.2, 9000], [false, 0.5, 9001]]){
      const m = new THREE.ShaderMaterial({ vertexShader: ZONE_VS, fragmentShader: ZONE_FS,
        uniforms: Object.assign({ uAlpha: { value: alpha } }, u),
        transparent: true, depthWrite: false, depthTest: !through, side: THREE.FrontSide });
      const mesh = new THREE.Mesh(geo, m);
      mesh.frustumCulled = false;             // the vertex shader places it; the geometry's bounds are the unit capsule
      mesh.renderOrder = order;
      // placed as the renderer reaches it, after the frame's world matrices -- the posed joints -- are current
      if (through) mesh.onBeforeRender = place;
      mats.push(m);
      group.add(mesh);
    }
    live.push({ slot, part, shape, a, b, u, place });
  }
  group.userData.placed = live.length;
  group.userData.skipped = skipped;
  // placed afresh from the joints' current world matrices, so it answers with nothing being rendered
  group.userData.readback = () => live.map(l => (l.place(), { slot: l.slot, part: l.part, shape: l.shape, a: l.a, b: l.b,
    A: l.u.uA.value.toArray().map(v => +v.toFixed(3)), B: l.u.uB.value.toArray().map(v => +v.toFixed(3)),
    r: +l.u.uR.value.toFixed(3) }));
  group.userData.setColor = c => { if (c) color.value.set(c[0], c[1], c[2]); };
  group.userData.getColor = () => color.value.toArray().map(v => +v.toFixed(3));
  group.userData.dispose = () => { geo.dispose(); for (const m of mats) m.dispose(); };
  return group;
}
