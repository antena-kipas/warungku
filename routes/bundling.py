"""Halaman Saran Bundling: barang yang sering dibeli bersamaan (algoritma Apriori),
disarankan sebagai paket (bundling).

Apriori DIHITUNG DI SERVER (alamat /api/bundling di warungku-server), karena server memegang
semua struk dari PC dan HP. Halaman ini meminta hasilnya, lalu menampilkannya dengan foto
dan harga dari data barang PC (id_barang di PC = id_barang di server).

Cadangan: kalau server tidak bisa dihubungi (internet putus, server mati, .env belum diisi),
Apriori dihitung di komputer ini dengan cara yang sama (ai/apriori.py = salinan persis
app/apriori.py di server), dari struk di database PC.
"""
import os
from collections import defaultdict
from datetime import timedelta

import httpx
from flask import Blueprint, render_template, request
from sqlalchemy import select

from ai.apriori import buat_aturan, cari_itemset_sering
from database import db, waktu_sekarang, Barang, DetailPenjualan, Penjualan
from helpers import url_gambar, wajib_login

bundling_bp = Blueprint('bundling', __name__)

PILIHAN_RENTANG = {'7': 7, '30': 30, '90': 90, 'semua': None}   # hari ke belakang

# Pengaturan awal SAMA dengan notebook KCB (kcb/Tubes_KCB_Apriori.ipynb):
# min_support 0,3% dan min_confidence 5% dipilih dari eksperimen Tahap 10 di notebook,
# dihitung dari semua transaksi supaya pasangan yang jarang pun cukup datanya.
BAWAAN = {'rentang': 'semua', 'support': 0.3, 'confidence': 5.0}  # support & confidence dalam persen
SUPPORT_TERKECIL = 0.1   # persen; batas bawah isian support
BATAS_LIFT_KUAT = 1.5    # sama dengan notebook: hanya aturan dengan lift >= 1,5 yang dijadikan saran paket
JUMLAH_SARAN = 6
BATAS_TUNGGU_SERVER = 8  # detik; lebih dari ini dianggap server tidak terjangkau


def angka_dari_form(nama, bawaan, terkecil, terbesar):
    """Ambil angka persen dari alamat halaman; nilai yang tidak masuk akal diganti nilai bawaan."""
    try:
        nilai = float(request.args.get(nama, bawaan))
    except ValueError:
        return bawaan
    return min(max(nilai, terkecil), terbesar)


# ---------------------------------------------------------------------------
# 1. Meminta hasil ke server
# ---------------------------------------------------------------------------

def minta_ke_server(rentang, support, confidence):
    """Mengembalikan (hasil, None) bila berhasil, atau (None, alasan gagal).

    Alamat dan kunci sama dengan yang dipakai sinkron (lihat sinkron_server.py):
    lapis 1 Service Token Cloudflare Access, lapis 2 token perangkat PC.
    """
    alamat = os.getenv('ALAMAT_SERVER', '').strip().rstrip('/')
    token = os.getenv('TOKEN_SERVER', '').strip()
    if not alamat or not token:
        return None, 'alamat/token server belum diisi di .env'
    kepala = {'Authorization': f'Bearer {token}'}
    if os.getenv('CF_ACCESS_CLIENT_ID', '').strip():
        kepala['CF-Access-Client-Id'] = os.environ['CF_ACCESS_CLIENT_ID'].strip()
        kepala['CF-Access-Client-Secret'] = os.getenv('CF_ACCESS_CLIENT_SECRET', '').strip()
    try:
        r = httpx.get(f'{alamat}/api/bundling', headers=kepala, timeout=BATAS_TUNGGU_SERVER,
                      follow_redirects=False,  # dialihkan ke login Cloudflare = gagal
                      params={'rentang': rentang, 'support': support, 'confidence': confidence})
    except httpx.HTTPError as e:
        return None, f'tidak tersambung ({type(e).__name__})'
    if r.status_code != 200:
        return None, f'server menjawab kode {r.status_code}'
    try:
        return r.json(), None
    except ValueError:
        return None, 'jawaban server tidak bisa dibaca'


# ---------------------------------------------------------------------------
# 2. Cadangan: menghitung di PC (cara dan bentuk hasilnya sama dengan server)
# ---------------------------------------------------------------------------

