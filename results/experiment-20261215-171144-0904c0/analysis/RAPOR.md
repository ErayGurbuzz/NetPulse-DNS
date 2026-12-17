# NetPulse-DNS nihai deney raporu

## Protokol

Üç NetEm tohumu 104729, 130363 ve 155921 olarak sabitlendi. Sekiz senaryonun her biri üç kez, toplam 24 koşuda çalıştırıldı. Tohumlar dalgalanma senaryosundaki NetEm rastgeleliğine uygulandı. Diğer senaryolar aynı müdahale zamanlarını ve gecikme profillerini kullandı. Nominal istek aralığı alan adı başına 1,25 sn, HTTP zaman aşımı 1 sn idi.

Her koşu yeni DNS süreci, yeni politika durumu ve boş Unbound önbelleğiyle başladı. İstemci her HTTP isteği için yeni bağlantı açtı. P4 sabit/kural, P5 kural, P6 sabit ve P6 ortak seçim aynı HTTP TTFB örneklerinden yararlandı. Değerlendirilen politika kodu `bf27dbe`, deney kayıt kodu `6da3e41` commit'indedir. Dondurulmuş plan ve yapılandırmalar sonuç klasöründedir.

**5220 DNS/HTTP denemesi**, **135 HTTP hatası** ve **899 yetkili DNS sorgusu** kaydedildi. Hataların tamamı arıza senaryosunda gerçekleşti. 5220 başarılı resolver yanıtından 4321 tanesinin istemci sorgu penceresinde yetkili sorgu yoktu. Bu yöntemle toplam isabet oranı %82,78 ve eşleşmeyen yetkili sorgu sayısı 0 oldu.

## P1–P6 ve TTL stratejileri

Tablo sekiz senaryodaki istekleri havuzlar. Gecikmeler yalnızca başarılı HTTP isteklerini içerir. P95 doğrusal enterpolasyonla hesaplandı. Sabit 30 sn P4 yalnızca TTL senaryosunda yer aldığı için genel tabloya alınmadı.

| Politika | Ort. ms | Medyan ms | P95 ms | Hata | Hata % | Yetkili DNS | İsabet % | HTTP seçim değişimi |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| P1 | 132,92 | 113,39 | 264,81 | 0 | 0,00 | 114 | 77,78 | 90 |
| P2 | 132,57 | 113,08 | 264,19 | 0 | 0,00 | 114 | 77,78 | 87 |
| P3 · TCP | 99,60 | 93,19 | 262,06 | 14 | 2,73 | 114 | 77,78 | 26 |
| P4 · TCP | 103,64 | 111,16 | 262,31 | 14 | 2,73 | 114 | 77,78 | 16 |
| P5 · 5 sn | 107,65 | 107,44 | 263,13 | 14 | 2,73 | 114 | 77,78 | 18 |
| P6 · ortak | 132,66 | 88,34 | 264,60 | 21 | 4,09 | 31 | 93,96 | 7 |
| P4 · 5 sn | 94,78 | 109,20 | 262,12 | 14 | 2,73 | 114 | 77,78 | 18 |
| P4 · kural | 131,40 | 86,92 | 264,73 | 22 | 4,29 | 32 | 93,76 | 4 |
| P5 · kural | 132,12 | 85,32 | 264,97 | 22 | 4,29 | 32 | 93,76 | 4 |
| P6 · 5 sn | 94,13 | 111,36 | 262,63 | 14 | 2,73 | 114 | 77,78 | 24 |

P1 ve P2’nin seçim değişimleri doğal Round Robin döngüsünü içerir. Bu sayılar performans kararsızlığı göstergesi olarak kullanılmadı. Üç arıza koşusunda P1’in önbelleği, A’nın kapalı kaldığı örnekleme penceresinde B ve C adreslerine denk geldi.

## P6 ile P4 + kural TTL

| Senaryo | P4 ort. / P95 (ms) | P6 ort. / P95 (ms) | P4 / P6 hata | P4 / P6 yetkili DNS |
| --- | --- | --- | --- | --- |
| Kararlı | 32,08 / 33,02 | 32,05 / 34,56 | 0 / 0 | 3 / 3 |
| Dalgalanma | 63,31 / 98,75 | 68,59 / 99,75 | 0 / 0 | 6 / 6 |
| Yakın performans | 77,58 / 105,65 | 77,52 / 105,91 | 0 / 0 | 3 / 3 |
| Kademeli bozulma | 145,88 / 246,19 | 148,69 / 245,56 | 0 / 0 | 3 / 3 |
| Ani değişim | 207,57 / 265,49 | 204,18 / 266,34 | 0 / 0 | 3 / 3 |
| Arıza | 54,35 / 116,41 | 55,85 / 116,47 | 22 / 21 | 5 / 4 |
| Gray Failure | 173,25 / 228,08 | 173,05 / 227,30 | 0 / 0 | 3 / 3 |
| TTL karşılaştırması | 199,03 / 266,29 | 201,40 / 265,99 | 0 / 0 | 6 / 6 |

