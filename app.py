from flask import Flask, render_template, request, jsonify, session
from functools import wraps
import hashlib as _hashlib
import hmac as _hmac
import secrets as _secrets
import sqlite3
import os
import sys
import time
from datetime import datetime, date
from calendar import monthrange

app = Flask(__name__)
app.secret_key = os.environ.get("KRESSOFT_SECRET_KEY", _secrets.token_hex(32))

# ── DEMO MOD ─────────────────────────────────────────────────────────────────
# Genel web demosunda (KRESSOFT_DEMO_MODE=1) veritabanını tehlikeye atabilecek
# birkaç endpoint kapatılır; diğer her şey normal çalışır.
DEMO_MODE = os.environ.get("KRESSOFT_DEMO_MODE") == "1"

# ── LİSANS KONTROLÜ ──────────────────────────────────────────────────────────
try:
    from lisans import app_lisans_kontrol
    _lisans_gecerli, _lisans_mesaj = app_lisans_kontrol()
    if _lisans_gecerli:
        print(f"[OK] Lisans: {_lisans_mesaj}")
    else:
        print(f"[UYARI] LISANS UYARISI: {_lisans_mesaj}")
        print("    Lisans almak için: www.szyonetimsistemleri.com")
except ImportError:
    print("[BILGI] lisans.py bulunamadi - demo modda calisiliyor.")
    _lisans_gecerli = True   # Demo modda kilitlenmiyor
    _lisans_mesaj   = "Demo Mod"
except Exception as e:
    print(f"[HATA] Lisans kontrolu hatasi: {e}")
    _lisans_gecerli = True
    _lisans_mesaj   = "Hata"

# DB yolu: önce KRESSOFT_DB_PATH env (demo/ayrı ortamlar için), sonra çalışma
# dizini, sonra script dizini
_script_dir = os.path.dirname(os.path.abspath(__file__))
if os.environ.get("KRESSOFT_DB_PATH"):
    DB_NAME = os.environ["KRESSOFT_DB_PATH"]
else:
    for _candidate in [
        os.path.join(_script_dir, "kressoft.db"),
        os.path.join(_script_dir, "kreş_erp.db"),
        os.path.join(_script_dir, "kres_erp.db"),
        os.path.join(os.getcwd(), "kressoft.db"),
        os.path.join(os.getcwd(), "kreş_erp.db"),
    ]:
        if os.path.exists(_candidate):
            DB_NAME = _candidate
            break
    else:
        DB_NAME = os.path.join(_script_dir, "kressoft.db")

def get_db_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


# ── DEMO: uygulama-ici periyodik sifirlama ───────────────────────────────────
# Sistem cron'una (reset_demo.sh) gerek kalmadan, DEMO_MODE'da demo veritabani
# taze seed'den yeniden uretilir. Bu sayede uygulama herhangi bir PaaS'a
# (Render/Koyeb/HF) tasinabilir. seed_demo_data.py import edildiginde yan etki
# uretir; bu yuzden AYRI bir alt-surec olarak calistirilir (import degil).
def _demo_reset():
    """Demo DB'yi taze seed'den yeniden olusturur (atomik takas)."""
    import shutil
    import subprocess
    seed_script = os.path.join(_script_dir, "demo", "seed_demo_data.py")
    seed_db     = os.path.join(_script_dir, "demo", "kressoft_demo_seed.db")
    env = dict(os.environ)
    env["KRESSOFT_SEEDING"] = "1"   # alt-surecin demo_baslat'i tetiklemesini engelle
    subprocess.run([sys.executable, seed_script], check=True, cwd=_script_dir, env=env)
    tmp = DB_NAME + ".new"
    shutil.copyfile(seed_db, tmp)
    os.replace(tmp, DB_NAME)        # ayni FS'te atomik: yeni istekler yeni dosyayi gorur


def _demo_reset_dongusu(saat=3):
    """Arka planda her `saat` saatte bir demo DB'yi sifirlar (daemon thread)."""
    import threading
    def _calis():
        while True:
            time.sleep(saat * 3600)
            try:
                _demo_reset()
                print(f"[DEMO] Veritabani sifirlandi ({datetime.now():%H:%M}).", flush=True)
            except Exception as e:
                print("[DEMO] Sifirlama hatasi:", e, flush=True)
    threading.Thread(target=_calis, daemon=True, name="demo-reset").start()


def demo_baslat(saat=3):
    """Sunucu acilisinda cagrilir (yalniz DEMO_MODE). Acilista taze DB kurar ve
    periyodik sifirlamayi baslatir. Seed alt-surecinde CAGRILMAZ."""
    if os.environ.get("KRESSOFT_SEEDING"):
        return
    print("[DEMO] Acilista taze seed olusturuluyor...", flush=True)
    _demo_reset()
    _demo_reset_dongusu(saat)
    print(f"[DEMO] {saat} saatlik otomatik sifirlama aktif.", flush=True)


def keep_warm_baslat(dakika=10):
    """Render free plan 15 dk boslukta uyur (~40sn soguk baslangic). Uygulama
    kendi public URL'sine periyodik GET atarak (Render LB uzerinden INBOUND
    sayilir) servisi sicak tutar. Harici servis/hesap gerekmez. Yalniz
    RENDER_EXTERNAL_URL (Render otomatik verir) veya KRESSOFT_KEEPWARM_URL
    tanimliysa calisir; yerelde sessizce atlanir."""
    url = os.environ.get("KRESSOFT_KEEPWARM_URL") or os.environ.get("RENDER_EXTERNAL_URL")
    if not url:
        return
    ping = url.rstrip("/") + "/saglik"
    import threading
    import urllib.request
    def _calis():
        while True:
            time.sleep(dakika * 60)
            try:
                urllib.request.urlopen(ping, timeout=15).read()
            except Exception as e:
                print("[KEEPWARM] ping hatasi:", e, flush=True)
    threading.Thread(target=_calis, daemon=True, name="keep-warm").start()
    print(f"[KEEPWARM] {dakika} dk'da bir {ping} pinglenerek sicak tutulacak.", flush=True)


# ── GUVENLiK: Sifre Hashleme ve Oturum Yonetimi ──────────────────────────────
_HASH_ITER = 100000
_HASH_SALT = b"SZKresSoft2026Salt"

def _sifre_hashle(sifre: str) -> str:
    """Sifreyi PBKDF2 ile hashler."""
    if not sifre:
        return ""
    h = _hashlib.pbkdf2_hmac("sha256", sifre.encode("utf-8"), _HASH_SALT, _HASH_ITER)
    return h.hex()

def _sifre_kontrol(sifre: str, hash_deger: str) -> bool:
    """Girilen sifreyi hash ile karsilastirir."""
    if not sifre or not hash_deger:
        return False
    # SHA256 hex = 64 karakter olmalı. Değilse eski/güvensiz şifredir.
    if len(hash_deger) != 64:
        return False
    return _secrets.compare_digest(_sifre_hashle(sifre), hash_deger)

