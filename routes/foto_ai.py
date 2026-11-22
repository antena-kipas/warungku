"""Halaman Foto Latih AI: mengumpulkan foto barang untuk melatih AI Visikom.

- Foto satuan  : beberapa foto per barang dari berbagai sudut, untuk mengenali barang.
- Foto campuran: foto belanjaan berisi banyak barang, untuk melatih YOLO mendeteksi barang.
Semua foto bisa diunduh sebagai satu file .zip yang tersusun rapi per barang.
"""
import csv
import io
import os
import re
import uuid
import zipfile

from flask import Blueprint, abort, current_app, jsonify, render_template, request, send_file, send_from_directory
from sqlalchemy import func

from database import db, waktu_sekarang, Barang, FotoLatih
from helpers import url_gambar, wajib_login

foto_ai_bp = Blueprint('foto_ai', __name__)

EKSTENSI = {'jpg', 'jpeg', 'png', 'webp'}
TARGET_PER_BARANG = 10      # jumlah foto satuan yang disarankan untuk setiap barang
MAKS_FOTO_SEKALI = 30       # batas jumlah foto dalam sekali unggah


def folder_foto():
    folder = os.path.join(current_app.root_path, 'data_ai', 'foto')
    os.makedirs(folder, exist_ok=True)
    return folder


def foto_ke_dict(f):
    return {
        'id': f.id_foto,
        'jenis': f.jenis,
        'id_barang': f.id_barang,
        'url': f'/foto-ai/berkas/{f.nama_file}',
        'waktu': f.waktu_unggah.strftime('%d/%m/%Y %H.%M'),
    }


@foto_ai_bp.route('/foto-ai')
@wajib_login
def halaman_foto_ai():
    jumlah = dict(db.session.query(FotoLatih.id_barang, func.count())
                  .filter(FotoLatih.jenis == 'satuan').group_by(FotoLatih.id_barang).all())
    barang = [{
        'id': b.id_barang,
        'nama': b.nama_barang,
        'gambar': url_gambar(b.gambar),
        'jumlah_foto': jumlah.get(b.id_barang, 0),
    } for b in Barang.query.order_by(Barang.nama_barang).all()]
    semua_foto = FotoLatih.query.order_by(FotoLatih.waktu_unggah.desc(), FotoLatih.id_foto.desc()).all()

    return render_template(
        'foto_ai.html',
        barang=barang,
        foto=[foto_ke_dict(f) for f in semua_foto],
        target=TARGET_PER_BARANG,
        maks_sekali=MAKS_FOTO_SEKALI,
    )


@foto_ai_bp.route('/foto-ai/unggah', methods=['POST'])
@wajib_login
def unggah_foto():
    jenis = request.form.get('jenis')
    if jenis not in ('satuan', 'campuran'):
        return jsonify(ok=False, pesan='Jenis foto tidak dikenal.'), 400

    id_barang = None
    if jenis == 'satuan':
        id_barang = request.form.get('id_barang', type=int)
        if id_barang is None or db.session.get(Barang, id_barang) is None:
            return jsonify(ok=False, pesan='Pilih barangnya dulu.'), 400

    berkas_list = [b for b in request.files.getlist('foto') if b and b.filename]
    if not berkas_list:
        return jsonify(ok=False, pesan='Belum ada foto yang dipilih.'), 400
    if len(berkas_list) > MAKS_FOTO_SEKALI:
        return jsonify(ok=False, pesan=f'Maksimal {MAKS_FOTO_SEKALI} foto dalam sekali unggah.'), 400

    tersimpan, ditolak = [], 0
    for berkas in berkas_list:
        ekstensi = berkas.filename.rsplit('.', 1)[-1].lower() if '.' in berkas.filename else ''
        if ekstensi not in EKSTENSI:
            ditolak += 1
            continue
        nama_file = f'{uuid.uuid4().hex}.{"jpg" if ekstensi == "jpeg" else ekstensi}'
        berkas.save(os.path.join(folder_foto(), nama_file))
        foto = FotoLatih(jenis=jenis, id_barang=id_barang, nama_file=nama_file, waktu_unggah=waktu_sekarang())
        db.session.add(foto)
        tersimpan.append(foto)

    db.session.commit()
    pesan = f'{len(tersimpan)} foto tersimpan.' + (f' {ditolak} file dilewati karena bukan foto JPG/PNG/WEBP.' if ditolak else '')
    return jsonify(ok=bool(tersimpan), pesan=pesan, foto=[foto_ke_dict(f) for f in tersimpan]), (200 if tersimpan else 400)


@foto_ai_bp.route('/foto-ai/<int:id_foto>/hapus', methods=['POST'])
@wajib_login
def hapus_foto(id_foto):
    foto = db.session.get(FotoLatih, id_foto)
    if foto is None:
        return jsonify(ok=False, pesan='Foto tidak ditemukan.'), 404
    jalur = os.path.join(folder_foto(), foto.nama_file)
    db.session.delete(foto)
    db.session.commit()
    if os.path.isfile(jalur):
        os.remove(jalur)
    return jsonify(ok=True)


@foto_ai_bp.route('/foto-ai/berkas/<nama_file>')
@wajib_login
def berkas_foto(nama_file):
    # Foto latih hanya bisa dilihat setelah login (tidak ditaruh di folder static)
    if not re.fullmatch(r'[0-9a-f]{32}\.(jpg|png|webp)', nama_file):
        abort(404)
    return send_from_directory(folder_foto(), nama_file)


def nama_folder(teks):
    """'Mie Instan Goreng' -> 'mie_instan_goreng' (aman dipakai sebagai nama folder)."""
    return re.sub(r'[^a-z0-9]+', '_', teks.lower()).strip('_') or 'barang'


@foto_ai_bp.route('/foto-ai/unduh')
@wajib_login
def unduh_dataset():
    """Semua foto dalam satu .zip:
        satuan/<id>_<nama_barang>/...   foto per barang
        campuran/...                    foto belanjaan untuk diberi kotak di Roboflow
        daftar_barang.csv               id, nama, jumlah foto satuan
    """
    wadah = io.BytesIO()
    jumlah_per_barang = {}
    with zipfile.ZipFile(wadah, 'w', zipfile.ZIP_STORED) as arsip:
        for foto in FotoLatih.query.order_by(FotoLatih.id_foto).all():
            jalur = os.path.join(folder_foto(), foto.nama_file)
            if not os.path.isfile(jalur):
                continue
            if foto.jenis == 'satuan' and foto.barang:
                folder = f'satuan/{foto.id_barang}_{nama_folder(foto.barang.nama_barang)}'
                jumlah_per_barang[foto.id_barang] = jumlah_per_barang.get(foto.id_barang, 0) + 1
            else:
                folder = 'campuran'
            arsip.write(jalur, f'{folder}/{foto.nama_file}')

        tabel = io.StringIO()
        penulis = csv.writer(tabel)
        penulis.writerow(['id_barang', 'nama_barang', 'jumlah_foto_satuan'])
        for b in Barang.query.order_by(Barang.id_barang).all():
            penulis.writerow([b.id_barang, b.nama_barang, jumlah_per_barang.get(b.id_barang, 0)])
        arsip.writestr('daftar_barang.csv', tabel.getvalue())

    wadah.seek(0)
    nama_zip = f'dataset_warungku_{waktu_sekarang():%Y%m%d_%H%M}.zip'
    return send_file(wadah, mimetype='application/zip', as_attachment=True, download_name=nama_zip)
