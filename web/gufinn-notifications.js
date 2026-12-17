const supported = () => 'Notification' in window && 'serviceWorker' in navigator && 'PushManager' in window;
const registration = () => navigator.serviceWorker.register('/gufinn-sw.js', { scope: '/gufinn' })
  .then(() => navigator.serviceWorker.ready);
// Service worker didaftarkan saat halaman dimuat. Begitu tombol Aktifkan diketuk, subscribe langsung dipanggil dari
// ketukan itu tanpa menunggu pendaftaran dulu (Safari di iPhone hanya mengizinkan push dari gestur pengguna).
let ready = null;
const loading = supported() && !/^\/gufinn-test\/?$/.test(location.pathname)
  ? registration().then((reg) => (ready = reg)).catch(() => null) : Promise.resolve(null);

// Safari biasa di iPhone/iPad (bukan dari ikon Layar Utama): push tidak tersedia di sana sama sekali.
const iosBrowser = () => (/iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)) &&
  !(navigator.standalone || matchMedia('(display-mode: standalone)').matches);

// Kunci publik VAPID (base64url, base64 biasa juga diterima) → byte mentah untuk applicationServerKey.
function keyBytes(text) {
  const b64 = text.trim().replace(/=+$/, '').replace(/-/g, '+').replace(/_/g, '/');
  return Uint8Array.from(atob(b64 + '='.repeat((4 - b64.length % 4) % 4)), (c) => c.charCodeAt(0));
}
const JENIS = { pemasukan: 'Pemasukan dicatat', pengeluaran: 'Pengeluaran dicatat', piutang: 'Piutang jatuh tempo',
  draf: 'Draf WhatsApp menunggu' };
const SALURAN = { whatsapp: 'WhatsApp', push: 'Push di perangkat' };
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

async function preferences(api, notify) {
  const box = document.getElementById('notif-prefs');
  try {
    const prefs = await api('GET', '/api/notifikasi');
    box.innerHTML = '<h3>Kabar yang dikirim</h3>' + Object.entries(prefs).map(([jenis, saluran]) =>
      `<fieldset class="grid"><legend>${esc(JENIS[jenis] || jenis)}</legend>${Object.entries(saluran).map(([nama, on]) =>
        `<label class="wa-toggle"><span>${esc(SALURAN[nama] || nama)}</span><input type="checkbox" role="switch"
          data-jenis="${esc(jenis)}" data-saluran="${esc(nama)}" ${on ? 'checked' : ''}></label>`).join('')}</fieldset>`).join('') +
      '<p class="muted">Pemasukan yang kamu catat lewat chat WhatsApp tidak dikirim ulang ke WhatsApp.</p>';
    for (const input of box.querySelectorAll('input[role=switch]')) {
      input.onchange = async () => {
        input.disabled = true;
        try {
          await api('POST', '/api/notifikasi', { jenis: input.dataset.jenis, saluran: input.dataset.saluran, nyala: input.checked });
          notify('Pengaturan notifikasi disimpan.');
        } catch (error) {
          input.checked = !input.checked;
          notify(error.message || 'Pengaturan belum tersimpan.');
        } finally { input.disabled = false; }
      };
    }
  } catch (error) {
    box.innerHTML = '<p class="muted">Pengaturan notifikasi belum dapat dimuat.</p>';
  }
}

