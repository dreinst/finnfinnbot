const DAY_MS = 86_400_000;
const calendarDay = (value) => Date.parse(value + 'T00:00:00Z') / DAY_MS;

export function forecastHistoryStart(day) {
  const [year, month] = day.split('-').map(Number);
  return new Date(Date.UTC(year, month - 4, 1)).toISOString().slice(0, 10);
}

export function monthForecast(transactions, day, monthEnd) {
  const month = day.slice(0, 7);
  const remaining = calendarDay(monthEnd) - calendarDay(day);
  const current = transactions.filter((tx) => tx.tanggal.startsWith(month) && tx.tanggal <= day);
  const spent = current.reduce((sum, tx) => sum + (tx.jenis === 'keluar' ? tx.jumlah : 0), 0);
  const income = current.reduce((sum, tx) => sum + (tx.jenis === 'masuk' ? tx.jumlah : 0), 0);
  const historyStart = forecastHistoryStart(day);
  const past = new Map();
  const recent = new Map();

  for (const tx of transactions) {
    if (tx.jenis !== 'keluar' || tx.tanggal >= day || tx.tanggal < historyStart) continue;
    const txMonth = tx.tanggal.slice(0, 7);
    const groups = txMonth === month ? recent : past;
    const key = txMonth === month ? tx.tanggal : txMonth;
    const group = groups.get(key) || { total: 0, days: new Set() };
    group.total += tx.jumlah;
    group.days.add(tx.tanggal);
    groups.set(key, group);
  }

  let sampleDays = 0;
  let sampleSpent = 0;
  let months = 0;
  for (const [key, group] of past) {
    if (group.days.size < 3) continue;
    const [year, number] = key.split('-').map(Number);
    sampleDays += new Date(Date.UTC(year, number, 0)).getUTCDate();
    sampleSpent += group.total;
    months++;
  }
  if (!months && recent.size >= 3) {
    const firstExpense = [...recent.keys()].sort()[0];
    const span = calendarDay(day) - calendarDay(firstExpense);
    if (span >= 7) {
      sampleDays = span;
      sampleSpent = [...recent.values()].reduce((sum, group) => sum + group.total, 0);
    }
  }

  if (remaining > 0 && !sampleDays) return null;
  const estimatedExpense = spent + (remaining ? Math.round(sampleSpent * remaining / sampleDays) : 0);
  return { spent, estimatedExpense, estimatedNet: income - estimatedExpense, remaining, months, sampleDays };
}
