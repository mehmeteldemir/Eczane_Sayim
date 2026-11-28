# Sayım — Başka Bilgisayara Kurulum ve Taşıma Rehberi

Bu rehber, **Sayım** uygulamasını mevcut bilgisayarınızdan alıp başka Windows bilgisayarlara **aynı ayarlar ve aynı ürün kataloğu ile** eksiksiz kurmanız için hazırlanmıştır.

---

## 1. Bu Bilgisayarda Kurulum Paketi Oluşturma

Mevcut klasördeki `paket_olustur.bat` dosyası yalnızca çalışması gereken üretim dosyalarını temiz bir ZIP (`Sayim_Kurulum_Paketi.zip`) hâline getirir. Test dosyaları, önbellekler (`__pycache__`, `.pytest_cache`) ve eski loglar pakete alınmaz.

- **Standart (İnternetli kurulum için):** `paket_olustur.bat` dosyasına çift tıklayın:
  1. **Hazır ürün kataloglu veritabanı (`sayim.db`) pakete dahil edilsin mi?** → **`E`** (Varsayılan — 31.495 ürünlü temiz kataloğunuzla birlikte taşır; `H` seçerseniz karşı PC'de sıfırdan boş veritabanı oluşur).
  2. **İnternetsiz bilgisayarlar için offline paketler (`paketler/`) indirilsin mi?** → **`H`** (Varsayılan — dosya boyutunu küçük tutar, yeni bilgisayarda `kurulum.bat` kütüphaneleri internetten kurar).
- **İnternetsiz Bilgisayarlar İçin Tam Çevrimdışı Paket:** İkinci soruya **`E`** cevabını verin (veya terminalden `paket_olustur.bat --offline` çalıştırın). Tüm `.whl` kütüphane dosyaları `paketler\` klasörü içinde ZIP'e eklenir.
- **Otomatik Hızlı Paket (Sorusuz):** Komut satırından `paket_olustur.bat --auto` çalıştırabilirsiniz.

Oluşan **`Sayim_Kurulum_Paketi.zip`** dosyasını USB bellek, ağ paylaşımı veya bulut üzerinden yeni bilgisayara aktarın.

---

## 2. Yeni Bilgisayarda Python Kurulumu

Yeni bilgisayarda Python 3.10 veya üzeri (önerilen: **Python 3.12**) yüklü değilse:

1. [https://www.python.org/downloads/](https://www.python.org/downloads/) adresinden Windows yükleyicisini indirin.
2. Yükleyiciyi açtığınızda **en alttaki `"Add python.exe to PATH"` kutucuğunu MUTLAKA işaretleyin**.
3. **"Install Now"** butonuna tıklayıp kurulumu tamamlayın.

> Bilgisayarda zaten Python 3.10+ ve PATH ayarı varsa bu adımı atlayabilirsiniz.

---

## 3. Paketi Çıkarma ve Tek Tıkla Kurulum (`kurulum.bat`)

1. `Sayim_Kurulum_Paketi.zip` dosyasına sağ tıklayıp **Tümünü Ayıkla...** deyin ve kalıcı bir klasöre çıkartın (ör. `C:\Sayim`).
   - *Önerilmez:* Geçici `Temp` klasörü veya ZIP'in doğrudan içinden çift tıklayarak çalıştırmayın; mutlaka klasöre çıkartın.
2. Çıkarttığınız klasördeki **`kurulum.bat`** dosyasına çift tıklayın.
3. `kurulum.bat` sırasıyla şunları otomatik yapar:
   - Python 3.10+ sürümünü doğrular,
   - Klasör içinde izole **`venv`** sanal ortamı oluşturur (bilgisayardaki diğer Python projeleriyle çakışmaz),
   - `paketler\` klasörü varsa **internetsiz**, yoksa **internetten** gerekli tüm kütüphaneleri (`Flask`, `Waitress`, `Werkzeug`, `Pandas`, `OpenPyXL`, `Requests`) kurar,
   - `sayim_config.ini` yoksa örnek dosyadan oluşturur,
   - Veritabanı tablolarını ve performans indekslerini kontrol eder (`db.init_db()`),
   - Tüm modülleri doğrulayıp hazır bildirimi gösterir.

---

## 4. Uygulamayı Başlatma

Kurulum tamamlandıktan sonra iki başlatma seçeneğiniz vardır:

### Seçenek A — Sistem Tepsisinde Sessiz Çalıştırma (`baslat_tepsi.bat`) *(Önerilen)*
- Arka planda **Waitress** üretim sunucusunu çalıştırır; siyah komut penceresi açık kalmaz.
- Sağ alt köşedeki sistem tepsisi simgesine sağ tıklayarak şu işlemleri tek tıkla yapabilirsiniz:
  - **Sayım Ekranını Aç** (`http://127.0.0.1:5000`)
  - **Ağ Adresini Kopyala** (telefon/tablet/el terminali için yerel ağ URL'sini panoya kopyalar)
  - **Şimdi Veritabanı Yedeği Al**
  - **Windows Açılışında Başlat** (bilgisayar her açıldığında sunucu otomatik başlar)
  - **Sunucuyu Güvenli Kapat**

### Seçenek B — Konsol Penceresi ile Çalıştırma (`baslat.bat`)
- Sunucu günlüklerini canlı görmek veya hızlı test yapmak istediğinizde `baslat.bat` dosyasını kullanabilirsiniz. Açıldıktan 2 saniye sonra varsayılan tarayıcıda sayım ekranını otomatik açar.

---

## 5. Aynı Ağdaki Telefon, Tablet ve El Terminallerinden Erişim

1. Sunucu bilgisayarda **`ag_izni_ac.bat`** dosyasına çift tıklayın (Windows Güvenlik Duvarı üzerinde **Özel** ve **Etki Alanı** ağları için seçili porta gelen TCP izni verir; UAC yönetici onayı ister).
2. `baslat_tepsi.bat` tepsi simgesine sağ tıklayıp **"Ağ Adresini Kopyala"** deyin (veya `baslat.bat` konsolundaki `Ağ / Mobil : http://192.168.x.x:5000` adresini okuyun).
3. Aynı Wi-Fi / yerel ağa bağlı telefon, tablet veya el terminalinin tarayıcısına bu adresi yazarak oturum açın.

### HTTPS (Şifreli Bağlantı)

Şifreler ve oturum bilgileri ağda şifreli taşınsın diye HTTPS önerilir. Telefon kamerası ile tarama gibi tarayıcı özellikleri de yalnızca HTTPS'te çalışır.

1. `sayim_config.ini` dosyasının `[sayim]` bölümüne `https_enabled = true` ekleyin ve uygulamayı yeniden başlatın.
2. İlk açılışta `certs/` klasöründe kendinden imzalı bir sertifika otomatik üretilir (localhost ve bilgisayarın ağ IP'lerini kapsar). Adresler artık `https://192.168.x.x:5000` olur.
3. Tarayıcı ilk girişte **"Bağlantınız gizli değil"** uyarısı gösterir; **Gelişmiş → Siteye ilerle** diyerek bir kez onaylayın. Bu, sertifika kendinden imzalı olduğu için normaldir.
4. Bilgisayarın IP adresi değişirse `certs/` klasörünü silip uygulamayı yeniden başlatın; yeni IP için sertifika yeniden üretilir.
5. Kurumsal bir sertifikanız varsa `ssl_cert_file` ve `ssl_key_file` ayarlarıyla PEM dosyalarının yolunu verebilirsiniz.

---

## 6. Giriş Bilgileri, Şifre Sıfırlama ve Sıfır Kurulum

- **Mevcut `admin` şifresi ile taşınan kurulum:** Pakete `sayim.db` dahil edildiyse, mevcut `admin` hesabınız ve şifreniz ile **31.495 ürünlü kataloğunuz** aynen çalışır.
- **`admin` şifresini sıfırlamak isterseniz:** Proje klasöründe komut satırı açıp şu komutu çalıştırın; ekrana yeni tek seferlik şifre yazdırılır (ilk girişte yeni şifre belirlemeniz istenir):
  ```bat
  venv\Scripts\python.exe reset.admin.py
  ```
- **Tamamen sıfır veritabanı ile başlamak isterseniz:** `sayim.db` dosyasını silin (veya yeniden adlandırın) ve `kurulum.bat` dosyasını çalıştırın. Konsolda yeni `admin` kullanıcısının tek seferlik şifresi yazdırılır.

---

## 7. Port Değiştirme (`sayim_config.ini`) ve Sık Karşılaşılan Sorunlar

Varsayılan port `5000`'dir. Aynı bilgisayarda başka bir program 5000 portunu kullanıyorsa:
1. `sayim_config.ini` dosyasını Not Defteri ile açın.
2. `[sayim]` bölümünün altına `port = 5050` satırını ekleyin (veya var olanı değiştirin) ve kaydedin.
3. Ardından `ag_izni_ac.bat` dosyasını yeniden çalıştırın ve uygulamayı başlatın (`baslat.bat` ve `ag_izni_ac.bat` portu otomatik olarak `sayim_config.ini` içinden okur).

| Sorun | Nedeni | Çözüm |
|---|---|---|
| `Python 3.10 veya uzeri bulunamadi` | Python kurulu değil veya PATH eklenmemiş | Python 3.12 kurulumunda **"Add python.exe to PATH"** kutucuğunu işaretleyin |
| `baslat.bat` / `baslat_tepsi.bat` kütüphane hatası | `kurulum.bat` çalıştırılmadan başlatılmış | Önce `kurulum.bat` dosyasını çalıştırın |
| Başka cihazdan `http://192.168.x.x:5000` açılmıyor | Windows Güvenlik Duvarı engelliyor veya ağ profili "Ortak (Public)" | `ag_izni_ac.bat` çalıştırın; Windows ağ profilini **Özel (Private)** yapın |
| `pip install` hata veriyor (internet yok) | Çevrimdışı ortamda normal `requirements.txt` indirilemiyor | Paketi kaynak PC'de `paket_olustur.bat --offline` ile oluşturun (`paketler\` dahil) |
| `admin` şifresi unutuldu | Şifre bilinmiyor | `venv\Scripts\python.exe reset.admin.py` komutunu çalıştırın |
