"""Petugas latar yang menyambungkan Flask PC ke server Warungku (warungku-server).

Prinsipnya sama dengan server: "kirim lewat HTTP, terima lewat WebSocket".

    [Flask PC]                                          [Server]
    route kasir/riwayat/restok/produk
        |  simpan ke PostgreSQL PC + 1 baris antrean_kirim (satu commit)
        v
    PENGIRIM (thread)  -- POST /api/kejadian -------->  catat, beri nomor versi
                                                          |
    PENDENGAR (thread) <-- WebSocket /ws?sejak=N -------  siarkan ke semua perangkat

Kenapa dua thread:
- Pengirim boleh macet menunggu internet tanpa mengganggu kasir; kasir tetap menyimpan ke
  database PC dan antreannya menumpuk sampai internet kembali.
- Pendengar terus terbuka supaya penjualan dari HP langsung masuk ke PC.

Aturan stok: angka stok dari server hanya dipakai kalau antrean PC sedang KOSONG. Kalau
antrean belum kosong, server belum tahu sebagian penjualan PC, jadi angkanya lebih tua
daripada angka PC. Begitu antrean habis terkirim, PC mengambil stok terbaru dari server sekali.

Pengaturan dibaca dari .env PC:
    ALAMAT_SERVER            mis. https://api.domainmu.id  (kosong = sinkron mati, PC jalan sendiri)
    TOKEN_SERVER             token perangkat PC dari tambah_perangkat.py di server
    CF_ACCESS_CLIENT_ID      Service Token Cloudflare Access (kosong kalau tidak dijaga Access)
    CF_ACCESS_CLIENT_SECRET
"""
import json
import os
import threading
import time
from datetime import datetime
from urllib.parse import quote

import httpx
from websockets.sync.client import connect as sambung_ws

from database import (db, waktu_sekarang, AntreanKirim, Barang, DetailPenjualan, Penjualan,
                      StatusSinkron)

JEDA_PERIKSA = 1   # detik: seberapa sering pengirim memeriksa antrean
JEDA_GAGAL = 5     # detik: jeda sebelum mencoba lagi setelah gagal tersambung
UKURAN_KELOMPOK = 200  # kejadian per kiriman (server menerima maks. 500)
EKSTENSI_GAMBAR_SERVER = {'jpg', 'jpeg', 'png', 'webp'}  # yang diterima server (SVG/GIF tidak)


def catat(pesan):
    """Pesan ke jendela terminal Flask, diberi awalan supaya mudah dibedakan."""
    print(f'[sinkron {waktu_sekarang():%H:%M:%S}] {pesan}', flush=True)


# ---------------------------------------------------------------------------
# Bantuan kecil
# ---------------------------------------------------------------------------

def _antrean_kosong():
    return AntreanKirim.query.filter(AntreanKirim.ditolak_pada.is_(None)).count() == 0


def _baca_versi():
    baris = db.session.get(StatusSinkron, 'versi_terakhir')
    return int(baris.nilai) if baris else 0


def _simpan_versi(versi):
    baris = db.session.get(StatusSinkron, 'versi_terakhir')
    if baris is None:
        db.session.add(StatusSinkron(kunci='versi_terakhir', nilai=str(versi)))
    else:
        baris.nilai = str(versi)


def _pakai_stok_server(peta_stok):
    """Menyamakan stok PC dengan angka server: {'12': 30, ...}."""
    for id_barang, stok in peta_stok.items():
        barang = db.session.get(Barang, int(id_barang))
        if barang is not None:
            barang.stok = stok


# ---------------------------------------------------------------------------
# PENGIRIM: antrean_kirim -> POST /api/kejadian/banyak (berkelompok)
# ---------------------------------------------------------------------------

