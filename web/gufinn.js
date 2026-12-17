import { api as serverApi, ServerStore } from './store.js';
import { DemoStore } from './gufinn-demo.js';
import { openNotifications } from './gufinn-notifications.js';
import { parseAmount, parseText } from './parse.js';
import { scanReceipt, stopOcr } from './ocr.js';

const $ = (id) => document.getElementById(id);
const dialog = $('dialog');
const content = $('dialog-content');
const formatter = new Intl.NumberFormat('id-ID');
const dateFormatter = new Intl.DateTimeFormat('id-ID', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
const jakarta = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Jakarta', year: 'numeric', month: '2-digit', day: '2-digit' });
const tabs = ['beranda', 'arus-kas', 'dompet', 'laporan', 'piutang'];
const state = { user: null, view: '', month: '', period: 'a-month', cats: [], wallets: [], drafts: [], index: new Map(), draw: 0 };
let receiptUrl = '', draft = null, pending = false, toastTimer;

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
}
const rp = (amount) => `Rp\u00a0${formatter.format(Math.abs(amount))}`; // spasi tak terputus: Rp dan angka tetap sebaris
const signed = (amount) => (amount < 0 ? '−' : amount > 0 ? '+' : '') + rp(amount);
const minus = (amount) => (amount < 0 ? '−' : '') + rp(amount);
// Label batang grafik: 214 rb, 1,9 jt, 1,3 M
function short(amount) {
  const unit = amount >= 1e9 ? [1e9, ' M'] : amount >= 1e6 ? [1e6, ' jt'] : amount >= 1e3 ? [1e3, ' rb'] : [1, ''];
  const value = amount / unit[0];
  const digits = unit[0] === 1 || value >= 100 ? 0 : 1;
  return formatter.format(Number(value.toFixed(digits))) + unit[1];
}
const iso = (date) => date.toISOString().slice(0, 10);
const localDate = () => {
  const parts = Object.fromEntries(jakarta.formatToParts().map(({ type, value }) => [type, value]));
  return `${parts.year}-${parts.month}-${parts.day}`;
};
const demo = /^\/gufinn-test\/?$/.test(location.pathname);
const store = demo ? new DemoStore(localDate()) : new ServerStore();
const api = demo ? store.api.bind(store) : serverApi;
const magic = !demo && location.pathname === '/gufinn/masuk';
const magicToken = magic ? new URLSearchParams(location.search).get('t') || '' : '';
if (demo) {
  $('login').hidden = true;
  $('demo-banner').hidden = false;
}
if (magic) {
  $('login').hidden = true;
  $('magic').hidden = false;
}
const humanDate = (date) => dateFormatter.format(new Date(date + 'T00:00:00Z'));
const monthLabel = (month) => new Intl.DateTimeFormat('id-ID', { month: 'long', year: 'numeric', timeZone: 'UTC' })
  .format(new Date(month + '-01T00:00:00Z'));
const net = (tx) => tx.jenis === 'masuk' ? tx.jumlah : -tx.jumlah;
function monthEnd(month) {
  const [year, numberedMonth] = month.split('-').map(Number);
  return iso(new Date(Date.UTC(year, numberedMonth, 0)));
}
function totals(items) {
  return items.reduce((result, tx) => {
    result[tx.jenis] += tx.jumlah;
    return result;
  }, { masuk: 0, keluar: 0 });
}
function notify(message) {
  $('toast').textContent = message;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3400);
}
function fail(error) {
  if (error.status === 401) {
    state.user = null;
    state.draw++;
    if (dialog.open) dialog.close();
    $('app').hidden = true;
    $('magic').hidden = true;
    $('login').hidden = false;
    return notify('Sesi berakhir. Masuk kembali untuk melanjutkan.');
  }
  notify(error.message || 'Terjadi kesalahan.');
}
function open(title, markup) {
  $('dialog-title').textContent = title;
  content.innerHTML = markup;
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}
function close() { if (dialog.open && !pending) dialog.close(); }
$('close').onclick = close;
dialog.addEventListener('cancel', (event) => { if (pending) event.preventDefault(); });
dialog.addEventListener('close', () => {
  if (dialog.open) return;
  draft = null;
  if (receiptUrl) URL.revokeObjectURL(receiptUrl);
  receiptUrl = '';
  content.replaceChildren();
  stopOcr();
});