P6'nın P95'i daha düşük olan senaryolar Kademeli bozulma, Gray Failure, TTL karşılaştırması. P4 + kural TTL'nin P95'i daha düşük olan senaryolar Kararlı, Dalgalanma, Yakın performans, Ani değişim, Arıza. Havuzlanmış P6 ortalaması 132,66 ms ve P95'i 264,60 ms. P4 + kural TTL ortalaması 131,40 ms ve P95'i 264,73 ms.

Kararlı senaryonun her tekrarında iki politika da A’yı seçti. Buna rağmen 130363 tohumunda P4 kural TTL ile 249,8 ms, 155921 tohumunda P6 ile 241,5 ms süren tekil başarılı istekler gözlendi. Kısa koşulardaki P95 farklarını sunucu seçimine bağlamak için yeterli dayanak yoktur.

## Arıza, önbellek ve Gray Failure

| Tohum | A durduktan sonra DOWN (sn) | A başladıktan sonra UP (sn) |
| --- | --- | --- |
| 104729 | 4,73 | 4,07 |
| 130363 | 4,40 | 3,77 |
| 155921 | 4,00 | 3,31 |

| Politika | A DOWN iken alternatif HTTP gözlenen koşu | Tespitten sonra ilk alternatif medyanı (sn) | Yetkili karar → başarılı HTTP medyanı (sn) |
| --- | --- | --- | --- |
| P1 | 3/3 | 0,64 | 5,11 |
| P2 | 3/3 | 0,64 | 5,11 |
| P4 · kural | 1/3 | 2,39 | 0,11 |
| P6 · ortak | 1/3 | 1,14 | 0,12 |
| P4 · 5 sn | 3/3 | 1,89 | 0,12 |
| P6 · 5 sn | 3/3 | 1,90 | 0,11 |

Arıza tespiti, A'nın Docker tarafından durdurulmasından DOWN turunun yayımlanmasına kadar ölçüldü. Üstteki medyanlar, DNS yanıtı ve başarılı HTTP bitişi DOWN–UP penceresinde olan ilk alternatif isteği kullanır. P1 ve P2'nin B kaydı DOWN öncesinde verilmişti. Bu nedenle yaklaşık 5,11 saniyelik yetkili karar → HTTP süresi, istemcinin önbellekte aynı B kaydını kullanmaya devam ettiği süreyi de kapsar. Fiziksel duruştan sonra başlatılan ilk başarılı alternatif HTTP, üç tohumun sırasıyla P1 için 6,426 / 7,627 / 6,430 ve P2 için 6,426 / 7,627 / 6,431. saniyesinde tamamlandı. Bu zamanlar istemci başlangıcına göredir. [Arıza tablosu](ariza-zamanlari.csv)

Gray Failure sırasında A UP kaldı. Yapay gecikme etkisi görülen 30 örnekte medyan TCP 10,78 ms, HTTP TTFB 211,32 ms idi. Tablolardaki istemci HTTP süreleri yeni TCP bağlantısı, HTTP yanıtı ve gövde okumasını kapsar.

## TTL ve geçiş zamanları

TTL senaryosunda B'den gelen ilk başarılı HTTP yanıtının tamamlanma zamanı, istemci başlangıcından itibaren ölçüldü.

| Tohum | P4 · 5 sn | P4 · 30 sn | P4 · kural | P6 · ortak |
| --- | --- | --- | --- | --- |
| 104729 | 12,62 | 31,38 | 31,38 | 31,37 |
| 130363 | 12,62 | 31,37 | 31,38 | 31,39 |
| 155921 | 12,62 | 31,37 | 31,37 | 31,37 |

