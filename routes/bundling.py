"""Halaman Saran Bundling: menjalankan Apriori pada transaksi warung untuk mencari
barang yang sering dibeli bersamaan, lalu menyarankannya sebagai paket (bundling)."""
from datetime import timedelta

from flask import Blueprint, render_template, request
from sqlalchemy.orm import selectinload

from ai.apriori import buat_aturan, cari_itemset_sering
from database import waktu_sekarang, Barang, Penjualan
from helpers import url_gambar, wajib_login

bundling_bp = Blueprint('bundling', __name__)

PILIHAN_RENTANG = {'7': 7, '30': 30, '90': 90, 'semua': None}   # hari ke belakang
BAWAAN = {'rentang': '30', 'support': 2.0, 'confidence': 30.0}  # support & confidence dalam persen
JUMLAH_SARAN = 6


def angka_dari_form(nama, bawaan, terkecil, terbesar):
    """Ambil angka persen dari alamat halaman; nilai yang tidak masuk akal diganti nilai bawaan."""
    try:
        nilai = float(request.args.get(nama, bawaan))
    except ValueError:
        return bawaan
    return min(max(nilai, terkecil), terbesar)


@bundling_bp.route('/bundling')
@wajib_login
def saran_bundling():
    # 1. Pengaturan dari pengguna
    rentang = request.args.get('rentang', BAWAAN['rentang'])
    if rentang not in PILIHAN_RENTANG:
        rentang = BAWAAN['rentang']
    min_support = angka_dari_form('support', BAWAAN['support'], 0.5, 50)
    min_confidence = angka_dari_form('confidence', BAWAAN['confidence'], 5, 100)

    # 2. Ambil transaksi (struk yang dibatalkan tidak ikut) dan ubah menjadi keranjang berisi id barang
    query = (Penjualan.query.options(selectinload(Penjualan.detail))
             .filter(Penjualan.dibatalkan_pada.is_(None)))
    if PILIHAN_RENTANG[rentang]:
        query = query.filter(Penjualan.waktu_transaksi >= waktu_sekarang() - timedelta(days=PILIHAN_RENTANG[rentang]))
    transaksi = [frozenset(d.id_barang for d in p.detail) for p in query.all()]

    # 3. Jalankan Apriori
    itemset_sering = cari_itemset_sering(transaksi, min_support / 100)
    aturan = buat_aturan(itemset_sering, min_confidence / 100)

    # 4. Ubah id barang menjadi data barang yang bisa ditampilkan
    peta = {b.id_barang: b for b in Barang.query.all()}

    def info(id_barang):
        b = peta.get(id_barang)
        return {'nama': b.nama_barang, 'gambar': url_gambar(b.gambar), 'harga': b.harga_eceran or b.harga_grosir} if b \
            else {'nama': f'(barang #{id_barang} sudah tidak ada)', 'gambar': None, 'harga': 0}

    daftar_aturan = [{
        'jika': [info(i) for i in sorted(a['jika'])],
        'maka': [info(i) for i in sorted(a['maka'])],
        'support': a['support'] * 100,
        'confidence': a['confidence'] * 100,
        'lift': a['lift'],
    } for a in aturan]

    # 5. Saran paket: satu saran untuk setiap kelompok barang (A->B dan B->A dihitung satu),
    #    hanya yang lift > 1 (benar-benar sering dibeli bersama, bukan kebetulan)
    saran, sudah = [], set()
    for a, tampil in zip(aturan, daftar_aturan):
        kelompok = a['jika'] | a['maka']
        if a['lift'] <= 1 or kelompok in sudah:
            continue
        sudah.add(kelompok)
        barang = tampil['jika'] + tampil['maka']
        saran.append({**tampil, 'barang': barang, 'total_harga': sum(b['harga'] for b in barang)})
        if len(saran) == JUMLAH_SARAN:
            break

    return render_template(
        'bundling.html',
        rentang=rentang, min_support=min_support, min_confidence=min_confidence,
        jumlah_transaksi=len(transaksi),
        jumlah_transaksi_banyak=sum(len(t) >= 2 for t in transaksi),
        itemset_sering=sorted(
            ({'barang': [info(i)['nama'] for i in sorted(s)], 'support': v * 100} for s, v in itemset_sering.items() if len(s) >= 2),
            key=lambda x: x['support'], reverse=True),
        aturan=daftar_aturan,
        saran=saran,
    )
