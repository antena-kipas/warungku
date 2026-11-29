"""Mengisi database PC dengan data Warung Yosep (versi skenario), lalu mengantrekannya ke server.

Data asal: kcb/data/warung_yosep_skenario/data_transaksi_warung_sembako_skenario.csv
(dataset Kaggle Yosep yang sudah "diskenariokan" untuk tugas KCB; lihat kcb/data/BACA_SAYA.md).

Cara pakai (database PC harus KOSONG, server juga harus kosong):
    python init_db.py --reset          # menghapus SEMUA data PC, membuat tabel + akun admin lagi
    python impor_yosep.py              # atau: python impor_yosep.py <jalur file csv>

Setelah skrip selesai, nyalakan Flask (python app.py). Petugas sinkron mengirim isi antrean
ke server secara berkelompok (200 kejadian per kiriman).

ASUMSI, karena data Yosep hanya berisi harga jual:
- harga modal  = 85% harga jual, dibulatkan ke ratusan rupiah
- harga grosir = harga eceran; semua struk bertipe Eceran
- stok akhir setiap barang = 50 (stok awal dihitung mundur: 50 + jumlah yang terjual)
- tanggal digeser maju (utuh per hari) supaya nota terakhir jatuh HARI INI; nota yang
  jamnya belum lewat (masih "di masa depan") tidak dimasukkan
- kolom Kasir, Metode Pembayaran, dan Diskon diabaikan (tabel PC tidak punya kolomnya);
  total struk = jumlah subtotal
- baris yang nama/harga/jumlahnya kosong dilewati
"""
import csv
import os
import sys
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path

import httpx

from app import app
from database import db, antre_kejadian, waktu_sekarang, AntreanKirim, Barang, DetailPenjualan, Penjualan

BERKAS_BAWAAN = (Path(__file__).resolve().parent.parent / 'kcb' / 'data' / 'warung_yosep_skenario'
                 / 'data_transaksi_warung_sembako_skenario.csv')
PERSEN_MODAL = 0.85
STOK_AKHIR = 50
UKURAN_POTONGAN = 1000  # struk per flush ke database (supaya memori tidak membengkak)


def baca_csv(jalur):
    """Membaca CSV menjadi {id_nota: {'tanggal', 'jam', 'items': {nama: [harga, jumlah]}}}."""
    nota = {}
    dilewati = 0
    with open(jalur, encoding='utf-8-sig', newline='') as berkas:
        for baris in csv.DictReader(berkas):
            nama = (baris['Nama Barang'] or '').strip()
            try:
                harga = int(float(baris['Harga Satuan']))
                jumlah = int(float(baris['Jumlah']))
            except (TypeError, ValueError):
                dilewati += 1
                continue
            if not nama or harga <= 0 or jumlah <= 0:
                dilewati += 1
                continue
            isi = nota.setdefault(baris['ID Transaksi'], {
                'tanggal': date.fromisoformat(baris['Tanggal']),
                'jam': time.fromisoformat(baris['Jam Transaksi']),
                'items': {},
            })
            if nama in isi['items']:  # barang yang sama tertulis dua kali di satu nota: digabung
                isi['items'][nama][1] += jumlah
            else:
                isi['items'][nama] = [harga, jumlah]
    return nota, dilewati


def cek_server_kosong():
    """Server harus kosong, supaya id_barang PC dan server cocok dan stok tidak dobel."""
    alamat = os.getenv('ALAMAT_SERVER', '').strip().rstrip('/')
    if not alamat:
        print('Catatan: ALAMAT_SERVER kosong, data hanya masuk ke PC.')
        return
    kepala = {'Authorization': f'Bearer {os.getenv("TOKEN_SERVER", "").strip()}'}
    if os.getenv('CF_ACCESS_CLIENT_ID', '').strip():
        kepala['CF-Access-Client-Id'] = os.environ['CF_ACCESS_CLIENT_ID'].strip()
        kepala['CF-Access-Client-Secret'] = os.getenv('CF_ACCESS_CLIENT_SECRET', '').strip()
    try:
        r = httpx.get(f'{alamat}/api/barang', headers=kepala, timeout=20)
    except httpx.HTTPError as e:
        sys.exit(f'Dibatalkan: server tidak bisa dihubungi ({e}). Periksa internet / .env.')
    if r.status_code != 200:
        sys.exit(f'Dibatalkan: server menjawab {r.status_code}. Periksa TOKEN_SERVER / CF_ACCESS_* di .env.')
    if r.json()['barang']:
        sys.exit(f'Dibatalkan: server sudah berisi {len(r.json()["barang"])} barang. '
                 'Impor hanya untuk server yang masih kosong.')
    print('Server kosong: aman untuk impor.')