def login_gerekli(f):
    """API endpointlerini koruyan dekorator."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if "kullanici" not in session:
            return jsonify({"status": "error", "message": "Oturum acilmamis! Lutfen giris yapin."}), 401
        return f(*args, **kwargs)
    return decorated

# ── LOGIN / LOGOUT ENDPOINT'LERI ─────────────────────────────────────────────
@app.route('/api/login', methods=['POST'])
def api_login():
    """Sunucu tarafli giris - session olusturur."""
    data = request.json
    if not data:
        return jsonify({"status": "error", "message": "Gecersiz istek."}), 400
    kullanici = (data.get('kullanici') or '').strip()
    sifre = data.get('sifre') or ''
    if not kullanici or not sifre:
        return jsonify({"status": "error", "message": "Kullanici adi ve sifre giriniz."}), 400
    conn = get_db_connection()
    row = conn.execute('SELECT * FROM ayarlar WHERE id=1').fetchone()
    conn.close()
    if not row:
        return jsonify({"status": "error", "message": "Sistem ayarlari bulunamadi."}), 500
    # Dogrulama
    if kullanici == 'admin' and _sifre_kontrol(sifre, row['admin_sifre'] or ''):
        session['kullanici'] = 'admin'
        session['rol'] = 'admin'
        return jsonify({"status": "success", "message": "Hosgeldiniz, Yonetici!", "rol": "admin", "kres_adi": row['kres_adi'] or 'SZ-Kres Akademisi'})
    elif kullanici == 'sorumlu' and _sifre_kontrol(sifre, row['sorumlu_sifre'] or ''):
        session['kullanici'] = 'sorumlu'
        session['rol'] = 'sorumlu'
        return jsonify({"status": "success", "message": "Hosgeldiniz, Sorumlu!", "rol": "sorumlu", "kres_adi": row['kres_adi'] or 'SZ-Kres Akademisi'})
    else:
        time.sleep(2) # Brute-force yavaslatma
        return jsonify({"status": "error", "message": "Kullanici adi veya sifre hatali!"}), 401

@app.route('/api/logout', methods=['POST'])
def api_logout():
    """Oturumu sonlandirir."""
    session.clear()
    return jsonify({"status": "success", "message": "Cikis yapildi."})

@app.route('/api/oturum', methods=['GET'])
def api_oturum():
    """Aktif oturum bilgisini dondurur."""
    if "kullanici" in session:
        return jsonify({"aktif": True, "kullanici": session['kullanici'], "rol": session.get('rol', '')})
    return jsonify({"aktif": False})


def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    
    # ÖĞRENCİ VE YOKLAMA TABLOLARI
    cursor.execute('''CREATE TABLE IF NOT EXISTS ogrenciler (id INTEGER PRIMARY KEY AUTOINCREMENT, ogr_no TEXT UNIQUE, kayit_tarihi TEXT, ad TEXT, soyad TEXT, tc_kimlik TEXT, dogum_tarihi TEXT, yas INTEGER, cinsiyet TEXT, sinif TEXT, durum TEXT DEFAULT 'Aktif', anne_ad TEXT, anne_tel TEXT, baba_ad TEXT, baba_tel TEXT, acil_ad TEXT, acil_tel TEXT, wp_oncelik TEXT, adres TEXT, kan_grubu TEXT, alerji TEXT, ilaclar TEXT, kronik_hastalik TEXT, ozel_notlar TEXT, nufus_cuzdani INTEGER DEFAULT 0, kayit_sozlesmesi INTEGER DEFAULT 0, asi_karti INTEGER DEFAULT 0, vesikalik INTEGER DEFAULT 0, saglik_raporu INTEGER DEFAULT 0, iban_bilgisi TEXT)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS yoklama (id INTEGER PRIMARY KEY AUTOINCREMENT, ogr_id INTEGER, tarih TEXT, saat TEXT, durum TEXT, teslim_alan TEXT, FOREIGN KEY(ogr_id) REFERENCES ogrenciler(id))''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS saglik_gelisim (id INTEGER PRIMARY KEY AUTOINCREMENT, ogr_id INTEGER, tarih TEXT, boy REAL, kilo REAL, not_durum TEXT, ilac_adi TEXT, ilac_doz TEXT, ilac_saat TEXT, veli_talimati TEXT, verildi_mi TEXT DEFAULT 'Hayır', verildi_saati TEXT, sabah_yemek TEXT, ogle_yemek TEXT, ikindi_yemek TEXT, uyku_durumu TEXT, uyku_dakika INTEGER, gun_notu TEXT, FOREIGN KEY(ogr_id) REFERENCES ogrenciler(id))''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS veli_notlari (id INTEGER PRIMARY KEY AUTOINCREMENT, ogr_id INTEGER, tarih TEXT, not_turu TEXT, icerik TEXT, FOREIGN KEY(ogr_id) REFERENCES ogrenciler(id))''')

    # PERSONEL VE MAAŞ TABLOLARI
    cursor.execute('''CREATE TABLE IF NOT EXISTS personel (id INTEGER PRIMARY KEY AUTOINCREMENT, personel_no TEXT UNIQUE, ad TEXT, soyad TEXT, tc_kimlik TEXT, dogum_tarihi TEXT, telefon TEXT, e_posta TEXT, adres TEXT, acil_ad TEXT, acil_tel TEXT, is_grid TEXT, gorev TEXT, sinif TEXT DEFAULT 'Sınıf Yok', kidem TEXT, calisma_sekli TEXT DEFAULT 'Tam Zamanlı', sicil_no TEXT, net_maas REAL DEFAULT 0, banka TEXT, iban TEXT, durum TEXT DEFAULT 'Aktif')''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS personel_cari (id INTEGER PRIMARY KEY AUTOINCREMENT, personel_id INTEGER, tarih TEXT, islem_turu TEXT, tutar REAL, aciklama TEXT, FOREIGN KEY(personel_id) REFERENCES personel(id))''')

    # FİNANS (AİDAT, TAHSİLAT)
    cursor.execute('''CREATE TABLE IF NOT EXISTS vba_finans (id INTEGER PRIMARY KEY AUTOINCREMENT, ogr_id INTEGER, islem_turu TEXT, odeme_turu TEXT, tarih TEXT, tutar REAL, donem TEXT, aciklama TEXT, makbuz_no TEXT, FOREIGN KEY(ogr_id) REFERENCES ogrenciler(id))''')

    # GENEL MUHASEBE (CARİ, KASA, BANKA, GİDER)
    cursor.execute('''CREATE TABLE IF NOT EXISTS m_cari_kartlar (id INTEGER PRIMARY KEY AUTOINCREMENT, unvan TEXT, tip TEXT, telefon TEXT, bakiye REAL DEFAULT 0, vade_gun INTEGER DEFAULT 30)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS m_cari_hareketler (id INTEGER PRIMARY KEY AUTOINCREMENT, cari_id INTEGER, tarih TEXT, islem_turu TEXT, belge_no TEXT, borc REAL DEFAULT 0, alacak REAL DEFAULT 0, aciklama TEXT, vade_tarihi TEXT, durum TEXT DEFAULT 'Ödenmedi', not_alani TEXT)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS m_kasa_hareketler (id INTEGER PRIMARY KEY AUTOINCREMENT, kasa_adi TEXT, tarih TEXT, islem_turu TEXT, belge_no TEXT, aciklama TEXT, giren REAL DEFAULT 0, cikan REAL DEFAULT 0, bakiye REAL DEFAULT 0)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS m_banka_hareketler (id INTEGER PRIMARY KEY AUTOINCREMENT, banka_adi TEXT, hesap_no TEXT, tarih TEXT, valor TEXT, islem_turu TEXT, giren REAL DEFAULT 0, cikan REAL DEFAULT 0, aciklama TEXT)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS m_giderler (id INTEGER PRIMARY KEY AUTOINCREMENT, belge_no TEXT, gider_turu TEXT, kategori TEXT, tedarikci TEXT, tarih TEXT, matrah REAL DEFAULT 0, kdv_oran REAL DEFAULT 0, kdv_tutar REAL DEFAULT 0, genel_toplam REAL DEFAULT 0, aciklama TEXT, odeme_sekli TEXT, not_alani TEXT)''')
    # Migration: m_giderler eski kolon adları
    for col in [('kategori','TEXT'), ('kdv_tutar','REAL DEFAULT 0'), ('odeme_sekli','TEXT'), ('not_alani','TEXT')]:
        try: cursor.execute(f'ALTER TABLE m_giderler ADD COLUMN {col[0]} {col[1]}')
        except: pass

    cursor.execute('''CREATE TABLE IF NOT EXISTS aidat_tanimlama (id INTEGER PRIMARY KEY AUTOINCREMENT, ogr_id INTEGER UNIQUE, ogr_adi TEXT, tutar REAL DEFAULT 3500, tarih TEXT, aciklama TEXT)''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS vba_etkinlik (id INTEGER PRIMARY KEY AUTOINCREMENT, tarih TEXT, ogr_id INTEGER, ogr_adi TEXT, etkinlik_adi TEXT, toplam_tutar REAL DEFAULT 0, taksit_sayisi INTEGER DEFAULT 1, taksit_tutari REAL DEFAULT 0, odeme_sayisi INTEGER DEFAULT 0, kalan_tutar REAL DEFAULT 0)''')

    cursor.execute('''CREATE TABLE IF NOT EXISTS yemek_menu (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tarih TEXT NOT NULL,
        gun TEXT,
        sabah TEXT DEFAULT '',
        ogle TEXT DEFAULT '',
        ikindi TEXT DEFAULT '',
        olusturma TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS yemek_sablon (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ad TEXT NOT NULL,
        sabah TEXT DEFAULT '',
        ogle TEXT DEFAULT '',
        ikindi TEXT DEFAULT ''
    )''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS kaza_olay (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ogr_id INTEGER NOT NULL,
        ogr_adi TEXT DEFAULT '',
        tarih TEXT NOT NULL,
        saat TEXT DEFAULT '',
        olay_turu TEXT DEFAULT '',
        siddet TEXT DEFAULT 'Hafif',
        olay_yeri TEXT DEFAULT '',
        aciklama TEXT DEFAULT '',
        tanik TEXT DEFAULT '',
        mudahale TEXT DEFAULT '',
        veli_bilgi TEXT DEFAULT 'Hayır',
        kayit_tarihi TEXT DEFAULT CURRENT_TIMESTAMP
    )''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS dijital_karne (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ogr_id INTEGER NOT NULL,
        donem TEXT NOT NULL,
        yil TEXT NOT NULL,
        puanlar TEXT DEFAULT '{}',
        yorum TEXT DEFAULT '',
        genel_puan REAL DEFAULT 0,
        tarih TEXT DEFAULT CURRENT_DATE,
        UNIQUE(ogr_id, donem, yil)
    )''')

    cursor.execute('''CREATE TABLE IF NOT EXISTS duyuru_arsiv (id INTEGER PRIMARY KEY AUTOINCREMENT, tarih TEXT, hedef TEXT, konu TEXT, mesaj TEXT, sayac INTEGER DEFAULT 0, durum TEXT DEFAULT 'Gönderildi')''')
    cursor.execute('''CREATE TABLE IF NOT EXISTS duyuru_sablonlar (id INTEGER PRIMARY KEY AUTOINCREMENT, konu TEXT UNIQUE, mesaj TEXT)''')

    # Varsayılan şablonlar
    cursor.execute("SELECT COUNT(*) FROM duyuru_sablonlar")
    if cursor.fetchone()[0] == 0:
        sablonlar = [
            ('Aidat Hatırlatma', 'Sayın Velimiz,\nAylık aidat ödemesini hatırlatmak isteriz. Ödemenizi en kısa sürede yapmanızı rica ederiz.\n\nSZ-KreşSoft'),
            ('Etkinlik Duyurusu', 'Sayın Velimiz,\nYaklaşan etkinliğimiz hakkında bilgi vermek isteriz.\n\nSZ-KreşSoft'),
            ('Veli Toplantısı', 'Sayın Velimiz,\nVeli toplantımıza davetlisiniz. Lütfen okul ile iletişime geçiniz.\n\nSZ-KreşSoft'),
            ('Tatil Duyurusu', 'Sayın Velimiz,\nOkulumuz tatil nedeniyle geçici olarak kapalıdır. Bilgilerinize sunarız.\n\nSZ-KreşSoft'),
        ]
        cursor.executemany('INSERT INTO duyuru_sablonlar (konu, mesaj) VALUES (?,?)', sablonlar)

    # AYARLAR VE SINIFLAR
    cursor.execute('''CREATE TABLE IF NOT EXISTS ayarlar (id INTEGER PRIMARY KEY AUTOINCREMENT, kres_adi TEXT, telefon TEXT, adres TEXT, std_aidat REAL, admin_sifre TEXT, sorumlu_sifre TEXT, kdv_oran REAL DEFAULT 20, izin_hakki INTEGER DEFAULT 14, vade_gun INTEGER DEFAULT 30, kurum_tel TEXT, kurum_adres TEXT, kurum_eposta TEXT, kurum_web TEXT)''')
    # Migration: eski ayarlar tablosuna yeni kolonlar
    for col, default in [('kdv_oran','20'),('izin_hakki','14'),('vade_gun','30'),('kurum_tel',"''"),('kurum_adres',"''"),('kurum_eposta',"''"),('kurum_web',"''"),('claude_api_key',"''")]:
        try: cursor.execute(f'ALTER TABLE ayarlar ADD COLUMN {col} TEXT DEFAULT {default}')
        except: pass
    cursor.execute('''CREATE TABLE IF NOT EXISTS siniflar (id INTEGER PRIMARY KEY AUTOINCREMENT, sinif_adi TEXT UNIQUE, kapasite INTEGER DEFAULT 0, sinif_aidat REAL, ogretmen TEXT, not_alani TEXT)''')
    # ── KAPSAMLI MİGRATİON: eksik kolonları tüm tablolara ekle ──────────
    migrations = {
        'ogrenciler': [
            ('veli_kimlik', 'INTEGER DEFAULT 0'),
        ],
        'm_banka_hareketler': [
            ('bakiye',   'REAL DEFAULT 0'),
            ('belge_no', 'TEXT'),
            ('not_alani','TEXT'),
        ],
        'm_kasa_hareketler': [
            ('not_alani', 'TEXT'),
        ],
        'm_giderler': [
            ('kategori',   'TEXT'),
            ('kdv_tutar',  'REAL DEFAULT 0'),
            ('odeme_sekli','TEXT'),
            ('not_alani',  'TEXT'),
        ],
        'siniflar': [
            ('sinif_aidat', 'REAL'),
            ('ogretmen',    'TEXT'),
            ('not_alani',   'TEXT'),
        ],
        'ayarlar': [
            ('kdv_oran',     'REAL DEFAULT 20'),
            ('izin_hakki',   'INTEGER DEFAULT 14'),
            ('vade_gun',     'INTEGER DEFAULT 30'),
            ('kurum_tel',    'TEXT'),
            ('kurum_adres',  'TEXT'),
            ('kurum_eposta', 'TEXT'),
            ('kurum_web',    'TEXT'),
        ],
    }
    for table, cols in migrations.items():
        for col_name, col_def in cols:
            try:
                cursor.execute(f'ALTER TABLE {table} ADD COLUMN {col_name} {col_def}')
            except:
                pass  # Zaten varsa geç

    # Migration: siniflar.ozel_aidat → sinif_aidat
    try:
        cols = [r[1] for r in cursor.execute("PRAGMA table_info(siniflar)").fetchall()]
        if 'ozel_aidat' in cols:
            cursor.execute("UPDATE siniflar SET sinif_aidat = ozel_aidat WHERE sinif_aidat IS NULL")
    except:
        pass

    cursor.execute("SELECT COUNT(*) FROM ayarlar")
    if cursor.fetchone()[0] == 0:
        admin_h = _sifre_hashle("1234")
        sorumlu_h = _sifre_hashle("4321")
        cursor.execute("INSERT INTO ayarlar (kres_adi, telefon, adres, std_aidat, admin_sifre, sorumlu_sifre) VALUES ('SZ-Kres Akademisi', '0555 123 4567', 'Şanlıurfa Seyrantepe', 3500.0, ?, ?)", (admin_h, sorumlu_h))
    cursor.execute("SELECT COUNT(*) FROM siniflar")
    if cursor.fetchone()[0] == 0:
        cursor.execute("INSERT INTO siniflar (sinif_adi, kapasite, sinif_aidat) VALUES ('Yeşilin Dili', 20, 3500.0), ('Beyazın Dili', 20, 3500.0), ('Gökkuşağı', 15, 4000.0)")

    conn.commit()
    conn.close()

# ----------------- AYARLAR & SINIFLAR -----------------
@app.route('/api/ayarlar', methods=['GET', 'POST'])
@login_gerekli
def yonet_ayarlar():
    conn = get_db_connection()
    if request.method == 'POST':
        data = request.json
        # claude_api_key varsa güncelle
        api_key = data.get('claude_api_key', '')
        if api_key:
            conn.execute('''UPDATE ayarlar SET kres_adi=?, telefon=?, adres=?, std_aidat=?,
                            kdv_oran=?, izin_hakki=?, vade_gun=?,
                            kurum_tel=?, kurum_adres=?, kurum_eposta=?, kurum_web=?,
                            claude_api_key=?
                            WHERE id=1''',
                         (data.get('kres_adi'), data.get('telefon'), data.get('adres'),
                          float(data.get('std_aidat') or 0),
                          float(data.get('kdv_oran') or 20),
                          int(data.get('izin_hakki') or 14),
                          int(data.get('vade_gun') or 30),
                          data.get('kurum_tel'), data.get('kurum_adres'),
                          data.get('kurum_eposta'), data.get('kurum_web'),
                          api_key))
        else:
            conn.execute('''UPDATE ayarlar SET kres_adi=?, telefon=?, adres=?, std_aidat=?,
                            kdv_oran=?, izin_hakki=?, vade_gun=?,
                            kurum_tel=?, kurum_adres=?, kurum_eposta=?, kurum_web=?
                            WHERE id=1''',
                         (data.get('kres_adi'), data.get('telefon'), data.get('adres'),
                          float(data.get('std_aidat') or 0),
                          float(data.get('kdv_oran') or 20),
                          int(data.get('izin_hakki') or 14),
                          int(data.get('vade_gun') or 30),
                          data.get('kurum_tel'), data.get('kurum_adres'),
                          data.get('kurum_eposta'), data.get('kurum_web')))
        conn.commit(); conn.close()
        return jsonify({"status": "success", "message": "Sistem ayarları kaydedildi!"})
    row = conn.execute('SELECT * FROM ayarlar WHERE id=1').fetchone()
    conn.close()
    if row:
        data = dict(row)
        data.pop('admin_sifre', None)
        data.pop('sorumlu_sifre', None)
        # API key'i gizle — sadece var/yok bilgisi ver
        has_key = bool(data.get('claude_api_key'))
        data.pop('claude_api_key', None)
        data['claude_api_key_set'] = has_key
        return jsonify(data)
    return jsonify({})

@app.route('/api/lisans', methods=['GET'])
def get_lisans_bilgi():
    """Lisans durumunu döndürür."""
    try:
        from lisans import lisans_dogrula_pc, _pc_kimlik_uret, _lisans_oku
        pc_id = _pc_kimlik_uret()
        kod   = _lisans_oku()
        gecerli, mesaj, p = lisans_dogrula_pc(kod)
        return jsonify({
            "gecerli":      gecerli,
            "mesaj":        mesaj,
            "pc_id":        pc_id,
            "isletme":      p.get("adi", "") if p else "",
            "tip":          p.get("tip", "") if p else "",
            "son_kullanim": p.get("son", "") if p else "",
            "aktif":        p is not None,
        })
    except ImportError:
        return jsonify({"gecerli": True, "mesaj": "Demo Mod", "pc_id": "", "aktif": False})
    except Exception as e:
        return jsonify({"gecerli": False, "mesaj": str(e), "pc_id": "", "aktif": False})

@app.route('/api/lisans/aktif', methods=['POST'])
def lisans_aktif_et():
    """Kullanıcının yapıştırdığı lisans kodunu doğrular ve kaydeder."""
    try:
        from lisans import _kodu_coz, lisans_dogrula_pc, _lisans_kaydet
        data = request.json
        kod  = (data.get('kod') or '').strip()
        if not kod:
            return jsonify({"gecerli": False, "mesaj": "Lisans kodu boş olamaz."})
        # Kodu çöz
        p = _kodu_coz(kod)
        if p is None:
            return jsonify({"gecerli": False, "mesaj": "Geçersiz lisans kodu. Lütfen kodu doğru kopyaladığınızdan emin olun."})
        # PC kontrolü dahil tam doğrulama
        gecerli, mesaj, payload = lisans_dogrula_pc(kod)
        if not gecerli:
            return jsonify({"gecerli": False, "mesaj": mesaj})
        # Kaydet
        _lisans_kaydet(kod)
        return jsonify({"gecerli": True, "mesaj": mesaj,
                        "isletme": payload.get("adi",""),
                        "tip":     payload.get("tip",""),
                        "son":     payload.get("son","")})
    except ImportError:
        return jsonify({"gecerli": False, "mesaj": "Lisans modülü bulunamadı."})
    except Exception as e:
        return jsonify({"gecerli": False, "mesaj": f"Hata: {str(e)}"})


@app.route('/api/siniflar/ekle', methods=['POST'])
@login_gerekli
def sinif_ekle():
    data = request.json
    conn = get_db_connection()
    existing = conn.execute('SELECT id FROM siniflar WHERE sinif_adi=?', (data.get('sinif_adi'),)).fetchone()
    if existing:
        conn.close()
        return jsonify({"status": "error", "message": "Bu sınıf adı zaten mevcut!"})
    conn.execute('''INSERT INTO siniflar (sinif_adi, kapasite, sinif_aidat, ogretmen, not_alani)
                    VALUES (?, ?, ?, ?, ?)''',
                 (data.get('sinif_adi'), data.get('kapasite', 0),
                  data.get('sinif_aidat') or None,
                  data.get('ogretmen'), data.get('not_alani')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"'{data.get('sinif_adi')}' sınıfı oluşturuldu!"})

@app.route('/api/siniflar/guncelle', methods=['POST'])
@login_gerekli
def sinif_guncelle():
    data = request.json
    conn = get_db_connection()
    conn.execute('''UPDATE siniflar SET sinif_adi=?, kapasite=?, sinif_aidat=?, ogretmen=?, not_alani=?
                    WHERE id=?''',
                 (data.get('sinif_adi'), data.get('kapasite', 0),
                  data.get('sinif_aidat') or None,
                  data.get('ogretmen'), data.get('not_alani'), data.get('id')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Sınıf bilgileri güncellendi!"})

@app.route('/api/siniflar/sil', methods=['POST'])
@login_gerekli
def sinif_sil():
    data = request.json
    conn = get_db_connection()
    row = conn.execute('SELECT sinif_adi FROM siniflar WHERE id=?', (data.get('id'),)).fetchone()
    adi = row['sinif_adi'] if row else '?'
    conn.execute('DELETE FROM siniflar WHERE id=?', (data.get('id'),))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"'{adi}' sınıfı silindi."})

@app.route('/api/ayarlar/sifre-degistir', methods=['POST'])
@login_gerekli
def sifre_degistir():
    if DEMO_MODE:
        return jsonify({"status": "error", "message": "Demo ortamında şifre değişikliği kapalıdır."}), 403
    data = request.json
    rol  = data.get('rol')
    eski = data.get('eski_sifre')
    yeni = data.get('yeni_sifre')
    conn = get_db_connection()
    row = conn.execute('SELECT * FROM ayarlar WHERE id=1').fetchone()
    if not row:
        conn.close()
        return jsonify({"status": "error", "message": "Ayarlar bulunamadı!"})
    # Mevcut şifreyi kontrol et
    mevcut = row['admin_sifre'] if rol == 'admin' else row['sorumlu_sifre']
    if not _sifre_kontrol(eski, mevcut or ''):
        conn.close()
        return jsonify({"status": "error", "message": "Mevcut şifre hatalı!"})

    if rol not in ['admin', 'sorumlu']:
        conn.close()
        return jsonify({"status": "error", "message": "Geçersiz rol!"})

    kolon = 'admin_sifre' if rol == 'admin' else 'sorumlu_sifre'
    conn.execute(f'UPDATE ayarlar SET {kolon}=? WHERE id=1', (_sifre_hashle(yeni),))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Şifre başarıyla güncellendi!"})


@app.route("/api/siniflar", methods=["GET"])
def get_siniflar():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM siniflar ORDER BY id ASC').fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])

# ----------------- ÖĞRENCİ KÜTÜĞÜ -----------------
@app.route('/api/ogrenciler', methods=['GET'])
def get_ogrenciler():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM ogrenciler ORDER BY id DESC').fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])

@app.route('/api/ogrenci/ekle', methods=['POST'])
@login_gerekli
def add_ogrenci():
    data = request.json
    conn = get_db_connection()
    tc = data.get('tc_kimlik')
    if tc and conn.execute("SELECT id FROM ogrenciler WHERE tc_kimlik = ?", (tc,)).fetchone():
        conn.close()
        return jsonify({"status": "error", "message": "HATA: Bu T.C. Kimlik numarası ile kayıtlı bir öğrenci zaten mevcut!"})

    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM ogrenciler")
    ogr_no = f"OGR-2026-{str(cursor.fetchone()[0] + 1).zfill(3)}"
    
    cursor.execute('''INSERT INTO ogrenciler (ogr_no, kayit_tarihi, ad, soyad, tc_kimlik, dogum_tarihi, yas, cinsiyet, sinif, durum, anne_ad, anne_tel, baba_ad, baba_tel, acil_ad, acil_tel, wp_oncelik, adres, kan_grubu, alerji, ilaclar, kronik_hastalik, ozel_notlar, nufus_cuzdani, kayit_sozlesmesi, veli_kimlik, vesikalik, saglik_raporu, iban_bilgisi) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Aktif', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (ogr_no, data.get('kayit_tarihi'), data.get('ad'), data.get('soyad'), tc, data.get('dogum_tarihi'), int(data.get('yas', 0)), data.get('cinsiyet'), data.get('sinif'), data.get('anne_ad'), data.get('anne_tel'), data.get('baba_ad'), data.get('baba_tel'), data.get('acil_ad'), data.get('acil_tel'), data.get('wp_oncelik'), data.get('adres'), data.get('kan_grubu'), data.get('alerji'), data.get('ilaclar'), data.get('kronik_hastalik'), data.get('ozel_notlar'), int(data.get('nufus_cuzdani', 0)), int(data.get('kayit_sozlesmesi', 0)), int(data.get('veli_kimlik', 0)), int(data.get('vesikalik', 0)), int(data.get('saglik_raporu', 0)), data.get('iban_bilgisi')))
    
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"{ogr_no} numaralı öğrenci başarıyla kaydedildi!"})

@app.route('/api/ogrenci/durum', methods=['POST'])
@login_gerekli
def degistir_ogrenci_durum():
    data = request.json
    conn = get_db_connection()
    conn.execute('UPDATE ogrenciler SET durum=? WHERE id=?', (data.get('durum'), data.get('id')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Öğrenci durumu başarıyla güncellendi."})

@app.route('/api/ogrenci/guncelle', methods=['POST'])
@login_gerekli
def guncelle_ogrenci():
    data = request.json
    ogr_id = data.get('id')
    if not ogr_id:
        return jsonify({"status": "error", "message": "Öğrenci ID eksik!"})
    conn = get_db_connection()
    conn.execute('''UPDATE ogrenciler SET
        kayit_tarihi=?, tc_kimlik=?, ad=?, soyad=?, cinsiyet=?, dogum_tarihi=?,
        yas=?, sinif=?, anne_ad=?, anne_tel=?, baba_ad=?, baba_tel=?,
        acil_ad=?, acil_tel=?, wp_oncelik=?, iban_bilgisi=?, adres=?,
        kan_grubu=?, alerji=?, ilaclar=?, kronik_hastalik=?, ozel_notlar=?,
        nufus_cuzdani=?, kayit_sozlesmesi=?, veli_kimlik=?, vesikalik=?, saglik_raporu=?
        WHERE id=?''',
        (data.get('kayit_tarihi'), data.get('tc_kimlik'), data.get('ad'), data.get('soyad'),
         data.get('cinsiyet'), data.get('dogum_tarihi'), data.get('yas'), data.get('sinif'),
         data.get('anne_ad'), data.get('anne_tel'), data.get('baba_ad'), data.get('baba_tel'),
         data.get('acil_ad'), data.get('acil_tel'), data.get('wp_oncelik'), data.get('iban_bilgisi'),
         data.get('adres'), data.get('kan_grubu'), data.get('alerji'), data.get('ilaclar'),
         data.get('kronik_hastalik'), data.get('ozel_notlar'),
         data.get('nufus_cuzdani', 0), data.get('kayit_sozlesmesi', 0),
         data.get('asi_karti', 0), data.get('vesikalik', 0), data.get('saglik_raporu', 0),
         ogr_id))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"{data.get('ad')} {data.get('soyad')} kaydı güncellendi!"})

@app.route('/api/finans/hareket-sil', methods=['POST'])
@login_gerekli
def finans_hareket_sil():
    data = request.json
    hid = data.get('id')
    if not hid:
        return jsonify({"status": "error", "message": "Geçersiz istek."})
    conn = get_db_connection()

    # Silinecek kaydı oku — bağlı tabloları bulmak için
    kayit = conn.execute('SELECT * FROM vba_finans WHERE id=?', (hid,)).fetchone()
    if not kayit:
        conn.close()
        return jsonify({"status": "error", "message": "Kayıt bulunamadı."})

    tarih      = kayit['tarih']
    tutar      = float(kayit['tutar'])
    odeme_turu = kayit['odeme_turu'] or ''
    islem_turu = kayit['islem_turu'] or ''
    aciklama   = kayit['aciklama']   or ''
    silinen    = []

    # ── KASA kaydını sil (Nakit / Nakit İade ödemeleri) ───────────────────────
    if odeme_turu in ('Nakit', 'Nakit İade'):
        # Aynı tarih + yaklaşık aynı tutar + Kasa hareketi
        kasa_rows = conn.execute(
            '''SELECT id FROM m_kasa_hareketler
               WHERE tarih=? AND (ABS(giren - ?) < 0.01 OR ABS(cikan - ?) < 0.01)
               ORDER BY id DESC LIMIT 1''',
            (tarih, tutar, tutar)
        ).fetchall()
        for r in kasa_rows:
            conn.execute('DELETE FROM m_kasa_hareketler WHERE id=?', (r['id'],))
            silinen.append(f"Kasa#{r['id']}")

    # ── BANKA kaydını sil (Havale/EFT, Kredi Kartı, Banka İadesi) ────────────
    elif odeme_turu in ('Havale/EFT', 'Kredi Kartı', 'Banka İadesi'):
        banka_rows = conn.execute(
            '''SELECT id FROM m_banka_hareketler
               WHERE tarih=? AND (ABS(giren - ?) < 0.01 OR ABS(cikan - ?) < 0.01)
               ORDER BY id DESC LIMIT 1''',
            (tarih, tutar, tutar)
        ).fetchall()
        for r in banka_rows:
            conn.execute('DELETE FROM m_banka_hareketler WHERE id=?', (r['id'],))
            silinen.append(f"Banka#{r['id']}")

    # ── PERSONEL CARİ kaydını sil (Maaş Ödemesi içeriyorsa) ──────────────────
    if 'Maaş' in islem_turu or 'Tahakkuk' in islem_turu:
        ogr_id = kayit['ogr_id']
        if ogr_id:
            prs_rows = conn.execute(
                '''SELECT id FROM personel_cari
                   WHERE tarih=? AND ABS(tutar - ?) < 0.01
                   ORDER BY id DESC LIMIT 1''',
                (tarih, tutar)
            ).fetchall()
            for r in prs_rows:
                conn.execute('DELETE FROM personel_cari WHERE id=?', (r['id'],))
                silinen.append(f"PersonelCari#{r['id']}")

    # ── GİDER kaydını sil (aynı tarih + tutar + Cari kaynaklıysa) ─────────────
    gider_rows = conn.execute(
        '''SELECT id FROM m_giderler
           WHERE tarih=? AND ABS(genel_toplam - ?) < 0.01
           ORDER BY id DESC LIMIT 1''',
        (tarih, tutar)
    ).fetchall()
    for r in gider_rows:
        conn.execute('DELETE FROM m_giderler WHERE id=?', (r['id'],))
        silinen.append(f"Gider#{r['id']}")

    # ── Ana finans kaydını sil ─────────────────────────────────────────────────
    conn.execute('DELETE FROM vba_finans WHERE id=?', (hid,))

    # ── Bakiyeleri yeniden hesapla ─────────────────────────────────────────────
    # Kasa bakiyelerini güncelle (sequential)
    try:
        kasa_harekeler = conn.execute(
            'SELECT id, giren, cikan FROM m_kasa_hareketler ORDER BY id ASC'
        ).fetchall()
        bakiye = 0
        for k in kasa_harekeler:
            bakiye += (k['giren'] or 0) - (k['cikan'] or 0)
            conn.execute('UPDATE m_kasa_hareketler SET bakiye=? WHERE id=?', (round(bakiye, 2), k['id']))
    except: pass

    # Banka bakiyelerini güncelle
    try:
        banka_harekeler = conn.execute(
            'SELECT id, giren, cikan FROM m_banka_hareketler ORDER BY id ASC'
        ).fetchall()
        bakiye = 0
        for b in banka_harekeler:
            bakiye += (b['giren'] or 0) - (b['cikan'] or 0)
            conn.execute('UPDATE m_banka_hareketler SET bakiye=? WHERE id=?', (round(bakiye, 2), b['id']))
    except: pass

    conn.commit()
    conn.close()

    mesaj = f"Hareket silindi."
    if silinen:
        mesaj += f" Bağlı kayıtlar da temizlendi: {', '.join(silinen)}"
    return jsonify({"status": "success", "message": mesaj})

@app.route('/api/finans/hareket-guncelle', methods=['POST'])
@login_gerekli
def finans_hareket_guncelle():
    data = request.json
    hid   = data.get('id')
    tutar = float(data.get('tutar', 0))
    if not hid or tutar <= 0:
        return jsonify({"status": "error", "message": "Geçersiz istek."})
    conn = get_db_connection()
    conn.execute('UPDATE vba_finans SET tutar=? WHERE id=?', (tutar, hid))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Hareket tutarı güncellendi!"})

# ─── AYARLAR — Gider Kalemleri ────────────────────────────────────────────────
@app.route('/api/ayarlar/gider-kalemleri', methods=['GET'])
@login_gerekli
def get_gider_kalemleri():
    conn = get_db_connection()
    try:
        conn.execute('CREATE TABLE IF NOT EXISTS gider_kalemleri (id INTEGER PRIMARY KEY AUTOINCREMENT, kalem_adi TEXT UNIQUE, kategori TEXT)')
        # Varsayılan kalemler
        if conn.execute('SELECT COUNT(*) FROM gider_kalemleri').fetchone()[0] == 0:
            for k in ['Personel Gideri','Kira Gideri','Elektrik/Su/Doğalgaz','Telefon/İnternet',
                      'Yakıt/Araç Gideri','Ofis/Kırtasiye','Reklam/Pazarlama','Muhasebe/Danışmanlık',
                      'Banka Masrafı','Vergi/Resim/Harç','Bakım/Onarım','Sigorta','Diğer Gider']:
                conn.execute('INSERT OR IGNORE INTO gider_kalemleri (kalem_adi, kategori) VALUES (?,?)', (k, 'Genel'))
        conn.commit()
        rows = conn.execute('SELECT * FROM gider_kalemleri ORDER BY kalem_adi ASC').fetchall()
    except: rows = []
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/ayarlar/gider-kalem-ekle', methods=['POST'])
@login_gerekli
def gider_kalem_ekle():
    data = request.json
    conn = get_db_connection()
    conn.execute('CREATE TABLE IF NOT EXISTS gider_kalemleri (id INTEGER PRIMARY KEY AUTOINCREMENT, kalem_adi TEXT UNIQUE, kategori TEXT)')
    conn.execute('INSERT OR IGNORE INTO gider_kalemleri (kalem_adi, kategori) VALUES (?,?)', (data.get('kalem_adi'), data.get('kategori')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"'{data.get('kalem_adi')}' gider kalemi eklendi!"})

@app.route('/api/ayarlar/gider-kalem-guncelle', methods=['POST'])
@login_gerekli
def gider_kalem_guncelle():
    data = request.json
    conn = get_db_connection()
    conn.execute('UPDATE gider_kalemleri SET kalem_adi=?, kategori=? WHERE id=?', (data.get('kalem_adi'), data.get('kategori'), data.get('id')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Gider kalemi güncellendi!"})

@app.route('/api/ayarlar/gider-kalem-sil', methods=['POST'])
@login_gerekli
def gider_kalem_sil():
    data = request.json
    conn = get_db_connection()
    conn.execute('DELETE FROM gider_kalemleri WHERE id=?', (data.get('id'),))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Gider kalemi silindi."})

# ─── AYARLAR — Personel Görevleri ─────────────────────────────────────────────
@app.route('/api/ayarlar/gorevler', methods=['GET'])
@login_gerekli
def get_gorevler():
    conn = get_db_connection()
    try:
        conn.execute('CREATE TABLE IF NOT EXISTS personel_gorevler (id INTEGER PRIMARY KEY AUTOINCREMENT, gorev_adi TEXT UNIQUE, aciklama TEXT)')
        if conn.execute('SELECT COUNT(*) FROM personel_gorevler').fetchone()[0] == 0:
            for g in ['Öğretmen','Yardımcı Anne','Mutfak Personeli','Servis Şoförü','Güvenlik','Temizlik','İdari Personel']:
                conn.execute('INSERT OR IGNORE INTO personel_gorevler (gorev_adi) VALUES (?)', (g,))
        conn.commit()
        rows = conn.execute('SELECT * FROM personel_gorevler ORDER BY gorev_adi ASC').fetchall()
    except: rows = []
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/ayarlar/gorev-ekle', methods=['POST'])
@login_gerekli
def gorev_ekle():
    data = request.json
    conn = get_db_connection()
    conn.execute('CREATE TABLE IF NOT EXISTS personel_gorevler (id INTEGER PRIMARY KEY AUTOINCREMENT, gorev_adi TEXT UNIQUE, aciklama TEXT)')
    conn.execute('INSERT OR IGNORE INTO personel_gorevler (gorev_adi, aciklama) VALUES (?,?)', (data.get('gorev_adi'), data.get('aciklama')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"'{data.get('gorev_adi')}' görevi eklendi!"})

@app.route('/api/ayarlar/gorev-guncelle', methods=['POST'])
@login_gerekli
def gorev_guncelle():
    data = request.json
    conn = get_db_connection()
    conn.execute('UPDATE personel_gorevler SET gorev_adi=?, aciklama=? WHERE id=?', (data.get('gorev_adi'), data.get('aciklama'), data.get('id')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Görev güncellendi!"})

@app.route('/api/ayarlar/gorev-sil', methods=['POST'])
def gorev_sil():
    data = request.json
    conn = get_db_connection()
    conn.execute('DELETE FROM personel_gorevler WHERE id=?', (data.get('id'),))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Görev silindi."})


@app.route('/api/ayarlar/yetki-kaydet', methods=['POST'])
@login_gerekli
def yetki_kaydet():
    data = request.json
    conn = get_db_connection()
    yetkiler = data.get('sorumlu_yetkiler', '')
    try:
        conn.execute('ALTER TABLE ayarlar ADD COLUMN sorumlu_yetkiler TEXT')
    except: pass
    conn.execute('UPDATE ayarlar SET sorumlu_yetkiler=? WHERE id=1', (yetkiler,))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Yetki tanımları kaydedildi."})



# ----------------- YOKLAMA VE GELİŞİM -----------------
@app.route('/api/yoklama/liste', methods=['GET'])
def get_yoklama_liste():
    conn = get_db_connection()
    rows = conn.execute('SELECT y.*, o.ogr_no, o.ad, o.soyad, o.sinif FROM yoklama y JOIN ogrenciler o ON y.ogr_id = o.id ORDER BY y.id DESC').fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])

@app.route('/api/yoklama/kaydet', methods=['POST'])
def save_yoklama():
    data = request.json
    conn = get_db_connection()
    conn.execute('INSERT INTO yoklama (ogr_id, tarih, saat, durum, teslim_alan) VALUES (?, ?, ?, ?, ?)', (data.get('ogr_id'), data.get('tarih'), data.get('saat'), data.get('durum'), data.get('teslim_alan')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Yoklama kaydı veritabanına işlendi."})

@app.route('/api/gelisim/kaydet', methods=['POST'])
def save_gelisim():
    data = request.json
    conn = get_db_connection()
    ogr_id  = data.get('ogr_id')
    tarih   = data.get('tarih', datetime.now().strftime('%Y-%m-%d'))

    # Boy/Kilo kaydı
    if data.get('boy'):
        # Önceki ölçümü bul
        prev = conn.execute(
            'SELECT boy, kilo FROM saglik_gelisim WHERE ogr_id=? AND boy IS NOT NULL ORDER BY id DESC LIMIT 1', (ogr_id,)
        ).fetchone()
        onceki_boy  = prev['boy']  if prev else None
        onceki_kilo = prev['kilo'] if prev else None
        conn.execute(
            '''INSERT INTO saglik_gelisim (ogr_id, tarih, boy, kilo, not_durum)
               VALUES (?, ?, ?, ?, ?)''',
            (ogr_id, tarih, float(data['boy']), float(data.get('kilo', 0)), data.get('not_durum'))
        )
        conn.commit(); conn.close()
        return jsonify({"status": "success", "message": "✅ Boy/Kilo ölçümü kaydedildi!"})

    # İlaç talimatı / verildi kaydı
    if data.get('ilac_adi'):
        conn.execute(
            '''INSERT INTO saglik_gelisim
               (ogr_id, tarih, ilac_adi, ilac_doz, ilac_saat, veli_talimati, verildi_mi, verildi_saati, not_durum)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            (ogr_id, tarih, data.get('ilac_adi'), data.get('ilac_doz'), data.get('ilac_saat'),
             data.get('veli_talimati'), data.get('verildi_mi', 'Bekliyor'),
             data.get('verildi_saati'), data.get('not_durum'))
        )
        conn.commit(); conn.close()
        durum = data.get('verildi_mi', 'Bekliyor')
        mesaj = "✅ İlaç talimatı kaydedildi!" if durum == 'Bekliyor' else "✅ İlaç verildi olarak işaretlendi!"
        return jsonify({"status": "success", "message": mesaj})

    # Yemek & Uyku kaydı
    conn.execute(
        '''INSERT INTO saglik_gelisim
           (ogr_id, tarih, sabah_yemek, ogle_yemek, ikindi_yemek, uyku_durumu, uyku_dakika, gun_notu)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (ogr_id, tarih, data.get('sabah_yemek'), data.get('ogle_yemek'),
         data.get('ikindi_yemek'), data.get('uyku_durumu'),
         int(data.get('uyku_dakika') or 0), data.get('gun_notu'))
    )
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "✅ Günlük yemek & uyku kaydı işlendi!"})

# ----------------- PERSONEL VE MAAŞ (Kıstelyevm ve Mükerrer Korumalı) -----------------
@app.route('/api/personel', methods=['GET'])
def get_personel():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM personel ORDER BY id DESC').fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/personel/izin/<int:id>', methods=['GET'])
def get_personel_izin(id):
    """İzin bakiyesi — izin tablosu olmadığında 0 döner."""
    return jsonify({"personel_id": id, "kullanilan": 0, "hakki": 14})

@app.route('/api/personel/guncelle', methods=['POST'])
@login_gerekli
def update_personel():
    data = request.json
    conn = get_db_connection()
    conn.execute('''UPDATE personel SET ad=?, soyad=?, tc_kimlik=?, dogum_tarihi=?, telefon=?,
                    e_posta=?, adres=?, acil_ad=?, acil_tel=?, is_grid=?, gorev=?, sinif=?,
                    calisma_sekli=?, net_maas=?, banka=?, iban=? WHERE id=?''',
                 (data.get('ad'), data.get('soyad'), data.get('tc_kimlik'), data.get('dogum_tarihi'),
                  data.get('telefon'), data.get('e_posta'), data.get('adres'), data.get('acil_ad'),
                  data.get('acil_tel'), data.get('is_grid'), data.get('gorev'), data.get('sinif'),
                  data.get('calisma_sekli'), float(data.get('net_maas', 0)), data.get('banka'),
                  data.get('iban'), data.get('id')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Personel özlük dosyası başarıyla güncellendi!"})

@app.route('/api/personel/durum', methods=['POST'])
def durum_personel():
    data = request.json
    conn = get_db_connection()
    conn.execute('UPDATE personel SET durum=? WHERE id=?', (data.get('durum'), data.get('id')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Personel kütük durumu değiştirildi."})

@app.route('/api/personel/cari/<int:id>', methods=['GET'])
def get_personel_cari(id):
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM personel_cari WHERE personel_id=? ORDER BY id DESC', (id,)).fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])

@app.route('/api/personel/ekle', methods=['POST'])
@login_gerekli
def add_personel():
    data = request.json
    conn = get_db_connection()
    tc = data.get('tc_kimlik')
    if tc and conn.execute("SELECT id FROM personel WHERE tc_kimlik = ?", (tc,)).fetchone():
        conn.close()
        return jsonify({"status": "error", "message": "HATA: Bu T.C. Kimlik numarası ile kayıtlı bir personel zaten mevcut!"})

    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM personel")
    per_no = f"PER-2026-{str(cursor.fetchone()[0] + 1).zfill(3)}"
    cursor.execute('''INSERT INTO personel (personel_no, ad, soyad, tc_kimlik, dogum_tarihi, telefon, e_posta, adres, acil_ad, acil_tel, is_grid, gorev, sinif, calisma_sekli, net_maas, banka, iban, durum)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Aktif')''',
                   (per_no, data.get('ad'), data.get('soyad'), tc, data.get('dogum_tarihi'),
                    data.get('telefon'), data.get('e_posta'), data.get('adres'), data.get('acil_ad'),
                    data.get('acil_tel'), data.get('is_grid'), data.get('gorev'),
                    data.get('sinif', 'Sınıf Yok'), data.get('calisma_sekli', 'Tam Zamanlı'),
                    float(data.get('net_maas', 0)), data.get('banka'), data.get('iban')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"{per_no} sicil numarasıyla personel kadroya alındı."})

@app.route('/api/personel/toplu-maas', methods=['POST'])
@login_gerekli
def toplu_maas_tahakkuk():
    data = request.json
    secili_ay_yil = data.get('donem') # YYYY-MM
    if not secili_ay_yil or '-' not in secili_ay_yil:
        return jsonify({"status": "error", "message": "Gecersiz donem formati! (YYYY-MM)"})
    yil, ay = map(int, secili_ay_yil.split('-'))
    son_gun = monthrange(yil, ay)[1]
    
    conn = get_db_connection()
    
    # MUKERRER KORUMASI: Bu donem icin zaten tahakkuk yapilmis mi?
    mevcut = conn.execute(
        "SELECT COUNT(*) FROM personel_cari WHERE islem_turu='Maa\u015f Tahakkuku' AND aciklama LIKE ?",
        (f"{secili_ay_yil}%",)
    ).fetchone()[0]
    if mevcut > 0:
        conn.close()
        return jsonify({"status": "error", "message": f"{secili_ay_yil} donemi icin zaten {mevcut} tahakkuk kaydi mevcut! Tekrar basilamaz."})
    
    personeller = conn.execute("SELECT id, net_maas, is_grid FROM personel WHERE durum='Aktif'").fetchall()
    bugun = datetime.now().strftime('%Y-%m-%d')
    
    hesaplanan_sayi = 0
    for per in personeller:
        is_grid = per['is_grid']
        maas = per['net_maas']
        if is_grid and is_grid.startswith(secili_ay_yil):
            baslama_gunu = int(is_grid.split('-')[2])
            calisilan_gun = son_gun - baslama_gunu + 1
            hakedis = round((maas / son_gun) * calisilan_gun, 2)
            aciklama = f"{secili_ay_yil} Maaşı (Kıstelyevm: {calisilan_gun} Gün)"
        else:
            hakedis = maas
            aciklama = f"{secili_ay_yil} Tam Maaş Tahakkuku"

        conn.execute('INSERT INTO personel_cari (personel_id, tarih, islem_turu, tutar, aciklama) VALUES (?, ?, ?, ?, ?)',
                     (per['id'], bugun, 'Maaş Tahakkuku', hakedis, aciklama))
        # ── GİDER ENTEGRASYONU ────────────────────────────────────────────
        try:
            prs_row = conn.execute('SELECT ad, soyad FROM personel WHERE id=?', (per['id'],)).fetchone()
            prs_adi = (prs_row['ad'] + ' ' + prs_row['soyad']) if prs_row else 'Personel'
            conn.execute('''INSERT INTO m_giderler
                            (tarih, gider_turu, tedarikci, matrah, genel_toplam, aciklama)
                            VALUES (?, 'Personel Gideri', ?, ?, ?, ?)''',
                         (bugun, prs_adi, hakedis, hakedis, aciklama))
        except Exception:
            pass  # Gider yazılamazsa tahakkuk yine de tamamlanır
        hesaplanan_sayi += 1

    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"{hesaplanan_sayi} personelin {secili_ay_yil} dönemi maaş tahakkukları kıstelyevm hesaplamasıyla basıldı!"})


# ─── RAPORLAR ─────────────────────────────────────────────────────────────────
@app.route('/api/raporlar/<tur>', methods=['GET'])
def get_rapor(tur):
    bas = request.args.get('bas', '2000-01-01')
    bit = request.args.get('bit', '2099-12-31')
    tip = request.args.get('tip', '')
    id_ = request.args.get('id', '')
    conn = get_db_connection()

    # ── ÖĞRENCİ (finans hareketi — borç + tahsilat) ───────────────────────────
    if tip == 'ogrenci' or (tur == 'cari' and tip == 'ogrenci'):
        q = """SELECT f.tarih,
                      o.ad||' '||o.soyad as cari_adi,
                      f.islem_turu,
                      CASE WHEN f.islem_turu='Borçlandırma' THEN f.tutar ELSE 0 END as borc,
                      CASE WHEN f.islem_turu='Tahsilat'     THEN f.tutar ELSE 0 END as alacak,
                      f.donem as aciklama,
                      CASE WHEN f.islem_turu='Tahsilat' THEN 'Tahsil Edildi'
                           ELSE 'Bekliyor' END as durum,
                      f.odeme_turu
               FROM vba_finans f
               LEFT JOIN ogrenciler o ON f.ogr_id = o.id
               WHERE f.tarih BETWEEN ? AND ?"""
        params = [bas, bit]
        if id_:
            q += " AND f.ogr_id=?"
            params.append(id_)
        q += " ORDER BY f.tarih ASC"
        rows = conn.execute(q, params).fetchall()
        conn.close()
        return jsonify([dict(r) for r in rows])

    # ── PERSONEL (tahakkuk + ödeme hareketi) ──────────────────────────────────
    if tip == 'personel' or (tur == 'cari' and tip == 'personel'):
        q = """SELECT pc.tarih,
                      p.ad||' '||p.soyad as cari_adi,
                      pc.islem_turu,
                      CASE WHEN pc.islem_turu LIKE '%Tahakkuk%' AND pc.islem_turu NOT LIKE '%Ödendi%'
                           THEN pc.tutar ELSE 0 END as borc,
                      CASE WHEN pc.islem_turu LIKE '%Ödeme%'
                           THEN pc.tutar ELSE 0 END as alacak,
                      pc.aciklama,
                      CASE WHEN pc.islem_turu LIKE '%Ödendi%' THEN 'Ödendi'
                           WHEN pc.islem_turu LIKE '%Ödeme%'  THEN 'Ödendi'
                           ELSE 'Bekliyor' END as durum
               FROM personel_cari pc
               LEFT JOIN personel p ON pc.personel_id = p.id
               WHERE pc.tarih BETWEEN ? AND ?"""
        params = [bas, bit]
        if id_:
            q += " AND pc.personel_id=?"
            params.append(id_)
        q += " ORDER BY pc.tarih ASC"
        rows = conn.execute(q, params).fetchall()
        conn.close()
        return jsonify([dict(r) for r in rows])

    # ── TEDARİKÇİ / CARİ HESAP ────────────────────────────────────────────────
    if tur == 'cari' or tip == 'tedarikci':
        q = """SELECT h.tarih, c.unvan as cari_adi, h.islem_turu,
                      h.borc, h.alacak, h.aciklama,
                      h.vade_tarihi, h.durum
               FROM m_cari_hareketler h
               LEFT JOIN m_cari_kartlar c ON h.cari_id = c.id
               WHERE h.tarih BETWEEN ? AND ?"""
        params = [bas, bit]
        if id_:
            q += " AND h.cari_id=?"
            params.append(id_)
        q += " ORDER BY h.tarih ASC"
        rows = conn.execute(q, params).fetchall()
        conn.close()
        return jsonify([dict(r) for r in rows])

    # ── AİDAT / TAHSİLAT ──────────────────────────────────────────────────────
    elif tur == 'finans':
        q = """SELECT f.tarih, o.ad||' '||o.soyad as ogr_adi,
                      f.islem_turu, f.tutar, f.donem, f.odeme_turu, f.aciklama
               FROM vba_finans f
               LEFT JOIN ogrenciler o ON f.ogr_id = o.id
               WHERE f.tarih BETWEEN ? AND ?"""
        params = [bas, bit]
        if id_:
            q += " AND f.ogr_id=?"
            params.append(id_)
        q += " ORDER BY f.tarih ASC"
        rows = conn.execute(q, params).fetchall()

    # ── GİDER ─────────────────────────────────────────────────────────────────
    elif tur == 'gider':
        q = "SELECT * FROM m_giderler WHERE tarih BETWEEN ? AND ? ORDER BY tarih ASC"
        rows = conn.execute(q, [bas, bit]).fetchall()

    # ── KASA ──────────────────────────────────────────────────────────────────
    elif tur == 'kasa':
        q = "SELECT * FROM m_kasa_hareketler WHERE tarih BETWEEN ? AND ? ORDER BY id ASC"
        rows = conn.execute(q, [bas, bit]).fetchall()

    # ── BANKA ─────────────────────────────────────────────────────────────────
    elif tur == 'banka':
        q = "SELECT * FROM m_banka_hareketler WHERE tarih BETWEEN ? AND ?"
        params = [bas, bit]
        if id_:
            q += " AND banka_adi=?"
            params.append(id_)
        q += " ORDER BY id ASC"
        rows = conn.execute(q, params).fetchall()

    else:
        conn.close()
        return jsonify([])

    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/finans/dashboard', methods=['GET'])
def finans_dashboard():
    conn = get_db_connection()
    ay_baslangic = datetime.now().strftime('%Y-%m') + '-01'
    tahsilat = conn.execute(
        "SELECT COALESCE(SUM(tutar),0) FROM vba_finans WHERE islem_turu='Tahsilat' AND tarih >= ?", (ay_baslangic,)
    ).fetchone()[0]
    gider = conn.execute(
        "SELECT COALESCE(SUM(genel_toplam),0) FROM m_giderler WHERE strftime('%Y-%m', tarih) = strftime('%Y-%m', 'now')"
    ).fetchone()[0]
    conn.close()
    return jsonify({"tahsilat": tahsilat, "gider": gider})

@app.route('/api/dashboard', methods=['GET'])
def ana_dashboard():
    """Ana dashboard için tüm özet verileri döndürür."""
    try:
        conn = get_db_connection()
        bugun = datetime.now().strftime('%Y-%m-%d')
        ay    = datetime.now().strftime('%Y-%m')

        toplam_ogr  = conn.execute("SELECT COUNT(*) FROM ogrenciler WHERE durum='Aktif'").fetchone()[0]
        pasif_ogr   = conn.execute("SELECT COUNT(*) FROM ogrenciler WHERE durum='Pasif'").fetchone()[0]

        siniflar   = conn.execute("SELECT sinif_adi, kapasite FROM siniflar").fetchall()
        toplam_kap = sum(s['kapasite'] or 0 for s in siniflar)
        doluluk_pct = round((toplam_ogr / toplam_kap * 100) if toplam_kap > 0 else 0, 1)

        bugun_geldi = conn.execute(
            "SELECT COUNT(DISTINCT ogr_id) FROM yoklama WHERE tarih=? AND durum='Geldi (Giriş Yaptı)'", (bugun,)
        ).fetchone()[0]
        bugun_devamsiz = conn.execute(
            "SELECT COUNT(DISTINCT ogr_id) FROM yoklama WHERE tarih=? AND durum='Devamsız (Gelmedi)'", (bugun,)
        ).fetchone()[0]

        ay_tahsilat = conn.execute(
            "SELECT COALESCE(SUM(tutar),0) FROM vba_finans WHERE islem_turu='Tahsilat' AND strftime('%Y-%m',tarih)=?", (ay,)
        ).fetchone()[0]
        ay_gider = conn.execute(
            "SELECT COALESCE(SUM(genel_toplam),0) FROM m_giderler WHERE strftime('%Y-%m',tarih)=?", (ay,)
        ).fetchone()[0]

        try:
            borclu_say = conn.execute(
                """SELECT COUNT(DISTINCT ogr_id) FROM vba_finans 
                   WHERE islem_turu='Borçlandırma' 
                   AND ogr_id NOT IN (
                       SELECT ogr_id FROM vba_finans 
                       WHERE islem_turu='Tahsilat' 
                       AND strftime('%Y-%m',tarih)=strftime('%Y-%m','now')
                   )"""
            ).fetchone()[0]
        except Exception:
            borclu_say = 0

        toplam_personel = conn.execute(
            "SELECT COUNT(*) FROM personel WHERE durum='Aktif'"
        ).fetchone()[0]

        # Son 6 ay grafik verisi
        aylik_data = []
        bugun_date = datetime.now()
        for i in range(5, -1, -1):
            ay_offset = bugun_date.month - i
            yil = bugun_date.year
            while ay_offset <= 0:
                ay_offset += 12
                yil -= 1
            ay_str   = f"{yil}-{ay_offset:02d}"
            ay_label = f"{ay_offset:02d}/{yil}"
            t = conn.execute(
                "SELECT COALESCE(SUM(tutar),0) FROM vba_finans WHERE islem_turu='Tahsilat' AND strftime('%Y-%m',tarih)=?",
                (ay_str,)
            ).fetchone()[0]
            g = conn.execute(
                "SELECT COALESCE(SUM(genel_toplam),0) FROM m_giderler WHERE strftime('%Y-%m',tarih)=?",
                (ay_str,)
            ).fetchone()[0]
            aylik_data.append({"ay": ay_label, "tahsilat": round(float(t), 2), "gider": round(float(g), 2)})

        try:
            vade_uyari = conn.execute(
                """SELECT COUNT(*) FROM m_cari_hareketler 
                   WHERE vade_tarihi IS NOT NULL AND vade_tarihi != ''
                   AND vade_tarihi <= date('now','+30 days') 
                   AND vade_tarihi >= date('now')
                   AND islem_turu='Fatura (Borç)'"""
            ).fetchone()[0]
        except Exception:
            vade_uyari = 0

        bugun_ay_gun  = datetime.now().strftime('-%m-%d')
        dogum_gunleri = conn.execute(
            "SELECT ad, soyad FROM ogrenciler WHERE dogum_tarihi LIKE ? AND durum='Aktif'",
            (f'%{bugun_ay_gun}',)
        ).fetchall()

        conn.close()
        return jsonify({
            "ogrenci":     {"aktif": toplam_ogr, "pasif": pasif_ogr,
                            "doluluk_pct": doluluk_pct, "toplam_kapasite": toplam_kap},
            "yoklama":     {"bugun_geldi": bugun_geldi, "bugun_devamsiz": bugun_devamsiz},
            "finans":      {"ay_tahsilat": round(float(ay_tahsilat), 2),
                            "ay_gider":   round(float(ay_gider), 2),
                            "ay_kar":     round(float(ay_tahsilat) - float(ay_gider), 2),
                            "borclu_say": borclu_say},
            "personel":    {"aktif": toplam_personel},
            "aylik_grafik": aylik_data,
            "vade_uyari":  vade_uyari,
            "dogum_gunleri": [{"ad": d["ad"], "soyad": d["soyad"]} for d in dogum_gunleri]
        })
    except Exception as e:
        import traceback
        return jsonify({"error": str(e), "traceback": traceback.format_exc()}), 500

@app.route('/api/finans/borclu-liste', methods=['GET'])
def get_borclu_liste():
    conn = get_db_connection()
    # Borçlandırma - Tahsilat farkı > 0 olan öğrenciler dönem bazlı
    rows = conn.execute('''
        SELECT f.ogr_id, o.ad || " " || o.soyad as ogr_adi, f.donem,
               SUM(CASE WHEN f.islem_turu="Borçlandırma" THEN f.tutar ELSE -f.tutar END) as tutar,
               MIN(f.tarih) as ilk_tarih
        FROM vba_finans f
        JOIN ogrenciler o ON f.ogr_id = o.id
        WHERE f.donem IS NOT NULL AND f.donem != ""
        GROUP BY f.ogr_id, f.donem
        HAVING tutar > 0
        ORDER BY ilk_tarih ASC
    ''').fetchall()
    bugun = datetime.now().date()
    result = []
    for r in rows:
        d = dict(r)
        try:
            ilk = date.fromisoformat(d['ilk_tarih']) if d['ilk_tarih'] else bugun
            d['gecikme_gun'] = (bugun - ilk).days
        except:
            d['gecikme_gun'] = 0
        result.append(d)
    conn.close()
    return jsonify(result)

@app.route('/api/finans/aidat-tanimla', methods=['POST'])
def aidat_tanimla():
    data = request.json
    conn = get_db_connection()
    ogr_id = data.get('ogr_id')
    tutar  = float(data.get('tutar', 0))
    tarih  = datetime.now().strftime('%Y-%m-%d')
    # Mevcut kaydı güncelle yoksa ekle
    existing = conn.execute('SELECT id FROM aidat_tanimlama WHERE ogr_id=?', (ogr_id,)).fetchone()
    if existing:
        conn.execute('UPDATE aidat_tanimlama SET tutar=?, tarih=?, aciklama=? WHERE ogr_id=?',
                     (tutar, tarih, data.get('aciklama'), ogr_id))
    else:
        # Öğrenci adını al
        ogr = conn.execute('SELECT ad, soyad FROM ogrenciler WHERE id=?', (ogr_id,)).fetchone()
        ogr_adi = (ogr['ad'] + ' ' + ogr['soyad']) if ogr else ''
        conn.execute('INSERT INTO aidat_tanimlama (ogr_id, ogr_adi, tutar, tarih, aciklama) VALUES (?,?,?,?,?)',
                     (ogr_id, ogr_adi, tutar, tarih, data.get('aciklama')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Aidat tanımı kaydedildi!"})

@app.route('/api/finans/aidat-tanim/<int:ogr_id>', methods=['GET'])
def get_aidat_tanim(ogr_id):
    conn = get_db_connection()
    row = conn.execute('SELECT * FROM aidat_tanimlama WHERE ogr_id=?', (ogr_id,)).fetchone()
    conn.close()
    return jsonify(dict(row) if row else {})

@app.route('/api/finans/aidat-tanim-liste', methods=['GET'])
def get_aidat_tanim_liste():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM aidat_tanimlama ORDER BY ogr_adi ASC').fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/finans/etkinlik-kaydet', methods=['POST'])
def etkinlik_kaydet():
    data = request.json
    conn = get_db_connection()
    ogr_id = data.get('ogr_id')
    toplam = float(data.get('toplam_tutar', 0))
    taksit_say = int(data.get('taksit_sayisi', 1))
    taksit_tutar = round(toplam / taksit_say, 2) if taksit_say > 0 else toplam
    tarih = data.get('tarih', datetime.now().strftime('%Y-%m-%d'))
    etkinlik_adi = data.get('etkinlik_adi', '')
    sayac = 0

    def kaydet_ve_borc(oid, oad):
        conn.execute('''INSERT INTO vba_etkinlik (tarih, ogr_id, ogr_adi, etkinlik_adi, toplam_tutar, taksit_sayisi, taksit_tutari, odeme_sayisi, kalan_tutar, vade_tarihi)
                       VALUES (?,?,?,?,?,?,?,0,?,?)''',
                     (tarih, oid, oad, etkinlik_adi, toplam, taksit_say, taksit_tutar, toplam, data.get('vade_tarihi', tarih)))
        # ── Öğrenci hesap hareketine borç at ──────────────────────────────
        conn.execute('''INSERT INTO vba_finans (ogr_id, islem_turu, odeme_turu, tarih, tutar, donem, aciklama, makbuz_no)
                        VALUES (?, 'Borçlandırma', 'Etkinlik', ?, ?, ?, ?, '')''',
                     (oid, tarih, toplam, etkinlik_adi, f'Etkinlik Tahakkuku: {etkinlik_adi}'))

    if ogr_id and int(ogr_id) > 0:
        ogr = conn.execute('SELECT ad, soyad FROM ogrenciler WHERE id=?', (ogr_id,)).fetchone()
        ogr_adi = (ogr['ad'] + ' ' + ogr['soyad']) if ogr else ''
        kaydet_ve_borc(ogr_id, ogr_adi)
        sayac = 1
    else:
        ogrenciler = conn.execute("SELECT id, ad, soyad FROM ogrenciler WHERE durum='Aktif'").fetchall()
        for o in ogrenciler:
            kaydet_ve_borc(o['id'], o['ad'] + ' ' + o['soyad'])
            sayac += 1

    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"{sayac} öğrenci için etkinlik kaydedildi ve hesap hareketlerine borç atıldı!"})

@app.route('/api/finans/etkinlikler/<int:ogr_id>', methods=['GET'])
def get_etkinlikler_ogr(ogr_id):
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM vba_etkinlik WHERE ogr_id=? AND kalan_tutar > 0 ORDER BY id DESC', (ogr_id,)).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/finans/etkinlikler-liste', methods=['GET'])
def get_etkinlikler_liste():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM vba_etkinlik ORDER BY id DESC LIMIT 100').fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/finans/etkinlik-odeme', methods=['POST'])
def etkinlik_odeme():
    data = request.json
    conn = get_db_connection()
    etkinlik_id = data.get('etkinlik_id')
    odeme = float(data.get('odeme', 0))
    if etkinlik_id:
        conn.execute('UPDATE vba_etkinlik SET kalan_tutar = MAX(0, kalan_tutar - ?) WHERE id=?', (odeme, etkinlik_id))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Etkinlik ödemesi güncellendi."})

# ─── İLETİŞİM VE DUYURU ───────────────────────────────────────────────────────
@app.route('/api/iletisim/sablonlar', methods=['GET'])
def get_sablonlar():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM duyuru_sablonlar ORDER BY konu ASC').fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/iletisim/sablon/<konu>', methods=['GET'])
def get_sablon(konu):
    conn = get_db_connection()
    row = conn.execute('SELECT * FROM duyuru_sablonlar WHERE konu=?', (konu,)).fetchone()
    conn.close()
    return jsonify(dict(row) if row else {})

@app.route('/api/iletisim/sablon-kaydet', methods=['POST'])
def sablon_kaydet():
    data = request.json
    conn = get_db_connection()
    existing = conn.execute('SELECT id FROM duyuru_sablonlar WHERE konu=?', (data.get('konu'),)).fetchone()
    if existing:
        conn.execute('UPDATE duyuru_sablonlar SET mesaj=? WHERE konu=?', (data.get('mesaj'), data.get('konu')))
    else:
        conn.execute('INSERT INTO duyuru_sablonlar (konu, mesaj) VALUES (?,?)', (data.get('konu'), data.get('mesaj')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Şablon kaydedildi!"})

@app.route('/api/iletisim/duyuru-kaydet', methods=['POST'])
def duyuru_kaydet():
    data = request.json
    conn = get_db_connection()
    tarih = datetime.now().strftime('%Y-%m-%d')
    conn.execute('INSERT INTO duyuru_arsiv (tarih, hedef, konu, mesaj, sayac, durum) VALUES (?,?,?,?,?,?)',
                 (tarih, data.get('hedef'), data.get('konu'), data.get('mesaj'), data.get('sayac', 0), 'Gönderildi'))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Duyuru arşivlendi."})

@app.route('/api/iletisim/duyuru-arsiv', methods=['GET'])
def get_duyuru_arsiv():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM duyuru_arsiv ORDER BY id DESC LIMIT 50').fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/iletisim/notlar-son', methods=['GET'])
def get_notlar_son():
    conn = get_db_connection()
    rows = conn.execute(
        '''SELECT v.*, o.ad || " " || o.soyad as ogr_adi FROM veli_notlari v
           LEFT JOIN ogrenciler o ON v.ogr_id = o.id
           ORDER BY v.id DESC LIMIT 50'''
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/finans/islem-ekle", methods=["POST"])
def finans_islem_ekle():
    data = request.json
    conn = get_db_connection()
    turu = data.get('islem_turu')
    makbuz_no = f"MKB-{datetime.now().strftime('%y%m%d%H%M%S')}" if turu == 'Tahsilat' else ''
    conn.execute('INSERT INTO vba_finans (ogr_id, islem_turu, odeme_turu, tarih, tutar, donem, aciklama, makbuz_no) VALUES (?, ?, ?, ?, ?, ?, ?, ?)', (data.get('ogr_id'), turu, data.get('odeme_turu', '-'), data.get('tarih'), float(data.get('tutar', 0)), data.get('donem'), data.get('aciklama'), makbuz_no))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": f"Mali hareket kaydedildi!", "makbuz_no": makbuz_no})

@app.route('/api/finans/ogrenci-ekstre/<int:id>', methods=['GET'])
def get_ogrenci_ekstre(id):
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM vba_finans WHERE ogr_id=? ORDER BY id DESC', (id,)).fetchall()
    bakiye = conn.execute("SELECT COALESCE(SUM(CASE WHEN islem_turu='Borçlandırma' THEN tutar ELSE -tutar END), 0) as bakiye FROM vba_finans WHERE ogr_id=?", (id,)).fetchone()['bakiye']
    conn.close()
    return jsonify({"hareketler": [dict(r) for r in rows], "bakiye": bakiye})

# ----------------- GENEL MUHASEBE MERKEZİ -----------------
@app.route('/api/muhasebe/cari-hareketler', methods=['GET'])
def get_cari_hareketler():
    cari_id = request.args.get('cari_id')
    conn = get_db_connection()
    if cari_id and int(cari_id) > 0:
        rows = conn.execute(
            '''SELECT h.*, c.unvan as cari_adi FROM m_cari_hareketler h
               LEFT JOIN m_cari_kartlar c ON h.cari_id = c.id
               WHERE h.cari_id=? ORDER BY h.id DESC LIMIT 100''', (cari_id,)
        ).fetchall()
    else:
        rows = conn.execute(
            '''SELECT h.*, c.unvan as cari_adi FROM m_cari_hareketler h
               LEFT JOIN m_cari_kartlar c ON h.cari_id = c.id
               ORDER BY h.id DESC LIMIT 100'''
        ).fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict(r)
        d['durum'] = d.get('durum') or ('Ödendi' if (d.get('alacak') or 0) >= (d.get('borc') or 0) else 'Ödenmedi')
        result.append(d)
    return jsonify(result)

@app.route('/api/muhasebe/vade-uyari', methods=['GET'])
def get_vade_uyari():
    conn = get_db_connection()
    rows = conn.execute(
        '''SELECT h.*, c.unvan as cari_adi FROM m_cari_hareketler h
           LEFT JOIN m_cari_kartlar c ON h.cari_id = c.id
           WHERE h.vade_tarihi IS NOT NULL AND h.vade_tarihi != ""
           AND (h.durum IS NULL OR h.durum NOT IN ("Ödendi"))
           ORDER BY h.vade_tarihi ASC'''
    ).fetchall()
    conn.close()
    bugun = datetime.now().date()
    result = []
    for r in rows:
        d = dict(r)
        try:
            vade = date.fromisoformat(d['vade_tarihi'][:10])
            d['kalan_gun'] = (vade - bugun).days
            d['kalan_tutar'] = (d.get('borc') or 0) - (d.get('alacak') or 0)
            if d['kalan_gun'] <= 30:
                result.append(d)
        except:
            pass
    return jsonify(result)

@app.route('/api/muhasebe/kasa-bakiye', methods=['GET'])
def get_kasa_bakiye():
    conn = get_db_connection()
    row = conn.execute('SELECT giren, cikan FROM m_kasa_hareketler ORDER BY id DESC LIMIT 1').fetchone()
    if row:
        # Toplam bakiye hesapla
        totals = conn.execute('SELECT COALESCE(SUM(giren),0)-COALESCE(SUM(cikan),0) as bakiye FROM m_kasa_hareketler').fetchone()
        bakiye = totals['bakiye']
    else:
        bakiye = 0
    conn.close()
    return jsonify({"bakiye": bakiye})

@app.route('/api/muhasebe/kasa-liste', methods=['GET'])
def get_kasa_liste():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM m_kasa_hareketler ORDER BY id DESC LIMIT 100').fetchall()
    conn.close()
    # Bakiye kümülatif hesapla
    result = []
    bakiye = 0
    for r in reversed([dict(x) for x in rows]):
        bakiye += (r.get('giren') or 0) - (r.get('cikan') or 0)
        r['bakiye'] = round(bakiye, 2)
        result.append(r)
    return jsonify(list(reversed(result)))

@app.route('/api/muhasebe/banka-bakiye', methods=['GET'])
def get_banka_bakiye():
    conn = get_db_connection()
    totals = conn.execute('SELECT COALESCE(SUM(giren),0)-COALESCE(SUM(cikan),0) as bakiye FROM m_banka_hareketler').fetchone()
    conn.close()
    return jsonify({"bakiye": totals['bakiye'] if totals else 0})

@app.route('/api/muhasebe/banka-liste', methods=['GET'])
def get_banka_liste():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM m_banka_hareketler ORDER BY id DESC LIMIT 100').fetchall()
    conn.close()
    result = []
    bakiye = 0
    for r in reversed([dict(x) for x in rows]):
        bakiye += (r.get('giren') or 0) - (r.get('cikan') or 0)
        r['bakiye'] = round(bakiye, 2)
        result.append(r)
    return jsonify(list(reversed(result)))


@app.route("/api/muhasebe/gider-ekle", methods=["POST"])
def gider_ekle():
    data = request.json
    conn = get_db_connection()
    matrah      = float(data.get('matrah', 0))
    kdv_oran    = float(data.get('kdv_oran', 0))
    kdv_tutari  = round(matrah * (kdv_oran / 100), 2)
    genel_toplam = round(matrah + kdv_tutari, 2)
    tarih        = data.get('tarih', datetime.now().strftime('%Y-%m-%d'))
    tedarikci    = data.get('tedarikci') or data.get('aciklama') or ''
    gider_turu   = data.get('gider_turu', '')
    odeme_sekli  = data.get('odeme_sekli', data.get('odeme_kaynagi', ''))
    aciklama     = data.get('aciklama', '')

    try:
        conn.execute('''INSERT INTO m_giderler
                        (belge_no, gider_turu, tedarikci, tarih, matrah, kdv_oran, genel_toplam, aciklama)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                     (data.get('belge_no'), gider_turu, tedarikci, tarih,
                      matrah, kdv_oran, genel_toplam, aciklama or gider_turu))
    except Exception as e:
        conn.close()
        return jsonify({"status": "error", "message": f"Gider kaydı hatası: {str(e)}"})

    # Otomatik kasa/banka hareketi
    kaynak = data.get('odeme_kaynagi', odeme_sekli)
    if kaynak in ('Kasa', 'Nakit'):
        prev = conn.execute('SELECT COALESCE(SUM(giren),0)-COALESCE(SUM(cikan),0) as b FROM m_kasa_hareketler').fetchone()
        bakiye = (prev['b'] or 0) - genel_toplam
        conn.execute('''INSERT INTO m_kasa_hareketler (kasa_adi, tarih, islem_turu, aciklama, giren, cikan, bakiye)
                        VALUES ('Ana Kasa', ?, 'Gider Ödemesi', ?, 0, ?, ?)''',
                     (tarih, f"{gider_turu}: {tedarikci}", genel_toplam, round(bakiye,2)))
    elif kaynak in ('Banka', 'Banka Havalesi'):
        prev = conn.execute('SELECT COALESCE(SUM(giren),0)-COALESCE(SUM(cikan),0) as b FROM m_banka_hareketler').fetchone()
        bakiye = (prev['b'] or 0) - genel_toplam
        banka_adi = data.get('banka_adi', 'Ziraat Bankası')
        conn.execute('''INSERT INTO m_banka_hareketler (banka_adi, hesap_no, tarih, valor, islem_turu, aciklama, giren, cikan, bakiye)
                        VALUES (?, '', ?, ?, 'Gider Ödemesi', ?, 0, ?, ?)''',
                     (banka_adi, tarih, tarih, f"{gider_turu}: {tedarikci}", genel_toplam, round(bakiye,2)))

    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Gider faturası deftere başarıyla işlendi!"})

@app.route('/api/muhasebe/gider-liste', methods=['GET'])
def get_giderler():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM m_giderler ORDER BY id DESC LIMIT 100').fetchall()
    toplam = conn.execute(
        'SELECT COALESCE(SUM(genel_toplam),0) FROM m_giderler WHERE strftime("%Y-%m", tarih) = strftime("%Y-%m", "now")'
    ).fetchone()[0]
    conn.close()
    return jsonify({"liste": [dict(r) for r in rows], "bu_ay_toplam": toplam})

@app.route('/api/muhasebe/cari-ekle', methods=['POST'])
def cari_ekle():
    data = request.json
    conn = get_db_connection()
    conn.execute('INSERT INTO m_cari_kartlar (unvan, tip, telefon, vade_gun) VALUES (?, ?, ?, ?)',
                 (data.get('unvan'), data.get('tip'), data.get('telefon'), int(data.get('vade_gun', 30))))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Yeni cari hesap kartı açıldı!"})

@app.route('/api/muhasebe/cariler', methods=['GET'])
def get_cariler():
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM m_cari_kartlar ORDER BY unvan ASC').fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])

@app.route('/api/muhasebe/cari-islem-ekle', methods=['POST'])
def cari_islem_ekle():
    data = request.json
    conn = get_db_connection()
    borc   = float(data.get('borc', 0))
    alacak = float(data.get('alacak', 0))
    tarih  = data.get('tarih', datetime.now().strftime('%Y-%m-%d'))
    durum  = data.get('durum', 'Ödenmedi')
    conn.execute('''INSERT INTO m_cari_hareketler
                    (cari_id, tarih, islem_turu, belge_no, borc, alacak, aciklama, vade_tarihi, durum, not_alani)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                 (data.get('cari_id'), tarih, data.get('islem_turu'), data.get('belge_no'),
                  borc, alacak, data.get('aciklama'), data.get('vade_tarihi'), durum, data.get('not')))
    conn.execute('UPDATE m_cari_kartlar SET bakiye = bakiye + ? - ? WHERE id=?',
                 (borc, alacak, data.get('cari_id')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Cari mutabakat hareketi işlendi!"})

@app.route('/api/muhasebe/kasa-islem', methods=['POST'])
@login_gerekli
def kasa_islem():
    data = request.json
    conn = get_db_connection()
    giren = float(data.get('giren', 0))
    cikan = float(data.get('cikan', 0))
    tarih = data.get('tarih', datetime.now().strftime('%Y-%m-%d'))
    aciklama = data.get('aciklama', '')
    prev = conn.execute('SELECT COALESCE(SUM(giren),0)-COALESCE(SUM(cikan),0) as b FROM m_kasa_hareketler').fetchone()
    onceki_bakiye = prev['b'] if prev else 0
    yeni_bakiye = round(onceki_bakiye + giren - cikan, 2)
    conn.execute('''INSERT INTO m_kasa_hareketler
                    (kasa_adi, tarih, islem_turu, belge_no, aciklama, giren, cikan, bakiye)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
                 (data.get('kasa_adi', 'Ana Kasa'), tarih,
                  data.get('islem_turu', 'Kasa Hareketi'), data.get('belge_no', ''),
                  aciklama, giren, cikan, yeni_bakiye))

    # ── CARİ BAĞLANTI: Personel ödemesi ise personel_cari'ye yaz ──────────
    cari_tip = data.get('cari_tip', '')
    cari_id  = data.get('cari_id')
    if cari_tip == 'Personel' and cari_id and cikan > 0:
        conn.execute('''INSERT INTO personel_cari (personel_id, tarih, islem_turu, tutar, aciklama)
                        VALUES (?, ?, 'Maaş Ödemesi (Kasa)', ?, ?)''',
                     (cari_id, tarih, cikan, aciklama or 'Kasa ödemesi'))
        # Tahakkuk kaydını "Ödendi" işaretle — en son bekleyeni bul
        conn.execute('''UPDATE personel_cari SET islem_turu = 'Maaş Tahakkuku (Ödendi)'
                        WHERE personel_id=? AND islem_turu='Maaş Tahakkuku'
                        AND id = (SELECT id FROM personel_cari WHERE personel_id=? AND islem_turu='Maaş Tahakkuku' ORDER BY id DESC LIMIT 1)''',
                     (cari_id, cari_id))

    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Kasa nakit akışı mühürlendi!"})

@app.route('/api/muhasebe/banka-islem', methods=['POST'])
@login_gerekli
def banka_islem():
    data = request.json
    conn = get_db_connection()
    giren = float(data.get('giren', 0))
    cikan = float(data.get('cikan', 0))
    tarih = data.get('tarih', datetime.now().strftime('%Y-%m-%d'))
    aciklama = data.get('aciklama', '')
    # Bakiye hesapla
    prev = conn.execute('SELECT COALESCE(SUM(giren),0)-COALESCE(SUM(cikan),0) as b FROM m_banka_hareketler').fetchone()
    onceki_bakiye = prev['b'] if prev else 0
    yeni_bakiye = round(onceki_bakiye + giren - cikan, 2)
    conn.execute('''INSERT INTO m_banka_hareketler
                    (banka_adi, hesap_no, tarih, valor, islem_turu, belge_no, giren, cikan, bakiye, aciklama)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                 (data.get('banka_adi'), data.get('hesap_no', ''), tarih,
                  data.get('valor', tarih), data.get('islem_turu'),
                  data.get('belge_no', ''), giren, cikan, yeni_bakiye, aciklama))

    # ── CARİ BAĞLANTI: Personel ödemesi ise personel_cari'ye yaz ──────────
    cari_tip = data.get('cari_tip', '')
    cari_id  = data.get('cari_id')
    if cari_tip == 'Personel' and cari_id and cikan > 0:
        conn.execute('''INSERT INTO personel_cari (personel_id, tarih, islem_turu, tutar, aciklama)
                        VALUES (?, ?, 'Maaş Ödemesi (Banka)', ?, ?)''',
                     (cari_id, tarih, cikan, aciklama or 'Banka ödemesi'))
        # Tahakkuk kaydını "Ödendi" işaretle
        conn.execute('''UPDATE personel_cari SET islem_turu = 'Maaş Tahakkuku (Ödendi)'
                        WHERE personel_id=? AND islem_turu='Maaş Tahakkuku'
                        AND id = (SELECT id FROM personel_cari WHERE personel_id=? AND islem_turu='Maaş Tahakkuku' ORDER BY id DESC LIMIT 1)''',
                     (cari_id, cari_id))

    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Banka hesap ekstresi güncellendi!"})

@app.route('/api/gelisim/liste/<int:ogr_id>', methods=['GET'])
def get_gelisim_liste(ogr_id):
    conn = get_db_connection()
    rows = conn.execute(
        'SELECT * FROM saglik_gelisim WHERE ogr_id=? ORDER BY id DESC LIMIT 20', (ogr_id,)
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/ilac/liste/<int:ogr_id>', methods=['GET'])
def get_ilac_liste(ogr_id):
    conn = get_db_connection()
    rows = conn.execute(
        'SELECT * FROM saglik_gelisim WHERE ogr_id=? AND ilac_adi IS NOT NULL AND ilac_adi != "" ORDER BY id DESC LIMIT 20', (ogr_id,)
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/yemek/liste/<int:ogr_id>', methods=['GET'])
def get_yemek_liste(ogr_id):
    conn = get_db_connection()
    rows = conn.execute(
        'SELECT * FROM saglik_gelisim WHERE ogr_id=? AND (sabah_yemek IS NOT NULL OR ogle_yemek IS NOT NULL) ORDER BY id DESC LIMIT 20', (ogr_id,)
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/iletisim/notlar/<int:ogr_id>', methods=['GET'])
def get_veli_notlari(ogr_id):
    conn = get_db_connection()
    rows = conn.execute(
        'SELECT * FROM veli_notlari WHERE ogr_id=? ORDER BY id DESC', (ogr_id,)
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/iletisim/not-ekle', methods=['POST'])
def iletisim_not_ekle():
    data = request.json
    conn = get_db_connection()
    conn.execute('INSERT INTO veli_notlari (ogr_id, tarih, not_turu, icerik) VALUES (?, ?, "İdari", ?)', (data.get('ogr_id'), data.get('tarih'), data.get('icerik')))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Veli notu arşive alındı."})

@app.route('/api/yemek-menu', methods=['GET'])
def yemek_menu_getir():
    """Belirli hafta için menü getirir"""
    hafta_bas = request.args.get('hafta_bas', '')
    if not hafta_bas:
        return jsonify([])
    conn = get_db_connection()
    # O haftanın 7 günü
    from datetime import date, timedelta
    try:
        bas = date.fromisoformat(hafta_bas)
    except:
        return jsonify([])
    sonuc = []
    for i in range(7):
        gun_tarihi = (bas + timedelta(days=i)).isoformat()
        row = conn.execute(
            "SELECT * FROM yemek_menu WHERE tarih=?", (gun_tarihi,)
        ).fetchone()
        if row:
            sonuc.append(dict(row))
        else:
            sonuc.append({
                'id': None, 'tarih': gun_tarihi, 'gun': '',
                'sabah': '', 'ogle': '', 'ikindi': ''
            })
    conn.close()
    return jsonify(sonuc)

@app.route('/api/yemek-menu/kaydet', methods=['POST'])
def yemek_menu_kaydet():
    """Haftalık menüyü kaydeder (upsert)"""
    data = request.json
    gunler = data.get('gunler', [])
    conn = get_db_connection()
    for g in gunler:
        mevcut = conn.execute(
            "SELECT id FROM yemek_menu WHERE tarih=?", (g['tarih'],)
        ).fetchone()
        if mevcut:
            conn.execute(
                "UPDATE yemek_menu SET sabah=?, ogle=?, ikindi=?, gun=? WHERE tarih=?",
                (g.get('sabah',''), g.get('ogle',''), g.get('ikindi',''), g.get('gun',''), g['tarih'])
            )
        else:
            conn.execute(
                "INSERT INTO yemek_menu (tarih, gun, sabah, ogle, ikindi) VALUES (?,?,?,?,?)",
                (g['tarih'], g.get('gun',''), g.get('sabah',''), g.get('ogle',''), g.get('ikindi',''))
            )
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": f"{len(gunler)} günlük menü kaydedildi."})

@app.route('/api/yemek-sablon', methods=['GET'])
def yemek_sablon_listesi():
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM yemek_sablon ORDER BY id DESC").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/yemek-sablon/ekle', methods=['POST'])
def yemek_sablon_ekle():
    data = request.json
    conn = get_db_connection()
    conn.execute(
        "INSERT INTO yemek_sablon (ad, sabah, ogle, ikindi) VALUES (?,?,?,?)",
        (data.get('ad',''), data.get('sabah',''), data.get('ogle',''), data.get('ikindi',''))
    )
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": "Şablon kaydedildi."})

@app.route('/api/yemek-sablon/sil/<int:id>', methods=['POST'])
def yemek_sablon_sil(id):
    conn = get_db_connection()
    conn.execute("DELETE FROM yemek_sablon WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": "Şablon silindi."})

@app.route('/api/kaza/liste', methods=['GET'])
def kaza_liste():
    ogr_id = request.args.get('ogr_id', '')
    tarih  = request.args.get('tarih', '')
    conn   = get_db_connection()
    sorgu  = "SELECT * FROM kaza_olay WHERE 1=1"
    params = []
    if ogr_id: sorgu += " AND ogr_id=?"; params.append(ogr_id)
    if tarih:  sorgu += " AND tarih=?";  params.append(tarih)
    sorgu += " ORDER BY tarih DESC, saat DESC"
    rows = conn.execute(sorgu, params).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/kaza/<int:id>', methods=['GET'])
def kaza_getir(id):
    conn = get_db_connection()
    row  = conn.execute("SELECT * FROM kaza_olay WHERE id=?", (id,)).fetchone()
    conn.close()
    return jsonify(dict(row) if row else {})

@app.route('/api/kaza/kaydet', methods=['POST'])
def kaza_kaydet():
    data = request.json
    conn = get_db_connection()
    kid  = data.get('id')
    if kid:
        conn.execute("""UPDATE kaza_olay SET ogr_id=?,ogr_adi=?,tarih=?,saat=?,
            olay_turu=?,siddet=?,olay_yeri=?,aciklama=?,tanik=?,mudahale=?,veli_bilgi=?
            WHERE id=?""",
            (data['ogr_id'], data.get('ogr_adi',''), data['tarih'], data.get('saat',''),
             data.get('olay_turu',''), data.get('siddet','Hafif'), data.get('olay_yeri',''),
             data.get('aciklama',''), data.get('tanik',''), data.get('mudahale',''),
             data.get('veli_bilgi','Hayır'), kid))
        mesaj = "Kayıt güncellendi."
    else:
        conn.execute("""INSERT INTO kaza_olay
            (ogr_id,ogr_adi,tarih,saat,olay_turu,siddet,olay_yeri,aciklama,tanik,mudahale,veli_bilgi)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (data['ogr_id'], data.get('ogr_adi',''), data['tarih'], data.get('saat',''),
             data.get('olay_turu',''), data.get('siddet','Hafif'), data.get('olay_yeri',''),
             data.get('aciklama',''), data.get('tanik',''), data.get('mudahale',''),
             data.get('veli_bilgi','Hayır')))
        mesaj = "Olay kaydedildi."
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": mesaj})

