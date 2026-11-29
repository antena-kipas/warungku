"""Lapisan database aplikasi kasir Warungku.

Posisi file ini dalam arsitektur proyek:

    [Komputer kasir]                      [Server Warungku di internet]    [HP]
    Flask Warungku  <-- file ini           FastAPI (warungku-server)        Flutter
    PostgreSQL lokal (localhost)           PostgreSQL sendiri

Database di sini HANYA milik komputer kasir: barang, transaksi, stok, akun login.
Server punya database sendiri di proyek terpisah. Kasir tidak pernah membuka
database server, dan server tidak pernah membuka database kasir; keduanya bertukar
data lewat jaringan: PC MENGIRIM kejadian lewat HTTP (tabel antrean_kirim) dan
MENERIMA kabar dari server lewat WebSocket (lihat sinkron_server.py). Karena
databasenya ada di komputer kasir, kasir tetap bisa berjualan walaupun internet mati.

SQLAlchemy dipakai sebagai penghubung Python ke PostgreSQL: tabel ditulis sebagai
class Python (lihat bagian "Tabel-tabel" di bawah), bukan perintah SQL mentah.
"""
import os
import uuid as uuid_lib
from datetime import datetime, timedelta, timezone

from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

# Indonesia bagian barat tidak punya jam musim panas, jadi selisihnya selalu +7 jam dari UTC.
WIB = timezone(timedelta(hours=7))


def waktu_sekarang():
    """Waktu saat ini dalam WIB.

    Jam transaksi selalu dicatat dalam WIB, tidak bergantung pada pengaturan zona waktu
    komputer kasir.
    """
    return datetime.now(WIB).replace(tzinfo=None)


def alamat_database():
    """Alamat PostgreSQL komputer kasir, diambil dari DATABASE_URL di file .env.

    Contoh isi .env:  DATABASE_URL=postgresql://warungku:passwordnya@localhost:5432/warungku
    """
    url = os.getenv('DATABASE_URL', '').strip()
    if not url.startswith('postgresql://'):
        raise SystemExit(
            'Gagal: DATABASE_URL di file .env belum diisi atau bukan alamat PostgreSQL '
            '(harus diawali "postgresql://"). Lihat contohnya di .env.example.'
        )
    # Beri tahu SQLAlchemy driver yang dipakai untuk berbicara dengan PostgreSQL (psycopg versi 3).
    return 'postgresql+psycopg://' + url[len('postgresql://'):]


def opsi_engine():
    """Pengaturan koneksi ke PostgreSQL."""
    return {
        # Kalau layanan PostgreSQL sempat dimatikan/dinyalakan ulang (misalnya komputer kasir
        # baru bangun dari sleep), koneksi lama sudah putus. Opsi ini memeriksa koneksi dulu
        # sebelum dipakai, supaya kasir tidak mendapat error.
        'pool_pre_ping': True,
    }


# ---------------------------------------------------------------------------
# Tabel-tabel
# Semua harga disimpan sebagai bilangan bulat rupiah (tidak ada sen).
# ---------------------------------------------------------------------------

class User(db.Model):
    """Hak akses login."""
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=False, unique=True)
    password = db.Column(db.String(255), nullable=False)  # berupa hash, bukan password asli
    role = db.Column(db.String(20), nullable=False)


class Barang(db.Model):
    """Master barang."""
    __tablename__ = 'barang'

    id_barang = db.Column(db.Integer, primary_key=True)
    barcode = db.Column(db.String(64), unique=True)  # boleh kosong untuk barang tanpa barcode
    nama_barang = db.Column(db.String(150), nullable=False)
    gambar = db.Column(db.String(255))  # nama file di static/uploads
    stok = db.Column(db.Integer, nullable=False, default=0)
    harga_beli = db.Column(db.Integer, nullable=False, default=0)
    harga_eceran = db.Column(db.Integer, nullable=False, default=0)
    harga_grosir = db.Column(db.Integer, nullable=False, default=0)

    def harga_untuk(self, tipe):
        """Harga jual sesuai tipe penjualan.

        Kalau harga untuk tipe itu belum diisi (0), pakai harga yang satunya.
        """
        if tipe == 'Grosir':
            return self.harga_grosir or self.harga_eceran
        return self.harga_eceran or self.harga_grosir

    def ke_data_server(self, stok_selisih):
        """Isi kejadian 'barang_simpan' untuk server.

        Yang dikirim PERUBAHAN stok (stok_selisih), bukan stok akhir, supaya tidak menimpa
        penjualan HP yang terjadi bersamaan.
        """
        return {
            'id_barang': self.id_barang,
            'barcode': self.barcode,
            'nama_barang': self.nama_barang,
            'gambar': self.gambar,
            'harga_beli': self.harga_beli,
            'harga_eceran': self.harga_eceran,
            'harga_grosir': self.harga_grosir,
            'stok_selisih': stok_selisih,
        }


