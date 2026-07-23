import os
import app as kres
from waitress import serve

# Güvenlik Ayarları
kres.app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax'
)

if __name__ == "__main__":
    # DEMO_MODE ise: açılışta taze seed'den DB kur + 3 saatlik otomatik
    # sıfırlamayı başlat (sistem cron'una gerek kalmaz → her PaaS'a taşınır).
    if getattr(kres, "DEMO_MODE", False):
        try:
            kres.demo_baslat()
        except Exception as e:
            print("[DEMO] Başlatma hatası:", e)

    # Render free plan uyku/soğuk-başlangıç önleme (kendi URL'sine periyodik ping).
    # RENDER_EXTERNAL_URL yoksa (yerel) sessizce atlanır.
    try:
        kres.keep_warm_baslat()
    except Exception as e:
        print("[KEEPWARM] Başlatma hatası:", e)

    # Render/PaaS PORT enjekte eder → 0.0.0.0'a bağlan. Yereldeyse (PORT yok)
    # eski davranış korunur: 127.0.0.1:5000.
    port = int(os.environ.get("PORT", 5000))
    host = "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1"
    print(f"SZ-KresSoft baslatiliyor... http://{host}:{port}", flush=True)
    serve(app=kres.app, host=host, port=port)
