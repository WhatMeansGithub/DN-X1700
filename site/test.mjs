// Tests for the web patcher core, for both pages. Needs the original firmware (not in the repo):
//   node site/test.mjs [path/to/X1700FW.BIN] [path/to/X1600FW.BIN] [path/to/X600FW.BIN]
// Defaults: firmware/original/. A missing X1600 or X600 original skips that suite (the X1700 one is required).
// It also builds zips of the firmware on the fly to test the zip path, like Denon's download.
import { createRequire } from 'node:module';
import { readFileSync, existsSync, writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { inflateRawSync } from 'node:zlib';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHash, randomBytes } from 'node:crypto';
import { deflateSync, inflateSync } from 'node:zlib';

const require = createRequire(import.meta.url);
const X = require('./patcher.js');
require('./patches.js');
require('./patches-filter.js');
if (existsSync(new URL('./patches-extras.js', import.meta.url))) require('./patches-extras.js');
require('./x1600/patches.js');
require('./x600/patches.js');
const Z = require('./zdeflate.js');
const D = require('./dspfilter.js');
const S = require('./dspsendlvl.js');
X.setInflate(async (d) => new Uint8Array(inflateRawSync(d)));

let fails = 0;
const ok = (name, cond, info = '') => { console.log(`${cond ? 'PASS' : 'FAIL'}  ${name} ${info}`); if (!cond) fails++; };
const throwsUser = (name, fn) => { try { fn(); ok(name, false, '(did not throw)'); } catch (e) { ok(name, e instanceof X.UserError, '-> ' + e.message.slice(0, 70)); } };
const py = (code, ...args) => execFileSync('python3', ['-I', '-c', code, ...args], { maxBuffer: 1 << 26 });

async function suite(label, P, path, fwName, zipName, size) {
  console.log(`\n== ${label}`);
  const orig = new Uint8Array(readFileSync(path));
  const L = (s) => `${label}: ${s}`;

  // raw .BIN
  const r = X.buildImage(orig, P);
  ok(L('raw BIN: result sha256 equals reference build'), r.sha256 === P.resultSha256, r.sha256.slice(0, 16));
  ok(L('raw BIN: updater integrity rule holds (' + (P.integrity || 'word sum') + ')'), X.integrityOk(r.image, P));
  if (P.integrity === 'crc32') ok(L('raw BIN: header untouched (last 32 bytes except the CRC)'), X.sha256(r.image.subarray(size - 32, size - 4)) === X.sha256(orig.subarray(size - 32, size - 4)));
  ok(L('raw BIN: 11 patch entries + new checksum word'), r.changes.length === 11 && r.checksumWord.new !== r.checksumWord.old, `${r.changes.length} changes`);
  ok(L('result has the expected size'), r.image.length === size, String(r.image.length));
  ok(L('original input is not modified'), X.sha256(orig) === P.originalSha256);

  // zip containing the BIN (deflate), as Denon distributes it
  const dir = join(tmpdir(), 'x1700-site-test'); execFileSync('mkdir', ['-p', dir]);
  const zpath = join(dir, `${label}.zip`);
  py(`import zipfile,sys;z=zipfile.ZipFile(sys.argv[1],'w',zipfile.ZIP_DEFLATED);z.write(sys.argv[2],sys.argv[3]);z.writestr('README.txt','x');z.close()`, zpath, path, `${zipName}/${fwName}`);
  const fromZip = await X.loadFirmware(new Uint8Array(readFileSync(zpath)), P.fwName);
  ok(L('zip: extracted firmware equals original'), X.sha256(fromZip) === P.originalSha256);
  ok(L('zip: patched result equals reference build'), X.buildImage(fromZip, P).sha256 === P.resultSha256);
  const stored = new Uint8Array(py(`import zipfile,sys,io;b=io.BytesIO();z=zipfile.ZipFile(b,'w',zipfile.ZIP_STORED);z.write(sys.argv[1],sys.argv[2]);z.close();sys.stdout.buffer.write(b.getvalue())`, path, fwName));
  ok(L('stored (uncompressed) zip works'), X.sha256(await X.loadFirmware(stored, P.fwName)) === P.originalSha256);
  let noEntry = false; try { await X.extractFromZip(new Uint8Array(py(`import zipfile,sys,io;b=io.BytesIO();z=zipfile.ZipFile(b,'w');z.writestr('other.txt','x');z.close();sys.stdout.buffer.write(b.getvalue())`)), P.fwName); } catch (e) { noEntry = e instanceof X.UserError && e.message.includes(fwName); }
  ok(L(`zip without ${fwName} gives a friendly error naming it`), noEntry);

  // things that must be refused
  throwsUser(L('wrong size is refused'), () => X.buildImage(orig.subarray(0, 1000), P));
  const tampered = orig.slice(); tampered[0x20000] ^= 1;
  throwsUser(L('modified firmware (1 bit) is refused'), () => X.buildImage(tampered, P));
  throwsUser(L('already patched firmware is refused'), () => X.buildImage(r.image, P));
  throwsUser(L(`wrong ${size} byte file is refused`), () => X.buildImage(new Uint8Array(size), P));
  return orig;
}

