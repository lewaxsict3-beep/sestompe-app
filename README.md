---
title: sestompe
emoji: 🎬
colorFrom: slate
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# sestompe — 7/24 Yayın Arşivi, Bulut Oto-Kayıt & Kalıcı Yedekleyici

## Bilgisayarımı (PC) Kullanır mı?
- **Kendi bilgisayarınızda (`python app.py`) çalıştırırsanız:** Hafif web arayüzünü ve aktifken seçtiğiniz Telegram/Google Drive yedeklemelerini kendi PC'niz üzerinden yürütür. (Yayıncıyı **"Bulut Oto-Kayıt"** listesine aldığınızda yayın kaydı karşı sunucuda yapıldığı için diskinizde 0 MB yer kaplar.)
- **Aşağıdaki ücretsiz bulut sunuculardan birine kurarsanız:** Bilgisayarınızı **%0 kullanır**. Bilgisayarınız günlerce kapalı kalsa bile site ve 7/24 oto-yedekleyici bulutta kesintisiz açık kalır.

---

## Ücretsiz 7/24 Kesintisiz Yayınlama (3 Seçenek)

### 1. Hugging Face Spaces (Ücretsiz 16 GB RAM · En Kolay)
1. [huggingface.co/new-space](https://huggingface.co/new-space) üzerinden **Docker -> Blank** seçip yeni bir Space oluşturun (**Private** önerilir).
2. Bu klasördeki tüm dosyaları Space deposuna yükleyin (`README.md` içindeki HF Spaces YAML ayarları hazırdır, `Dockerfile` non-root UID 1000 ile tam uyumludur).
3. Space **Settings -> Variables & Secrets** kısmına isteğe bağlı olarak `SESTOMPE_ADMIN_PASS`, `TG_BOT_TOKEN`, `TG_CHAT_ID` vb. ekleyin (veya açılan siteden **Kalıcı Arşiv** sekmesinden girin).
4. Space linkinizi (ör. `https://kullanici-sestompe.hf.space`) GitHub deponuzun **Settings -> Secrets and variables -> Actions** bölümüne `SESTOMPE_URL` adıyla ekleyin. Projeye ekli `.github/workflows/keepalive.yml` her 10 dakikada `/health` adresine istek atarak sunucuyu uyanık tutar.

### 2. Oracle Cloud Always Free VPS (Ömür Boyu Uykusuz 7/24)
Ücretsiz Ubuntu VM üzerinde uyuma süresi olmadan çalışır ve `/data` kalıcı diski korunur:
```bash
cp .env.example .env
docker compose up -d --build
```

### 3. Render (Tek Tıkla Docker)
Projede hazır `render.yaml` bulunur. GitHub deponuzu Render'a bağlayın ve `.github/workflows/keepalive.yml` için `SESTOMPE_URL` sırrını tanımlayın.
