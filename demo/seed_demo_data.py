"""SZ-KresSoft demo veritabani ureticisi.

Calisma dizininden bagimsiz, TAMAMEN AYRI bir sqlite dosyasi
(demo/kressoft_demo_seed.db) uretir ve icini kurgusal ornek veriyle doldurur.
Gercek uretim veritabanina (D:\\SZ-KresSoft\\kressoft.db) ASLA dokunmaz --
app.py'nin KRESSOFT_DB_PATH env destegi sayesinde hedef dosya acikca
belirtilir ve script sonunda bu yolun beklenenle eslestigi dogrulanir.

Sema, app.py'deki init_db() cagrilarak (gercek migrasyon mantigiyla) olusturulur.
Kullanim:
    python demo/seed_demo_data.py
"""
from __future__ import annotations

import os
import random
import sys
from datetime import date, timedelta

_DEMO_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_DIR = os.path.dirname(_DEMO_DIR)
TARGET_DB = os.path.join(_DEMO_DIR, "kressoft_demo_seed.db")
_REAL_PROD_DB = os.path.join(_REPO_DIR, "kressoft.db")

if os.path.abspath(TARGET_DB) == os.path.abspath(_REAL_PROD_DB):
    raise SystemExit("GUVENLIK: hedef demo db, gercek uretim db'siyle ayni! Durduruldu.")

if os.path.exists(TARGET_DB):
    os.remove(TARGET_DB)

# app.py'yi import etmeden ONCE hedef DB yolunu env ile sabitliyoruz.
os.environ["KRESSOFT_DB_PATH"] = TARGET_DB
sys.path.insert(0, _REPO_DIR)
import app as kressoft_app  # noqa: E402  (env ayarlandiktan sonra import edilmeli)

assert os.path.abspath(kressoft_app.DB_NAME) == os.path.abspath(TARGET_DB), (
    f"app.py beklenmedik DB'ye baglandi: {kressoft_app.DB_NAME}"
)

random.seed(42)
BUGUN = date.today()

AD_LISTESI_KIZ = ["Elif", "Zeynep", "Asel", "Defne", "Mira", "Ada", "Ecrin", "Nehir", "Sude", "Yaren"]
AD_LISTESI_ERKEK = ["Yusuf", "Emir", "Kerem", "Alparslan", "Bera", "Eymen", "Kuzey", "Mikail", "Poyraz", "Aras"]
SOYAD_LISTESI = ["Yildiz", "Kaya", "Demir", "Sahin", "Celik", "Aydin", "Ozturk", "Arslan", "Dogan", "Kilic"]
SINIFLAR = ["Yeşilin Dili", "Beyazın Dili", "Gökkuşağı"]


def fake_tc(i: int) -> str:
    # Gercek TC kimlik algoritmasiyla ESLESMEYEN, acikca sahte bir desen.
    return f"1111{i:07d}"


def fake_tel(i: int) -> str:
    return f"0555 000 {i:02d} {i:02d}"