// SHA-256 against Node's own implementation (several sizes around block boundaries)
const p1700 = process.argv[2] || new URL('../firmware/original/X1700FW.BIN', import.meta.url).pathname;
const p1600 = process.argv[3] || new URL('../firmware/original/X1600FW.BIN', import.meta.url).pathname;
if (!existsSync(p1700)) { console.error('original firmware not found:', p1700); process.exit(2); }
const o1700 = new Uint8Array(readFileSync(p1700));
for (const n of [0, 1, 55, 56, 63, 64, 65, 1000, o1700.length]) {
  const data = o1700.subarray(0, n);
  ok(`sha256 matches node:crypto for ${n} bytes`, X.sha256(data) === createHash('sha256').update(data).digest('hex'));
}

const p600 = process.argv[4] || new URL('../firmware/original/X600FW.BIN', import.meta.url).pathname;
const P1700 = globalThis.X1700_PATCHES, P1600 = globalThis.X1600_PATCHES, P600 = globalThis.X600_PATCHES;
await suite('X1700', P1700, p1700, 'X1700FW.BIN', 'firmware-dnx1700-v2000', 0x400000);

// Filter Control (same page, second patch set): USB fix + menu control of the Parameters filter
{
  console.log('\n== X1700 Filter Control');
  const PF = globalThis.X1700_FILTER_PATCHES;
  const rf = X.buildImage(o1700, PF);
  ok('filter: result sha256 equals reference build', rf.sha256 === PF.resultSha256, rf.sha256.slice(0, 16));
  ok('filter: updater integrity rule holds', X.integrityOk(rf.image, PF));
  ok('filter: USB patches first, then filter-menu', PF.patchSets.join() === P1700.patchSets.concat(['101-filter-menu']).join(), PF.patchSets.join());
  ok('filter: differs from the USB-only result', rf.sha256 !== P1700.resultSha256);
  ok('filter: 14 patch entries + new checksum word', rf.changes.length === 14 && rf.checksumWord.new !== rf.checksumWord.old, String(rf.changes.length));
  ok('filter: Denon DSP package (0x1041A8..0x11FFC8) untouched', X.sha256(rf.image.subarray(0x1041A8, 0x11FFC8)) === X.sha256(o1700.subarray(0x1041A8, 0x11FFC8)));
  const touched = new Set(); for (const c of rf.changes.filter((c) => c.patch === '101-filter-menu')) for (let i = 0; i < c.new.length / 2; i++) touched.add(c.offset + i);
  ok('filter: its patches only touch free flash after the application and one pointer', [...touched].every((o) => (o >= 0xD3A00 && o < 0x100000) || (o >= 0x16C00 && o < 0x16C04)));
  throwsUser('filter: modified firmware is refused', () => { const t = o1700.slice(); t[0x20000] ^= 1; X.buildImage(t, PF); });
  throwsUser('filter: already patched firmware is refused', () => X.buildImage(rf.image, PF));
  throwsUser('filter: USB-only result is refused as input', () => X.buildImage(X.buildImage(o1700, P1700).image, PF));
}
if (existsSync(p1600)) {
  const o1600 = await suite('X1600', P1600, p1600, 'X1600FW.BIN', 'firmware-dnx1600-v2000', 0x200000);
  console.log('\n== cross-model');
  throwsUser('X1600 firmware is refused by the X1700 page', () => X.buildImage(o1600, P1700));
  throwsUser('X1700 firmware is refused by the X1600 page', () => X.buildImage(o1700, P1600));
  let wrongZip = false; try { await X.loadFirmware(new Uint8Array(py(`import zipfile,sys,io;b=io.BytesIO();z=zipfile.ZipFile(b,'w');z.write(sys.argv[1],'X1700FW.BIN');z.close();sys.stdout.buffer.write(b.getvalue())`, p1700)), P1600.fwName); } catch (e) { wrongZip = e instanceof X.UserError; }
  ok('X1700 zip dropped on the X1600 page gives a friendly error', wrongZip);
  ok('X1600 data is marked tested (confirmed by one owner)', P1600.untested === false && P1600.fwName === 'X1600FW.BIN' && P1600.size === 0x200000);
} else console.log('\n(X1600 original not found, X1600 suite skipped)');

