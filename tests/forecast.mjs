import assert from 'node:assert/strict';
import { forecastHistoryStart, monthForecast } from '../web/forecast.mjs';

const payment = (tanggal, jumlah, jenis = 'keluar') => ({ tanggal, jumlah, jenis });

assert.equal(forecastHistoryStart('2027-01-15'), '2026-10-01');
assert.equal(monthForecast([payment('2027-01-13', 50_000)], '2027-01-15', '2027-01-31'), null);

const dates = ['2026-11-01', '2026-11-05', '2026-11-28'];
const previous = [
  ...dates.map((day) => payment(day, 300_000)),
  payment('2027-01-01', 2_500_000, 'masuk'),
  payment('2027-01-03', 600_000),
  payment('2027-01-25', 4_000_000, 'masuk'),
  payment('2027-01-27', 999_999)
];
assert.deepEqual(monthForecast(previous, '2027-01-15', '2027-01-31'), {
  spent: 600_000, estimatedExpense: 1_080_000, estimatedNet: 1_420_000, remaining: 16, months: 1, sampleDays: 30
});

const recent = ['2028-02-01', '2028-02-04', '2028-02-05'].map((day) => payment(day, 30_000));
assert.equal(monthForecast(recent, '2028-02-10', '2028-02-29').estimatedExpense, 280_000);
assert.equal(monthForecast(recent, '2028-02-29', '2028-02-29').estimatedNet, -90_000);
console.log('Proyeksi: data minim, pergantian tahun, bulan kabisat, dan transaksi mendatang lulus.');