def seed_ogrenciler(conn):
    ogrenciler = []
    idx = 1
    for sinif in SINIFLAR:
        for _ in range(6):
            kiz = random.random() < 0.5
            ad = random.choice(AD_LISTESI_KIZ if kiz else AD_LISTESI_ERKEK)
            soyad = random.choice(SOYAD_LISTESI)
            kayit_tarihi = (BUGUN - timedelta(days=random.randint(30, 400))).isoformat()
            dogum = (BUGUN - timedelta(days=random.randint(3 * 365, 6 * 365))).isoformat()
            conn.execute(
                """INSERT INTO ogrenciler
                   (ogr_no, kayit_tarihi, ad, soyad, tc_kimlik, dogum_tarihi, yas, cinsiyet,
                    sinif, durum, anne_ad, anne_tel, baba_ad, baba_tel, acil_ad, acil_tel,
                    adres, kan_grubu)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    f"OGR{idx:04d}", kayit_tarihi, ad, soyad, fake_tc(idx), dogum,
                    BUGUN.year - int(dogum[:4]), "Kiz" if kiz else "Erkek", sinif, "Aktif",
                    f"{random.choice(AD_LISTESI_KIZ)} {soyad}", fake_tel(idx),
                    f"{random.choice(AD_LISTESI_ERKEK)} {soyad}", fake_tel(idx + 100),
                    f"{random.choice(AD_LISTESI_KIZ)} {soyad}", fake_tel(idx + 200),
                    "Demo Mahallesi, Örnek Cad. No:1, Şanlıurfa", random.choice(["A Rh+", "0 Rh+", "B Rh+", "AB Rh+"]),
                ),
            )
            ogrenciler.append((idx, ad, soyad, sinif))
            idx += 1
    return ogrenciler


def seed_personel(conn):
    roller = [
        ("Ayşe", "Yönetici", "Yeşilin Dili", 28000),
        ("Fatma", "Öğretmen", "Beyazın Dili", 22000),
        ("Merve", "Öğretmen", "Gökkuşağı", 22000),
        ("Hatice", "Aşçı", "Sınıf Yok", 18000),
        ("Ali", "Temizlik Görevlisi", "Sınıf Yok", 16000),
    ]
    for i, (ad, gorev, sinif, maas) in enumerate(roller, start=1):
        conn.execute(
            """INSERT INTO personel
               (personel_no, ad, soyad, tc_kimlik, dogum_tarihi, telefon, e_posta, adres,
                gorev, sinif, calisma_sekli, sicil_no, net_maas, banka, iban, durum)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                f"PRS{i:03d}", ad, random.choice(SOYAD_LISTESI), fake_tc(900 + i),
                "1990-01-01", fake_tel(300 + i), f"{ad.lower()}.demo@example.com",
                "Demo Mahallesi, Şanlıurfa", gorev, sinif, "Tam Zamanlı", f"SC{i:03d}",
                maas, "Demo Bank", f"TR00 0000 0000 0000 0000 0000 {i:02d}", "Aktif",
            ),
        )


def seed_yoklama(conn, ogrenciler):
    for gun_once in range(14, -1, -1):
        gun = BUGUN - timedelta(days=gun_once)
        if gun.weekday() >= 5:
            continue
        for (oid, *_rest) in ogrenciler:
            if random.random() < 0.9:
                conn.execute(
                    "INSERT INTO yoklama (ogr_id, tarih, saat, durum, teslim_alan) VALUES (?,?,?,?,?)",
                    (oid, gun.isoformat(), "08:30", "Geldi (Giriş Yaptı)", "Veli"),
                )


def seed_aidat_ve_finans(conn, ogrenciler):
    sinif_aidat = {"Yeşilin Dili": 3500.0, "Beyazın Dili": 3500.0, "Gökkuşağı": 4000.0}
    for (oid, ad, soyad, sinif) in ogrenciler:
        tutar = sinif_aidat[sinif]
        conn.execute(
            "INSERT INTO aidat_tanimlama (ogr_id, ogr_adi, tutar, tarih) VALUES (?,?,?,?)",
            (oid, f"{ad} {soyad}", tutar, BUGUN.isoformat()),
        )
        # Son 3 ayin bir kismi odenmis, gostermek icin bazilari odenmemis birakiliyor.
        for ay_once in range(3, 0, -1):
            if random.random() < 0.75:
                odeme_tarih = (BUGUN.replace(day=1) - timedelta(days=30 * (ay_once - 1)))
                conn.execute(
                    """INSERT INTO vba_finans (ogr_id, islem_turu, odeme_turu, tarih, tutar, donem, aciklama, makbuz_no)
                       VALUES (?,?,?,?,?,?,?,?)""",
                    (oid, "Aidat Tahsilat", "Nakit", odeme_tarih.isoformat(), tutar,
                     odeme_tarih.strftime("%Y-%m"), "Aylık aidat ödemesi", f"MK{oid:04d}{ay_once}"),
                )


