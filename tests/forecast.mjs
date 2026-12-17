// Paritas web/forecast.mjs (mode demo) dengan finnfinn/proyeksi.py lewat tests/fixtures/proyeksi.json.
// Berkas kasus ditulis oleh python -m tests.test_proyeksi --tulis dan dicek ulang oleh tes Python.
// Jalankan: node tests/forecast.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { forecastHistoryStart, monthSummary, round1000 } from '../web/forecast.mjs';

const ROOT = dirname(dirname(fileURLToPath(import.meta.url)));
const cases = JSON.parse(readFileSync(join(ROOT, 'tests', 'fixtures', 'proyeksi.json'), 'utf8'));

const iso = (n) => new Date(n * 86_400_000).toISOString().slice(0, 10);
const num = (day) => Date.parse(day + 'T00:00:00Z') / 86_400_000;
const tx = (tanggal, jumlah, o) => ({ tanggal, jumlah, jenis: o.jenis || 'keluar', kategori: o.kategori || 'Makanan & Minuman',
  subkategori: o.sub || 'Makan di luar', catatan: o.catatan || '' });

// sama dengan luaskan() di tests/test_proyeksi.py
function expand(recipe) {
  const out = [];
  for (const r of recipe) {
    if (r[0] === 'tx') { out.push(tx(r[1], r[2], r[3])); continue; }
    for (let d = num(r[1]); d <= num(r[2]); d++) {
      const day = iso(d);
      if (r[0] === 'harian') out.push(tx(day, r[3], r[4]));
      else if (Number(day.slice(8)) === r[3]) out.push(tx(day, r[4], r[5]));
    }
  }
  return out;
}

assert.equal(forecastHistoryStart('2027-01-15'), '2026-10-01');
assert.deepEqual([1499, 1500, -1500, -1499, 0].map(round1000), [1000, 2000, -2000, -1000, 0]);
for (const c of cases) assert.deepEqual(monthSummary(expand(c.resep), c.hari, c.pertama), c.hasil, c.nama);
console.log(`Proyeksi: ${cases.length} kasus sama dengan proyeksi.py (3 hari data, tengah bulan, belanja besar, 29 Feb, tanggal 31, pergantian tahun).`);
