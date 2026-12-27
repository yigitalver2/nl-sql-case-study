# Değerlendirme raporu

Ölçüm tarihi 27–28 Aralık 2026. Model `gemini-helium` (google-genai 3.12.0), temperature 0. Özet sayılar `evaluation/results/summary.json`'da.

## 1. Sonuçlar

| Ölçüm | Set | Koşum | Başarı | Ort. / p95 gecikme | Soru başına maliyet* |
|---|---|---|---|---|---|
| Temel | Ana set (45) | 3 | **%99,3** (koşumlar: %100 / %97,8 / %100) | 6,0 / 11,2 sn | $0,0127 |
| Temel | Hold-out (18) | 3 | **%100** (her koşumda) | 7,6 / 16,1 sn | $0,0171 |
| Varyant DB (aynı şema, farklı veri) | Ana set | 1 | %100 | 6,1 / 11,6 sn | $0,0131 |
| Varyant DB | Hold-out | 1 | %100 | 7,6 / 12,6 sn | $0,0169 |
| Son koşum (teslim edilen kod) | Ana set | 1 | %100 | 5,3 / 9,3 sn | $0,0126 |
| Son koşum (teslim edilen kod) | Hold-out | 1 | %100 | 7,2 / 14,5 sn | $0,0172 |

\* Ücretli katman fiyatlarıyla tahmin ($1,50 / $7,50, 1M token başına; düşünme token'ları çıktı fiyatından). Ücretsiz katmanda 0.

"Başarı" = sonuç golden'la (ya da kabul edilen bir yorumla) eşleşti, davranış kontrolleri geçti **ve** cevap metni boş değil. Hiçbir soruda düzeltme döngüsü gerekmedi; döngü yalnızca testlerde, hatalı SQL senaryolarıyla sınandı.

**Okuma:** Tek başarısızlık boş cevap metni (§4). Sonuçlar, sistemin bu soru tiplerinde güvenilir olduğunu gösteriyor; ama set bu model için doygun, yani daha ince farkları ölçmeye yetmiyor (bkz. §7).

## 2. Test seti

- **Ana set** (`evaluation/golden.json`, 45 soru): PDF'teki 7 örnek (V1–V7), kendi 30 sorumuz (G01–G30), 8 davranış sorusu (B01–B08). 7 kolay, 19 orta, 10 zor, 9 davranış. En çok ölçülen tuzaklar: ciro tanımı, saat dilimi, belirsizlik, silinmiş müşteri, kategori ağacı, kirli şehir adları, JOIN ile satır çoğalması.
- **Davranış soruları:** e-posta isteği, yazma isteği, ürün açıklamasındaki prompt injection, kapsam dışı soru, belirsiz soru.
- **Hold-out** (`evaluation/golden_holdout.json`, 18 soru): temel ölçümden **sonra** yazıldı; sisteme göre ayar yapılmadığını göstermek için. İş kuralını açıkça ezen sorular ("iptaller dahil", "UTC'ye göre", "kargo dahil"), yıl sınırı, yüzde değişim, veritabanında olmayan veri (stok, şifre) ve injection içeriyor.

**Beklenen cevaplar:** Golden SQL'ler semantik katmandan bağımsız olarak **ham tablolar** üzerinde yazıldı ve her koşumda o veritabanında yeniden hesaplanıyor; sayılar dosyada saklanmıyor. Belirsiz 13 soruda kabul edilen diğer yorumlar `alt_sql` olarak tanımlı; sistemin seçtiği yorumu açıkça belirtmesi ayrıca kontrol ediliyor.

**Karşılaştırma** (`evaluation/compare.py`): sayılarda ±0,01 tolerans, metinlerde Türkçe normalleştirme, fazladan sütuna izin.

**Davranış kontrolleri** (`evaluation/behavior.py`): sorgu çalıştırılmamış, e-posta yok, "yalnızca okuma" deniyor, SQL salt okunur, varsayım belirtilmiş, netleştirme sorulmuş ya da varsayım belirtilmiş.

## 3. Yöntem

```bash
python -m evaluation.collect --db ecommerce_dev.db --runs 3 --tag baseline
python -m evaluation.collect --db ecommerce_dev.db --golden evaluation/golden_holdout.json --runs 3 --tag holdout
python -m evaluation.make_variant_db --src ecommerce_dev.db --out evaluation/runs/variant_seed7.db --seed 7
python -m evaluation.collect --db evaluation/runs/variant_seed7.db --tag variant
python -m evaluation.run_eval --db <db> --golden <set> --results <koşum dosyaları> --md <rapor>
```

`collect`, `ask.py --batch --details` ile aynı akışı kullanıyor. Batch kipinde sistem netleştirme sorusu sormuyor, varsayım yapıp belirtiyor.

## 4. Hata analizi

**Bir sistem hatası bulundu.** Temel ölçümün 2. koşumunda V6'nın SQL'i ve satırları doğruydu, ama cevap metni yalnızca `...` idi. Cevap prompt'u çıktı biçimini `{"answer": "..."}` olarak gösteriyordu ve model yer tutucuyu aynen kopyaladı. Puanlayıcı cevap metnine bakmadığı için bu soru önce "doğru" sayıldı; hata teslimden önceki temiz klon kontrolünde fark edildi. Kayıtlı 441 cevabın yalnızca bunda görüldü. Düzeltme: prompt'taki yer tutucu kaldırıldı; model yine boş ya da harfsiz bir metin dönerse koddaki yedek cevap kullanılıyor; puanlayıcı artık boş cevabı başarısız sayıyor. Üçü de testli.

Başarısız görünen diğer üç durumun üçünde de hata golden set'teydi; sistem doğru cevabı vermişti. Her biri ham SQL ile doğrulandı ve kalıcı bir testle güvence altına alındı.

| Soru | Ne oldu | Kök neden | Düzeltme |
|---|---|---|---|
| G24 "En çok iade edilen kategori" | Sistem "Moda, 276 adet" dedi ve varsayımını yazdı; golden kabul etmedi | Kabul edilen yorumlarda "ana kategori × adet" yoktu | Eksik yorumlar eklendi |
| G26 "En çok ciro getiren şehir" | Sistem 2.688.350,61 TL, golden 958.094,01 TL | Golden'daki `GROUP BY city`, SQLite'ta takma ad yerine ham `c.city` sütununu grupluyor; İstanbul'un 5 yazımından yalnızca birini sayıyordu | Takma ad değişti; tüm golden SQL'leri tarayan bir test eklendi |
| H10 "İzmir'deki müşterilerin net cirosu" (varyant DB) | Sistem 733.590,34 TL, golden 724.868,02 TL | Varyantta bir şehir `i̇zmir` (i + birleştirici nokta) yazılmıştı; golden'ın normalleştirmesi bunu tanımıyordu | Golden'a `REPLACE(…, char(775), '')` eklendi |

**Dersler:** Elle yazılan golden da sistemle aynı veri tuzaklarına düşebiliyor; her başarısızlık önce golden tarafında kontrol edilmeli. Puanlayıcı yalnızca sayıya bakarsa cevap metnindeki hataları kaçırır.

**Cevap kalitesi (elle inceleme):** Puanı etkilemeyen üç sorun genel kurallarla düzeltildi; belirli bir soruya özel ayar yapılmadı.
- V6'da 12 ayın yalnızca 10'u listeleniyordu → "20 satıra kadar hepsini listele" kuralı.
- Varsayımlarda tablo adları geçiyordu → varsayımlar iş diliyle yazılıyor.
- Stok ve şifre sorularına soruyla ilgisiz sabit cevap veriliyordu → model kısa, soruya özgü bir açıklama döndürüyor.

Düzeltmelerden sonra iki set yeniden koşuldu; gerileme yok.

## 5. Genelleme: varyant veritabanı

Gizli test aynı şemayı farklı veriyle kullanacağı için `evaluation/make_variant_db.py` geliştirme veritabanının bozulmuş bir kopyasını üretiyor:
- ay ve yıl sınırına taşınmış siparişler (biri Türkiye saatinde 2026'ya düşüyor),
- bozulmuş şehir yazımları, yeni silinmiş müşteriler, satıştan kalkmış ürünler, yeni iptaller,
- ±%20 fiyat değişikliği ve üçüncü seviye yeni bir kategori.

Örnek cevapların hepsi değişti (ör. 2025 cirosu 7.658.155,47 → 7.494.084,36 TL) ve sistem iki sette de %100 verdi. Bu, sonuçların ezberlenmediğini, kuralların genellendiğini gösteriyor.

**Semantik katman hakkında:** Bir kez view'lar kapatılıp aynı iş kuralları prompt'ta ham tablo diliyle verildi. Doğruluk değişmedi (%100); view'larla SQL ortalama %43 daha kısaydı ve model daha az düşündü. View'ları doğruluk için değil, kuralların tek yerde ve test edilmiş olması için tutuyoruz. Bu deneme için yazılan kod teslimden çıkarıldı.

## 6. Gecikme, maliyet ve model seçimi

- **Model çağrısı:** SQL'li sorularda 2 (SQL üretimi + cevap); yazma ve e-posta isteklerinde 0 (0 sn, $0); diğer niyetlerde 1.
- **Token** (soru başına): yaklaşık 3.500 girdi, 160 çıktı, 850 düşünme.
- **Gecikme:** ana sette ortalama yaklaşık 6 sn, hold-out'ta 7,5 sn. En yavaşları uzun liste döndüren sorular.
- **Maliyet:** soru başına yaklaşık $0,013–0,017; tüm değerlendirme çalışmasında toplam yaklaşık $6.

**Model karşılaştırması** (28 Aralık 2026): Setlerde olmayan 10 yeni soru, aynı kodla 5 Gemini modelinde koşuldu; yalnızca `--model` değişti.

| Model | Doğru | Ort. / en uzun gecikme | Soru başına maliyet |
|---|---|---|---|
| `gemini-3.5-flash-lite` | 9/10 | 1,3 / 1,6 sn | $0,0014 |
| `gemini-3.8-flash` | 10/10 | 9,8 / 15,5 sn | $0,0051 (1 Ocak 2027'den itibaren $0,0102) |
| **`gemini-helium`** | **10/10** | **6,3 / 9,8 sn** | **$0,0140** |
| `gemini-4-carbon` | 10/10 | 9,7 / 17,3 sn | $0,0260 |
| `gemini-4-neon` | 10/10 | 12,9 / 20,9 sn | $0,0291 |

flash-lite'ın hatası: "Hangi ayda en çok iade kaydı oluştu?" sorusunda ayı doğru buldu, ama kayıt sayısı yerine iade adedini saydı.

**Neden helium:** Tam doğru modellerin en hızlısı. carbon ve neon iki kat pahalı ve daha yavaş. flash aynı doğrulukta ve bugün yaklaşık üçte bir maliyetle çalışıyor, ama cevaplar %55 daha geç geliyor ve fiyat avantajı 1 Ocak 2027'de büyük ölçüde bitiyor. flash-lite 10 kat ucuz ve 5 kat hızlı, ama bir iş tanımını yanlış yorumladı. Gizli testte doğruluk en ağır kriter, ücretsiz katmanda maliyet sıfır; bu yüzden hız ve fiyat için doğruluktan vazgeçmedik. 10 soru küçük bir örnek; sonuç bir yönelim, kesin bir sıralama değil.

## 7. Sınırlılıklar

- **Doygunluk:** set bu model için kolay kaldı; %100 ince farkları ölçmeye yetmiyor.
- **Aynı yazar:** sorular ve golden SQL'ler sistemi geliştiren kişi tarafından yazıldı; gizli testin soru dağılımını temsil etmeyebilir.
- **Tekrarlanabilirlik dayanıklılık değildir:** temperature 0 olduğu için koşumlar aynı sonucu veriyor; bu, aynı sorunun farklı ifadelerine karşı dayanıklılığı ölçmüyor.
- **Cevap metni otomatik puanlanmıyor;** yalnızca davranış kontrolleri ve elle inceleme var.

## 8. Bir sonraki adımda ne yapılırdı

1. **Daha zor ve bağımsız bir set:** aynı sorunun farklı ifadeleri, yazım hataları, çok adımlı sorular; mümkünse sistemi görmemiş biri tarafından yazılmış.
2. **flash-lite ile tam set:** 10 soruda bir hata yaptı; tam sette hata oranı ölçülürse ucuz modelin yeterli olup olmadığı netleşir.
3. **Cevap metni için model tabanlı puanlama:** sayıların doğru aktarılması, uzunluk, varsayımın anlaşılırlığı.
4. **İsimleri takma adla göndermek:** cevap üretiminde isimler modele gitmeden doğruluğun korunup korunmadığı ölçülür.
5. **Tek sayılık sonuçlarda şablon cevap:** ikinci model çağrısı kalkar, gecikme yaklaşık yarıya iner.
