"""Halaman Barang Masuk (restok): mencatat barang yang datang dari supplier.

Setiap barang masuk:
- stok barang bertambah sesuai jumlah yang datang
- harga modal barang diganti dengan harga beli terbaru (dipakai untuk menghitung untung)
"""
from flask import Blueprint, jsonify, render_template, request
from sqlalchemy import func
from sqlalchemy.orm import joinedload, selectinload

from database import db, antre_kejadian, waktu_sekarang, Barang, Pembelian, DetailPembelian, Supplier
from helpers import url_gambar, wajib_login

barang_masuk_bp = Blueprint('barang_masuk', __name__)

JUMLAH_RIWAYAT = 15  # banyaknya catatan barang masuk terakhir yang ditampilkan


@barang_masuk_bp.route('/barang-masuk')
@wajib_login
def halaman_barang_masuk():
    barang_list = Barang.query.order_by(Barang.nama_barang).all()
    riwayat = (
        Pembelian.query
        .options(joinedload(Pembelian.supplier), selectinload(Pembelian.detail).joinedload(DetailPembelian.barang))
        .order_by(Pembelian.waktu_pembelian.desc(), Pembelian.id_pembelian.desc())
        .limit(JUMLAH_RIWAYAT)
        .all()
    )
    return render_template(
        'barang_masuk.html',
        barang=[{
            'id': b.id_barang,
            'barcode': b.barcode or '',
            'nama': b.nama_barang,
            'gambar': url_gambar(b.gambar),
            'stok': b.stok,
            'harga_beli': b.harga_beli,
        } for b in barang_list],
        daftar_supplier=[s.nama_supplier for s in Supplier.query.order_by(Supplier.nama_supplier).all()],
        riwayat=[p.ke_dict() for p in riwayat],
        jumlah_riwayat=JUMLAH_RIWAYAT,
    )


@barang_masuk_bp.route('/api/pembelian', methods=['POST'])
@wajib_login
def simpan_barang_masuk():
    data = request.get_json(silent=True) or {}

    # 1. Periksa isian tiap barang
    isian = {}
    for item in data.get('items') or []:
        try:
            id_barang = int(item.get('id_barang'))
            jumlah = int(item.get('jumlah'))
            harga = int(item.get('harga_beli'))
        except (TypeError, ValueError, AttributeError):
            return jsonify(ok=False, pesan='Isian barang masuk tidak terbaca.'), 400
        if not 1 <= jumlah <= 99999:
            return jsonify(ok=False, pesan='Jumlah barang harus antara 1 sampai 99.999.'), 400
        if not 0 <= harga <= 100_000_000:
            return jsonify(ok=False, pesan='Harga modal tidak wajar.'), 400
        if id_barang in isian:
            return jsonify(ok=False, pesan='Ada barang yang tercatat dua kali.'), 400
        isian[id_barang] = (jumlah, harga)

    if not isian:
        return jsonify(ok=False, pesan='Belum ada barang yang dicatat.'), 400

    barang_list = Barang.query.filter(Barang.id_barang.in_(list(isian))).all()
    peta_barang = {b.id_barang: b for b in barang_list}
    if len(peta_barang) != len(isian):
        return jsonify(ok=False, pesan='Ada barang yang sudah tidak terdaftar. Muat ulang halaman.'), 400

    # 2. Supplier boleh dikosongkan. Kalau namanya belum pernah dipakai, dibuat baru.
    supplier = None
    nama_supplier = ' '.join(str(data.get('supplier') or '').split())[:150]
    if nama_supplier:
        supplier = Supplier.query.filter(func.lower(Supplier.nama_supplier) == nama_supplier.lower()).first()
        if supplier is None:
            supplier = Supplier(nama_supplier=nama_supplier)
            db.session.add(supplier)

    # 3. Catat barang masuk, tambah stok, perbarui harga modal
    pembelian = Pembelian(supplier=supplier, waktu_pembelian=waktu_sekarang(), total_biaya=0)
    for id_barang, (jumlah, harga) in isian.items():
        barang = peta_barang[id_barang]
        pembelian.detail.append(DetailPembelian(
            id_barang=id_barang,
            jumlah_masuk=jumlah,
            harga_beli_satuan=harga,
            subtotal=jumlah * harga,
        ))
        pembelian.total_biaya += jumlah * harga
        barang.stok += jumlah
        barang.harga_beli = harga

    db.session.add(pembelian)
    # Kabari server: stok bertambah dan harga modal berubah (nama supplier tidak dikirim)
    antre_kejadian('restok', {'items': [
        {'id_barang': id_barang, 'jumlah': jumlah, 'harga_beli_satuan': harga}
        for id_barang, (jumlah, harga) in isian.items()
    ]})
    db.session.commit()

    return jsonify(ok=True, **pembelian.ke_dict(), stok={str(b.id_barang): b.stok for b in barang_list})
