// Salinan finnfinn/proyeksi.py untuk mode demo (/gufinn-test), yang berjalan tanpa server. Aplikasi yang masuk
// memakai GET /api/proyeksi, jadi angka web dan WhatsApp datang dari satu fungsi Python. Aturan dan definisinya
// ditulis di proyeksi.py; tests/forecast.mjs menjaga keduanya tetap sama lewat tests/fixtures/proyeksi.json.
const DAY_MS = 86_400_000;
export const BESAR_X = 3;
export const LANTAI_X = 5;
export const RUTIN_PER_BULAN = 2;
export const MIN_HARI = 14;
export const MIN_TERCATAT = 7;
export const KASAR_HARI = 30;

const dayNumber = (value) => Date.parse(value + 'T00:00:00Z') / DAY_MS;
const isoDay = (number) => new Date(number * DAY_MS).toISOString().slice(0, 10);
const sum = (rows) => rows.reduce((total, tx) => total + tx.jumlah, 0);

export function round1000(n) {
  const sign = n < 0 ? -1 : 1;
  return sign * Math.floor((Math.abs(n) + 500) / 1000) * 1000;
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

export function monthsBack(day, n) {
  const [year, month] = day.split('-').map(Number);
  return new Date(Date.UTC(year, month - 1 - n, 1)).toISOString().slice(0, 10);
}

export function monthEnd(day) {
  const [year, month] = day.split('-').map(Number);
  return new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10);
}

export const forecastHistoryStart = (day) => monthsBack(day, 3);
export const jenisName = (tx) => (tx.subkategori === 'Umum' ? tx.kategori : tx.subkategori);

export function monthSummary(tx, day, first = null) {
  const start = day.slice(0, 8) + '01';
  const end = monthEnd(day);
  const remaining = dayNumber(end) - dayNumber(day);
  const month = tx.filter((t) => t.tanggal >= start && t.tanggal <= end);
  const masuk = sum(month.filter((t) => t.jenis === 'masuk'));
  const keluar = sum(month.filter((t) => t.jenis === 'keluar'));
  const planned = month.filter((t) => t.tanggal > day);
  const past = tx.filter((t) => t.tanggal <= day);
  const firstDay = [...past.map((t) => t.tanggal), ...(first ? [first] : [])].sort()[0] || null;
  const hariData = firstDay ? dayNumber(day) - dayNumber(firstDay) + 1 : 0;
  const result = {
    hari: day, akhir: end, sisa_hari: remaining, masuk, keluar,
    masuk_rencana: sum(planned.filter((t) => t.jenis === 'masuk')),
    keluar_rencana: sum(planned.filter((t) => t.jenis === 'keluar')),
    hari_data: hariData, hari_tercatat: new Set(past.map((t) => t.tanggal)).size, status: '', hari_sampel: null,
    rata_harian: null, estimasi: null, perkiraan_keluar: null, sisa: masuk - keluar, belanja_besar: [], tanpa_rata: []
  };
  if (remaining === 0) return { ...result, status: 'selesai', estimasi: 0, perkiraan_keluar: keluar };
  if (hariData < MIN_HARI || result.hari_tercatat < MIN_TERCATAT) return { ...result, status: 'kurang' };

  const from = [firstDay, monthsBack(day, 3)].sort()[1];
  const yesterday = isoDay(dayNumber(day) - 1);
  const window = tx.filter((t) => t.jenis === 'keluar' && t.tanggal >= from && t.tanggal <= yesterday);
  const days = dayNumber(day) - dayNumber(from);

  const months = [];
  for (let m = from.slice(0, 8) + '01'; m <= yesterday; m = monthsBack(m, -1)) months.push(m.slice(0, 7));
  const perKat = new Map();
  const perDay = new Map();
  const count = new Map();
  for (const t of window) {
    const kat = perKat.get(t.kategori) || new Map();
    kat.set(t.tanggal.slice(0, 7), (kat.get(t.tanggal.slice(0, 7)) || 0) + t.jumlah);
    perKat.set(t.kategori, kat);
    perDay.set(t.tanggal, (perDay.get(t.tanggal) || 0) + t.jumlah);
    const key = t.kategori + '\u0000' + t.subkategori;
    count.set(key, (count.get(key) || 0) + 1);
  }
  const floor = perDay.size ? LANTAI_X * median(perDay.values()) : 0;
  const plannedKeys = new Set(planned.filter((t) => t.jenis === 'keluar').map((t) => t.kategori + '\u0000' + t.subkategori));
  const noAverage = new Set([...plannedKeys].filter((key) => (count.get(key) || 0) <= RUTIN_PER_BULAN * months.length));

  let base = 0;
  const big = [];
  for (const t of window) {
    const monthly = perKat.get(t.kategori);
    const without = months.map((m) => (monthly.get(m) || 0) - (m === t.tanggal.slice(0, 7) ? t.jumlah : 0));
    if (t.jumlah > BESAR_X * median(without) && t.jumlah > floor) big.push(t);
    else if (!noAverage.has(t.kategori + '\u0000' + t.subkategori)) base += t.jumlah;
  }
  const rata = Math.floor((base * 2 + days * 1000) / (days * 2000)) * 1000;
  const estimasi = rata * remaining;
  const perkiraan = round1000(keluar + estimasi);
  big.sort((a, b) => (a.tanggal < b.tanggal ? -1 : a.tanggal > b.tanggal ? 1 : b.jumlah - a.jumlah));
  return {
    ...result, status: hariData <= KASAR_HARI ? 'kasar' : 'normal', hari_sampel: days, rata_harian: rata, estimasi,
    perkiraan_keluar: perkiraan, sisa: round1000(masuk - perkiraan),
    belanja_besar: big.map((t) => ({ tanggal: t.tanggal, catatan: t.catatan || jenisName(t), kategori: t.kategori, jumlah: t.jumlah })),
    tanpa_rata: [...new Set([...noAverage].map((key) => {
      const [kategori, subkategori] = key.split('\u0000');
      return jenisName({ kategori, subkategori });
    }))].sort()
  };
}