function row(tx) {
  const plan = tx.tanggal > localDate() ? ` <span class="plan-tag">rencana ${esc(humanDate(tx.tanggal).replace(/ \d{4}$/, ''))}</span>` : '';
  return `<li class="row-item"><button type="button" class="row-button spread" data-tx="${tx.id}">
    <span class="compact"><strong>${esc(tx.catatan || tx.subkategori)}</strong>
      <small>${esc([tx.kategori, tx.dompet, tx.waktu].filter(Boolean).join(' · '))}${plan}</small></span>
    <span class="value ${tx.jenis === 'masuk' ? 'income' : ''}">${signed(net(tx))}</span></button></li>`;
}
function items(list, empty = 'Belum ada catatan.') {
  return list.length ? `<ul class="card item-list">${list.map(row).join('')}</ul>` : `<p class="card muted">${empty}</p>`;
}
function amounts(total) {
  return `<div class="summary"><div class="compact"><small>Masuk</small><strong class="income">+${rp(total.masuk)}</strong></div>
    <div class="compact"><small>Keluar</small><strong>−${rp(total.keluar)}</strong></div></div>`;
}
function heading(name, subtitle) {
  return `<div class="grid"><h1>${name}</h1>${subtitle ? `<p class="muted">${subtitle}</p>` : ''}</div>`;
}
function lackingData(s) {
  return s.hari_data < 14 ? `Belum cukup data (baru ${s.hari_data} hari)` : `Belum cukup data (baru ${s.hari_tercatat} hari tercatat)`;
}
// Satu definisi sisa dari GET /api/proyeksi (finnfinn/proyeksi.py): masuk dan keluar tercatat bulan ini termasuk
// rencana, dikurangi perkiraan pengeluaran sisa hari. Hero Beranda, kartu ini, dan WhatsApp memakai angka yang sama.
function sisaLabel(s) {
  if (s.status === 'selesai') return 'Sisa akhir bulan';
  return s.estimasi === null ? 'Sisa tercatat bulan ini' : 'Perkiraan sisa akhir bulan';
}
function planLine(s) {
  if (!s.masuk_rencana && !s.keluar_rencana) return '';
  const parts = [s.masuk_rencana && `+${rp(s.masuk_rencana)} masuk`, s.keluar_rencana && `−${rp(s.keluar_rencana)} keluar`].filter(Boolean);
  return `<small>Termasuk rencana: ${parts.join(', ')}</small>`;
}
function forecastCard(s, compact = false) {
  const title = '<h2>Proyeksi akhir bulan</h2>';
  const link = compact ? '<a class="quiet forecast-link" href="#laporan">Lihat di Laporan</a>' : '';
  if (s.status === 'selesai') return `<section class="card grid">${title}
    <p class="muted">Bulan ini berakhir hari ini. Pengeluaran bulan ini ${rp(s.keluar)}, sisa ${minus(s.sisa)}.</p>${link}</section>`;
  if (s.status === 'kurang') return `<section class="card grid">${title}
    <p><strong>${lackingData(s)}</strong></p>
    <p class="muted">Perkiraan muncul setelah 14 hari sejak catatan pertama dan paling sedikit 7 hari tercatat. Sampai saat itu sisa di atas belum dikurangi pengeluaran ${s.sisa_hari} hari lagi.</p>${link}</section>`;
  const big = s.belanja_besar;
  const bigTotal = big.reduce((sum, b) => sum + b.jumlah, 0);
  return `<section class="card grid">${title}
    ${s.status === 'kasar' ? '<p><span class="check">Perkiraan kasar</span></p>' : ''}
    <div class="summary">
      <div class="compact"><small>Perkiraan pengeluaran</small><strong>${rp(s.perkiraan_keluar)}</strong></div>
      <div class="compact"><small>Perkiraan sisa</small><strong>${minus(s.sisa)}</strong></div>
    </div>
    <p class="muted">Rata-rata ${rp(s.rata_harian)} per hari dari ${s.hari_sampel} hari terakhir, tanpa belanja besar. Dikali ${s.sisa_hari} hari lagi: ${rp(s.estimasi)}.</p>
    ${big.length ? `<div class="grid basis"><small>Belanja besar tidak dirata-rata (${rp(bigTotal)})</small>${(compact ? [...big].sort((a, b) => b.jumlah - a.jumlah).slice(0, 2) : big).map((b) =>
      `<div class="spread"><span>${esc(b.catatan)} <small>${esc(humanDate(b.tanggal))}</small></span><span class="value">${rp(b.jumlah)}</span></div>`).join('')}
      ${compact && big.length > 2 ? `<small>dan ${big.length - 2} lainnya</small>` : ''}</div>` : ''}
    ${s.tanpa_rata.length ? `<small>Tidak dirata-rata karena sudah dicatat sebagai rencana: ${esc(s.tanpa_rata.join(', '))}.</small>` : ''}
    ${link}
  </section>`;
}
function home(rows, s) {
  return `<div class="stack">
    ${heading('Halo, ' + esc(state.user.nama || 'Pemilik'), monthLabel(state.month))}
    <section class="hero card grid"><h2>${sisaLabel(s)}</h2><p class="amount">${minus(s.sisa)}</p>${amounts(s)}${planLine(s)}</section>
    ${state.drafts.length ? `<button class="card spread wa-card" type="button" data-wa-drafts>
      <strong>${state.drafts.length} draf perlu dicek, dari WhatsApp</strong><span aria-hidden="true">›</span></button>` : ''}
    ${forecastCard(s, true)}
    <div class="spread"><h2>Transaksi terbaru</h2><a class="quiet" href="#arus-kas">Lihat semua</a></div>
    ${items(rows.slice(0, 5))}
    <section class="card spread"><p>WhatsApp</p>
      <button type="button" class="quiet" data-whatsapp>Detail</button></section>
  </div>`;
}
function cash(rows, selected = '') {
  const q = selected.trim().toLocaleLowerCase('id-ID');
  const days = new Map();
  for (const tx of rows) {
    if (q && ![tx.catatan, tx.kategori, tx.dompet, String(tx.jumlah)].some((value) => String(value || '').toLocaleLowerCase('id-ID').includes(q))) continue;
    if (!days.has(tx.tanggal)) days.set(tx.tanggal, []);
    days.get(tx.tanggal).push(tx);
  }
  $('cash-list').innerHTML = days.size ? Array.from(days, ([day, txs]) =>
    `<section class="grid"><div class="spread"><h3>${humanDate(day)}</h3><small>${signed(txs.reduce((s, tx) => s + net(tx), 0))}</small></div>${items(txs)}</section>`
  ).join('') : '<p class="card muted">Tidak ada transaksi yang cocok.</p>';
}
function monthInput() {
  return `<label>Periode<input id="month" type="month" value="${esc(state.month)}"></label>`;
}
function wallets(data) {
  return `<div class="stack">${heading('Dompet', 'Jumlah bersih transaksi sampai hari ini, tanpa saldo awal. Transaksi rencana belum dihitung.')}
    <a class="card spread" href="#piutang"><strong>Piutang</strong><span class="muted">Lihat rincian ›</span></a>
    ${data.length ? `<section class="card grid">${data.map((w) => `<div class="spread"><div class="compact">
    <h3>${esc(w.dompet || 'Belum dipilih')}</h3><small>${w.n} transaksi${w.rencana ? ` · rencana ${signed(w.rencana)}` : ''}</small></div>
    <strong class="value ${w.total > 0 ? 'income' : ''}">${signed(w.total)}</strong></div>`).join('')}</section>`
    : '<p class="card muted">Nama dompet akan muncul setelah dipakai untuk mencatat.</p>'}</div>`;
}
function receivableList(rows) {
  const today = localDate();
  const balance = rows.reduce((sum, row) => sum + row.amount - row.paid, 0);
  return `<div class="stack">
    <a class="muted" href="#dompet">‹ Dompet</a>
    ${heading('Piutang')}
    <section class="card hero grid"><h2>Sisa piutang</h2><p class="amount">${rp(balance)}</p></section>
    <button class="primary" id="add-receivable" type="button">Tambah piutang</button>
    ${rows.length ? rows.map((row) => {
      const remaining = row.amount - row.paid;
      const overdue = remaining > 0 && row.due_date && row.due_date < today;
      const due = row.due_date ? `Jatuh tempo ${humanDate(row.due_date)}` : 'Tanpa tanggal jatuh tempo';
      return `<section class="card grid">
        <div class="spread"><h3>${esc(row.debtor)}</h3>
          <span class="${remaining ? 'check' : 'income'}">${remaining ? overdue ? 'Lewat tempo' : row.paid ? 'Dibayar sebagian' : 'Terbuka' : 'Lunas'}</span></div>
        <div class="spread"><span class="muted">Sisa ${rp(remaining)}</span><strong>${rp(row.amount)}</strong></div>
        <small>${due}${row.paid ? ` · Dibayar ${rp(row.paid)}` : ''}</small>
        ${row.note ? `<p class="muted">${esc(row.note)}</p>` : ''}
        ${remaining ? `<button type="button" class="secondary" data-receivable-pay="${row.id}">Catat pembayaran</button>` : ''}
      </section>`;
    }).join('') : '<p class="card muted">Belum ada piutang pribadi.</p>'}
  </div>`;
}

