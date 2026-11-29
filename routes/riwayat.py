"""Halaman Riwayat Transaksi: melihat struk per tanggal, cetak ulang, dan membatalkan struk."""
from datetime import date, datetime, timedelta

from flask import Blueprint, jsonify, redirect, render_template, request, url_for
from sqlalchemy.orm import joinedload, selectinload

from database import db, antre_kejadian, waktu_sekarang, Penjualan, DetailPenjualan
from helpers import wajib_login

riwayat_bp = Blueprint('riwayat', __name__)

NAMA_HARI = ['Senin', 'Selasa', 'Rabu', 'Kamis', 'Jumat', 'Sabtu', 'Minggu']
NAMA_BULAN = ['Januari', 'Februari', 'Maret', 'April', 'Mei', 'Juni', 'Juli',
              'Agustus', 'September', 'Oktober', 'November', 'Desember']


def tanggal_panjang(tanggal):
    """date(2026, 11, 22) -> 'Minggu, 22 November 2026'"""
    return f'{NAMA_HARI[tanggal.weekday()]}, {tanggal.day} {NAMA_BULAN[tanggal.month - 1]} {tanggal.year}'


@riwayat_bp.route('/riwayat')
@wajib_login
def daftar_riwayat():
    hari_ini = waktu_sekarang().date()

    # Cari berdasarkan nomor struk: lompat ke tanggal struk itu dan langsung buka isinya
    nomor = request.args.get('no', '').strip().lstrip('#')
    if nomor:
        penjualan = db.session.get(Penjualan, int(nomor)) if nomor.isdigit() and len(nomor) <= 9 else None
        if penjualan is None:
            return redirect(url_for('riwayat.daftar_riwayat', tanggal=request.args.get('tanggal', ''), tidak_ada=nomor))
        return redirect(url_for('riwayat.daftar_riwayat',
                                tanggal=penjualan.waktu_transaksi.date().isoformat(), buka=penjualan.id_penjualan))

    # Tanggal yang dilihat (bawaan: hari ini). Tanggal yang salah tulis atau di masa depan dianggap hari ini.
    try:
        tanggal = date.fromisoformat(request.args.get('tanggal', ''))
    except ValueError:
        tanggal = hari_ini
    tanggal = min(tanggal, hari_ini)

    awal = datetime.combine(tanggal, datetime.min.time())
    daftar_penjualan = (
        Penjualan.query
        .options(selectinload(Penjualan.detail).joinedload(DetailPenjualan.barang))
        .filter(Penjualan.waktu_transaksi >= awal, Penjualan.waktu_transaksi < awal + timedelta(days=1))
        .order_by(Penjualan.waktu_transaksi.desc(), Penjualan.id_penjualan.desc())
        .all()
    )
    struk_sah = [p for p in daftar_penjualan if not p.dibatalkan]

    return render_template(
        'riwayat.html',
        tanggal=tanggal,
        judul_tanggal=tanggal_panjang(tanggal),
        hari_ini=tanggal == hari_ini,
        tanggal_maks=hari_ini.isoformat(),  # kalender tidak bisa memilih tanggal setelah hari ini
        kemarin=(tanggal - timedelta(days=1)).isoformat(),
        besok=(tanggal + timedelta(days=1)).isoformat(),
        daftar=[p.ke_dict() for p in daftar_penjualan],
        ringkasan={
            'pendapatan': sum(p.total_belanja for p in struk_sah),
            'struk_sah': len(struk_sah),
            'struk_batal': len(daftar_penjualan) - len(struk_sah),
        },
        buka=request.args.get('buka', type=int),
        tidak_ada=request.args.get('tidak_ada', ''),
    )


@riwayat_bp.route('/api/penjualan/<int:id_penjualan>/batal', methods=['POST'])
@wajib_login
def batalkan_penjualan(id_penjualan):
    """Membatalkan satu struk: stok barangnya dikembalikan, struknya ditandai batal (tidak dihapus)."""
    penjualan = db.session.get(Penjualan, id_penjualan)
    if penjualan is None:
        return jsonify(ok=False, pesan='Struk tidak ditemukan.'), 404
    if penjualan.dibatalkan:
        return jsonify(ok=False, pesan=f'Struk #{id_penjualan} sudah dibatalkan sebelumnya.'), 409

    for baris in penjualan.detail:
        baris.barang.stok += baris.jumlah  # barang kembali ke rak
    penjualan.dibatalkan_pada = waktu_sekarang()
    # Kabari server: cukup sebut uuid struknya, server yang mengembalikan stoknya sendiri
    antre_kejadian('pembatalan', {'uuid_penjualan': penjualan.uuid})
    db.session.commit()

    return jsonify(ok=True, **penjualan.ke_dict())