def impor(jalur):
    nota, dilewati = baca_csv(jalur)

    # 1. Geser tanggal: nota terakhir jatuh hari ini. Nota yang jamnya belum lewat dibuang.
    sekarang = waktu_sekarang()
    geser = sekarang.date() - max(n['tanggal'] for n in nota.values())
    daftar_nota = []
    dibuang = 0
    for id_nota, n in nota.items():
        waktu = datetime.combine(n['tanggal'] + geser, n['jam'])
        if waktu > sekarang:
            dibuang += 1
            continue
        daftar_nota.append((waktu, id_nota, n['items']))
    daftar_nota.sort()  # urut waktu, supaya stok di server berkurang sesuai urutan kejadian

    # 2. Barang: harga jual = harga yang paling sering muncul (4 barang punya lebih dari satu harga)
    harga_per_nama = defaultdict(Counter)
    terjual_per_nama = Counter()
    for _, _, items in daftar_nota:
        for nama, (harga, jumlah) in items.items():
            harga_per_nama[nama][harga] += 1
            terjual_per_nama[nama] += jumlah

    peta_barang = {}
    for id_barang, nama in enumerate(sorted(harga_per_nama), start=1):
        harga = harga_per_nama[nama].most_common(1)[0][0]
        barang = Barang(
            id_barang=id_barang,
            nama_barang=nama,
            stok=STOK_AKHIR,
            harga_beli=round(harga * PERSEN_MODAL / 100) * 100,
            harga_eceran=harga,
            harga_grosir=harga,
        )
        db.session.add(barang)
        # Ke server dikirim stok AWAL; setelah semua penjualan diterapkan, sisanya = STOK_AKHIR
        antre_kejadian('barang_simpan', barang.ke_data_server(stok_selisih=STOK_AKHIR + terjual_per_nama[nama]))
        peta_barang[nama] = barang
    db.session.flush()
    # id_barang diisi manual, jadi penghitung otomatis PostgreSQL perlu disetel ke angka terakhir
    # (kalau tidak, barang baru dari halaman Produk akan bentrok dengan id 1).
    if db.engine.dialect.name == 'postgresql':
        db.session.execute(db.text("SELECT setval(pg_get_serial_sequence('barang', 'id_barang'), "
                                   "(SELECT MAX(id_barang) FROM barang))"))

    # 3. Struk + detail + antrean
    pendapatan = 0
    for nomor, (waktu, _, items) in enumerate(daftar_nota, start=1):
        struk = Penjualan(uuid=str(uuid.uuid4()), asal='PC', waktu_transaksi=waktu,
                          tipe_penjualan='Eceran', total_belanja=0)
        for nama, (harga, jumlah) in items.items():
            barang = peta_barang[nama]
            struk.detail.append(DetailPenjualan(
                id_barang=barang.id_barang, jumlah=jumlah, harga_satuan=harga,
                harga_beli_satuan=barang.harga_beli, subtotal=harga * jumlah,
            ))
            struk.total_belanja += harga * jumlah
        db.session.add(struk)
        db.session.flush()
        struk.nomor_struk = f'PC-{struk.id_penjualan:06d}'
        antre_kejadian('penjualan', {
            'nomor_struk': struk.nomor_struk,
            'waktu_transaksi': waktu.isoformat(),
            'tipe': 'Eceran',
            'items': [{'id_barang': d.id_barang, 'jumlah': d.jumlah, 'harga_satuan': d.harga_satuan,
                       'harga_beli_satuan': d.harga_beli_satuan} for d in struk.detail],
        }, uuid_kejadian=struk.uuid)
        pendapatan += struk.total_belanja
        if nomor % UKURAN_POTONGAN == 0:
            db.session.flush()
            db.session.expunge_all()  # lepaskan struk yang sudah ditulis dari memori
            peta_barang = {b.nama_barang: b for b in Barang.query.all()}
            print(f'  {nomor} / {len(daftar_nota)} struk ...', flush=True)

    db.session.commit()  # semuanya tersimpan sekaligus, atau tidak sama sekali

    tanggal = [w.date() for w, _, _ in daftar_nota]
    print('\nIMPOR SELESAI')
    print(f'  barang            : {len(harga_per_nama)}')
    print(f'  struk             : {len(daftar_nota)}  (dibuang karena jamnya belum lewat: {dibuang})')
    print(f'  baris CSV rusak   : {dilewati} dilewati')
    print(f'  tanggal digeser   : {geser.days} hari -> {min(tanggal)} s.d. {max(tanggal)}')
    print(f'  total pendapatan  : Rp {pendapatan:,}'.replace(',', '.'))
    print(f'  antrean ke server : {AntreanKirim.query.count()} kejadian (dikirim saat Flask menyala)')


if __name__ == '__main__':
    jalur = Path(sys.argv[1]) if len(sys.argv) > 1 else BERKAS_BAWAAN
    if not jalur.is_file():
        sys.exit(f'File CSV tidak ditemukan: {jalur}')
    with app.app_context():
        if Barang.query.first() or Penjualan.query.first() or AntreanKirim.query.first():
            sys.exit('Dibatalkan: database PC belum kosong. Jalankan dulu: python init_db.py --reset')
        cek_server_kosong()
        impor(jalur)
