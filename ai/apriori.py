"""Algoritma Apriori untuk mencari barang yang sering dibeli bersamaan (market basket analysis).

Ditulis sendiri tanpa pustaka tambahan supaya setiap langkahnya bisa dijelaskan.

Istilah (N = jumlah seluruh transaksi):
    itemset        : kumpulan barang, misalnya {Mie Instan, Telur}
    support(X)     : seberapa sering X muncul         = jumlah transaksi yang memuat X / N
    aturan A -> B  : "kalau membeli A, juga membeli B"
    confidence     : peluang membeli B jika membeli A = support(A dan B) / support(A)
    lift           : seberapa kuat hubungannya         = confidence / support(B)
                     lift > 1  -> A dan B sering dibeli bersama (lebih dari kebetulan)
                     lift = 1  -> tidak ada hubungan
                     lift < 1  -> justru jarang dibeli bersama

Prinsip Apriori: kalau sebuah itemset jarang muncul, semua itemset yang lebih besar yang
memuatnya PASTI juga jarang. Jadi calon itemset ukuran k cukup dibentuk dari itemset
ukuran k-1 yang sudah lolos, sehingga jumlah kombinasi yang dihitung jauh lebih sedikit.
"""
from itertools import combinations


def hitung_support(calon, transaksi):
    """Menghitung support setiap calon itemset.

    Semua calon dalam satu putaran berukuran sama (k barang). Untuk setiap keranjang dibuat
    semua kombinasi k barang dari isinya, lalu hitungan ditambah kalau kombinasi itu termasuk
    calon (langkah "subset" pada Apriori). Isi keranjang warung rata-rata hanya 3-4 barang,
    jadi kombinasinya sedikit: jauh lebih cepat daripada mencocokkan ribuan calon satu per
    satu ke setiap keranjang, dengan hasil hitungan yang sama persis.
    """
    if not calon:
        return {}
    jumlah = {itemset: 0 for itemset in calon}
    k = len(next(iter(calon)))  # ukuran calon pada putaran ini
    for keranjang in transaksi:
        for bagian in combinations(keranjang, k):  # keranjang < k barang -> tidak ada kombinasi
            itemset = frozenset(bagian)
            if itemset in jumlah:  # kombinasi ini salah satu calon
                jumlah[itemset] += 1
    n = len(transaksi)
    return {itemset: hitung / n for itemset, hitung in jumlah.items()}


def buat_calon(itemset_lolos, k):
    """Membentuk calon itemset berukuran k dari itemset berukuran k-1 yang lolos.

    Langkah 1 (join) : gabungkan dua itemset k-1 yang hasilnya berukuran tepat k.
    Langkah 2 (prune): buang calon yang salah satu himpunan bagiannya (k-1) tidak lolos.
    """
    lolos = set(itemset_lolos)
    calon = set()
    daftar = list(lolos)
    for i in range(len(daftar)):
        for j in range(i + 1, len(daftar)):
            gabungan = daftar[i] | daftar[j]
            if len(gabungan) != k:
                continue
            if all(frozenset(bagian) in lolos for bagian in combinations(gabungan, k - 1)):
                calon.add(gabungan)
    return calon


def cari_itemset_sering(transaksi, min_support, maks_ukuran=3):
    """Langkah utama Apriori: mencari semua itemset dengan support >= min_support.

    transaksi   : daftar keranjang, setiap keranjang berupa frozenset id barang
    min_support : batas bawah support, misalnya 0.02 (= 2% transaksi)
    maks_ukuran : ukuran itemset terbesar yang dicari (3 sudah cukup untuk warung)
    Mengembalikan dict {itemset: support}.
    """
    if not transaksi:
        return {}

    # Tingkat 1: setiap barang sendiri-sendiri
    calon = {frozenset([barang]) for keranjang in transaksi for barang in keranjang}
    semua_lolos = {}
    k = 1
    while calon and k <= maks_ukuran:
        support = hitung_support(calon, transaksi)
        lolos = {itemset: nilai for itemset, nilai in support.items() if nilai >= min_support}
        semua_lolos.update(lolos)
        k += 1
        calon = buat_calon(lolos.keys(), k)
    return semua_lolos


def buat_aturan(itemset_sering, min_confidence):
    """Membentuk aturan A -> B dari setiap itemset sering yang berisi 2 barang atau lebih.

    Mengembalikan daftar dict {jika, maka, support, confidence, lift}, urut dari lift terbesar.
    """
    aturan = []
    for itemset, support_gabungan in itemset_sering.items():
        if len(itemset) < 2:
            continue
        # Coba setiap cara membagi itemset menjadi "jika" (A) dan "maka" (B)
        for ukuran in range(1, len(itemset)):
            for bagian in combinations(itemset, ukuran):
                jika = frozenset(bagian)
                maka = itemset - jika
                # Support A dan B pasti sudah dihitung, karena keduanya himpunan bagian itemset sering
                confidence = support_gabungan / itemset_sering[jika]
                if confidence < min_confidence:
                    continue
                aturan.append({
                    'jika': jika,
                    'maka': maka,
                    'support': support_gabungan,
                    'confidence': confidence,
                    # lift = confidence / support(B), ditulis dalam bentuk setara
                    # support(A dan B) / (support(A) x support(B)). Bentuk ini memberi angka yang
                    # persis sama untuk A -> B dan B -> A, sehingga saat lift-nya seri urutan
                    # ditentukan oleh confidence (arah dengan persentase lebih besar didahulukan).
                    'lift': support_gabungan / (itemset_sering[jika] * itemset_sering[maka]),
                })
    aturan.sort(key=lambda a: (a['lift'], a['confidence']), reverse=True)
    return aturan