function receivableForm(row) {
  const remaining = row ? row.amount - row.paid : 100_000_000_000;
  open(row ? 'Catat pembayaran' : 'Tambah piutang', `<form id="receivable-form" class="grid">
    ${row ? `<p>${esc(row.debtor)} · Sisa ${rp(remaining)}</p>`
      : '<label>Nama peminjam<input name="debtor" required maxlength="80"></label>'}
    <label>Nominal dalam rupiah<input name="amount" required type="number" min="1" max="${remaining}" step="1" inputmode="numeric"></label>
    ${row ? `<label>Tanggal pembayaran<input name="paid_on" type="date" required value="${localDate()}" max="${localDate()}"></label>`
      : '<label>Jatuh tempo<input name="due_date" type="date"></label><label>Catatan<input name="note" maxlength="160"></label>'}
    <button type="submit" class="primary">Simpan</button>
    <p class="message" id="receivable-error" role="status" hidden></p>
  </form>`);
  const requestId = crypto.randomUUID();
  $('receivable-form').onsubmit = async (event) => {
    event.preventDefault();
    if (pending) return;
    const form = event.target;
    const button = form.querySelector('button');
    const data = Object.fromEntries(new FormData(form));
    pending = button.disabled = true;
    try {
      await api('POST', row ? `/api/receivables/${row.id}/payments` : '/api/receivables', {
        ...data, amount: Number(data.amount), request_id: requestId
      });
      dialog.close();
      notify(row ? 'Pembayaran tersimpan.' : 'Piutang tersimpan.');
      render();
    } catch (error) {
      if (error.status === 401) fail(error);
      else {
        $('receivable-error').textContent = error.message;
        $('receivable-error').hidden = false;
      }
    } finally { pending = button.disabled = false; }
  };
}