def hitung_di_pc(rentang, support, confidence):
    # Isi setiap struk yang TIDAK dibatalkan, berupa kumpulan id barang
    perintah = (select(DetailPenjualan.id_penjualan, DetailPenjualan.id_barang)
                .join(Penjualan, Penjualan.id_penjualan == DetailPenjualan.id_penjualan)
                .where(Penjualan.dibatalkan_pada.is_(None)))
    if PILIHAN_RENTANG[rentang]:
        perintah = perintah.where(
            Penjualan.waktu_transaksi >= waktu_sekarang() - timedelta(days=PILIHAN_RENTANG[rentang]))
    isi = defaultdict(set)
    for id_penjualan, id_barang in db.session.execute(perintah):
        isi[id_penjualan].add(id_barang)
    transaksi = [frozenset(barang) for barang in isi.values()]

    itemset_sering = cari_itemset_sering(transaksi, support / 100)
    aturan = buat_aturan(itemset_sering, confidence / 100)

    def daftar_barang(kumpulan):
        return [{'id_barang': i, 'nama': None} for i in sorted(kumpulan)]   # nama diisi saat ditampilkan

    def ke_dict(a):
        return {'jika': daftar_barang(a['jika']), 'maka': daftar_barang(a['maka']),
                'support': a['support'] * 100, 'confidence': a['confidence'] * 100, 'lift': a['lift']}

    # Saran paket: satu untuk setiap kelompok barang (A->B dan B->A dihitung satu), hanya pola
    # kuat (lift >= BATAS_LIFT_KUAT). Lift sedikit di atas 1 kebanyakan hanya kebetulan
    # (lihat Tahap 11 di notebook KCB). Aturan sudah urut dari lift lalu confidence terbesar.
    saran, sudah = [], set()
    for a in aturan:
        kelompok = a['jika'] | a['maka']
        if a['lift'] < BATAS_LIFT_KUAT or kelompok in sudah:
            continue
        sudah.add(kelompok)
        saran.append(ke_dict(a))
        if len(saran) == JUMLAH_SARAN:
            break

    return {
        'jumlah_transaksi': len(transaksi),
        'jumlah_transaksi_banyak': sum(len(t) >= 2 for t in transaksi),
        'saran': saran,
        'aturan': [ke_dict(a) for a in aturan],
        'itemset_sering': sorted(
            ({'barang': daftar_barang(s), 'support': v * 100} for s, v in itemset_sering.items() if len(s) >= 2),
            key=lambda x: x['support'], reverse=True),
    }


# ---------------------------------------------------------------------------
# 3. Halaman
# ---------------------------------------------------------------------------

@bundling_bp.route('/bundling')
@wajib_login
def saran_bundling():
    # 1. Pengaturan dari pengguna
    rentang = request.args.get('rentang', BAWAAN['rentang'])
    if rentang not in PILIHAN_RENTANG:
        rentang = BAWAAN['rentang']
    min_support = angka_dari_form('support', BAWAAN['support'], SUPPORT_TERKECIL, 50)
    min_confidence = angka_dari_form('confidence', BAWAAN['confidence'], 5, 100)

    # 2. Minta ke server; kalau gagal, hitung sendiri di PC
    hasil, alasan_gagal = minta_ke_server(rentang, min_support, min_confidence)
    sumber = 'server'
    if hasil is None:
        sumber = 'pc'
        hasil = hitung_di_pc(rentang, min_support, min_confidence)

    # 3. Tambahkan foto & harga dari data barang PC (nama juga dari PC bila barangnya ada)
    peta = {b.id_barang: b for b in Barang.query.all()}

    def info(b_hasil):
        b = peta.get(b_hasil['id_barang'])
        if b:
            return {'nama': b.nama_barang, 'gambar': url_gambar(b.gambar), 'harga': b.harga_eceran or b.harga_grosir}
        return {'nama': b_hasil['nama'] or f'(barang #{b_hasil["id_barang"]} tidak ada di PC)', 'gambar': None, 'harga': 0}

    def tampil(a):
        return {**a, 'jika': [info(b) for b in a['jika']], 'maka': [info(b) for b in a['maka']]}

    saran = []
    for s in hasil['saran']:
        s = tampil(s)
        barang = s['jika'] + s['maka']
        saran.append({**s, 'barang': barang, 'total_harga': sum(b['harga'] for b in barang)})

    return render_template(
        'bundling.html',
        rentang=rentang, min_support=min_support, min_confidence=min_confidence,
        support_terkecil=SUPPORT_TERKECIL, batas_lift=BATAS_LIFT_KUAT,
        sumber=sumber, alasan_gagal=alasan_gagal,
        versi_server=hasil.get('versi'), dihitung_pada=hasil.get('dihitung_pada'),
        jumlah_transaksi=hasil['jumlah_transaksi'],
        jumlah_transaksi_banyak=hasil['jumlah_transaksi_banyak'],
        itemset_sering=[{'barang': [info(b)['nama'] for b in s['barang']], 'support': s['support']}
                        for s in hasil['itemset_sering']],
        aturan=[tampil(a) for a in hasil['aturan']],
        saran=saran,
    )