class Penjualan(db.Model):
    """Struk kasir."""
    __tablename__ = 'penjualan'

    id_penjualan = db.Column(db.Integer, primary_key=True)
    # Tiga kolom untuk sinkron dengan server:
    #   uuid        : kode unik struk, sama di PC dan server (juga dipakai sebagai UUID kejadiannya)
    #   nomor_struk : 'PC-000123' untuk struk dari PC, 'HP-000045' untuk struk dari HP (dibuat server)
    #   asal        : 'PC' atau 'HP'
    uuid = db.Column(db.String(36), unique=True)
    nomor_struk = db.Column(db.String(20), unique=True)
    asal = db.Column(db.String(2), nullable=False, default='PC')
    waktu_transaksi = db.Column(db.DateTime, nullable=False, default=waktu_sekarang, index=True)
    tipe_penjualan = db.Column(db.String(10), nullable=False)  # 'Eceran' atau 'Grosir'
    total_belanja = db.Column(db.Integer, nullable=False)
    # Kosong = struk sah. Terisi = struk dibatalkan pada jam tersebut.
    # Struk yang dibatalkan TIDAK dihapus, supaya riwayatnya tetap bisa dilihat.
    dibatalkan_pada = db.Column(db.DateTime, nullable=True)

    detail = db.relationship('DetailPenjualan', backref='penjualan', cascade='all, delete-orphan')

    @property
    def dibatalkan(self):
        return self.dibatalkan_pada is not None

    def ke_dict(self):
        """Isi struk dalam bentuk yang dipakai layar kasir dan halaman riwayat."""
        return {
            'id_penjualan': self.id_penjualan,
            'uuid': self.uuid,
            'nomor_struk': self.nomor_struk,
            'asal': self.asal,
            'waktu': self.waktu_transaksi.strftime('%d/%m/%Y %H.%M'),
            'jam': self.waktu_transaksi.strftime('%H.%M'),
            'tipe': self.tipe_penjualan,
            'total': self.total_belanja,
            'jumlah_barang': sum(d.jumlah for d in self.detail),
            'dibatalkan': self.dibatalkan,
            'dibatalkan_pada': self.dibatalkan_pada.strftime('%d/%m/%Y %H.%M') if self.dibatalkan else None,
            'items': [{
                'nama': d.barang.nama_barang,
                'jumlah': d.jumlah,
                'harga_satuan': d.harga_satuan,
                'subtotal': d.subtotal,
            } for d in self.detail],
        }


# Kolom yang ditambahkan SETELAH tabelnya pernah dibuat. db.create_all() hanya membuat tabel
# baru, tidak menambah kolom ke tabel lama, jadi kolom-kolom ini ditambahkan oleh init_db.py.
# Setiap menambah kolom baru ke tabel lama, catat di sini.
KOLOM_TAMBAHAN = [
    ('penjualan', 'dibatalkan_pada', 'TIMESTAMP NULL'),
    ('penjualan', 'uuid', 'VARCHAR(36) NULL UNIQUE'),
    ('penjualan', 'nomor_struk', 'VARCHAR(20) NULL UNIQUE'),
    ('penjualan', 'asal', "VARCHAR(2) NOT NULL DEFAULT 'PC'"),
]


class DetailPenjualan(db.Model):
    """Isi keranjang belanja dari satu struk."""
    __tablename__ = 'detail_penjualan'

    id_detail = db.Column(db.Integer, primary_key=True)
    id_penjualan = db.Column(db.Integer, db.ForeignKey('penjualan.id_penjualan'), nullable=False, index=True)
    id_barang = db.Column(db.Integer, db.ForeignKey('barang.id_barang'), nullable=False, index=True)
    jumlah = db.Column(db.Integer, nullable=False)
    harga_satuan = db.Column(db.Integer, nullable=False)
    # Harga modal saat barang dijual, disimpan supaya untung tetap benar walau harga modal berubah.
    harga_beli_satuan = db.Column(db.Integer, nullable=False, default=0)
    subtotal = db.Column(db.Integer, nullable=False)

    barang = db.relationship('Barang')


class FotoLatih(db.Model):
    """Foto untuk melatih AI Visikom.

    jenis 'satuan'   : foto SATU barang (id_barang terisi). Dipakai sebagai contoh untuk pengenalan barang.
    jenis 'campuran' : foto BANYAK barang sekaligus seperti belanjaan sungguhan (id_barang kosong).
                       Dipakai melatih YOLO; kotak tiap barang diberi di Roboflow / Label Studio.
    File fotonya disimpan di folder data_ai/foto, bukan di database.
    """
    __tablename__ = 'foto_latih'

    id_foto = db.Column(db.Integer, primary_key=True)
    jenis = db.Column(db.String(10), nullable=False)
    id_barang = db.Column(db.Integer, db.ForeignKey('barang.id_barang'), nullable=True, index=True)
    nama_file = db.Column(db.String(100), nullable=False, unique=True)
    waktu_unggah = db.Column(db.DateTime, nullable=False, default=waktu_sekarang)

    barang = db.relationship('Barang')