| Politika | Yetkili yanıtlarda TTL dağılımı (TTL: adet) | Karar → istemci DNS medyanı (ms) | Karar → HTTP medyanı (ms) |
| --- | --- | --- | --- |
| P4 · 5 sn | 5 sn: 114 | 1,99 | 113,66 |
| P4 · 30 sn | 30 sn: 6 | 3,30 | 115,26 |
| P4 · kural | 5 sn: 5, 30 sn: 27 | 2,27 | 114,05 |
| P5 · kural | 5 sn: 5, 30 sn: 27 | 1,96 | 113,75 |
| P6 · 5 sn | 5 sn: 114 | 2,06 | 113,02 |
| P6 · ortak | 10 sn: 1, 30 sn: 30 | 2,72 | 115,04 |

Bu medyanlar gerçek yetkili sunucu değişiminden sonra ilgili DNS yanıtı veya HTTP bağlantısı gözlenebilen olayları kapsar. Önbellek nedeniyle henüz yeni yetkili karar oluşmamış süre, arıza tespiti ve ilk alternatif bağlantı tablosunda görünür.

## Dosyalar

- Ham kayıtlar üst dizindeki `seed-*/` klasörlerinin `*-client.jsonl`, `*-authority.jsonl` ve `*-actions.jsonl` dosyaları.
- Tablolar [koşular](kosular.csv), [senaryolar](senaryolar.csv), [genel](genel.csv), [TTL](ttl-dagilimi.csv), [arıza](ariza-zamanlari.csv), [geçişler](yonlendirme-gecisleri.csv) ve [eşleşmiş farklar](p6-p4-eslesmis.csv).

### Grafikler

PNG dosyaları 300 DPI, SVG dosyaları vektöreldir. Grafiklerde ayrı tekrar olarak işaretlenen noktalar üç NetEm tohumuna aittir. Kutu ve ECDF grafikleri yalnızca başarılı istemci isteklerini içerir. P6 zaman grafiğinde yetkili DNS’in seçtiği TTL, resolver yanıtında kalan TTL’den ayrı gösterilir.

| Grafik | 300 DPI PNG | Vektörel SVG |
| --- | --- | --- |
| Ortalama ve P95 HTTP gecikmesi | [PNG](01-gecikme.png) | [SVG](01-gecikme.svg) |
| Başarısız HTTP istekleri | [PNG](02-basarisizlik.png) | [SVG](02-basarisizlik.svg) |
| Yetkili DNS sorgu yükü | [PNG](03-dns-yuku.png) | [SVG](03-dns-yuku.svg) |
| Sabit ve dinamik TTL | [PNG](04-ttl-karsilastirma.png) | [SVG](04-ttl-karsilastirma.svg) |
| Arıza ve toparlanma | [PNG](05-ariza.png) | [SVG](05-ariza.svg) |
| Gray Failure sırasında TCP ve HTTP TTFB | [PNG](06-gray-failure.png) | [SVG](06-gray-failure.svg) |
| P6 sunucu seçimi ve TTL | [PNG](07-p6-secim-ttl.png) | [SVG](07-p6-secim-ttl.svg) |
| DNS sorgu yükü ve HTTP gecikmesi | [PNG](08-odunlesim.png) | [SVG](08-odunlesim.svg) |
| P95 gecikme ısı haritası | [PNG](09-p95-isi-haritasi.png) | [SVG](09-p95-isi-haritasi.svg) |
| Başarılı HTTP gecikmesi kutu grafiği | [PNG](10-http-kutu-grafigi.png) | [SVG](10-http-kutu-grafigi.svg) |
| HTTP gecikmesi ECDF | [PNG](11-http-ecdf.png) | [SVG](11-http-ecdf.svg) |
| P4 kural TTL ve P6 ortak seçim | [PNG](12-p4-kural-p6-karsilastirma.png) | [SVG](12-p4-kural-p6-karsilastirma.svg) |
| P6’nın seçtiği TTL dağılımı | [PNG](13-p6-ttl-dagilimi.png) | [SVG](13-p6-ttl-dagilimi.svg) |

## Sınırlamalar

Kısa koşular tek bir Docker laboratuvarında, ortak üç backend ve tek bir resolver ile yapıldı. Mutlak süreler üretim performansını temsil etmez. Üç tekrar özellikle dalgalanmayı örnekler ve istatistiksel üstünlük testi oluşturmaz. Kısa aralıkta önbelleğe alınan uzun TTL, bozulma görülmeden önce verilmiş olabilir ve Unbound TTL dolana kadar adresi değiştirmeyebilir. Erken arıza hataları, sağlık algılama süresi ve önbellek süresi ayrı etkiler olarak ele alındı.