function report(rows, s) {
  const now = localDate();
  const t = totals(rows);
  const groups = new Map();
  const categories = new Map();
  let plannedTotal = 0;
  const year = state.month.slice(0, 4);
  const monthMode = state.period === 'a-month';
  const last = Number(monthEnd(state.month).slice(8));
  for (const tx of rows) {
    if (tx.jenis !== 'keluar') continue;
    const key = String(monthMode ? 1 + Math.floor((Number(tx.tanggal.slice(8)) - 1) / 7) * 7 : Number(tx.tanggal.slice(5, 7)));
    const group = groups.get(key) || { done: 0, plan: 0 };
    // rencana (bertanggal sesudah hari ini) digambar terpisah dan tidak dihitung sebagai realisasi
    if (tx.tanggal > now) { group.plan += tx.jumlah; plannedTotal += tx.jumlah; }
    else { group.done += tx.jumlah; categories.set(tx.kategori, (categories.get(tx.kategori) || 0) + tx.jumlah); }
    groups.set(key, group);
  }
  const shown = now.startsWith(year) ? Math.max(Number(now.slice(5, 7)), ...[...groups.keys()].map(Number)) : 12;
  const keys = monthMode
    ? Array.from({ length: Math.ceil(last / 7) }, (_, i) => String(i * 7 + 1))
    : Array.from({ length: shown }, (_, i) => String(i + 1));
  const max = Math.max(1, ...[...groups.values()].map((g) => g.done + g.plan));
  const label = (key) => {
    if (!monthMode) return new Intl.DateTimeFormat('id-ID', { month: 'short', timeZone: 'UTC' }).format(new Date(Date.UTC(2000, Number(key) - 1, 1)));
    const end = Math.min(Number(key) + 6, last);
    return end > Number(key) ? `${key}-${end}` : key;
  };
  const current = (key) => monthMode
    ? now.startsWith(state.month) && Number(now.slice(8)) >= Number(key) && Number(now.slice(8)) < Number(key) + 7
    : now.startsWith(year) && Number(now.slice(5, 7)) === Number(key);
  return `<div class="stack">${heading('Laporan')}
    <div class="actions">${monthInput()}<label>Kelompok<select id="period">
      <option value="a-month" ${monthMode ? 'selected' : ''}>Bulan</option><option value="a-year" ${monthMode ? '' : 'selected'}>Tahun</option></select></label></div>
    <section class="hero card grid"><h2>${monthMode ? monthLabel(state.month) : year}</h2>${amounts(t)}${s ? planLine(s) : ''}</section>
    ${s ? forecastCard(s) : ''}
    <section class="card grid"><h2>Pengeluaran per ${monthMode ? 'minggu' : 'bulan'}</h2>
      <div class="chart" role="list">${keys.map((key) => {
        const g = groups.get(key) || { done: 0, plan: 0 };
        const name = label(key);
        const read = `${monthMode ? 'Tanggal ' : ''}${name}: ${rp(g.done)}${g.plan ? `, rencana ${rp(g.plan)}` : ''}`;
        return `<div class="bar-group" role="listitem" aria-label="${esc(read)}"><span class="bar-value" aria-hidden="true">${g.done ? short(g.done) : g.plan ? '' : '0'}${g.plan ? `<small>+${short(g.plan)}</small>` : ''}</span>
          <div class="bar-track" aria-hidden="true">${g.plan ? `<div class="bar plan" style="height:${Math.max(4, 100 * g.plan / max)}%"></div>` : ''}<div class="bar ${current(key) ? 'current' : ''}" style="height:${g.done ? Math.max(4, 100 * g.done / max) : 0}%"></div></div>
          <small aria-hidden="true">${esc(name)}</small></div>`;
      }).join('')}</div>
      <small>${monthMode ? 'Rentang tanggal di bawah batang. ' : ''}${plannedTotal ? 'Batang bergaris adalah rencana, belum terjadi.' : ''}</small></section>
    <section class="card grid"><h2>Per kategori</h2>${categories.size ? [...categories].sort((a,b) => b[1]-a[1]).map(([name, amount]) =>
      `<div class="spread"><span>${esc(name)}</span><strong class="value">${rp(amount)}</strong></div>`).join('') : '<p class="muted">Belum ada pengeluaran pada periode ini.</p>'}
      ${plannedTotal ? `<small>Rencana ${rp(plannedTotal)} belum termasuk.</small>` : ''}</section>
  </div>`;
}
async function render() {
  if (!state.user) return;
  const current = ++state.draw;
  const hash = location.hash.slice(1);
  state.view = tabs.includes(hash) ? hash : 'beranda';
  const view = state.view;
  const slot = $('view');
  slot.setAttribute('aria-busy', 'true');
  for (const link of document.querySelectorAll('[data-tab]')) {
    if (link.dataset.tab === (view === 'piutang' ? 'dompet' : view)) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  slot.innerHTML = '<p class="muted" role="status">Memuat catatan…</p>';
  try {
    if (view === 'piutang') {
      const data = await api('GET', '/api/receivables');
      if (current !== state.draw) return;
      slot.innerHTML = receivableList(data);
      $('add-receivable').onclick = () => receivableForm();
      for (const button of slot.querySelectorAll('[data-receivable-pay]')) {
        const row = data.find((item) => String(item.id) === button.dataset.receivablePay);
        button.onclick = () => receivableForm(row);
      }
      return;
    }
    if (view === 'dompet') {
      const data = await api('GET', '/api/wallets');
      if (current !== state.draw) return;
      state.wallets = data;
      slot.innerHTML = wallets(data);
      return;
    }
    const today = localDate();
    if (view === 'beranda') state.month = today.slice(0, 7);
    const yearly = view === 'laporan' && state.period === 'a-year';
    const showForecast = !yearly && view !== 'arus-kas' && state.month === today.slice(0, 7);
    const year = state.month.slice(0, 4);
    const start = yearly ? year + '-01-01' : state.month + '-01';
    const end = yearly ? year + '-12-31' : monthEnd(state.month);
    const [rows, drafts, summary] = await Promise.all([
      store.list(start, end),
      view === 'beranda' && !demo ? api('GET', '/api/drafts') : [],
      showForecast ? api('GET', `/api/proyeksi?hari=${today}`) : null
    ]);
    if (current !== state.draw) return;
    state.index = new Map(rows.map((tx) => [String(tx.id), tx]));
    if (view === 'beranda') {
      state.drafts = drafts;
      slot.innerHTML = home(rows, summary);
    }
    if (view === 'laporan') slot.innerHTML = report(rows, summary);
    if (view === 'arus-kas') {
      slot.innerHTML = `<div class="stack">${heading('Arus Kas')}<div class="grid">${monthInput()}
        <label>Cari transaksi<input id="search" type="search" placeholder="Nama, kategori, atau jumlah"></label></div>
        <section class="card">${amounts(totals(rows))}</section><div id="cash-list" class="stack"></div></div>`;
      cash(rows);
      $('search').oninput = (e) => cash(rows, e.target.value);
    }
    const month = $('month');
    if (month) month.onchange = (e) => { if (/^\d{4}-\d{2}$/.test(e.target.value)) { state.month = e.target.value; render(); } };
    if ($('period')) $('period').onchange = (e) => { state.period = e.target.value; render(); };
  } catch (error) {
    if (current !== state.draw) return;
    slot.innerHTML = '<p class="card muted">Catatan belum dapat dimuat. Muat ulang halaman untuk mencoba kembali.</p>';
    fail(error);
  } finally {
    if (current === state.draw) slot.removeAttribute('aria-busy');
  }
}

function categoryChoices(jenis, current) {
  return state.cats.filter((c) => c.jenis === jenis && (c.aktif || c.id === current));
}
function categoryId(tx) {
  return state.cats.find((c) => c.jenis === tx.jenis && c.kategori === tx.kategori && c.subkategori === tx.subkategori)?.id || '';
}
function syncWallets() {
  $('wallet-options').replaceChildren(...state.wallets.filter((w) => w.dompet).map((w) => {
    const option = document.createElement('option');
    option.value = w.dompet;
    return option;
  }));
}
function editDraft() {
  const { tx, old, waId, proof } = draft;
  syncWallets();
  open(old ? 'Ubah transaksi' : waId ? 'Ubah draf' : 'Ketik jumlah', `<form id="entry" class="grid">
    ${waId ? `<p class="muted">${esc(proof.label)}</p>` : ''}
    <div class="actions"><label>Jenis<select name="jenis"><option value="keluar">Pengeluaran</option><option value="masuk">Pemasukan</option></select></label>
      <label>Nominal<input inputmode="numeric" name="jumlah" placeholder="Rp 0" value="${tx.jumlah ? formatter.format(tx.jumlah) : ''}" required></label></div>
    <label>Catatan<input name="catatan" maxlength="80" placeholder="Contoh: Kopi Tuku" value="${esc(tx.catatan)}"></label>
    <div class="actions"><label>Tanggal<input name="tanggal" type="date" required value="${esc(tx.tanggal)}"></label>
      <label>Waktu<input type="time" name="waktu" value="${esc(tx.waktu)}"></label></div>
    <label>Kategori<select name="category" required></select></label>
    <label>Dompet<input name="dompet" list="wallet-options" maxlength="40" placeholder="Contoh: GoPay" value="${esc(tx.dompet)}"></label>
    <button class="primary" type="submit">Lanjut</button>
    ${old ? '<button class="danger-button" id="remove" type="button">Pindahkan ke Sampah</button>' : ''}
    <p id="entry-error" class="message" role="status" hidden></p>
  </form>`);
  const form = $('entry');
  const fields = form.elements;
  fields.jenis.value = tx.jenis;
  const category = fields.category;
  const populate = (selected) => {
    category.innerHTML = '<option value="">Pilih kategori</option>' + categoryChoices(fields.jenis.value, selected)
      .map((c) => `<option value="${c.id}">${esc(c.kategori)} · ${esc(c.subkategori)}</option>`).join('');
    category.value = selected || '';
  };
  populate(categoryId(tx));
  fields.jenis.onchange = () => populate('');
  const readEntry = () => {
    const rawAmount = fields.jumlah.value.trim();
    const parsed = parseAmount(rawAmount);
    const c = state.cats.find((item) => String(item.id) === category.value);
    const amount = parsed?.jumlah;
    if (!amount || !Number.isSafeInteger(amount) || amount > 100_000_000_000 || parsed.multiple || parsed.ambiguous || !c) {
      $('entry-error').textContent = 'Periksa nominal dan pilih kategori.';
      $('entry-error').hidden = false;
      return false;
    }
    Object.assign(draft.tx, {
      jenis: fields.jenis.value, jumlah: amount, catatan: fields.catatan.value.trim(), tanggal: fields.tanggal.value, waktu: fields.waktu.value,
      kategori: c.kategori, subkategori: c.subkategori, dompet: fields.dompet.value.trim()
    });
    return true;
  };
  form.onsubmit = (e) => { e.preventDefault(); if (readEntry()) review(); };
  if (old) $('remove').onclick = () => confirmDelete();
}
function newDraft(tx = {}, proof = null, old = null, waId = null) {
  draft = { tx: { jenis: 'keluar', jumlah: null, tanggal: localDate(), waktu: '', catatan: '', dompet: '', sumber: 'app', ...tx }, proof, old, waId };
}
function jamPesan(row) {
  return row.dikirim_at.slice(11, 16).replace(':', '.');
}
async function drafWhatsApp(terbaru = false) {
  if (pending) return;
  open('Draf WhatsApp', '<p class="muted" role="status">Memuat draf…</p>');
  const loading = content.firstElementChild;
  try {
    const rows = await api('GET', '/api/drafts');
    if (!dialog.open || content.firstElementChild !== loading) return;
    const check = (row) => {
      newDraft(row, { label: `Bukti dari WhatsApp, dikirim ${jamPesan(row)}`, text: row.bukti }, null, row.id);
      review();
    };
    if (rows.length === 1 || (terbaru && rows.length)) return check(rows[0]);
    content.innerHTML = rows.length ? `<div class="card grid">${rows.map((row, i) =>
      `<button class="row-button spread" type="button" data-draft-index="${i}"><span class="compact">
        <strong>${esc(row.catatan || row.subkategori || 'Draf WhatsApp')}</strong>
        <small>${esc([row.dompet, jamPesan(row)].filter(Boolean).join(' · '))}</small></span>
        <span class="value">${row.jumlah ? rp(row.jumlah) : 'Isi nominal'}</span></button>`).join('')}</div>`
      : '<p class="card muted">Tidak ada draf yang perlu dicek.</p>';
    for (const button of content.querySelectorAll('[data-draft-index]')) {
      button.onclick = () => check(rows[button.dataset.draftIndex]);
    }
    if (!rows.length) render();
  } catch (error) {
    if (content.firstElementChild === loading) loading.textContent = 'Draf belum dapat dimuat.';
    fail(error);
  }
}
function catat() {
  if (pending) return;
  const latest = state.drafts[0];
  open('Catat', `<div class="grid"><form id="quick-entry" class="card grid">
    <label>Tulis transaksi<input name="entry" placeholder="Contoh: kopi tuku 38rb gopay" maxlength="160" required></label>
    <button type="submit" class="primary">Buat draf</button></form>
    <div class="actions"><button class="secondary" type="button" id="manual">Ketik jumlah</button>
      <button class="secondary" type="button" id="scan">Foto struk</button></div>
    <input id="receipt-file" type="file" accept="image/*" hidden>
    <p id="scan-status" class="muted" role="status" hidden></p>
    <button type="button" class="card wa-card compact" data-whatsapp><strong>Lebih cepat lewat WhatsApp</strong>
      <small>Kirim teks, foto struk, atau pesan suara.</small></button>
    ${latest ? `<button type="button" class="secondary" data-wa-drafts="terbaru">Draf terbaru dari WhatsApp${esc(
      [latest.dompet, jamPesan(latest)].filter(Boolean).map((part) => ', ' + part).join(''))}</button>` : ''}
  </div>`);
  $('manual').onclick = () => { newDraft(); editDraft(); };
  $('quick-entry').onsubmit = (e) => {
    e.preventDefault();
    const proof = e.target.elements.entry.value.trim();
    if (!proof) return;
    const parsed = parseText(proof, localDate());
    const words = (text) => ' ' + text.toLocaleLowerCase('id-ID').replace(/[^\p{L}\p{N}]+/gu, ' ').trim() + ' ';
    const normalizedProof = words(proof);
    const detected = [...state.wallets.map((w) => w.dompet), 'GoPay', 'BCA', 'Tunai', 'OVO', 'DANA']
      .filter(Boolean).sort((a, b) => b.length - a.length)
      .find((wallet) => normalizedProof.includes(words(wallet)));
    if (detected && parsed.catatan.toLowerCase().endsWith(' ' + detected.toLowerCase())) {
      parsed.catatan = parsed.catatan.slice(0, -detected.length).trimEnd();
    }
    newDraft({ ...parsed, dompet: detected || '' }, { text: proof });
    if (!parsed.jumlah || parsed.ambiguous || parsed.multiple || !categoryId(draft.tx)) editDraft();
    else review();
  };
  $('scan').onclick = () => $('receipt-file').click();
  $('receipt-file').onchange = async (e) => {
    const [file] = e.target.files;
    if (!file || pending) return;
    pending = true;
    const status = $('scan-status');
    status.hidden = false;
    status.textContent = 'Membaca struk…';
    for (const button of content.querySelectorAll('button')) button.disabled = true;
    try {
      const data = await scanReceipt(file, localDate(), (msg) => { status.textContent = msg; });
      if (receiptUrl) URL.revokeObjectURL(receiptUrl);
      if (['image/jpeg', 'image/png', 'image/webp', 'image/gif', 'image/avif'].includes(file.type)) receiptUrl = URL.createObjectURL(file);
      newDraft({ ...data, sumber: 'struk' }, { receipt: true });
      if (!data.jumlah || !categoryId(draft.tx)) editDraft();
      else review();
    } catch (error) {
      status.textContent = error.message || 'Struk belum terbaca.';
      for (const button of content.querySelectorAll('button')) button.disabled = false;
    } finally {
      pending = false;
      await stopOcr();
    }
  };
}
function review() {
  const { tx, proof, waId } = draft;
  open('Cek draf', `<div class="grid">
    <section class="card grid"><small>${tx.jenis === 'masuk' ? 'Pemasukan' : 'Pengeluaran'}</small>
      <p class="amount">${tx.jumlah ? rp(tx.jumlah) : 'Isi nominal'}</p><h3>${esc(tx.catatan || tx.subkategori || 'Draf transaksi')}</h3>
      <small>${esc([humanDate(tx.tanggal), tx.waktu].filter(Boolean).join(', '))}</small></section>
    ${proof ? `<section class="card grid"><h3>${esc(proof.label || (proof.receipt ? 'Bukti dari foto struk' : 'Catatan dari web'))}</h3>
      ${proof.receipt && receiptUrl ? `<details><summary>Lihat foto struk</summary><img class="receipt" alt="Foto struk yang kamu pilih" src="${esc(receiptUrl)}"></details>` : ''}
      ${proof.text ? `<p class="proof">${esc(proof.text)}</p>` : ''}</section>` : ''}
    <div class="spread"><h2>Kategori dan dompet</h2><span class="check">Cek lagi</span></div>
    <section class="card grid">
      <div class="spread"><span class="muted">Kategori</span><strong>${esc(tx.kategori || 'Belum dipilih')}</strong></div>
      <small>${esc(tx.subkategori)}</small>
      <div class="spread"><span class="muted">Dompet</span><strong>${esc(tx.dompet || 'Belum dipilih')}</strong></div>
    </section>
    <button id="save" class="primary" type="button" ${tx.jumlah && categoryId(tx) ? '' : 'disabled'}>Simpan</button>
    <div class="actions"><button id="edit" class="secondary" type="button">Ubah</button>
      <button id="discard" class="danger-button" type="button">Buang draf</button></div>
    <small>Catatan baru berubah setelah kamu menekan Simpan.</small></div>`);
  $('edit').onclick = editDraft;
  $('discard').onclick = waId ? buangDrafWhatsApp : close;
  $('save').onclick = saveDraft;
}
async function saveDraft() {
  if (pending) return;
  const { tx, old, waId } = draft;
  pending = true;
  const button = $('save');
  button.disabled = true;
  try {
    const saved = waId ? await api('POST', `/api/drafts/${waId}/simpan`, tx)
      : old ? await store.update(old.id, tx) : await store.add(tx);
    open('Tersimpan', `<div class="grid"><section class="hero card grid"><p class="amount">${signed(net(saved))}</p>
      <p>${esc(saved.catatan || saved.subkategori)}</p></section>
      <button class="primary" id="finish" type="button">Kembali ke ${state.view === 'beranda' ? 'Beranda' : 'daftar'}</button>
      <button class="secondary" id="undo" type="button">Urungkan</button></div>`);
    $('finish').onclick = close;
    $('undo').onclick = async (e) => {
      if (pending) return;
      pending = true;
      e.target.disabled = true;
      try {
        if (old) await store.update(old.id, old);
        else await store.remove(saved.id);
        dialog.close();
        notify('Perubahan diurungkan.');
        render();
      } catch (error) { fail(error); }
      finally { pending = false; e.target.disabled = false; }
    };
    api('GET', '/api/wallets').then((data) => { state.wallets = data; }).catch(() => {});
    render();
  } catch (error) {
    if (waId && error.status === 404) {
      dialog.close();
      render();
    }
    fail(error);
  } finally {
    pending = false;
    button.disabled = false;
  }
}
async function buangDrafWhatsApp() {
  if (pending) return;
  pending = true;
  const button = $('discard');
  button.disabled = true;
  try {
    await api('DELETE', `/api/drafts/${draft.waId}`);
    dialog.close();
    notify('Draf dibuang.');
    render();
  } catch (error) {
    if (error.status === 404) {
      dialog.close();
      render();
    }
    fail(error);
  } finally {
    pending = false;
    button.disabled = false;
  }
}
function confirmDelete() {
  const tx = draft.old;
  open('Pindahkan ke Sampah', `<div class="grid"><p>${esc(tx.catatan || tx.subkategori)} bisa dipulihkan selama 30 hari.</p>
    <button id="confirm-delete" class="danger-button" type="button">Pindahkan ke Sampah</button>
    <button id="cancel-delete" class="secondary" type="button">Batal</button></div>`);
  $('cancel-delete').onclick = editDraft;
  $('confirm-delete').onclick = async (e) => {
    if (pending) return;
    pending = true;
    e.target.disabled = true;
    try {
      await store.remove(tx.id);
      dialog.close();
      notify('Catatan dipindahkan ke Sampah.');
      render();
    } catch (error) { fail(error); }
    finally { pending = false; e.target.disabled = false; }
  };
}
async function whatsapp() {
  if (pending) return;
  open('WhatsApp', '<p class="muted" role="status">Memuat koneksi…</p>');
  const loading = content.firstElementChild;
  try {
    const data = demo ? { tersedia: false } : await api('GET', '/api/wa');
    if (!dialog.open || content.firstElementChild !== loading) return;
    const connected = data.aktif && data.status === 'WORKING';
    const status = connected ? 'Terhubung' : !data.tersedia ? 'Belum terhubung' : !data.aktif ? 'Dijeda'
      : data.status === 'TIDAK_TERJANGKAU' ? 'Sesi WAHA tidak terjangkau' : 'Sesi WAHA belum siap';
    content.innerHTML = `<div class="grid"><section class="card grid">
      <p class="connection" data-connected="${connected}"><span aria-hidden="true"></span> ${status}</p>
      <div class="spread"><h3>Nomor Gufinn</h3><strong>${esc(data.nomor || 'Belum tersedia')}</strong></div>
      ${data.tersedia ? `<label class="wa-toggle"><span>Laporan harian 23.00 WIB</span>
        <input type="checkbox" role="switch" name="laporan_harian" ${data.laporan_harian ? 'checked' : ''}></label>
      <label class="wa-toggle"><span>Pengingat piutang</span>
        <input type="checkbox" role="switch" name="pengingat_tagihan" ${data.pengingat_tagihan ? 'checked' : ''}></label>` : ''}
      </section>
      ${data.tersedia ? `<button id="wa-test" type="button" class="secondary" ${connected ? '' : 'disabled'}>Kirim pesan uji</button>
      ${data.peran === 'anggota' ? '' : `<button id="wa-active" type="button" class="${data.aktif ? 'danger-button' : 'primary'}">${data.aktif ? 'Putuskan' : 'Sambungkan lagi'}</button>`}` : ''}
      <details class="card grid"><summary>Contoh percakapan</summary>
        <p>Kamu · kopi tuku 38rb gopay</p>
        <p>Gufinn · Draf baru. Keluar Rp 38.000 dari GoPay. Balas <strong>ok</strong> untuk simpan.</p>
        <p>Gufinn · Laporan harian 14 Des. Keluar Rp 215.000.</p>
      </details>
      <p class="muted">WAHA bukan jalur resmi WhatsApp, jadi nomor bisa diblokir.</p></div>`;
    if (!data.tersedia) return;
    const change = async (button, path, values, message, refresh = false) => {
      if (pending) return;
      pending = true;
      for (const control of content.querySelectorAll('button, input')) control.disabled = true;
      try {
        await api('POST', path, values);
        notify(message);
      } catch (error) {
        if (button.type === 'checkbox') button.checked = !button.checked;
        fail(error);
        refresh = false;
      } finally {
        pending = false;
        for (const control of content.querySelectorAll('button, input')) control.disabled = control.id === 'wa-test' && !connected;
      }
      if (refresh && dialog.open) whatsapp();
    };
    for (const input of content.querySelectorAll('input[role=switch]')) {
      input.onchange = () => change(input, '/api/wa/pengaturan', { [input.name]: input.checked }, 'Pengaturan disimpan.');
    }
    $('wa-test').onclick = (e) => change(e.currentTarget, '/api/wa/uji', {}, 'Pesan uji terkirim.');
    if ($('wa-active')) $('wa-active').onclick = (e) => change(e.currentTarget, '/api/wa/pengaturan', { aktif: !data.aktif },
      data.aktif ? 'WhatsApp dijeda.' : 'WhatsApp diaktifkan lagi.', true);
  } catch (error) {
    if (content.firstElementChild === loading) loading.textContent = 'Koneksi WhatsApp belum dapat dimuat.';
    fail(error);
  }
}
async function trash() {
  open('Sampah', '<p class="muted" role="status">Memuat…</p>');
  try {
    const rows = await api('GET', '/api/trash');
    if (!dialog.open || $('dialog-title').textContent !== 'Sampah') return;
    content.innerHTML = rows.length ? `<div class="card grid">${rows.map((tx) => `<div class="spread"><div class="compact">
      <strong>${esc(tx.catatan || tx.subkategori)}</strong><small>${rp(tx.jumlah)} · ${humanDate(tx.tanggal)}</small></div>
      <button type="button" data-restore="${tx.id}" class="secondary">Pulihkan</button></div>`).join('')}</div>` : '<p class="card muted">Sampah kosong.</p>';
  } catch (error) { fail(error); }
}
async function people() {
  open('Orang', '<p class="muted" role="status">Memuat…</p>');
  let rows;
  try { rows = await api('GET', '/api/orang'); } catch (error) { fail(error); return; }
  if (!dialog.open || $('dialog-title').textContent !== 'Orang') return;
  const anggota = rows.filter((o) => o.peran === 'anggota');
  content.innerHTML = `<div class="grid"><section class="card grid">${rows.map((o) => `<div class="spread"><div class="compact">
      <strong>${esc(o.nama)}</strong><small>${esc(o.nomor || 'Nomor belum ada')} · ${o.peran === 'pemilik' ? 'Pemilik' : o.aktif ? 'Aktif' : 'Nonaktif'}</small></div>
      ${o.peran === 'anggota' ? `<button type="button" class="${o.aktif ? 'quiet' : 'secondary'}" data-person="${o.id}" data-active="${o.aktif}">${o.aktif ? 'Nonaktifkan' : 'Aktifkan'}</button>` : ''}</div>`).join('')}
      ${anggota.length ? '' : '<p class="muted">Belum ada anggota.</p>'}</section>
    <form id="invite-form" class="card grid"><h3>Undang lewat WhatsApp</h3>
      <label>Nomor WhatsApp<input name="nomor" inputmode="tel" autocomplete="off" required maxlength="20" placeholder="0812 3456 7890"></label>
      <label>Nama<input name="nama" autocomplete="off" required maxlength="40"></label>
      <p class="message" id="invite-error" role="status" hidden></p>
      <button class="primary" type="submit">Undang dan kirim sambutan</button></form>
    <p class="muted">Tiap orang hanya melihat catatannya sendiri. Di sini kamu hanya melihat nama dan nomor tersamar. Paling banyak 20 orang.</p></div>`;
  for (const button of content.querySelectorAll('[data-person]')) {
    button.onclick = async () => {
      button.disabled = true;
      try {
        await api('POST', `/api/orang/${button.dataset.person}`, { aktif: button.dataset.active !== 'true' });
        notify(button.dataset.active === 'true' ? 'Akses dicabut. Catatannya tetap disimpan.' : 'Akses dibuka lagi.');
        people();
      } catch (error) { fail(error); button.disabled = false; }
    };
  }
  $('invite-form').onsubmit = async (e) => {
    e.preventDefault();
    const form = e.target;
    const button = form.querySelector('button');
    button.disabled = true;
    $('invite-error').hidden = true;
    try {
      await api('POST', '/api/orang', { nomor: form.nomor.value.trim(), nama: form.nama.value.trim() });
      notify('Undangan dibuat. Sambutan dikirim lewat WhatsApp.');
      people();
    } catch (error) {
      $('invite-error').textContent = error.message || 'Undangan belum dapat dibuat.';
      $('invite-error').hidden = false;
      button.disabled = false;
    }
  };
}
function privacy() {
  const own = demo ? 'Mode tes memakai data contoh di peramban ini.' : state.user?.peran === 'anggota'
    ? 'Disimpan di server Gufinn. Orang lain di Gufinn tidak bisa membuka catatanmu. Pemilik hanya melihat namamu dan nomor yang disamarkan.' : 'Disimpan di server Gufinn milikmu.';
  open('Privasi dan data', `<div class="grid"><section class="card grid">
    <div class="compact"><h3>Catatan</h3><p class="muted">${own}</p></div>
    <div class="compact"><h3>Foto struk</h3><p class="muted">Dibaca di perangkatmu. Gufinn menyimpan catatannya saja.</p></div>
    ${demo ? '' : `<div class="compact"><h3>Pesan dan foto WhatsApp</h3><p class="muted">Tetap ada di chatmu. Gufinn menyimpan teks bukti selama draf masih ada dan membaca foto tanpa menyimpan salinannya.</p></div>
    <div class="compact"><h3>Suara WhatsApp</h3><p class="muted">Diubah jadi teks di server.</p></div>
    <div class="compact"><h3>AI Gufinn</h3><p class="muted">Saat kamu bertanya, pesan dan catatan terkait dikirim ke Kimi. Maksimal 8 pesan disimpan sebagai konteks. Setelah 2 jam konteks tidak dipakai lagi. Ketik chat baru untuk menghapusnya.</p></div>`}
    ${demo ? '' : '<div class="compact"><h3>Cadangan</h3><p class="muted">Dicadangkan setiap hari. Server menyimpan 14 cadangan terbaru.</p></div>'}
    <div class="compact"><h3>Statistik penggunaan</h3><p class="muted">Mati.</p></div>
    </section><button type="button" class="secondary" data-whatsapp>Koneksi WhatsApp</button>
    ${!demo && state.user?.peran === 'pemilik' ? '<button type="button" class="secondary" id="people">Orang</button>' : ''}
    <button type="button" class="secondary" id="trash">Sampah</button>
    ${demo ? '<button type="button" class="quiet" id="reset-demo">Reset data contoh</button>' : '<button type="button" class="quiet" id="logout">Keluar</button>'}</div>`);
  $('trash').onclick = trash;
  if ($('people')) $('people').onclick = people;
  if (demo) {
    $('reset-demo').onclick = () => {
      open('Reset data contoh', '<div class="grid"><p>Perubahan tes di peramban ini akan diganti dengan data contoh awal.</p><button type="button" class="danger-button" id="confirm-reset-demo">Reset</button></div>');
      $('confirm-reset-demo').onclick = async () => {
        store.reset();
        state.wallets = await api('GET', '/api/wallets');
        dialog.close();
        notify('Data contoh direset.');
        render();
      };
    };
  } else {
    $('logout').onclick = async () => {
      try { await api('POST', '/api/web/logout', {}); location.reload(); }
      catch (error) { fail(error); }
    };
  }
}
async function enter() {
  state.user = await api('GET', '/api/me');
  if (state.user.mode !== 'owner') throw new Error('Akses web khusus pemilik.');
  [state.cats, state.wallets] = await Promise.all([store.categories(), api('GET', '/api/wallets')]);
  state.month = localDate().slice(0, 7);
  if (magic) history.replaceState(null, '', '/gufinn');  // token tidak tertinggal di alamat dan riwayat
  $('login').hidden = true;
  $('magic').hidden = true;
  $('app').hidden = false;
  render();
}
$('login-form').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const button = form.querySelector('button');
  button.disabled = true;
  $('login-error').hidden = true;
  try {
    await api('POST', '/api/web/login', { key: form.elements.key.value.trim() });
    form.reset();
    await enter();
  } catch (error) {
    $('login-error').textContent = error.message;
    $('login-error').hidden = false;
  } finally { button.disabled = false; }
};
$('wa-form').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const button = form.querySelector('button');
  const status = $('wa-status');
  button.disabled = true;
  status.hidden = true;
  try {
    const res = await api('POST', '/api/web/wa-link', { nomor: form.elements.nomor.value.trim() });
    status.textContent = res.pesan;
    status.classList.add('ok');
  } catch (error) {
    status.textContent = error.message;
    status.classList.remove('ok');
  } finally {
    status.hidden = false;
    button.disabled = false;
  }
};
// Nomor yang baru diketik untuk minta tautan juga dipakai di form kode, supaya tidak perlu diketik dua kali.
$('wa-form').elements.nomor.oninput = (e) => { $('kode-form').elements.nomor.value = e.target.value; };
// Pesan galat lama tidak boleh tertinggal saat isian diubah atau saat browser menahan kiriman karena isian tidak valid.
const sembunyikanGalatKode = () => { $('kode-error').hidden = true; };
$('kode-form').addEventListener('input', sembunyikanGalatKode);
$('kode-form').addEventListener('invalid', sembunyikanGalatKode, true);
$('wa-form').elements.nomor.addEventListener('input', sembunyikanGalatKode);
$('kode-form').onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const button = form.querySelector('button');
  button.disabled = true;
  $('kode-error').hidden = true;
  try {
    await api('POST', '/api/web/wa-kode', { nomor: form.elements.nomor.value.trim(), kode: form.elements.kode.value.trim() });
    form.reset();
    await enter();
  } catch (error) {
    $('kode-error').textContent = error.message;
    $('kode-error').hidden = false;
  } finally { button.disabled = false; }
};
$('magic-go').onclick = async (e) => {
  const button = e.target;
  button.disabled = true;
  $('magic-error').hidden = true;
  try {
    await api('POST', '/api/web/wa-login', { t: magicToken });
    await enter();
  } catch (error) {
    $('magic-error').textContent = error.message;
    $('magic-error').hidden = false;
    $('magic-back').hidden = false;
    button.disabled = false;
  }
};
$('privacy').onclick = privacy;
$('notifications').onclick = () => openNotifications({ open, api, notify, demo });
document.addEventListener('click', async (e) => {
  if (pending) return;
  if (e.target.closest('[data-create]')) catat();
  if (e.target.closest('[data-whatsapp]')) whatsapp();
  const daftarDraf = e.target.closest('[data-wa-drafts]');
  if (daftarDraf) drafWhatsApp(daftarDraf.dataset.waDrafts === 'terbaru');
  const edit = e.target.closest('[data-tx]');
  if (edit) {
    const tx = state.index.get(edit.dataset.tx);
    if (tx) { newDraft(tx, null, tx); editDraft(); }
  }
  const restore = e.target.closest('[data-restore]');
  if (restore) {
    restore.disabled = true;
    try {
      await api('POST', '/api/trash/' + restore.dataset.restore + '/restore', {});
      notify('Catatan dipulihkan.');
      trash();
      render();
    } catch (error) { restore.disabled = false; fail(error); }
  }
});
window.addEventListener('hashchange', () => { window.scrollTo(0, 0); render(); });
window.addEventListener('focus', () => {
  if (!demo && state.view === 'beranda' && !dialog.open && !pending) render();
});
enter().catch((error) => { if (error.status !== 401) fail(error); });