class AntreanKirim(db.Model):
    """Kejadian yang menunggu dikirim ke server (sering disebut "outbox").

    Setiap kali PC mengubah data (jual, batal, restok, simpan barang), satu baris ditambahkan
    di sini DALAM COMMIT YANG SAMA dengan perubahannya. Jadi kalau internet mati, transaksinya
    tetap tersimpan dan kejadiannya menunggu di sini. Petugas latar (sinkron_server.py)
    mengirimnya berurutan, lalu menghapus barisnya setelah server menjawab "tercatat".
    """
    __tablename__ = 'antrean_kirim'

    id_antrean = db.Column(db.Integer, primary_key=True)  # urutan kirim
    uuid = db.Column(db.String(36), nullable=False, unique=True)
    jenis = db.Column(db.String(20), nullable=False)  # barang_simpan / penjualan / pembatalan / restok
    data = db.Column(db.JSON, nullable=False)
    dibuat_pada = db.Column(db.DateTime, nullable=False, default=waktu_sekarang)
    percobaan = db.Column(db.Integer, nullable=False, default=0)
    # Terisi = server MENOLAK kejadian ini (misalnya barangnya tidak dikenal). Tidak dikirim lagi,
    # supaya antrean di belakangnya tidak macet. Alasannya disimpan di pesan_galat.
    ditolak_pada = db.Column(db.DateTime)
    pesan_galat = db.Column(db.Text)


def antre_kejadian(jenis, data, uuid_kejadian=None):
    """Menambahkan satu kejadian ke antrean kirim. Belum di-commit: pemanggil yang meng-commit
    bersama perubahan datanya."""
    db.session.add(AntreanKirim(
        uuid=uuid_kejadian or str(uuid_lib.uuid4()),
        jenis=jenis,
        data=data,
        dibuat_pada=waktu_sekarang(),
    ))


class StatusSinkron(db.Model):
    """Catatan kecil milik sinkron. Saat ini hanya satu: 'versi_terakhir', yaitu nomor kejadian
    terakhir dari server yang sudah diterapkan di PC. Saat tersambung lagi, PC meminta
    "kejadian sesudah versi ini" supaya penjualan HP selama PC mati tidak terlewat."""
    __tablename__ = 'status_sinkron'

    kunci = db.Column(db.String(40), primary_key=True)
    nilai = db.Column(db.String(200), nullable=False)


class Supplier(db.Model):
    """Tempat warung membeli barang (toko grosir, sales, pasar)."""
    __tablename__ = 'supplier'

    id_supplier = db.Column(db.Integer, primary_key=True)
    nama_supplier = db.Column(db.String(150), nullable=False)
    kontak = db.Column(db.String(100))


class Pembelian(db.Model):
    """Barang masuk (restok): satu kali belanja barang dari supplier."""
    __tablename__ = 'pembelian'

    id_pembelian = db.Column(db.Integer, primary_key=True)
    id_supplier = db.Column(db.Integer, db.ForeignKey('supplier.id_supplier'))  # boleh kosong
    waktu_pembelian = db.Column(db.DateTime, nullable=False, default=waktu_sekarang)
    total_biaya = db.Column(db.Integer, nullable=False)

    supplier = db.relationship('Supplier')
    detail = db.relationship('DetailPembelian', backref='pembelian', cascade='all, delete-orphan')

    def ke_dict(self):
        """Isi catatan barang masuk dalam bentuk yang dipakai halaman Barang Masuk."""
        return {
            'id_pembelian': self.id_pembelian,
            'waktu': self.waktu_pembelian.strftime('%d/%m/%Y %H.%M'),
            'supplier': self.supplier.nama_supplier if self.supplier else '-',
            'total': self.total_biaya,
            'jumlah_barang': sum(d.jumlah_masuk for d in self.detail),
            'items': [{
                'nama': d.barang.nama_barang,
                'jumlah': d.jumlah_masuk,
                'harga_satuan': d.harga_beli_satuan,
                'subtotal': d.subtotal,
            } for d in self.detail],
        }


class DetailPembelian(db.Model):
    """Isi satu catatan barang masuk: barang apa, berapa banyak, harga modal berapa."""
    __tablename__ = 'detail_pembelian'

    id_detail_beli = db.Column(db.Integer, primary_key=True)
    id_pembelian = db.Column(db.Integer, db.ForeignKey('pembelian.id_pembelian'), nullable=False)
    id_barang = db.Column(db.Integer, db.ForeignKey('barang.id_barang'), nullable=False)
    jumlah_masuk = db.Column(db.Integer, nullable=False)
    harga_beli_satuan = db.Column(db.Integer, nullable=False)
    subtotal = db.Column(db.Integer, nullable=False)

    barang = db.relationship('Barang')