@app.route('/api/kaza/sil/<int:id>', methods=['POST'])
def kaza_sil(id):
    conn = get_db_connection()
    conn.execute("DELETE FROM kaza_olay WHERE id=?", (id,))
    conn.commit(); conn.close()
    return jsonify({"status": "success", "message": "Kayıt silindi."})

@app.route('/api/karne', methods=['GET'])
def karne_getir():
    ogr_id = request.args.get('ogr_id')
    donem  = request.args.get('donem')
    yil    = request.args.get('yil')
    conn   = get_db_connection()
    row    = conn.execute(
        "SELECT * FROM dijital_karne WHERE ogr_id=? AND donem=? AND yil=?",
        (ogr_id, donem, yil)
    ).fetchone()
    conn.close()
    if not row:
        return jsonify({})
    d = dict(row)
    import json as _json
    d['puanlar'] = _json.loads(d.get('puanlar') or '{}')
    return jsonify(d)

@app.route('/api/karne/<int:id>', methods=['GET'])
def karne_getir_id(id):
    conn = get_db_connection()
    row  = conn.execute("SELECT * FROM dijital_karne WHERE id=?", (id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({})
    import json as _json
    d = dict(row)
    d['puanlar'] = _json.loads(d.get('puanlar') or '{}')
    return jsonify(d)

@app.route('/api/karne/liste', methods=['GET'])
def karne_liste():
    ogr_id = request.args.get('ogr_id')
    conn   = get_db_connection()
    rows   = conn.execute(
        "SELECT id, donem, yil, genel_puan, tarih FROM dijital_karne WHERE ogr_id=? ORDER BY yil DESC, id DESC",
        (ogr_id,)
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/karne/kaydet', methods=['POST'])
def karne_kaydet():
    import json as _json
    data       = request.json
    ogr_id     = data.get('ogr_id')
    donem      = data.get('donem')
    yil        = data.get('yil')
    yorum      = data.get('yorum', '')
    puanlar    = _json.dumps(data.get('puanlar', {}), ensure_ascii=False)
    genel_puan = data.get('genel_puan', 0)
    tarih      = datetime.now().strftime('%Y-%m-%d')
    conn       = get_db_connection()
    mevcut = conn.execute(
        "SELECT id FROM dijital_karne WHERE ogr_id=? AND donem=? AND yil=?",
        (ogr_id, donem, yil)
    ).fetchone()
    if mevcut:
        conn.execute(
            "UPDATE dijital_karne SET puanlar=?, yorum=?, genel_puan=?, tarih=? WHERE id=?",
            (puanlar, yorum, genel_puan, tarih, mevcut['id'])
        )
        mesaj = "Karne güncellendi."
    else:
        conn.execute(
            "INSERT INTO dijital_karne (ogr_id, donem, yil, puanlar, yorum, genel_puan, tarih) VALUES (?,?,?,?,?,?,?)",
            (ogr_id, donem, yil, puanlar, yorum, genel_puan, tarih)
        )
        mesaj = "Karne kaydedildi."
    conn.commit()
    conn.close()
    return jsonify({"status": "success", "message": mesaj})

@app.route('/api/ai-rapor/uret', methods=['POST'])
def ai_rapor_uret():
    """Rapor üretir — API key varsa Claude, yoksa akıllı şablon kullanır"""
    try:
        import urllib.request
        import json as _json

        data   = request.json
        prompt = data.get('prompt', '')
        veri   = data.get('veri', {})

        # API key kontrolü
        conn = get_db_connection()
        ayarlar_row = conn.execute("SELECT claude_api_key FROM ayarlar WHERE id=1").fetchone()
        conn.close()
        api_key = ''
        if ayarlar_row:
            api_key = ayarlar_row['claude_api_key'] or ''
        if not api_key:
            api_key = os.environ.get('ANTHROPIC_API_KEY', '')

        # API key varsa → Claude API
        if api_key and prompt:
            payload = _json.dumps({
                "model": "claude-sonnet-4-6",
                "max_tokens": 1000,
                "messages": [{"role": "user", "content": prompt}]
            }).encode('utf-8')
            req = urllib.request.Request(
                'https://api.anthropic.com/v1/messages',
                data=payload,
                headers={
                    'Content-Type': 'application/json',
                    'anthropic-version': '2023-06-01',
                    'x-api-key': api_key
                },
                method='POST'
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = _json.loads(resp.read().decode('utf-8'))
                metin  = result.get('content', [{}])[0].get('text', '')
                return jsonify({"metin": metin, "status": "success", "mod": "ai"})

        # API key yoksa → Akıllı Şablon
        if not veri:
            return jsonify({"error": "Veri eksik"}), 400
        metin = sablon_rapor_uret(veri, data.get('ton', 'sicak'), data.get('kres_adi', ''), data.get('ekstra', ''))
        return jsonify({"metin": metin, "status": "success", "mod": "sablon"})

    except urllib.error.HTTPError as e:
        hata = e.read().decode('utf-8')
        return jsonify({"error": f"API hatası: {hata}"}), 500
    except Exception as e:
        import traceback
        return jsonify({"error": str(e), "traceback": traceback.format_exc()}), 500


def sablon_rapor_uret(v, ton, kres_adi, ekstra=''):
    """API key olmadan akıllı şablon ile kişisel rapor üretir"""
    ad      = v.get('ad', '')
    soyad   = v.get('soyad', '')
    sinif   = v.get('sinif', '')
    geldi   = int(v.get('geldi', 0))
    devamsiz= int(v.get('devamsiz', 0))
    boy     = v.get('son_boy')
    kilo    = v.get('son_kilo')
    yemek   = v.get('yemek_puan', '')
    uyku    = v.get('uyku_ort')
    borc    = float(v.get('borc', 0))
    ilac    = int(v.get('ilac_sayisi', 0))
    toplam  = geldi + devamsiz

    # Devam değerlendirmesi
    if toplam == 0:
        devam_cumlesi = f"{ad}'ın bu dönemde devam kaydı bulunmamaktadır."
    elif devamsiz == 0:
        devam_cumlesi = f"{ad} bu ay hiç devamsızlık yapmadan {geldi} gün eksiksiz okula geldi. Bu düzenli devam takdire şayandır."
    elif devamsiz <= 2:
        devam_cumlesi = f"{ad} bu ay {geldi} gün okula geldi, {devamsiz} gün devamsız kaldı. Genel devam durumu oldukça iyidir."
    elif devamsiz <= 5:
        devam_cumlesi = f"{ad} bu ay {geldi} gün devam etti, {devamsiz} günlük devamsızlığı bulunmaktadır. Devam düzeninin artırılması gelişimine katkı sağlayacaktır."
    else:
        devam_cumlesi = f"{ad} bu ay {devamsiz} gün devamsız kaldı. Düzenli okula devamın sağlanması için veli iş birliğini önemle rica ederiz."

    # Boy/kilo
    if boy and kilo:
        gelisim_cumlesi = f"Yapılan periyodik ölçümlerde {ad}'ın boyu {boy} cm, kilosu {kilo} kg olarak kayıt edilmiştir. Fiziksel gelişimi yaşına uygundur."
    else:
        gelisim_cumlesi = f"{ad}'ın bu dönemde boy ve kilo ölçümü yapılmamıştır. Bir sonraki ölçüm sağlık takibi açısından önem taşımaktadır."

    # Beslenme
    if yemek == 'İyi':
        yemek_cumlesi = f"Beslenme alışkanlıkları son derece olumludur; {ad} yemeklerini büyük bir iştahla tüketmekte, bu durum sağlıklı büyümesine önemli katkı sağlamaktadır."
    elif yemek == 'Orta':
        yemek_cumlesi = f"{ad}'ın beslenme alışkanlıkları orta düzeydedir. Yemek çeşitlerine alışma sürecinde olduğu gözlemlenmektedir."
    elif yemek == 'Az':
        yemek_cumlesi = f"{ad}'ın iştahsızlık sorunu gözlemlenmektedir. Evde de dengeli beslenme alışkanlıklarının desteklenmesini tavsiye ederiz."
    else:
        yemek_cumlesi = ""

    # Uyku
    if uyku:
        if uyku >= 90:
            uyku_cumlesi = f"Öğle uykusunda ortalama {uyku} dakika dinlenen {ad}, dinlendikten sonra oldukça enerjik ve neşeli olmaktadır."
        elif uyku >= 60:
            uyku_cumlesi = f"Öğle uykusunda ortalama {uyku} dakika uyumaktadır. Uyku düzeninin biraz daha artırılması verimliliğini olumlu etkileyecektir."
        else:
            uyku_cumlesi = f"{ad}'ın öğle uykusu süresi ortalama {uyku} dakika ile oldukça kısadır. Daha uzun ve kaliteli uyku için desteğe ihtiyacı olabilir."
    else:
        uyku_cumlesi = ""

    # İlaç notu
    ilac_cumlesi = ""
    if ilac > 0:
        ilac_cumlesi = f"Bu ay {ilac} kez ilaç uygulaması yapılmıştır; tüm uygulamalar veli talimatına uygun şekilde gerçekleştirilmiştir."

    # Ton'a göre kapanış
    ton_kapanislar = {
        'sicak':    f"Sevgili {ad}'ımızın gelişimini birlikte takip etmekten büyük mutluluk duyuyoruz. Her zaman yanınızdayız.",
        'resmi':    f"Öğrencimizin gelişimine verdiğiniz destek için teşekkür eder, iş birliğinizin devamını dileriz.",
        'eglenceli':f"Harika {ad}'ımız her gün bizi gülümsetiyor! Birlikte büyüyen, birlikte öğrenen bir aileyiz. 🌟",
        'detayli':  f"Yukarıda özetlenen gelişim alanlarında aile desteğinin kritik önemi bulunmaktadır. Herhangi bir konuda görüşmek üzere randevu alabilirsiniz.",
    }
    kapanış = ton_kapanislar.get(ton, ton_kapanislar['sicak'])

    # Ekstra not
    ekstra_cumlesi = f"\n{ekstra}" if ekstra else ""

    parcalar = [
        "Sayın Velimiz,",
        "",
        devam_cumlesi,
        gelisim_cumlesi,
    ]
    if yemek_cumlesi: parcalar.append(yemek_cumlesi)
    if uyku_cumlesi:  parcalar.append(uyku_cumlesi)
    if ilac_cumlesi:  parcalar.append(ilac_cumlesi)
    if ekstra_cumlesi: parcalar.append(ekstra_cumlesi)
    parcalar += ["", kapanış, "", f"{kres_adi} Öğretmen Kadrosu"]

    return "\n".join(parcalar)

@app.route('/api/ai-rapor/veri', methods=['GET'])
def ai_rapor_veri():
    """AI rapor için öğrencinin aylık verilerini toplar"""
    try:
        ogr_id = request.args.get('ogr_id', '')
        ay     = request.args.get('ay', '')
        yil    = request.args.get('yil', '')
        if not ogr_id or not ay or not yil:
            return jsonify({"error": "Eksik parametre"}), 400

        ay_str = f"{yil}-{int(ay):02d}"
        conn   = get_db_connection()

        ogr = conn.execute("SELECT * FROM ogrenciler WHERE id=?", (ogr_id,)).fetchone()
        if not ogr:
            conn.close()
            return jsonify({"error": "Öğrenci bulunamadı"}), 404
        ogr = dict(ogr)

        yok = conn.execute("""
            SELECT durum, COUNT(*) as sayi FROM yoklama
            WHERE ogr_id=? AND strftime('%Y-%m', tarih)=?
            GROUP BY durum
        """, (ogr_id, ay_str)).fetchall()
        geldi = devamsiz = gec = 0
        for r in yok:
            if 'Geldi' in (r['durum'] or ''):    geldi    += r['sayi']
            elif 'Devamsız' in (r['durum'] or ''): devamsiz += r['sayi']
            elif 'Geç' in (r['durum'] or ''):    gec      += r['sayi']

        saglik = conn.execute("""
            SELECT boy, kilo FROM saglik_gelisim
            WHERE ogr_id=? AND strftime('%Y-%m', tarih)=? AND boy IS NOT NULL
            ORDER BY tarih DESC LIMIT 1
        """, (ogr_id, ay_str)).fetchone()

        yemek = conn.execute("""
            SELECT sabah_yemek, ogle_yemek, ikindi_yemek, uyku_dakika
            FROM saglik_gelisim
            WHERE ogr_id=? AND strftime('%Y-%m', tarih)=?
        """, (ogr_id, ay_str)).fetchall()

        uyku_ort = yemek_puan = None
        if yemek:
            uykular = [r['uyku_dakika'] for r in yemek if r['uyku_dakika']]
            if uykular:
                uyku_ort = round(sum(uykular) / len(uykular))
            skor_map = {'Hepsini Bitirdi': 3, 'Yarım Bitirdi': 2, 'Çok Az Yedi': 1, 'Yemedi': 0}
            skorlar  = [skor_map[r[a]] for r in yemek for a in ['sabah_yemek','ogle_yemek','ikindi_yemek'] if r[a] and r[a] in skor_map]
            if skorlar:
                ort = sum(skorlar)/len(skorlar)
                yemek_puan = 'İyi' if ort >= 2.5 else 'Orta' if ort >= 1.5 else 'Az'

        ilac = conn.execute("""
            SELECT COUNT(*) FROM saglik_gelisim
            WHERE ogr_id=? AND strftime('%Y-%m', tarih)=? AND ilac_adi IS NOT NULL AND ilac_adi != ''
        """, (ogr_id, ay_str)).fetchone()[0]

        try:
            fin  = conn.execute("""
                SELECT COALESCE(SUM(CASE WHEN islem_turu='Borçlandırma' THEN tutar ELSE 0 END),0) -
                       COALESCE(SUM(CASE WHEN islem_turu='Tahsilat' THEN tutar ELSE 0 END),0) as net
                FROM vba_finans WHERE ogr_id=?
            """, (ogr_id,)).fetchone()
            borc = max(0, float(fin['net'] or 0))
        except Exception:
            borc = 0

        conn.close()
        return jsonify({
            "ad": ogr.get('ad',''), "soyad": ogr.get('soyad',''),
            "sinif": ogr.get('sinif',''), "yas": ogr.get('yas',''),
            "alerji": ogr.get('alerji',''),
            "anne_tel": ogr.get('anne_tel',''), "baba_tel": ogr.get('baba_tel',''),
            "geldi": geldi, "devamsiz": devamsiz, "gec": gec,
            "son_boy": saglik['boy'] if saglik else None,
            "son_kilo": saglik['kilo'] if saglik else None,
            "yemek_puan": yemek_puan, "uyku_ort": uyku_ort,
            "ilac_sayisi": ilac, "borc": borc
        })
    except Exception as e:
        import traceback
        return jsonify({"error": str(e), "traceback": traceback.format_exc()}), 500

    # Yoklama
    yok = conn.execute("""
        SELECT durum, COUNT(*) as sayi FROM yoklama
        WHERE ogr_id=? AND strftime('%Y-%m', tarih)=?
        GROUP BY durum
    """, (ogr_id, ay_str)).fetchall()
    geldi = devamsiz = gec = 0
    for r in yok:
        if 'Geldi' in r['durum']:    geldi    += r['sayi']
        elif 'Devamsız' in r['durum']: devamsiz += r['sayi']
        elif 'Geç' in r['durum']:    gec      += r['sayi']

    # Boy/kilo (son kayıt)
    saglik = conn.execute("""
        SELECT boy, kilo FROM saglik_gelisim
        WHERE ogr_id=? AND strftime('%Y-%m', tarih)=? AND boy IS NOT NULL
        ORDER BY tarih DESC LIMIT 1
    """, (ogr_id, ay_str)).fetchone()

    # Yemek & Uyku ortalaması
    yemek = conn.execute("""
        SELECT sabah_yemek, ogle_yemek, ikindi_yemek, uyku_dakika
        FROM saglik_gelisim
        WHERE ogr_id=? AND strftime('%Y-%m', tarih)=? AND uyku_dakika IS NOT NULL
    """, (ogr_id, ay_str)).fetchall()

    uyku_ort   = None
    yemek_puan = None
    if yemek:
        uykular = [r['uyku_dakika'] for r in yemek if r['uyku_dakika']]
        if uykular:
            uyku_ort = round(sum(uykular) / len(uykular))
        yemek_skorlari = []
        skor_map = {'Hepsini Bitirdi': 3, 'Yarım Bitirdi': 2, 'Çok Az Yedi': 1, 'Yemedi': 0}
        for r in yemek:
            for alan in ['sabah_yemek', 'ogle_yemek', 'ikindi_yemek']:
                if r[alan] and r[alan] in skor_map:
                    yemek_skorlari.append(skor_map[r[alan]])
        if yemek_skorlari:
            ort = sum(yemek_skorlari) / len(yemek_skorlari)
            yemek_puan = 'İyi' if ort >= 2.5 else 'Orta' if ort >= 1.5 else 'Az'

    # İlaç sayısı
    ilac = conn.execute("""
        SELECT COUNT(*) FROM saglik_gelisim
        WHERE ogr_id=? AND strftime('%Y-%m', tarih)=? AND ilac_adi IS NOT NULL AND ilac_adi != ''
    """, (ogr_id, ay_str)).fetchone()[0]

    # Aidat borç
    try:
        fin = conn.execute("""
            SELECT COALESCE(SUM(CASE WHEN islem_turu='Borçlandırma' THEN tutar ELSE 0 END), 0) -
                   COALESCE(SUM(CASE WHEN islem_turu='Tahsilat' THEN tutar ELSE 0 END), 0) as net
            FROM vba_finans WHERE ogr_id=?
        """, (ogr_id,)).fetchone()
        borc = max(0, float(fin['net'] or 0))
    except:
        borc = 0

    conn.close()
    return jsonify({
        "ad":         ogr.get('ad', ''),
        "soyad":      ogr.get('soyad', ''),
        "sinif":      ogr.get('sinif', ''),
        "yas":        ogr.get('yas', ''),
        "alerji":     ogr.get('alerji', ''),
        "anne_tel":   ogr.get('anne_tel', ''),
        "baba_tel":   ogr.get('baba_tel', ''),
        "geldi":      geldi,
        "devamsiz":   devamsiz,
        "gec":        gec,
        "son_boy":    saglik['boy'] if saglik else None,
        "son_kilo":   saglik['kilo'] if saglik else None,
        "yemek_puan": yemek_puan,
        "uyku_ort":   uyku_ort,
        "ilac_sayisi": ilac,
        "borc":       borc
    })

@app.route('/api/yedek/indir', methods=['GET'])
@login_gerekli
def yedek_indir():
    """Veritabanını indir"""
    import shutil
    from flask import send_file
    try:
        yedek_yolu = os.path.join(_script_dir, 'yedek_temp.db')
        shutil.copy2(DB_NAME, yedek_yolu)
        tarih = datetime.now().strftime('%Y%m%d_%H%M%S')
        return send_file(
            yedek_yolu,
            as_attachment=True,
            download_name=f'SZ_KresSoft_Yedek_{tarih}.db',
            mimetype='application/octet-stream'
        )
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/yedek/yukle', methods=['POST'])
@login_gerekli
def yedek_yukle():
    """Yedek veritabanını geri yükle"""
    if DEMO_MODE:
        return jsonify({"status": "error", "message": "Demo ortamında bu özellik kapalıdır."}), 403
    import shutil
    try:
        if 'dosya' not in request.files:
            return jsonify({"status": "error", "message": "Dosya seçilmedi."})
        dosya = request.files['dosya']
        if not dosya.filename.endswith('.db'):
            return jsonify({"status": "error", "message": "Sadece .db dosyası yüklenebilir."})
        # Önce mevcut DB'yi yedekle
        tarih = datetime.now().strftime('%Y%m%d_%H%M%S')
        shutil.copy2(DB_NAME, os.path.join(_script_dir, f'onceki_yedek_{tarih}.db'))
        # Yeni DB'yi yükle
        dosya.save(DB_NAME)
        return jsonify({"status": "success", "message": "Veritabanı başarıyla geri yüklendi. Sistemi yeniden başlatın."})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/export/ogrenciler', methods=['GET'])
def export_ogrenciler():
    """Öğrenci listesini CSV olarak indir"""
    import csv, io
    conn = get_db_connection()
    rows = conn.execute("SELECT ogr_no, ad, soyad, tc_kimlik, dogum_tarihi, yas, cinsiyet, sinif, durum, anne_ad, anne_tel, baba_ad, baba_tel, wp_oncelik, kan_grubu, alerji FROM ogrenciler ORDER BY sinif, soyad").fetchall()
    conn.close()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Öğrenci No','Ad','Soyad','T.C. Kimlik','Doğum Tarihi','Yaş','Cinsiyet','Sınıf','Durum','Anne Adı','Anne Tel','Baba Adı','Baba Tel','WP Öncelik','Kan Grubu','Alerji'])
    for r in rows:
        writer.writerow(list(r))
    output.seek(0)
    from flask import Response
    tarih = datetime.now().strftime('%Y%m%d')
    return Response(
        '\ufeff' + output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename=ogrenciler_{tarih}.csv'}
    )

@app.route('/api/export/aidat', methods=['GET'])
def export_aidat():
    """Aidat hareketlerini CSV olarak indir"""
    import csv, io
    bas = request.args.get('bas', '')
    bit = request.args.get('bit', '')
    conn = get_db_connection()
    sorgu = "SELECT tarih, ogr_adi, islem_turu, odeme_turu, tutar, donem, aciklama, makbuz_no FROM vba_finans WHERE 1=1"
    params = []
    if bas: sorgu += " AND tarih >= ?"; params.append(bas)
    if bit: sorgu += " AND tarih <= ?"; params.append(bit)
    sorgu += " ORDER BY tarih DESC"
    rows = conn.execute(sorgu, params).fetchall()
    conn.close()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Tarih','Öğrenci','İşlem Türü','Ödeme Türü','Tutar','Dönem','Açıklama','Makbuz No'])
    for r in rows:
        writer.writerow(list(r))
    output.seek(0)
    from flask import Response
    tarih = datetime.now().strftime('%Y%m%d')
    return Response(
        '\ufeff' + output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename=aidat_{tarih}.csv'}
    )

@app.route('/api/export/personel', methods=['GET'])
def export_personel():
    """Personel listesini CSV olarak indir"""
    import csv, io
    conn = get_db_connection()
    rows = conn.execute("SELECT per_no, ad, soyad, tc_kimlik, dogum_tarihi, ise_giris, gorev, sinif, calisma_sekli, net_maas, banka, durum FROM personel ORDER BY ad").fetchall()
    conn.close()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Personel No','Ad','Soyad','T.C. Kimlik','Doğum Tarihi','İşe Giriş','Görev','Sınıf','Çalışma Şekli','Net Maaş','Banka','Durum'])
    for r in rows:
        writer.writerow(list(r))
    output.seek(0)
    from flask import Response
    tarih = datetime.now().strftime('%Y%m%d')
    return Response(
        '\ufeff' + output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename=personel_{tarih}.csv'}
    )

@app.route('/api/export/kasa', methods=['GET'])
def export_kasa():
    """Kasa hareketlerini CSV olarak indir"""
    import csv, io
    bas = request.args.get('bas', '')
    bit = request.args.get('bit', '')
    conn = get_db_connection()
    sorgu = "SELECT tarih, islem_turu, aciklama, giren, cikan, bakiye FROM m_kasa_hareketler WHERE 1=1"
    params = []
    if bas: sorgu += " AND tarih >= ?"; params.append(bas)
    if bit: sorgu += " AND tarih <= ?"; params.append(bit)
    sorgu += " ORDER BY tarih DESC"
    rows = conn.execute(sorgu, params).fetchall()
    conn.close()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Tarih','İşlem Türü','Açıklama','Giren','Çıkan','Bakiye'])
    for r in rows:
        writer.writerow(list(r))
    output.seek(0)
    from flask import Response
    tarih = datetime.now().strftime('%Y%m%d')
    return Response(
        '\ufeff' + output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename=kasa_{tarih}.csv'}
    )

@app.route('/favicon.ico')
def favicon():
    return '', 204

@app.route('/')
def main_index():
    return render_template('index.html', demo_mode=DEMO_MODE)

@app.route('/saglik')
def saglik():
    """Keep-warm/health probe - hafif, kimlik dogrulama gerektirmez."""
    return jsonify({"ok": True})

# Uygulama baslarken her zaman init_db cagir (migration guvenligi)
init_db()

if __name__ == '__main__':
    app.run(debug=False, port=5000)