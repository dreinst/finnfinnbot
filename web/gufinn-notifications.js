const supported = () => 'Notification' in window && 'serviceWorker' in navigator && 'PushManager' in window;
const registration = () => navigator.serviceWorker.register('/gufinn-sw.js', { scope: '/gufinn' });

export function openNotifications({ open, api, notify, demo }) {
  open('Notifikasi', `<div class="card grid">
    <p>Terima notifikasi untuk transaksi yang dicatat dan piutang yang jatuh tempo.</p>
    <p id="push-status" class="muted" role="status"></p>
    <button id="push-enable" class="primary" type="button" hidden>Aktifkan di perangkat ini</button>
    <button id="push-test" class="secondary" type="button" hidden>Kirim notifikasi uji</button>
    <button id="push-disable" class="quiet" type="button" hidden>Nonaktifkan di perangkat ini</button>
  </div>`);
  const status = document.getElementById('push-status');
  const enable = document.getElementById('push-enable');
  const test = document.getElementById('push-test');
  const disable = document.getElementById('push-disable');
  if (demo) {
    status.textContent = 'Mode tes memakai data contoh. Aktifkan push dari akun pribadi untuk menerima notifikasi di HP.';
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
      const permission = await Notification.requestPermission();
      if (permission !== 'granted') {
        status.textContent = 'Izin notifikasi belum diberikan.';
        return;
      }
      const reg = await registration();
      const ready = reg.active ? reg : await navigator.serviceWorker.ready;
      device = await ready.pushManager.getSubscription() ||
        await ready.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
      await api('POST', '/api/push/device', device.toJSON());
      display(true);
    } catch (error) {
      status.textContent = error.message || 'Notifikasi belum dapat diaktifkan.';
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
