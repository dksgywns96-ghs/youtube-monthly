// 공개 사이트 데이터 암호화/복호화. 비밀번호(SITE_PASSWORD)로 AES-256-GCM(PBKDF2-SHA256 600000회).
// 사용: SITE_PASSWORD=... node encrypt_site.mjs <원본data폴더> <출력data폴더>          (암호화)
//       SITE_PASSWORD=... node encrypt_site.mjs --decrypt <암호data폴더> <출력폴더>   (복호화: 매일 빌드가 이어 받기용)
// API 키는 더 이상 사이트에 넣지 않는다(보기 전용). 내용이 같은 파일은 다시 암호화하지 않아 저장소가 불필요하게 커지지 않게 한다.
import { readFileSync, writeFileSync, readdirSync, mkdirSync, rmSync, existsSync } from 'node:fs';
import { pbkdf2Sync, randomBytes, createCipheriv, createDecipheriv } from 'node:crypto';
const args = process.argv.slice(2);
const pw = process.env.SITE_PASSWORD;
if (!pw) throw new Error('SITE_PASSWORD 없음');
const iter = 600000;
const derive = (salt) => pbkdf2Sync(pw, salt, iter, 32, 'sha256');
const decWith = (key, b64) => { const b = Buffer.from(b64.trim(), 'base64'); const d = createDecipheriv('aes-256-gcm', key, b.subarray(0, 12));
  d.setAuthTag(b.subarray(-16)); return Buffer.concat([d.update(b.subarray(12, -16)), d.final()]).toString('utf8'); };
const encWith = (key, text) => { const iv = randomBytes(12); const c = createCipheriv('aes-256-gcm', key, iv);
  return Buffer.concat([iv, c.update(text, 'utf8'), c.final(), c.getAuthTag()]).toString('base64'); };
const oldKey = (dir) => { // 기존 사이트의 salt 로 만든 키(비밀번호가 맞을 때만)
  try { const m = JSON.parse(readFileSync(`${dir}/meta.json`, 'utf8')); const k = derive(Buffer.from(m.salt, 'base64'));
    decWith(k, readFileSync(`${dir}/manifest.enc`, 'utf8')); return { key: k, salt: m.salt }; } catch { return null; } };

if (args[0] === '--decrypt') {
  const [, src, out] = args; const o = oldKey(src);
  if (!o) { console.log('복호화할 기존 데이터 없음(또는 비밀번호 다름)'); process.exit(0); }
  mkdirSync(out, { recursive: true }); let n = 0;
  for (const f of readdirSync(src)) {
    if (!f.endsWith('.enc') || f === 'secret.enc') continue;
    try { writeFileSync(`${out}/${f.replace(/\.enc$/, '.json')}`, decWith(o.key, readFileSync(`${src}/${f}`, 'utf8'))); n++; } catch { console.log('복호화 실패:', f); }
  }
  console.log(`복호화 ${n}개`);
} else {
  const [src, out] = args; mkdirSync(out, { recursive: true });
  const o = oldKey(out); let fresh, saltB64; // 비밀번호가 같으면 기존 salt 유지(안 바뀐 파일은 그대로 둠)
  if (o) { fresh = o.key; saltB64 = o.salt; } else { const s = randomBytes(16); fresh = derive(s); saltB64 = s.toString('base64'); }
  writeFileSync(`${out}/meta.json`, JSON.stringify({ salt: saltB64, iter }));
  const want = new Set(); let changed = 0;
  for (const f of readdirSync(src)) {
    if (!f.endsWith('.json')) continue;
    const name = f.replace(/\.json$/, '.enc'); want.add(name);
    const text = readFileSync(`${src}/${f}`, 'utf8'); const p = `${out}/${name}`;
    if (o && existsSync(p)) { try { if (decWith(fresh, readFileSync(p, 'utf8')) === text) continue; } catch {} }
    writeFileSync(p, encWith(fresh, text)); changed++;
  }
  for (const f of readdirSync(out)) if (f.endsWith('.enc') && !want.has(f)) rmSync(`${out}/${f}`); // 예전 secret.enc(키) 포함 정리
  console.log(`암호화 완료(바뀐 파일 ${changed}개)`);
}
