# Tasarım notu: 200 tablo, kişisel veri, Oracle

Senaryo: aynı asistan, kişisel veri içeren 200 tabloluk bir Oracle veritabanı üzerinde çalışacak. Bugünkü mimari üç katmana ayrılıyor: sözdizimi ağacıyla doğrulama, salt okunur bağlantı ve iş kurallarını taşıyan semantik katman. Bu ayrım korunuyor; değişmesi gereken yerler aşağıda.

**1. Şema boyutu: tüm şema prompt'a sığmaz.** 200 tablonun tamamını her soruda prompt'a koymak hem maliyeti hem hata oranını artırır. Önerilen yapı iki aşamalı:
- İlk aşama, soruya uygun 5–10 tabloyu veya view'ı seçer. Seçim; tablo açıklamaları, sütun adları ve geçmiş soru–SQL örnekleri üzerinde gömme (embedding) araması ile yapılır.
- İkinci aşama, yalnızca bu alt şemayla SQL üretir.
- Asıl yatırım, iş alanlarına göre ayrılmış **semantik view'lardır** (ör. kart işlemleri, krediler). Bu projede view'lar doğruluğu değiştirmedi; 6 tabloda model ham tablolarla da doğru SQL yazdı. Ama SQL'i %43 kısalttı ve gecikmeyi azalttı (bkz. `docs/EVALUATION.md` §5). 200 tabloda ham şemayı modele anlatmak mümkün olmadığından view'ların değeri burada çok daha büyük olur.

*Ödünleşim:* Tablo seçimi yanlış yaparsa doğru SQL yazılamaz. Bunu azaltmak için seçici geniş tutulur (yüksek recall); düzeltme döngüsü "tablo bulunamadı" hatasında seçimi genişletir. Bunun bedeli daha uzun prompt'tur. View'ların bakım maliyeti de veri ekibine geçer.

**2. Güvenlik ve yetkilendirme: kontrol modelde değil veritabanında.**
- **Kimlik:** Sorgular uygulama hesabıyla değil, **kullanıcının kendi kimliğiyle** (proxy user) çalışır.
- **Erişim:** Tablo ve sütun erişimini Oracle'ın kendi mekanizmaları sınırlar: `GRANT`, Virtual Private Database / satır düzeyi güvenlik, Data Redaction. Bugünkü SQLite authorizer'ı bu katmanın küçük bir karşılığıdır.
- **Yazma koruması:** Hesap yalnızca `SELECT` yetkisine sahiptir. Uygulama tarafındaki AST doğrulaması ikinci savunma hattı olarak kalır.
- **Limitler:** Satır ve süre limitleri Oracle Resource Manager profilleriyle uygulanır.
- **Denetim:** Her soru, üretilen SQL ve kullanıcı birlikte loglanır.

*Ödünleşim:* Kullanıcı başına yetki, önbelleğe alınmış cevapların kullanıcılar arasında paylaşılmasını engeller ve bağlantı havuzunu karmaşıklaştırır. Buna karşılık yetki hatası LLM'in yanılmasına bağlı olmaz.

**3. Kişisel veri: modele giden veri en aza indirilir.**
- **Şema düzeyi:** Kişisel veri sütunları sınıflandırılır (TCKN, telefon, IBAN, adres…). Bunlar ya semantik view'lara hiç konmaz ya da maskelenmiş türevleriyle konur (ör. yaş grubu, il).
- **Cevap adımı:** Cevap üretilirken model satırları değil, **takma adlı** (pseudonymized) değerleri görür; gerçek değerler cevaba kodla geri yerleştirilir. Bu projede e-posta hiçbir zaman modele gitmiyor, ama isimler gidiyor. Bankada bu kabul edilmez.
- **Model barındırma:** Model ya kurum içinde barındırılır ya da veri saklamayan bir sözleşmeyle kullanılır. Ücretsiz bulut katmanı söz konusu olamaz.

*Ödünleşim:* Maskeleme, "Ayşe Yılmaz'ın son siparişi ne?" gibi isimle sorulan soruları zorlaştırır. Çözüm, isimden kimliğe eşlemeyi yetkili bir arama adımında yapmaktır; modelin bu eşlemeyi görmesi gerekmez. Bu ek bir adım ve ek gecikme demektir.

**4. SQL lehçesi.** Oracle'da `strftime` ve `LIMIT` yok. Bunların yerine `TO_CHAR`, `TRUNC`, `FROM_TZ … AT TIME ZONE 'Europe/Istanbul'` ve `FETCH FIRST n ROWS ONLY` kullanılır; Türkçe büyük/küçük harf için `NLS_SORT` gerekir. Önerilen yaklaşım:
- Saat dilimi ve iş kuralları semantik view'larda Oracle SQL'i olarak yazılır; modelin bu ayrıntıları bilmesi gerekmez.
- Doğrulama `sqlglot` ile `read="oracle"` kullanılarak yapılır; prompt'taki örnekler Oracle lehçesine çevrilir.
- Sorgu çalıştırılmadan önce `EXPLAIN PLAN` ile maliyeti kontrol edilir.

*Ödünleşim:* Model standart SQL yazıp `sqlglot` ile Oracle'a çevrilebilir. Ama çeviri, tarih işlemlerinde ve analitik fonksiyonlarda sessizce anlam değiştirebilir; doğrudan Oracle SQL ürettirmek daha güvenilirdir.

**5. Maliyet ve gecikme.** Bugün soru başına yaklaşık 6 saniye ve $0,013 harcanıyor: iki model çağrısı, yaklaşık 3.500 girdi token'ı. Azaltma yolları:
- Tablo seçimi prompt'u küçültür.
- Sabit prompt ön eki önbelleğe alınır.
- Doğrulanmış soru–SQL önbelleği tutulur.
- Tek sayılık cevaplarda ikinci çağrı şablonla değiştirilir.

*Ödünleşim:* Daha ucuz bir model maliyeti düşürür ama zor sorularda doğruluğu düşürebilir. Model seçimi bu repodaki değerlendirme setiyle ölçülerek yapılmalı.