def seed_muhasebe(conn):
    tedarikciler = [("Demo Gıda Toptan", "Tedarikçi"), ("Demo Temizlik Ltd.", "Tedarikçi")]
    for unvan, tip in tedarikciler:
        conn.execute("INSERT INTO m_cari_kartlar (unvan, tip, telefon, bakiye, vade_gun) VALUES (?,?,?,?,?)",
                     (unvan, tip, "0555 111 22 33", 0, 30))

    kasa_bakiye = 15000.0
    for gun_once in range(10, 0, -1):
        gun = BUGUN - timedelta(days=gun_once)
        giren = random.choice([0, 500, 1200, 0])
        cikan = random.choice([0, 300, 850, 0])
        kasa_bakiye += giren - cikan
        conn.execute(
            """INSERT INTO m_kasa_hareketler (kasa_adi, tarih, islem_turu, belge_no, aciklama, giren, cikan, bakiye)
               VALUES (?,?,?,?,?,?,?,?)""",
            ("Ana Kasa", gun.isoformat(), "Tahsilat" if giren else "Ödeme", f"KS{gun_once:03d}",
             "Demo kasa hareketi", giren, cikan, kasa_bakiye),
        )

    banka_bakiye = 42000.0
    for gun_once in range(10, 0, -1):
        gun = BUGUN - timedelta(days=gun_once)
        giren = random.choice([0, 3500, 4000, 0])
        cikan = random.choice([0, 2000, 0])
        banka_bakiye += giren - cikan
        conn.execute(
            """INSERT INTO m_banka_hareketler (banka_adi, hesap_no, tarih, valor, islem_turu, giren, cikan, aciklama, bakiye)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            ("Demo Bank", "TR00 0000 0000 0000 0000 0000 01", gun.isoformat(), gun.isoformat(),
             "Havale" if giren else "Ödeme", giren, cikan, "Demo banka hareketi", banka_bakiye),
        )

    giderler = [
        ("Gıda", "Mutfak", "Demo Gıda Toptan", 4200.0, 20, "Nakit"),
        ("Fatura", "Elektrik", "Demo Elektrik A.Ş.", 1850.0, 20, "Havale"),
        ("Kırtasiye", "Eğitim Materyali", "Demo Kırtasiye", 650.0, 20, "Kredi Kartı"),
    ]
    for i, (kategori, gider_turu, tedarikci, matrah, kdv_oran, odeme) in enumerate(giderler, start=1):
        kdv_tutar = round(matrah * kdv_oran / 100, 2)
        conn.execute(
            """INSERT INTO m_giderler
               (belge_no, gider_turu, kategori, tedarikci, tarih, matrah, kdv_oran, kdv_tutar,
                genel_toplam, aciklama, odeme_sekli)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (f"GD{i:03d}", gider_turu, kategori, tedarikci, (BUGUN - timedelta(days=i * 3)).isoformat(),
             matrah, kdv_oran, kdv_tutar, matrah + kdv_tutar, "Demo gider kaydı", odeme),
        )


def seed_yemek(conn):
    gunler = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma"]
    menuler = [
        ("Süt, poğaça", "Mercimek çorbası, pilav, salata", "Meyve"),
        ("Peynir, zeytin, ekmek", "Tavuk sote, bulgur pilavı", "Yoğurt"),
        ("Yumurta, domates", "Kıymalı makarna, salata", "Kek"),
        ("Süt, kuru üzüm", "Etli nohut, pilav", "Meyve"),
        ("Peynir, bal", "Balık, salata, patates", "Sütlaç"),
    ]
    pazartesi = BUGUN - timedelta(days=BUGUN.weekday())
    for i, gun in enumerate(gunler):
        sabah, ogle, ikindi = menuler[i]
        conn.execute(
            "INSERT INTO yemek_menu (tarih, gun, sabah, ogle, ikindi) VALUES (?,?,?,?,?)",
            ((pazartesi + timedelta(days=i)).isoformat(), gun, sabah, ogle, ikindi),
        )
    conn.execute("INSERT INTO yemek_sablon (ad, sabah, ogle, ikindi) VALUES (?,?,?,?)",
                 ("Standart Hafta", "Süt, poğaça", "Mercimek çorbası, pilav", "Meyve"))