if (existsSync(p600)) {
  const o600 = await suite('X600', P600, p600, 'X600FW.BIN', 'firmware-dnx600-v1030', 0x200000);
  console.log('\n== X600 specifics');
  throwsUser('X600 firmware is refused by the X1700 page', () => X.buildImage(o600, P1700));
  if (existsSync(p1600)) throwsUser('X600 firmware is refused by the X1600 page', () => X.buildImage(o600, P1600));
  throwsUser('X1700 firmware is refused by the X600 page', () => X.buildImage(o1700, P600));
  ok('X600 data is marked tested (confirmed by one owner), CRC-32, v1.030', P600.untested === false && P600.fwName === 'X600FW.BIN' && P600.size === 0x200000 && P600.integrity === 'crc32' && P600.version === 'v1.030');
  const bad = o600.slice(); bad[bad.length - 1] ^= 1;
  throwsUser('X600 with a wrong CRC is refused', () => X.buildImage(bad, P600));
  const res = X.buildImage(o600, P600).image;
  ok('X600 size field in the header is kept', new DataView(res.buffer).getUint32(res.length - 8, false) === 0x200000);
  ok('X600 CRC matches Python tools/checksum.py', py(`import sys;sys.path.insert(0,'tools');import checksum;d=open(sys.argv[1],'rb').read();print(int(checksum.ok_crc32(d)))`, (await (async()=>{const {writeFileSync}=await import('node:fs');const f=join(tmpdir(),'x600-result.bin');writeFileSync(f,res);return f;})())).toString().trim() === '1');
} else console.log('\n(X600 original not found, X600 suite skipped)');

// ---- zdeflate: our own zlib inflate and optimal-parsing deflate ----
{
  console.log('\n== zdeflate');
  const text = new TextEncoder().encode('the quick brown fox jumps over the lazy dog. '.repeat(300) + 'DN-X600 '.repeat(50));
  const noise = new Uint8Array(randomBytes(20000));
  const mixed = new Uint8Array(30000); for (let i = 0; i < mixed.length; i++) mixed[i] = (i * 7 + (i >> 5) * 13 + (i % 251 < 40 ? 0 : i * 31)) & 255;
  const cases = { empty: new Uint8Array(0), one: new Uint8Array([42]), zeros: new Uint8Array(100000), text, noise, mixed, same: new Uint8Array(70000).fill(7) };
  for (const [n, d] of Object.entries(cases)) {
    const z = Z.deflate(d);
    ok(`zdeflate ${n}: Node zlib inflates it back`, Buffer.compare(inflateSync(z), d) === 0, `${d.length} -> ${z.length}`);
    ok(`zdeflate ${n}: our inflate reads it back`, Buffer.compare(Z.inflate(z).data, d) === 0);
  }
  for (const [n, d] of Object.entries(cases)) ok(`zdeflate inflate reads Node zlib output (${n})`, Buffer.compare(Z.inflate(new Uint8Array(deflateSync(d, { level: 9 }))).data, d) === 0);
  ok('zdeflate: stored block input is read', Buffer.compare(Z.inflate(new Uint8Array(deflateSync(noise, { level: 0 }))).data, noise) === 0);
  ok('zdeflate: fixed-Huffman stream is read', Buffer.compare(Z.inflate(new Uint8Array(deflateSync(text, { strategy: 4 }))).data, text) === 0);
  ok('zdeflate: no larger than zlib level 9 on text', Z.deflate(text).length <= deflateSync(text, { level: 9 }).length);
  let bad = false; try { const z = Z.deflate(text); z[z.length - 1] ^= 1; Z.inflate(z); } catch (e) { bad = true; }
  ok('zdeflate: a wrong Adler-32 is detected', bad);
}