class Pengirim:
    def __init__(self, app, klien):
        self.app = app
        self.klien = klien
        self.perlu_segarkan_stok = True  # sekali saat Flask baru menyala

    def jalan(self):
        while True:
            try:
                with self.app.app_context():
                    ada_kerja = self.kirim_kelompok()
            except httpx.TransportError as e:
                catat(f'Server tidak terjangkau ({type(e).__name__}). Antrean menunggu, coba lagi {JEDA_GAGAL} detik lagi.')
                time.sleep(JEDA_GAGAL)
                continue
            except Exception as e:  # jangan sampai thread mati karena satu kesalahan
                catat(f'Pengirim galat: {e!r}')
                time.sleep(JEDA_GAGAL)
                continue
            if not ada_kerja:
                time.sleep(JEDA_PERIKSA)

    def amplop(self, item):
        """Bentuk satu kejadian seperti yang diminta server (lihat skema.KejadianMasuk di server)."""
        data = dict(item.data)
        if item.jenis == 'barang_simpan':
            data['gambar'] = self.unggah_gambar(data.get('gambar'))
        return {
            'uuid': item.uuid,
            'jenis': item.jenis,
            'waktu_terjadi': item.dibuat_pada.isoformat(),
            'data': data,
        }

    def kirim_kelompok(self):
        """Mengirim sampai UKURAN_KELOMPOK kejadian tertua sekaligus ke /api/kejadian/banyak.
        Mengembalikan True kalau ada yang dikerjakan."""
        daftar = (AntreanKirim.query.filter(AntreanKirim.ditolak_pada.is_(None))
                  .order_by(AntreanKirim.id_antrean).limit(UKURAN_KELOMPOK).all())
        if not daftar:
            if self.perlu_segarkan_stok:
                self.segarkan_stok()
            return False

        r = self.klien.post('/api/kejadian/banyak', json=[self.amplop(item) for item in daftar])
        if r.status_code in (404, 405, 422):
            # 404/405: server versi lama belum punya alamat ini. 422: ada amplop yang bentuknya
            # rusak sehingga SELURUH kelompok ditolak. Dua-duanya: kirim satu per satu saja.
            return self.kirim_satu(daftar[0])
        if r.status_code != 200:
            return self.gagal(daftar[0], r)

        hasil = {h['uuid']: h for h in r.json()['hasil']}
        ditolak = 0
        for item in daftar:
            h = hasil.get(item.uuid)
            if h is None:
                continue  # tidak dijawab server: tetap di antrean, dikirim lagi nanti
            if h['status'] == 200:
                db.session.delete(item)  # tercatat di server (termasuk kiriman ulang)
            else:
                # Server menolak isinya; dikirim ulang pun akan ditolak lagi. Ditandai dan dilewati.
                item.ditolak_pada = waktu_sekarang()
                item.pesan_galat = h.get('pesan', '')[:1000]
                ditolak += 1
                catat(f'DITOLAK server: {item.jenis} {item.uuid}: {item.pesan_galat[:200]}')
        db.session.commit()
        self.perlu_segarkan_stok = True
        sisa = AntreanKirim.query.filter(AntreanKirim.ditolak_pada.is_(None)).count()
        catat(f'Terkirim {len(daftar) - ditolak} kejadian, ditolak {ditolak}, sisa antrean {sisa}.')
        return True

    def kirim_satu(self, item):
        """Cara lama: satu kejadian ke /api/kejadian."""
        r = self.klien.post('/api/kejadian', json=self.amplop(item))

        if r.status_code == 200:
            # Tercatat di server (termasuk kiriman ulang yang dulu sempat terputus): hapus dari antrean
            db.session.delete(item)
            db.session.commit()
            self.perlu_segarkan_stok = True
            catat(f'Terkirim: {item.jenis} (versi server {r.json().get("versi")}).')
            return True

        if r.status_code in (409, 422):
            # Server menolak isinya. Dikirim ulang pun akan ditolak lagi, jadi ditandai dan dilewati.
            item.ditolak_pada = waktu_sekarang()
            item.pesan_galat = r.text[:1000]
            db.session.commit()
            catat(f'DITOLAK server: {item.jenis} {item.uuid}: {r.text[:200]}')
            return True

        return self.gagal(item, r)

    def gagal(self, item, r):
        """401/403 (token/Cloudflare), 302 (dialihkan ke login Access), 5xx (server bermasalah):
        bukan salah isi kejadian, jadi dicoba lagi nanti."""
        item.percobaan += 1
        item.pesan_galat = f'{r.status_code}: {r.text[:500]}'
        db.session.commit()
        catat(f'Gagal kirim ({r.status_code}). {self.saran(r.status_code)} Coba lagi {JEDA_GAGAL} detik lagi.')
        time.sleep(JEDA_GAGAL)
        return False

    def unggah_gambar(self, nama_file):
        """Mengunggah foto barang ke server. Mengembalikan nama file yang dikirim di kejadian,
        atau None kalau gambarnya tidak bisa/tidak perlu diunggah."""
        if not nama_file:
            return None
        ekstensi = nama_file.rsplit('.', 1)[-1].lower()
        jalur = os.path.join(self.app.root_path, 'static', 'uploads', os.path.basename(nama_file))
        if ekstensi not in EKSTENSI_GAMBAR_SERVER or not os.path.isfile(jalur):
            return None
        with open(jalur, 'rb') as berkas:
            r = self.klien.put(f'/api/gambar/{quote(nama_file)}', files={'foto': (nama_file, berkas)})
        if r.status_code != 200:
            catat(f'Gambar {nama_file} gagal diunggah ({r.status_code}); barang dikirim tanpa gambar.')
            return None
        return nama_file

    def segarkan_stok(self):
        """Antrean baru saja kosong: ambil stok semua barang dari server, sekali."""
        r = self.klien.get('/api/barang')
        if r.status_code != 200:
            catat(f'Gagal mengambil stok server ({r.status_code}). {self.saran(r.status_code)}')
            time.sleep(JEDA_GAGAL)
            return
        if _antrean_kosong():  # periksa lagi: siapa tahu ada penjualan baru selama menunggu jawaban
            _pakai_stok_server({str(b['id_barang']): b['stok'] for b in r.json()['barang']})
            db.session.commit()
            self.perlu_segarkan_stok = False

    @staticmethod
    def saran(kode):
        if kode in (301, 302, 303, 307):
            return 'Dialihkan ke halaman login Cloudflare: periksa CF_ACCESS_CLIENT_ID/SECRET di .env.'
        if kode == 401:
            return 'Token perangkat ditolak: periksa TOKEN_SERVER di .env.'
        if kode == 403:
            return 'Akses ditolak: periksa Service Token Cloudflare atau jenis perangkat.'
        return ''


