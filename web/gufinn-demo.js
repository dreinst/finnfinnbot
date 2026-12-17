import { SEED } from './store.js';
import { monthSummary } from './forecast.mjs';

const KEY = 'gufinn-demo-v1';
const TRASH_DAYS = 30 * 86_400_000;
const sampleExpenses = [
  ['Belanja dapur', 'Makanan & Minuman', 'Groceries', 'BCA', 580_000],
  ['Kopi Tuku', 'Makanan & Minuman', 'Makan di luar', 'GoPay', 38_000],
  ['Isi bensin', 'Transportasi', 'BBM', 'BCA', 150_000],
  ['Tagihan internet', 'Tagihan', 'Internet', 'BCA', 345_000],
  ['Makan siang', 'Makanan & Minuman', 'Makan di luar', 'Tunai', 72_000],
  ['Belanja mingguan', 'Makanan & Minuman', 'Groceries', 'GoPay', 395_000],
];

function seed(today) {
  const [year, month] = today.split('-').map(Number);
  const entries = [];
  const add = (date, jenis, details) => {
    if (date > today) return;
    const [catatan, kategori, subkategori, dompet, jumlah] = details;
    entries.push({ id: entries.length + 1, tanggal: date, jenis, catatan, kategori, subkategori, dompet, jumlah, waktu: '10:23', sumber: 'app' });
  };
  for (let offset = 3; offset >= 0; offset--) {
    const date = (day) => new Date(Date.UTC(year, month - 1 - offset, day)).toISOString().slice(0, 10);
    add(date(1), 'masuk', ['Gaji', 'Gaji', 'Umum', 'BCA', 7_500_000]);
    sampleExpenses.forEach((row, index) => add(date(index * 4 + 2), 'keluar', row));
  }
  return { entries, next: entries.length + 1, receivables: [
    { id: 1, debtor: 'Rudi', amount: 700_000, paid: 200_000, due_date: today, note: 'Data contoh' }
  ] };
}

export class DemoStore {
  constructor(today) {
    this.today = today;
    this.data = seed(today);
    try {
      const saved = JSON.parse(localStorage.getItem(KEY));
      if (saved && Array.isArray(saved.entries) && Number.isSafeInteger(saved.next)) this.data = saved;
    } catch { /* Use the example data if storage is unavailable. */ }
  }

  persist() {
    try { localStorage.setItem(KEY, JSON.stringify(this.data)); }
    catch { /* Keep the current demo usable in this tab. */ }
  }

  reset() {
    this.data = seed(this.today);
    this.persist();
  }

  async categories() {
    return SEED.map(([jenis, kategori, subkategori, ikon, aktif], i) => ({ id: i + 1, jenis, kategori, subkategori, ikon, aktif }));
  }

  async list(from, to) {
    return this.data.entries.filter((tx) => !tx.deleted_at && tx.tanggal >= from && tx.tanggal <= to)
      .sort((a, b) => b.tanggal.localeCompare(a.tanggal) || b.waktu.localeCompare(a.waktu) || b.id - a.id);
  }

  async add(tx) {
    const row = { ...tx, id: this.data.next++ };
    this.data.entries.push(row);
    this.persist();
    return row;
  }

  async update(id, tx) {
    const index = this.data.entries.findIndex((row) => row.id === id && !row.deleted_at);
    if (index < 0) throw new Error('Catatan tidak ditemukan.');
    const row = { ...tx, id };
    this.data.entries[index] = row;
    this.persist();
    return row;
  }

  async remove(id) {
    const row = this.data.entries.find((item) => item.id === id && !item.deleted_at);
    if (!row) throw new Error('Catatan tidak ditemukan.');
    row.deleted_at = Date.now();
    this.persist();
  }

  async api(method, url, body) {
    if (method === 'GET' && url === '/api/me') return { mode: 'owner', nama: 'Penguji' };
    const forecast = /^\/api\/proyeksi\?hari=(\d{4}-\d{2}-\d{2})$/.exec(url);
    if (method === 'GET' && forecast) return monthSummary(this.data.entries.filter((tx) => !tx.deleted_at), forecast[1]);
    if (method === 'GET' && url === '/api/wallets') {
      const totals = new Map();
      for (const tx of this.data.entries) {
        if (tx.deleted_at) continue;
        const dompet = tx.dompet || '';
        const wallet = totals.get(dompet) || { dompet, total: 0, n: 0, rencana: 0 };
        wallet[tx.tanggal > this.today ? 'rencana' : 'total'] += tx.jenis === 'masuk' ? tx.jumlah : -tx.jumlah;
        wallet.n++;
        totals.set(dompet, wallet);
      }
      return [...totals.values()];
    }
    if (method === 'GET' && url === '/api/receivables') return this.data.receivables || [];
    if (method === 'POST' && url === '/api/receivables') {
      if (!this.data.receivables) this.data.receivables = [];
      const rows = this.data.receivables;
      const row = { id: rows.length + 1, paid: 0, ...body };
      rows.push(row);
      this.persist();
      return row;
    }
    const payment = /^\/api\/receivables\/(\d+)\/payments$/.exec(url);
    if (method === 'POST' && payment) {
      const row = this.data.receivables?.find((item) => item.id === Number(payment[1]));
      if (!row || body.amount > row.amount - row.paid) throw new Error('Pembayaran melebihi sisa piutang.');
      row.paid += body.amount;
      this.persist();
      return row;
    }
    const cutoff = Date.now() - TRASH_DAYS;
    if (method === 'GET' && url === '/api/trash') {
      return this.data.entries.filter((tx) => tx.deleted_at >= cutoff).sort((a, b) => b.deleted_at - a.deleted_at);
    }
    const restore = /^\/api\/trash\/(\d+)\/restore$/.exec(url);
    if (method === 'POST' && restore) {
      const tx = this.data.entries.find((row) => row.id === Number(restore[1]) && row.deleted_at >= cutoff);
      if (!tx) throw new Error('Catatan tidak tersedia.');
      delete tx.deleted_at;
      this.persist();
      return { ok: true };
    }
    throw new Error('Fitur ini tidak tersedia dalam mode tes.');
  }
}
