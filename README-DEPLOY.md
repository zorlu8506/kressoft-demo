# SZ-KresSoft — Genel Web Demosu (Render)

Bu klasör, **kayıt gerektirmeyen** herkese açık demonun deploy paketidir.
İçinde **gerçek müşteri verisi yoktur** — demo verisi her açılışta ve her 3 saatte
bir `demo/seed_demo_data.py` ile sahte veriden yeniden üretilir.

## Nasıl çalışır
- `KRESSOFT_DEMO_MODE=1` → ziyaretçi **şifresiz** doğrudan panele düşer (otomatik
  giriş `admin/1234`), tehlikeli endpoint'ler (şifre değiştirme, yedek yükleme) kapalı.
- `run_prod.py` açılışta `demo_baslat()` çağırır: taze DB kurar + 3 saatlik
  otomatik sıfırlama thread'ini başlatır (sistem cron gerekmez).
- `PORT` Render tarafından enjekte edilir; uygulama `0.0.0.0:$PORT`'a bağlanır.

## Render'a kurulum (özet)
1. Bu klasörü bir **GitHub reposuna** (private olabilir) push et.
2. Render → New → **Blueprint** (render.yaml'ı otomatik okur) veya **Web Service**:
   - Build: `pip install -r requirements.txt`
   - Start: `python run_prod.py`
   - Env: `KRESSOFT_DEMO_MODE=1`, `KRESSOFT_DB_PATH=/tmp/kressoft_demo.db`
3. Deploy sonrası Settings → **Custom Domains** → `demo.velikresportal.com` ekle,
   verilen CNAME'i DNS'e gir.

## Kaynak repodan güncelleme
Ana koddan (`D:\SZ-KresSoft`) değişiklik geldiğinde şu dosyaları buraya kopyala:
`app.py`, `run_prod.py`, `templates/index.html`, `static/css/style.css`,
`demo/seed_demo_data.py` → sonra commit & push.