// ---- X600 baked Filter Control (site/dspfilter.js), cross-checked against tools/dsp_filter.py ----
if (existsSync(p600)) {
  console.log('\n== X600 Filter Control (DSP package rebuild)');
  const o600 = new Uint8Array(readFileSync(p600));
  const usb = X.buildImage(o600, P600);
  const P2 = D.P2_OFF, P2E = D.P2_ENDS.X600, LEN = P2E - P2;
  const sec = (img) => D.readPackage(img, 'X600').data.map((x) => createHash('sha256').update(x).digest('hex'));
  const origSecs = sec(o600);
  const same = (a, b) => Buffer.compare(Buffer.from(a), Buffer.from(b)) === 0;

  // 1. Denon-stock settings reproduce the original DSP data exactly
  const stock = D.build(o600, 'X600', { lp: 0.46, hp: 0.46, gate: 400, range: 'stock' });
  ok('stock curve + resonance 0.46 + gate 400 Hz: gate lands on Denon\'s step 170', stock.info.gateIndex === 170, String(stock.info.gateIndex));
  ok('stock settings: all nine DSP sections decompress to the original data', stock.info.data.every((d, k) => same(d, stock.info.origData[k])));
  ok('stock settings: the package is byte-identical to the original', same(stock.pkg, o600.subarray(P2, P2E)));
  const stock2 = D.build(o600, 'X600', D.fromForm({ lpPercent: 52, hpPercent: 52, gate: 400, range: 'stock' }));
  ok('form values "Denon stock" (52 %, 52 %, 400 Hz, Stock) map to the same thing', same(stock2.pkg, o600.subarray(P2, P2E)) && D.isStock({ lpPercent: 52, hpPercent: 52, gate: 400, range: 'stock' }));
  const sg = D.build(o600, 'X600', { lp: 0.46, hp: 0.46, gate: 'stock', range: 'stock' });
  ok('gate "stock" (index 170, constants untouched) is identical too', same(sg.pkg, o600.subarray(P2, P2E)));
  ok('percent to resonance: 28 % = 0.25, 52 % = 0.46, 100 % = 0.893, 0 % = 0', D.resonanceFromPercent(28) === 0.25 && D.resonanceFromPercent(52) === 0.46 && Math.abs(D.resonanceFromPercent(100) - 0.892857) < 1e-6 && D.resonanceFromPercent(0) === 0);

  // 2. JS output decompresses to what Python produces (sha256 of each unpacked section), for several parameter sets
  const sets = [
    { lp: 0.25, hp: 0.20, gate: 400, range: 600 }, { lp: 0.25, hp: 0.196, gate: 400, range: 600 }, { lp: 0.46, hp: 0.46, gate: 400, range: 'stock' },
    { lp: 0, hp: 0, gate: 'off', range: 150 }, { lp: 0.893, hp: 0.893, gate: 1000, range: 2500 }, { lp: 0.3, hp: 0.1, gate: 105, range: 350 },
    { lp: 0.12, hp: 0.7, gate: 'off', range: 'stock' }, { lp: 0.5, hp: 0.35, gate: 250, range: 1200 }, { lp: 0.46, hp: 0.46, gate: 400, range: 600 },
  ];
  const pyExe = new URL('../.venv/bin/python', import.meta.url).pathname;
  const pyCases = sets.map((c) => ({ ...c, gate: c.gate === 'off' ? -1 : c.gate, range: c.range === 'stock' ? null : c.range }));
  const code = `import sys,json,hashlib,struct,zlib;sys.path.insert(0,'tools')
import dsp_filter as d
out=[]
for c in json.loads(sys.argv[1]):
    new,info=d.build('X600',c['lp'],c['hp'],c['gate'],c['range'] if c['range'] else 'stock',False)
    secs=[]
    for k in range(9):
        s,_,size,packed=struct.unpack('>4I',new[12+16*k:28+16*k]);o=s-0x80000000
        secs.append(hashlib.sha256(zlib.decompressobj().decompress(d.swap(new[o:o+((packed+3)&~3)]))).hexdigest())
    out.append({'secs':secs,'gate':info['gate_index']})
print(json.dumps(out))`;
  let pyOut = null;
  if (existsSync(pyExe)) pyOut = JSON.parse(execFileSync(pyExe, ['-I', '-c', code, JSON.stringify(pyCases)], { maxBuffer: 1 << 26, cwd: new URL('..', import.meta.url).pathname }).toString());
  else console.log('(.venv python not found: Python cross-check skipped)');
  const label = (c) => `LPF ${c.lp} HPF ${c.hp} gate ${c.gate} range ${c.range}`;
  for (let i = 0; i < sets.length; i++) {
    const r = D.build(o600, 'X600', sets[i]);
    const shas = r.info.data.map((d) => createHash('sha256').update(d).digest('hex'));
    ok(`fits in the original package (${label(sets[i])})`, r.pkg.length === LEN && r.info.slack >= 0, `slack ${r.info.slack}`);
    ok(`sections unpack to the same data in a separate inflater (${label(sets[i])})`, (() => {
      const dv = new DataView(r.pkg.buffer, r.pkg.byteOffset, r.pkg.length);
      for (let k = 0; k < 9; k++) {
        const s = dv.getUint32(12 + 16 * k) - 0x80000000, packed = dv.getUint32(12 + 16 * k + 12);
        if (createHash('sha256').update(inflateSync(Buffer.from(D.swap(r.pkg.subarray(s, s + ((packed + 3) & ~3)))), { finishFlush: 2 })).digest('hex') !== shas[k]) return false;
      }
      return true;
    })());
    if (pyOut) ok(`JS and Python (tools/dsp_filter.py) agree on all 9 unpacked sections (${label(sets[i])})`, shas.every((h, k) => h === pyOut[i].secs[k]) && r.info.gateIndex === pyOut[i].gate, `gate ${r.info.gateIndex}`);
  }

  // 3. every range option x a spread of gates and resonances fits and round-trips (build verifies each section)
  let worst = Infinity, count = 0;
  for (const range of ['stock', ...D.MIDS]) for (const gate of ['off', 100, 400, 1000]) {
    const r = D.build(o600, 'X600', { lp: 0.893, hp: 0.893, gate: range === 'stock' && gate === 'off' ? 'off' : gate, range });
    worst = Math.min(worst, r.info.slack); count++;
  }
  ok(`all ${count} range/gate corners fit with extreme resonance`, worst >= 0, `smallest slack ${worst} bytes`);
  const dflt = D.build(o600, 'X600', {});
  console.log(`      default settings: slack ${dflt.info.slack} bytes; extreme corners: smallest slack ${worst} bytes; recompressed sections ${dflt.info.recompressed}`);

  // 4. the whole image: USB fix + filter, CRC rule, only the DSP package and the CRC differ from the USB-only build
  const fi = D.applyToImage(usb.image, 'X600', {}, X, P600);
  ok('filter image: same size, CRC-32 valid by the updater rule', fi.image.length === usb.image.length && X.integrityOk(fi.image, P600));
  ok('filter image: matches Python tools/checksum.py CRC rule', (() => { const f = join(tmpdir(), 'x600-filter.bin'); writeFileSync(f, fi.image); return py(`import sys;sys.path.insert(0,'tools');import checksum;d=open(sys.argv[1],'rb').read();print(int(checksum.ok_crc32(d)))`, f).toString().trim() === '1'; })());
  const diffs = []; for (let i = 0; i < fi.image.length; i++) if (fi.image[i] !== usb.image[i]) diffs.push(i);
  ok('filter image: only the DSP package (0x1041A8..0x11F020) and the CRC differ from the USB-only build', diffs.every((i) => (i >= P2 && i < P2E) || i >= fi.image.length - 4), `${diffs.length} bytes differ`);
  ok('filter image: the USB patches are still in place', P600.patches.every((e) => X.toHex(fi.image.subarray(e.offset, e.offset + e.new.length / 2)) === e.new));
  ok('filter image: differs from the USB-only build', X.sha256(fi.image) !== usb.sha256);
  const idImg = D.applyToImage(usb.image, 'X600', { lp: 0.46, hp: 0.46, gate: 400, range: 'stock' }, X, P600);
  ok('filter image with Denon-stock settings equals the USB-only build exactly', idImg.image.length === usb.image.length && X.sha256(idImg.image) === usb.sha256);
  // 5. refusals
  let refused = false; try { D.build(o600.subarray(0, 0x100000), 'X600', {}); } catch (e) { refused = e instanceof D.FilterError; }
  ok('a truncated image is refused with a FilterError', refused);
  refused = false; try { const t = o600.slice(); t[P2 + 1] ^= 1; D.build(t, 'X600', {}); } catch (e) { refused = e instanceof D.FilterError; }
  ok('a damaged DSP package header is refused', refused);
  refused = false; try { const t = o600.slice(); t[P2 + 12 + 16 * 2 + 3] ^= 4; D.build(t, 'X600', {}); } catch (e) { refused = e instanceof D.FilterError; }
  ok('a damaged DSP section is refused', refused);
}