export function openNotifications({ open, api, notify, demo }) {
  open('Notifikasi', `<div class="card grid">
    <p>Terima kabar pemasukan, piutang jatuh tempo, dan draf yang menunggu.</p>
    <div id="push-ios" class="grid" hidden>
      <p>Di iPhone, notifikasi hanya jalan kalau Gufinn dibuka dari ikonnya di Layar Utama.</p>
      <ol class="steps">
        <li>Di Safari, ketuk tombol <strong>Bagikan</strong> (kotak dengan panah ke atas).</li>
        <li>Pilih <strong>Tambah ke Layar Utama</strong>, lalu ketuk <strong>Tambah</strong>.</li>
        <li>Buka Gufinn dari ikon itu, masuk pakai kode dari WhatsApp, lalu aktifkan notifikasi di sini.</li>
      </ol>
    </div>
    <p id="push-status" class="muted" role="status"></p>
    <button id="push-enable" class="primary" type="button" hidden>Aktifkan di perangkat ini</button>
    <button id="push-test" class="secondary" type="button" hidden>Kirim notifikasi uji</button>
    <button id="push-disable" class="quiet" type="button" hidden>Nonaktifkan di perangkat ini</button>
  </div>${demo ? '' : '<section id="notif-prefs" class="card grid" aria-live="polite"><p class="muted">Memuat…</p></section>'}`);
  const status = document.getElementById('push-status');
  const enable = document.getElementById('push-enable');
  const test = document.getElementById('push-test');
  const disable = document.getElementById('push-disable');
  if (demo) {
    status.textContent = 'Mode tes memakai data contoh. Aktifkan push dari akun pribadi untuk menerima notifikasi di HP.';
    return;
  }
  preferences(api, notify);
  if (iosBrowser()) {
    document.getElementById('push-ios').hidden = false;
    return;
  }
  if (!supported()) {
    status.textContent = 'Push belum tersedia di peramban ini. Di iPhone, tambahkan Gufinn ke Layar Utama lalu buka dari ikonnya.';
    return;
  }
  if (Notification.permission === 'denied') {
    status.textContent = 'Izin notifikasi diblokir. Buka pengaturan notifikasi perangkat atau peramban.';
    return;
  }
  let device;
  let key;
  const display = (active) => {
    status.textContent = active ? 'Notifikasi aktif di perangkat ini.' : 'Notifikasi belum aktif di perangkat ini.';
    enable.hidden = active;
    test.hidden = disable.hidden = !active;
  };
  async function start() {
    try {
      [{ key }, device] = await Promise.all([
        api('GET', '/api/push/key'),
        navigator.serviceWorker.getRegistration('/gufinn').then((reg) => reg?.pushManager.getSubscription())
      ]);
      if (!key) {
        status.textContent = 'Pengiriman push belum tersedia.';
        return;
      }
      if (device) await api('POST', '/api/push/device', device.toJSON());
      display(Boolean(device));
    } catch (error) {
      status.textContent = error.message;
    }
  }
  enable.onclick = async () => {
    enable.disabled = true;
    try {
      // subscribe sendiri meminta izin notifikasi kalau belum diberikan, jadi ia yang pertama dipanggil dari ketukan.
      const reg = ready || await loading || await registration();
      device = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
      await api('POST', '/api/push/device', device.toJSON());
      display(true);
    } catch (error) {
      // Galat dari peramban (DOMException) berbahasa Inggris, jadi diganti. Galat dari server sudah berbahasa Indonesia.
      status.textContent = error.name === 'NotAllowedError' || Notification.permission === 'denied'
        ? 'Izin notifikasi belum diberikan.'
        : error instanceof DOMException ? 'Notifikasi belum dapat diaktifkan di perangkat ini. Periksa izin notifikasi, lalu coba lagi.'
          : error.message || 'Notifikasi belum dapat diaktifkan.';
    } finally {
      enable.disabled = false;
    }
  };
  test.onclick = async () => {
    test.disabled = true;
    try {
      await api('POST', '/api/push/test', { endpoint: device.endpoint });
      notify('Notifikasi uji sudah dikirim.');
    } catch (error) { status.textContent = error.message; }
    finally { test.disabled = false; }
  };
  disable.onclick = async () => {
    disable.disabled = true;
    try {
      await api('DELETE', '/api/push/device', { endpoint: device.endpoint });
      await device.unsubscribe();
      device = null;
      display(false);
    } catch (error) { status.textContent = error.message; }
    finally { disable.disabled = false; }
  };
  start();
}