# ---------------------------------------------------------------------------
# PENDENGAR: WebSocket /ws -> database PC
# ---------------------------------------------------------------------------

class Pendengar:
    def __init__(self, app, alamat, token, kepala_cf):
        self.app = app
        self.alamat_ws = alamat.replace('https://', 'wss://').replace('http://', 'ws://')
        self.token = token
        self.kepala_cf = kepala_cf

    def jalan(self):
        while True:
            try:
                with self.app.app_context():
                    sejak = _baca_versi()
                alamat = f'{self.alamat_ws}/ws?token={quote(self.token)}&sejak={sejak}'
                with sambung_ws(alamat, additional_headers=self.kepala_cf, open_timeout=15) as ws:
                    catat(f'WebSocket tersambung (meminta kejadian sesudah versi {sejak}).')
                    for teks in ws:  # menunggu pesan berikutnya dari server, terus-menerus
                        with self.app.app_context():
                            self.terapkan(json.loads(teks))
            except Exception as e:
                catat(f'WebSocket terputus ({type(e).__name__}: {str(e)[:120]}). Sambung lagi {JEDA_GAGAL} detik lagi.')
            time.sleep(JEDA_GAGAL)

    def terapkan(self, pesan):
        if pesan.get('tipe') == 'stok':
            # Pesan pembuka setelah tersambung: stok semua barang + versi terbaru server
            if _antrean_kosong():
                _pakai_stok_server(pesan['stok'])
            _simpan_versi(max(_baca_versi(), pesan['versi']))
            db.session.commit()
            return

        if pesan.get('tipe') != 'kejadian' or pesan['versi'] <= _baca_versi():
            return  # sudah pernah diterapkan (bisa terkirim dobel saat baru tersambung)

        jenis, data = pesan['jenis'], pesan['data']
        if jenis == 'penjualan' and data.get('asal') == 'HP':
            self.simpan_struk_hp(data)
        elif jenis == 'pembatalan':
            self.tandai_batal(data)
        elif jenis == 'minta_cetak':
            catat(f'HP minta struk {data.get("nomor_struk")} dicetak (fitur cetak belum dibuat).')
        # barang_simpan & restok hanya datang dari PC ini sendiri: cukup ambil angka stoknya.

        if _antrean_kosong():
            _pakai_stok_server(pesan.get('stok', {}))
        _simpan_versi(pesan['versi'])
        db.session.commit()

    def simpan_struk_hp(self, data):
        """Penjualan dari HP dicatat juga di PC supaya muncul di Riwayat dan dashboard PC."""
        if Penjualan.query.filter_by(uuid=data['uuid']).first():
            return  # sudah ada
        id_barang = {baris['id_barang'] for baris in data['items']}
        peta = {b.id_barang: b for b in Barang.query.filter(Barang.id_barang.in_(id_barang)).all()}
        if len(peta) != len(id_barang):
            catat(f'Struk {data["nomor_struk"]} dilewati: ada barang yang tidak ada di PC.')
            return
        struk = Penjualan(
            uuid=data['uuid'],
            nomor_struk=data['nomor_struk'],
            asal='HP',
            waktu_transaksi=_ke_waktu(data['waktu_transaksi']),
            tipe_penjualan=data['tipe'],
            total_belanja=data['total'],
        )
        for baris in data['items']:
            struk.detail.append(DetailPenjualan(
                id_barang=baris['id_barang'],
                jumlah=baris['jumlah'],
                harga_satuan=baris['harga_satuan'],
                harga_beli_satuan=baris['harga_beli_satuan'],
                subtotal=baris['subtotal'],
            ))
            # Dikurangi di PC juga; kalau antrean kosong, nanti ditimpa angka server (hasilnya sama)
            barang = peta[baris['id_barang']]
            barang.stok = max(barang.stok - baris['jumlah'], 0)
        db.session.add(struk)
        catat(f'Struk HP masuk: {data["nomor_struk"]}, total {data["total"]}.')

    def tandai_batal(self, data):
        struk = Penjualan.query.filter_by(uuid=data['uuid_penjualan']).first()
        if struk is None or struk.dibatalkan:
            return  # pembatalan dari PC ini sendiri: sudah ditandai saat tombol batal ditekan
        for baris in struk.detail:
            baris.barang.stok += baris.jumlah
        struk.dibatalkan_pada = _ke_waktu(data.get('dibatalkan_pada')) or waktu_sekarang()