// ---- X1700 Extra fixes & features: flash patches + DSP send-level routine built in the browser (site/dspsendlvl.js) ----
{
  const PX = globalThis.X1700_EXTRAS_PATCHES, p1700 = process.argv[2] || new URL('../firmware/original/X1700FW.BIN', import.meta.url).pathname;
  if (PX && existsSync(p1700)) {
    console.log('\n== X1700 Extra fixes & features');
    const orig = new Uint8Array(readFileSync(p1700));
    const sh = X.buildImage(orig, PX);
    ok('SH-side image equals the reference build (Filter Control + extension, DSP untouched)', sh.sha256 === PX.resultSha256);
    const r = S.applyToImage(sh.image, PX.dsp, X, PX);
    ok('final image sha256 equals the pinned browser build', X.sha256(r.image) === PX.finalSha256, X.sha256(r.image).slice(0, 16));
    ok('updater integrity rule holds (word sum 0xFFFFFFFF)', X.integrityOk(r.image, PX) && r.image.length === 0x400000);
    ok('DSP package fits with room to spare', r.slack > 1000, `slack ${r.slack} bytes; recompressed sections ${r.recompressed}`);
    const secs = D.readPackage(r.image, 'X1700').data.map((d) => X.sha256(d));
    ok('all nine DSP sections unpack to the reference (Python zopfli build) content', secs.every((h, k) => h === PX.dsp.sectionSha256[k]));
    const diffs = []; for (let i = 0; i < r.image.length; i++) if (r.image[i] !== sh.image[i]) diffs.push(i);
    ok('only the DSP package (0x1041A8..0x11FFC8) and the checksum differ from the SH-side image', diffs.every((i) => (i >= D.P2_OFF && i < D.P2_ENDS.X1700) || i >= r.image.length - 4), `${diffs.length} bytes`);
    ok('the Filter Control + extension patches are still in place', PX.patches.every((e) => X.toHex(r.image.subarray(e.offset, e.offset + e.new.length / 2)) === X.toHex(sh.image.subarray(e.offset, e.offset + e.new.length / 2))));
    const f = join(tmpdir(), 'x1700-extras.bin'); writeFileSync(f, r.image);
    let guard = ''; try { guard = execFileSync('python3', ['tools/guard_update_path.py', 'check', f], { cwd: new URL('..', import.meta.url).pathname }).toString(); } catch (e) { guard = String(e.stdout || e.message); }
    ok('update-path guard (tools/guard_update_path.py check) passes on the browser-built image', /OK/i.test(guard) && !/FAIL/i.test(guard), guard.trim().split('\n').pop().slice(0, 80));
    let refused = false; try { const t = sh.image.slice(); t[D.P2_OFF + 1] ^= 1; S.build(t, PX.dsp, X.sha256); } catch (e) { refused = e instanceof D.FilterError; }
    ok('a damaged DSP package header is refused', refused);
    refused = false; try { S.build(orig, Object.assign({}, PX.dsp, { callOld: PX.dsp.callOld ^ 1 }), X.sha256); } catch (e) { refused = e instanceof D.FilterError; }
    ok('an unexpected call site word is refused', refused);
    refused = false; try { S.applyToImage(X.buildImage(orig, PX).image, Object.assign({}, PX.dsp, { sectionSha256: PX.dsp.sectionSha256.map((h, k) => k === 2 ? '0'.repeat(64) : h) }), X, PX); } catch (e) { refused = e instanceof D.FilterError; }
    ok('a wrong reference hash for a DSP section is refused', refused);
  }
}

console.log(fails ? `\n${fails} FAILED` : '\nALL PASS');
process.exit(fails ? 1 : 0);
