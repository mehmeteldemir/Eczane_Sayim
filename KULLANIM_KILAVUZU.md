# Sayım — Eczane ve Medikal Stok Sayım Sistemi Kullanım Kılavuzu

**Sayım**, eczane ve medikal depolar için geliştirilmiş, yerel ağda internet bağlantısı olmadan çalışabilen, **İTS karekod (GS1 DataMatrix)**, **EAN/UPC** ve **iç barkodları** tanıyan çok kullanıcılı stok sayım ve karşılaştırma uygulamasıdır.

---

## İçindekiler

1. [Temel Özellikler](#1-temel-özellikler)
2. [Kurulum ve Başlatma](#2-kurulum-ve-başlatma)
3. [Kullanıcı Rolleri ve Yetkiler](#3-kullanıcı-rolleri-ve-yetkiler)
4. [Adım Adım Kullanım Akışı](#4-adım-adım-kullanım-akışı)
   - [Adım 1: Stok Listesi Yükleme](#adım-1-stok-listesi-yükleme-stok-yükleme)
   - [Adım 2: Sayım Oturumu Oluşturma ve Takip](#adım-2-sayım-oturumu-oluşturma-ve-takip-oturumlar)
   - [Adım 3: Barkod ve İTS Karekod Okutma](#adım-3-barkod-ve-i̇ts-karekod-okutma-sayım-ekranı)
   - [Adım 4: Raporlama ve Excel Çıktısı](#adım-4-raporlama-ve-excel-çıktısı-raporlar)
5. [Ürün Kataloğu, Kullanıcılar ve Sistem Yönetimi](#5-ürün-kataloğu-kullanıcılar-ve-sistem-yönetimi)
6. [Yapılandırma (`sayim_config.ini`)](#6-yapılandırma-sayim_configini)
7. [Sık Karşılaşılan Sorunlar ve Çözümleri](#7-sık-karşılaşılan-sorunlar-ve-çözümleri)

---

## 1. Temel Özellikler

- **İTS Karekod (GS1 DataMatrix) Desteği:** GTIN, seri numarası, LOT ve SKT bilgilerini otomatik ayrıştırır. Aynı sayım oturumunda aynı ilaç serisinin ikinci kez okutulmasını veritabanı düzeyinde engeller.
- **Düz Barkod ve İç Kod Desteği:** İlaç dışı ürünler (dermokozmetik, medikal, sarf vb.) için EAN-8/12/13/14 ve Code128 gibi iç barkodları adet girişiyle sayar.
- **Akıllı Excel / CSV Stok İçe Aktarma:** Farklı sütun adlarını otomatik tanır, hatalı satırları Excel raporu olarak verir ve kayıt öncesi önizleme (`dry_run`) sunar.
- **Canlı İlerleme ve Çevrimdışı Kuyruk:** Wi-Fi bağlantısı kopsa bile sayım cihazındaki okumalar tarayıcıda saklanır ve bağlantı geri geldiğinde tek tıkla sunucuya gönderilir.
- **5 Sekmeli Detaylı Excel Raporu:** Karşılaştırma, farklı çıkan ürünler, İlaç LOT & SKT analizi ve tüm ham okutmaları tek dosyada dışa aktarır.
- **Sıfır Dış Bağımlılık:** Arayüz tamamen yerel olarak sunulur; internet olmadan hızlı çalışır.

---

## 2. Kurulum ve Başlatma

### Gereksinimler
- **Python 3.10 veya üzeri** (3.12 önerilir)
- Bağımlılıkların kurulumu için proje klasöründe şu komutu çalıştırın:

```powershell
pip install -r requirements.txt
```

### Sunucuyu Çalıştırma

```powershell
python app.py
```

### İlk Kurulum ve Giriş
1. Veritabanı (`sayim.db`) ilk kez oluşturuluyorsa, program konsola tek seferlik bir **`admin`** şifresi yazar.
2. Tarayıcıdan **`http://127.0.0.1:5000`** adresini açın.
3. Konsolda gösterilen şifre ile giriş yapın. Güvenlik gereği sistem sizden **Şifre Değişikliği Gerekli** ekranında yeni bir şifre belirlemenizi ister.

### Yerel Ağdaki Diğer Cihazlardan Erişim
- Aynı Wi-Fi / yerel ağdaki telefon, tablet veya el terminallerinden bağlanmak için sunucu bilgisayarın yerel IP adresini öğrenin (`ipconfig` komutu ile IPv4 adresi, örn. `192.168.1.25`).
- Diğer cihazın tarayıcısına **`http://192.168.1.25:5000`** yazarak giriş yapabilirsiniz.

---

## 3. Kullanıcı Rolleri ve Yetkiler

| Menü / İşlem | Yönetici (`admin`) | Yetkili (`yetkili`) | Sayımcı (`sayimci`) |
|---|:---:|:---:|:---:|
| **Sayım Ekranı** (okutma, geri alma) | Evet | Evet | Evet *(varsayılan ekran)* |
| **Oturumlar** (açma, ekip/bölge atama, kilitleme) | Evet | Evet | Hayır |
| **Kapanmış Oturumu Tekrar Açma / Boş Oturum Silme** | Evet | Hayır | Hayır |
| **Canlı İlerleme İzleme** | Evet | Evet | Hayır |
| **Stok Yükleme ve İnceleme** | Evet | Evet | Hayır |
| **Kayıtlı Stok Silme** | Evet | Hayır | Hayır |
| **Raporlar ve Excel İndirme** | Evet | Evet | Hayır |
| **Ürün Kataloğu Düzenleme** | Evet | Evet | Hayır |
| **Kullanıcı Yönetimi** | Evet | Hayır | Hayır |
| **Sistem** (Yedekleme ve Audit Log) | Evet | Hayır | Hayır |

> **Not:** Güvenlik ayarları gereği sayımcılar diğer sayımcıların okumalarını ve (ayar değiştirilmediyse) sistemdeki stok miktarlarını göremez.

---

## 4. Adım Adım Kullanım Akışı

### Adım 1: Stok Listesi Yükleme (`Stok Yükleme`)

Eczane programınızdan aldığınız güncel stok listesini `.xlsx`, `.xlsm` veya `.csv` formatında yükleyin:

1. **1. Dosya Seç:** Dosyayı sürükleyip bırakın veya **Dosya Seç** butonuna tıklayın (varsayılan üst sınır 20 MB).
2. **2. Sütun Eşleştir:**
   - Program **Başlık Satırı**nı ve sütunları (*Barkod*, *Stok Miktarı*, *Ürün Adı*, *Grup*, *Alternatif Barkod*, *Ürün Türü*) otomatik tahmin eder.
   - Gerekirse açılır listelerden sütunları düzeltin, yüklemeye açıklayıcı bir **İçe Aktarma Adı** verin (örn. *Kasım 2026 Eczane Stoğu*) ve **Kontrol Et (Önizleme)** butonuna basın.
   - *İpucu:* Excel'de **Ürün Türü** sütunu varsa ve değeri `İlaç` olarak işaretliyse ürün otomatik olarak karekod zorunlu ilaç sınıfına alınır.
3. **3. Kontrol & Kaydet:**
   - Özet kartlarında geçerli ürün sayısını, toplam adedi, birleştirilen mükerrer barkodları ve varsa hatalı satırları görün.
   - Hatalı satır varsa **Hata Raporu** butonundan düzeltme listesini Excel olarak indirebilir veya **Hatalı Satırları Atla** kutusunu işaretleyip **Stoku Kaydet** ile devam edebilirsiniz.

Alt bölümdeki **Kayıtlı Stok Listeleri** tablosundan geçmiş yüklemelerin içeriğini **İncele** ile arayabilir; henüz bir oturuma bağlanmamış stokları (yönetici olarak) **Sil** ile kaldırabilirsiniz.

---

### Adım 2: Sayım Oturumu Oluşturma ve Takip (`Oturumlar`)

1. **Yeni Oturum** butonuna tıklayın.
2. Oturum adını yazın ve **Karşılaştırılacak Stok Kaydı** listesinden az önce yüklediğiniz stoku seçin (isterseniz **Stok bağlantısı yok** seçerek serbest sayım da açabilirsiniz).
3. **Sayım Ekibi ve Bölge Ataması** tablosundan sayıma katılacak kullanıcıları işaretleyip her birine raf/bölge (örn. *Ön raf*, *Soğuk zincir*, *Depo*) yazabilirsiniz. Hiç kimse işaretlenmezse oturum tüm sayımcılara açık olur.
4. **Oturumu Aç** dediğinizde sayımcılar kendi ekranlarında oturumu görmeye başlar.

#### Oturum Durumları
- **Açık:** Okutma ve düzeltme yapılabilir.
- **Kilitli:** Yeni okutma yapılamaz; yalnızca yönetici ve yetkililer kontrol/düzeltme yapabilir.
- **Kapalı:** Sayım sonlanmıştır; sayımcılar oturumu göremez. Kapanmış oturumu yalnızca **Yönetici (`admin`)** yeniden açabilir.

#### Canlı İlerleme
Oturum satırındaki **İlerleme** butonuna basarak anlık okutma sayısını, stok kapsama yüzdesini, SKT'si geçmiş/yaklaşan ilaç sayılarını ve kullanıcı bazlı performansı görebilir, **5 sn otomatik yenile** kutusunu açarak sayımı canlı izleyebilirsiniz.

---

### Adım 3: Barkod ve İTS Karekod Okutma (`Sayım Ekranı`)

Sayımcı giriş yaptığında doğrudan bu ekran açılır.

1. Üstteki **Aktif Sayım Oturumu** listesinden sayım yapılacak oturumu seçin (size özel bölge atanmışsa **Bölge / Raf** alanı otomatik dolar).
2. İmleç otomatik olarak **Barkod / İTS Karekod** kutusundadır; el terminali veya barkod okuyucuyla doğrudan okutun (okuyucu sonunda Enter gönderdiğinde otomatik kaydedilir).
   - *Okuyucu Notu:* Bazı okuyucular GS (ASCII 29) ayırıcısı yerine `Ctrl+]` veya `<GS>` gönderir; giriş alanı bunları otomatik destekler. Ayırıcı hiç yoksa sistem seri/LOT sınırını tahmin ederek uyarı notuyla kaydeder.
3. **İlaç ve Ürün Farkı:**
   - **İlaç (İTS Karekod):** Adet her zaman **1** olarak kaydedilir. Aynı seri aynı oturumda ikinci kez okutulamaz. İlaç olarak bilinen bir ürünün düz EAN barkodu okutulursa sistem reddeder ve karekod okutmanızı ister.
   - **İlaç Dışı Ürünler:** Okutmadan önce yan taraftaki **− / +** butonları veya hızlı **1 / 5 / 10** tuşlarıyla adet belirleyebilirsiniz. Okutmadan sonra adet güvenliğiniz için otomatik olarak `1`'e döner.

#### Geri Bildirim Renkleri ve Sesler
- **Yeşil:** Başarıyla kaydedildi (kısa onay sesi).
- **Sarı (Uyarı):** Kaydedildi ancak dikkat edilmesi gereken bir durum var — örn. SKT yakın (varsayılan 90 gün), SKT geçmiş (politika `uyar` ise), stok listesinde olmayan ürün veya standart dışı barkod (çift uyarı tonu).
- **Kırmızı (Hata):** Kaydedilmedi — örn. mükerrer seri, geçersiz barkod veya ilaçta düz barkod kullanımı (düşük hata tonu).
- Üst çubuktaki **Ses Açık / Ses Kapalı** butonundan sesleri dilediğiniz zaman kapatabilirsiniz.

#### Çevrimdışı (Offline) Çalışma
Okutma sırasında Wi-Fi veya sunucu bağlantısı kesilirse okutma kaybolmaz; tarayıcının yerel kuyruğuna alınır ve üstte **"Çevrimdışı kuyrukta gönderilmeyi bekleyen X okutma var"** uyarısı çıkar. Bağlantı geldiğinde **Şimdi Gönder** butonuna tıklayarak tüm bekleyen okumaları topluca aktarabilirsiniz.

#### Geri Alma ve Düzeltme
- En son yaptığınız okumayı tek tıkla silmek için **Son Okumayı Geri Al** butonunu kullanın.
- Alttaki **Son Okutmalarım** tablosundan arama yapabilir, ilaç dışı ürünlerin **Adet** bilgisini düzeltebilir veya **Sil** ile silebilirsiniz *(varsayılan ayarlarda sayımcılar yalnızca kendi son 30 dakikalık okumalarını değiştirebilir)*.

---

### Adım 4: Raporlama ve Excel Çıktısı (`Raporlar`)

1. Üstten raporlamak istediğiniz oturumu seçin (oturum kapalıyken de rapor alınabilir).
2. Üstteki 4 KPI kartından **Sayılma Oranı**, **Toplam Stok / Sayılan**, **Net Fark** ve **Fark Özeti**ni inceleyin.
3. Sekmeler arasında geçiş yapın:
   - **Karşılaştırma:** Tüm ürünlerin stok, sayılan, fark ve durum bilgileri. Durum haplarıyla (*Eksik*, *Fazla*, *Sayılmadı*, *Stokta yok*, *Tolerans*, *Eşit*) veya ada/barkoda göre anında filtreleyin.
   - **Farklılar:** Yalnızca stoğuyla uyuşmayan ürünleri fark büyüklüğüne göre sıralar.
   - **İlaç LOT & SKT:** Okutulan ilaçların LOT ve son kullanma tarihlerini kalan gün sayısı ve **Geçmiş / Yakın / Normal** rozetleriyle listeler.
4. **Excel Raporu İndir** butonuna tıklayarak 5 sekmeli biçimlendirilmiş Excel dosyasını indirin:
   - **Özet:** Oturum bilgileri, durum dağılımı ve SKT adet özetleri
   - **Karşılaştırma:** Tüm ürünlerin renk kodlu tam tablosu
   - **Farklılar:** Sadece eksik/fazla/sayılmayan/stok dışı kalemler
   - **İlaç LOT-SKT:** LOT ve SKT bazlı dağılım
   - **Okutmalar:** Tarih, kullanıcı, seri, LOT, SKT ve bölge içeren ham okutma listesi

---

## 5. Ürün Kataloğu, Kullanıcılar ve Sistem Yönetimi

### Ürün Kataloğu (`Ürün Kataloğu`)
- Sayım veya stok yükleme sırasında oluşan tüm ürünleri arayabilir ve tür filtreleyebilirsiniz.
- Bir ürünün yanındaki **Düzenle** butonuna tıklayarak adını, grubunu ve türünü (**İlaç** / **Ürün**) değiştirebilirsiniz.
- Aynı ürün için tedarikçi/koli kaynaklı **Alternatif Barkodlar** ekleyip kaldırabilirsiniz; alternatif barkod okutulduğunda sistem bunu otomatik olarak ana ürüne eşler.

### Kullanıcı Yönetimi (`Kullanıcılar` — Sadece Admin)
- **Yeni Kullanıcı** ile `sayimci`, `yetkili` veya `admin` hesabı açın. Şifre boş bırakılırsa sistem güvenli bir geçici şifre üretir ve kopyalanabilir pencerede gösterir.
- Kullanıcı ilk girişte geçici şifresini değiştirmek zorundadır.
- **Şifre Sıfırla** ilgili kullanıcının açık oturumlarını kapatır ve yeni geçici şifre üretir.
- 5 kez üst üste hatalı şifre girilen hesap 10 dakika kilitlenir; yönetici isterse **Kilidi Aç** ile kilidi anında kaldırabilir.
- Sistemde kalan son aktif yöneticinin yetkisi kaldırılamaz veya hesabı pasifleştirilemez.

### Sistem ve Yedekleme (`Sistem` — Sadece Admin)
- **Veritabanı Yedekleri:** **Şimdi Yedek Al** butonuyla sayım devam ederken bile veritabanının atomik yedeğini (`backups/sayim_YYYYMMDD_HHMMSS.db`) alabilir ve **İndir** ile bilgisayarınıza kaydedebilirsiniz.
- **İşlem Kayıtları (Audit Log):** Girişler, stok yüklemeleri, oturum değişiklikleri, okutma silme/düzeltme ve yedekleme gibi tüm kritik hareketleri kullanıcı/işlem arayarak inceleyebilirsiniz.

---

## 6. Yapılandırma (`sayim_config.ini`)

Varsayılan kuralları değiştirmek için [sayim_config.ini.example](file:///c:/Users/Mehmet/Desktop/Devam%20Eden%20Proje/Python/Sayım/sayim_config.ini.example) dosyasını aynı klasörde **`sayim_config.ini`** adıyla kopyalayın, düzenleyin ve sunucuyu yeniden başlatın.

| Ayar | Varsayılan | Açıklama |
|---|---|---|
| `port` | `5000` | Sunucunun dinleyeceği port numarası |
| `secret_key` | `degistir-beni` | Canlı ortamda rastgele uzun bir metinle değiştirin |
| `debug_errors` | `false` | Hata detaylarının istemciye gönderilip gönderilmeyeceği |
| `show_stock_to_counter` | `false` | `true` yapılırsa sayımcılar okutma sırasında sistem stoğunu görür |
| `require_datamatrix_for_drugs` | `true` | İlaç olarak işaretli ürünlerde düz barkodu engeller |
| `expired_policy` | `uyar` | SKT geçmiş ilaçlarda `uyar` veya `reddet` |
| `expiry_warn_days` | `90` | SKT yaklaşma uyarı eşiği (gün) |
| `undo_window_minutes` | `30` | Sayımcının kendi okumasını geri alma/düzeltme süresi (dk) |
| `stock_dup_policy` | `topla` | Stok Excel'inde aynı barkod tekrarı: `topla`, `son` veya `hata` |
| `diff_tolerance_qty` / `pct` | `0` / `0.0` | Raporda tolerans içi kabul edilecek adet veya yüzde farkı |
| `gs_aliases` | `<GS>,{GS},^],␝` | Okuyucuların GS (ASCII 29) yerine gönderdiği karakter dizileri |
| `serial_len_hints` | *(boş)* | GS gönderemeyen okuyucular için olası seri uzunlukları (örn. `12,14,16`) |
| `backup_keep` | `14` | Saklanacak en güncel yedek dosya sayısı |

---

## 7. Sık Karşılaşılan Sorunlar ve Çözümleri

- **`admin` şifresini unuttum:**
  Proje klasöründe `python reset.admin.py` komutunu çalıştırın; konsolda yeni bir geçici `admin` şifresi üretilir.
- **Karekod okutulurken "Ayırıcı (GS) yok; seri/LOT sınırı tahmin edildi" uyarısı alıyorum:**
  Barkod okuyucunuz ASCII 29 (GS) karakterini klavye emülasyonuyla iletmiyor olabilir. Okuyucunuzu `<GS>` veya `^]` ön/ara karakteri gönderecek şekilde ayarlayabilir ya da kullandığınız ilaç serilerinin uzunluklarını `sayim_config.ini` içindeki `serial_len_hints` ayarına ekleyebilirsiniz.
- **"Bu ürün ilaç: karekodu (DataMatrix) okutun" hatası çıkıyor ama ürün ilaç değil:**
  **Ürün Kataloğu** ekranından ürünü bulup **Düzenle** diyerek türünü **Ürün** olarak güncelleyin.
- **Telefon veya tabletten bağlanamıyorum:**
  Sunucu bilgisayar ile mobil cihazın aynı ağda olduğundan emin olun ve Windows Güvenlik Duvarı üzerinden `5000` (veya seçtiğiniz) TCP portuna yerel ağda izin verin.
- **Değişikliklerden sonra eski ekran veya hata görünüyor:**
  Açık kalmış önceki sunucu terminal penceresini kapatıp `python app.py` ile yeniden başlatın ve tarayıcıda sayfayı yenileyin (`Ctrl+F5`).