def _ke_waktu(teks):
    """'2026-11-30T10:15:00' -> datetime (tanpa zona waktu, WIB)."""
    return datetime.fromisoformat(teks).replace(tzinfo=None) if teks else None


# ---------------------------------------------------------------------------
# Menyalakan kedua petugas
# ---------------------------------------------------------------------------

def mulai_sinkron(app):
    alamat = os.getenv('ALAMAT_SERVER', '').strip().rstrip('/')
    token = os.getenv('TOKEN_SERVER', '').strip()
    if not alamat or not token:
        catat('ALAMAT_SERVER / TOKEN_SERVER belum diisi di .env: PC berjalan sendiri tanpa server.')
        return

    # Lapis 1: Cloudflare Access (Service Token). Lapis 2: token perangkat milik server.
    kepala_cf = {}
    if os.getenv('CF_ACCESS_CLIENT_ID', '').strip():
        kepala_cf = {
            'CF-Access-Client-Id': os.environ['CF_ACCESS_CLIENT_ID'].strip(),
            'CF-Access-Client-Secret': os.getenv('CF_ACCESS_CLIENT_SECRET', '').strip(),
        }
    klien = httpx.Client(
        base_url=alamat,
        headers={**kepala_cf, 'Authorization': f'Bearer {token}'},
        timeout=15,
        follow_redirects=False,  # dialihkan ke login Cloudflare = gagal, jangan diikuti
    )

    # daemon=True: thread ikut berhenti saat Flask dimatikan (Ctrl+C)
    threading.Thread(target=Pengirim(app, klien).jalan, name='sinkron-pengirim', daemon=True).start()
    threading.Thread(target=Pendengar(app, alamat, token, kepala_cf).jalan, name='sinkron-pendengar', daemon=True).start()
    catat(f'Sinkron menyala ke {alamat}.')