def seed_diger(conn, ogrenciler):
    conn.execute(
        "INSERT INTO duyuru_arsiv (tarih, hedef, konu, mesaj, sayac, durum) VALUES (?,?,?,?,?,?)",
        (BUGUN.isoformat(), "Tüm Veliler", "Veli Toplantısı",
         "Sayın Velimiz,\nVeli toplantımıza davetlisiniz.\n\nSZ-KreşSoft (DEMO)", 18, "Gönderildi"),
    )
    conn.execute(
        "INSERT INTO duyuru_arsiv (tarih, hedef, konu, mesaj, sayac, durum) VALUES (?,?,?,?,?,?)",
        ((BUGUN - timedelta(days=5)).isoformat(), "Tüm Veliler", "Aidat Hatırlatma",
         "Sayın Velimiz,\nAylık aidat ödemesini hatırlatmak isteriz.\n\nSZ-KreşSoft (DEMO)", 18, "Gönderildi"),
    )

    ornek = ogrenciler[0]
    conn.execute(
        """INSERT INTO kaza_olay
           (ogr_id, ogr_adi, tarih, saat, olay_turu, siddet, olay_yeri, aciklama, mudahale, veli_bilgi)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (ornek[0], f"{ornek[1]} {ornek[2]}", (BUGUN - timedelta(days=7)).isoformat(), "10:15",
         "Düşme", "Hafif", "Oyun Bahçesi", "Kaydırakta hafif sıyrık oluştu.",
         "Yara bakımı yapıldı, soğuk kompres uygulandı.", "Evet"),
    )

    conn.execute(
        """INSERT INTO dijital_karne (ogr_id, donem, yil, puanlar, yorum, genel_puan, tarih)
           VALUES (?,?,?,?,?,?,?)""",
        (ornek[0], "1. Dönem", str(BUGUN.year), '{"sosyal_gelisim": 4, "motor_beceri": 5, "dil_gelisim": 4}',
         "Gelişimi yaşına uygun, sosyal etkinliklere aktif katılım gösteriyor.", 4.3, BUGUN.isoformat()),
    )


def seed_yardimci_tablolar(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS gider_kalemleri (id INTEGER PRIMARY KEY AUTOINCREMENT, kalem_adi TEXT UNIQUE, kategori TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS personel_gorevler (id INTEGER PRIMARY KEY AUTOINCREMENT, gorev_adi TEXT UNIQUE, aciklama TEXT)")
    for kalem, kategori in [("Gıda", "Mutfak"), ("Elektrik", "Fatura"), ("Su", "Fatura"), ("Eğitim Materyali", "Kırtasiye")]:
        conn.execute("INSERT OR IGNORE INTO gider_kalemleri (kalem_adi, kategori) VALUES (?,?)", (kalem, kategori))
    for gorev in ["Öğretmen", "Yönetici", "Aşçı", "Temizlik Görevlisi"]:
        conn.execute("INSERT OR IGNORE INTO personel_gorevler (gorev_adi) VALUES (?)", (gorev,))


def main():
    conn = kressoft_app.get_db_connection()
    conn.execute("UPDATE ayarlar SET kres_adi=? WHERE id=1", ("SZ-Kres Akademisi (DEMO)",))

    ogrenciler = seed_ogrenciler(conn)
    seed_personel(conn)
    seed_yoklama(conn, ogrenciler)
    seed_aidat_ve_finans(conn, ogrenciler)
    seed_muhasebe(conn)
    seed_yemek(conn)
    seed_diger(conn, ogrenciler)
    seed_yardimci_tablolar(conn)

    conn.commit()

    print(f"Demo veritabani hazir: {TARGET_DB}")
    for tablo in [
        "ogrenciler", "personel", "yoklama", "aidat_tanimlama", "vba_finans",
        "m_cari_kartlar", "m_kasa_hareketler", "m_banka_hareketler", "m_giderler",
        "yemek_menu", "duyuru_arsiv", "kaza_olay", "dijital_karne",
    ]:
        n = conn.execute(f"SELECT COUNT(*) FROM {tablo}").fetchone()[0]
        print(f"  {tablo:<20} {n} satir")
    conn.close()


if __name__ == "__main__":
    main()
