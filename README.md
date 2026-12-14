---
title: sestompe
emoji: 🎬
colorFrom: slate
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# sestompe

[Uygulamayı aç](https://sestompe-app.onrender.com) · [Servis durumu](https://sestompe-app.onrender.com/health)

Ana sayfa ve paketler herkese açıktır. Üye girişi `/login`, kayıt `/login?mode=register`, yönetici girişi `/admin` adresindedir. Oturum açan kullanıcılar ana sayfada kendi stüdyosunu görür.

## Render

- GitHub deposundaki `render.yaml` yeni Blueprint kurulumlarında Docker, tek Gunicorn işçisi ve `/health` kontrolünü ayarlar. Mevcut servislerde **Settings** bölümünde dağıtım dalının `main`, otomatik dağıtımın açık ve sağlık yolunun `/health` olduğunu doğrulayın.
- **Environment** bölümünde `SESTOMPE_SECRET` ve `SESTOMPE_ADMIN_PASS` için iki ayrı, güçlü ve gizli değer kullanın. Yeni Blueprint kurulumları bunları üretir. Eski ortak yönetici parolası kullanımdan kaldırıldı. Özel bir yönetici şifresi kayıtlı değilse erişim için `SESTOMPE_ADMIN_PASS` gerekir. Sabit oturum anahtarı olmayan kurulumlarda yeniden başlatma oturumları kapatır.
- Ücretsiz servis boşta uyuyabilir ve yeniden dağıtımda yerel dosyalar silinebilir. Kullanıcılar ve yapılandırma için kalıcı disk veya `HF_TOKEN` ve `HF_STATE_REPO` ile **özel** bir Hugging Face veri kümesi kullanın. Bu eşitleme video dosyalarını kapsamaz. İzinli kayıtları ayrıca yedekleyin.
- GitHub Actions sağlık kontrolü her 10 dakika için planlanır. GitHub işleri geciktirebilir veya atlayabilir. Bu izleme kesintisiz çalışmayı garanti etmez. Uykuya geçmeyen bir servis için Render'da sürekli açık bir instance gerekir.

## Yerel çalışma

Python 3.11 ve FFmpeg gerekir. Kurulumdan önce veri ve erişim ayarlarını ortam değişkenleriyle verin. Parolaları depoya eklemeyin.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python app.py
```

Arka plan kayıt işçilerini başlatmadan arayüzü incelemek için `SESTOMPE_NO_BG_WORKERS=1 flask --app app run` kullanılabilir. API çağrıları harici servislere erişebilir.

Arayüzde Manrope (SIL OFL, `static/brand/OFL.txt`) ve Simple Icons platform simgeleri kullanılır. Kapak görseli yapay zekâyla oluşturulmuştur.
