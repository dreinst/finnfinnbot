"""Tes lama memanggil db langsung di thread utama sebagai pemilik. Kode aplikasi selalu menetapkan pengguna sendiri."""
from finnfinn import db

db.pakai(db.PEMILIK)
