# NetPulse-DNS nihai deney karşılaştırması

P6-v1 mevcut P6'dır. P6-v0 yalnız belirsizlik cezasını çıkarır. İki varyant da aynı risk terimini ve sağlık/ısınma kurallarını kullanır.

Başarısız tüm istekler birleşik maliyete 1.000 ms olarak girer. Ortalama, medyan ve P95 sütunları yalnız başarılı HTTP sürelerine aittir.

## Bulgular

İki yeni tohumla altı 180 saniyelik koşul ve iki 60 saniyelik tek-rota kontrolü yürütüldü. Nominal istemci süresi 38 dakika, plan yazımından son yetkili kayıt dışa aktarımına kadar geçen süre 42 dakika 47 saniye. 14 koşuda 10.538 istemci isteği, 1.341 yetkili karar ve 1.224 tam probe turu doğrulandı. 165 hatanın tamamı arıza fazlarında olumlu DNS yanıtından sonra gerçekleşti. Dinamik jitter fazlarının ve arızanın komut ve etkili zamanları ayrı JSONL kayıtlarındadır. [Dondurulmuş plan](../plan.json)

- **Dinamik dalgalanma.** Sabit 5 sn altında P6-v1/P6-v0 P95 değerleri ilk tohumda **72,10/89,84 ms**, ikincide **66,21/113,47 ms**. Her rota her tekrarda 29 yetkili sorgu yaptı. V1'in belirsizlik terimi bu koşulda kuyruk gecikmesini düşürdü. Ortalama gecikmede fark aynı tutarlılıkla görülmedi. Ortak TTL modunda havuz P95 v1 için **72,98**, v0 için **139,68 ms** oldu. Sorgu sayıları **13/12**.
- **Eşit ortalamalı durağan negatif kontrol.** A ve B için aynı NetEm parametreleri ve farklı gecikme dizileri kullanıldı. Ölçülen A/B probe TTFB ortalamaları sırasıyla **27,71/27,04** ve **27,38/24,84 ms**. Ortak TTL modunda v1/v0 P95 değerleri **79,21/76,69 ms**, yetkili sorgu sayıları **32/12**. V1 daha fazla sorgu karşılığında P95 avantajı göstermedi. Birleşik ortalama v1 için 57,95, v0 için 58,57 ms idi.
- **Arıza ve başarısızlık yanlılığı.** Erken fazda P6-v1 ortak TTL'nin başarılı HTTP P95'i **26,29 ms**, aynı politikanın 5 sn rotasında **112,21 ms** idi. Ancak ortak TTL rotasında **20/290** istek başarısız oldu, sabit rotada **11/290**. 1.000 ms ceza ile birleşik maliyet **90,78/68,51 ms** oldu. Ortak TTL rotaları erken fazda A yeniden erişilebilir olana kadar cache'deki A'yı kullandı. Geç fazda iki ortak rota da **12/290** hata aldı ve yaklaşık **8,44 sn** sonra alternatif yanıt gözlendi.
- **Rota etkileşimi.** İki eşleşmede de paylaşımlı HTTP ve DNS P95 tek-rota ölçümünden yüksekti. Farklı koşu sırası da ölçümü etkileyebilir. Bu sınırlı kontrol, eşzamanlı iş yükünün etkisini göz ardı etmeyi desteklemiyor. Ana kıyaslar aynı paylaşımlı iş yükünde yapıldı.
- **P6-v2 kararı.** Fark gürültüsünü önceki iki arşivden ayrı ayrı kestirerek yapılan çevrimdışı değerlendirmede v2, aynı 36 aday kararının hiçbirinde v0'dan ayrılmadı. V2 etkinleştirilmedi. V0/v1 sonuçları v2'nin canlı performansını ölçmüyor. İki tekrar ve tek Docker ağındaki gözlemler istatistiksel üstünlük iddiası için yeterli değil. [Çevrimdışı teşhis](../diagnosis/RAPOR.md)

## Senaryo tabloları

| Senaryo | Rota | Ort. / medyan / P95 (ms) | Hata % | DNS / 100 | HTTP geçişi | Birleşik (ms) | Pareto |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| Kararlı | P4 · 5 sn | 23,67 / 23,15 / 27,59 | 0,00 | 20,00 | 0 | 23,67 | Evet |
| Kararlı | P4 · kural | 23,71 / 23,18 / 28,28 | 0,00 | 4,14 | 0 | 23,71 | — |
| Kararlı | P6-v1 · 5 sn | 23,72 / 23,15 / 27,89 | 0,00 | 20,00 | 0 | 23,72 | — |
| Kararlı | P6-v0 · 5 sn | 23,75 / 23,21 / 27,77 | 0,00 | 20,00 | 0 | 23,75 | — |
| Kararlı | P6-v1 · ortak | 23,70 / 23,28 / 27,53 | 0,00 | 4,14 | 0 | 23,70 | Evet |
| Kararlı | P6-v0 · ortak | 23,79 / 23,39 / 28,47 | 0,00 | 4,14 | 0 | 23,79 | — |
| Yakın performans | P4 · 5 sn | 74,10 / 73,60 / 77,78 | 0,00 | 20,00 | 0 | 74,10 | — |
| Yakın performans | P4 · kural | 73,92 / 73,30 / 77,36 | 0,00 | 4,14 | 0 | 73,92 | — |
| Yakın performans | P6-v1 · 5 sn | 74,07 / 73,38 / 78,03 | 0,00 | 20,00 | 0 | 74,07 | — |
| Yakın performans | P6-v0 · 5 sn | 73,96 / 73,33 / 78,15 | 0,00 | 20,00 | 0 | 73,96 | — |
| Yakın performans | P6-v1 · ortak | 74,10 / 73,37 / 78,22 | 0,00 | 4,14 | 0 | 74,10 | — |
| Yakın performans | P6-v0 · ortak | 73,83 / 73,24 / 77,51 | 0,00 | 4,14 | 0 | 73,83 | Evet |
| Dalgalanma | P4 · 5 sn | 61,27 / 62,19 / 111,75 | 0,00 | 20,00 | 8 | 61,27 | — |
| Dalgalanma | P4 · kural | 65,63 / 62,71 / 113,86 | 0,00 | 7,59 | 6 | 65,63 | — |
| Dalgalanma | P6-v1 · 5 sn | 60,31 / 62,19 / 69,13 | 0,00 | 20,00 | 14 | 60,31 | Evet |
| Dalgalanma | P6-v0 · 5 sn | 60,63 / 62,08 / 109,26 | 0,00 | 20,00 | 21 | 60,63 | — |
| Dalgalanma | P6-v1 · ortak | 61,46 / 62,44 / 72,98 | 0,00 | 4,48 | 4 | 61,46 | Evet |
| Dalgalanma | P6-v0 · ortak | 73,73 / 64,45 / 139,68 | 0,00 | 4,14 | 3 | 73,73 | Evet |
| Eşit ortalamalı jitter | P4 · 5 sn | 58,27 / 58,16 / 79,09 | 0,00 | 20,00 | 16 | 58,27 | — |
| Eşit ortalamalı jitter | P4 · kural | 57,73 / 57,72 / 78,55 | 0,00 | 14,48 | 10 | 57,73 | Evet |
| Eşit ortalamalı jitter | P6-v1 · 5 sn | 58,01 / 57,92 / 78,15 | 0,00 | 20,00 | 24 | 58,01 | — |
| Eşit ortalamalı jitter | P6-v0 · 5 sn | 59,70 / 58,78 / 82,90 | 0,00 | 20,00 | 28 | 59,70 | — |
| Eşit ortalamalı jitter | P6-v1 · ortak | 57,95 / 58,14 / 79,21 | 0,00 | 11,03 | 14 | 57,95 | Evet |
| Eşit ortalamalı jitter | P6-v0 · ortak | 58,57 / 58,54 / 76,69 | 0,00 | 4,14 | 3 | 58,57 | Evet |
| Arıza | P4 · 5 sn | 28,65 / 23,28 / 111,58 | 3,79 | 20,00 | 4 | 65,49 | Evet |
| Arıza | P4 · kural | 23,37 / 23,05 / 26,01 | 6,90 | 4,14 | 0 | 90,73 | Evet |
| Arıza | P6-v1 · 5 sn | 31,79 / 23,26 / 112,21 | 3,79 | 20,00 | 4 | 68,51 | — |
| Arıza | P6-v0 · 5 sn | 31,81 / 23,25 / 112,31 | 3,79 | 20,00 | 4 | 68,53 | — |
| Arıza | P6-v1 · ortak | 23,43 / 22,93 / 26,29 | 6,90 | 4,14 | 0 | 90,78 | — |
| Arıza | P6-v0 · ortak | 23,59 / 23,23 / 26,68 | 6,90 | 4,14 | 0 | 90,93 | — |
| Arıza · geç faz | P4 · 5 sn | 30,51 / 23,35 / 112,81 | 4,14 | 20,00 | 4 | 70,63 | — |
| Arıza · geç faz | P4 · kural | 40,02 / 23,54 / 113,88 | 4,14 | 4,14 | 4 | 79,74 | Evet |
| Arıza · geç faz | P6-v1 · 5 sn | 30,47 / 23,32 / 113,02 | 4,14 | 20,00 | 4 | 70,59 | — |
| Arıza · geç faz | P6-v0 · 5 sn | 30,34 / 23,31 / 112,10 | 4,14 | 20,00 | 4 | 70,46 | Evet |
| Arıza · geç faz | P6-v1 · ortak | 40,04 / 23,53 / 113,51 | 4,14 | 4,14 | 4 | 79,76 | — |
| Arıza · geç faz | P6-v0 · ortak | 40,09 / 23,56 / 113,80 | 4,14 | 4,14 | 4 | 79,81 | — |

## Arıza ve rota yükü

Süre, fiziksel duruştan sonra başlayan ilk başarılı alternatif HTTP isteğinin bitişine kadardır. UP öncesindeki geçiş ile koşu sonuna kadar gözlenen geçiş ayrı verildi.

| Faz | Tohum | Rota | UP öncesi ilk alternatif (sn) | Koşu sonuna kadar ilk alternatif (sn) |
| --- | ---: | --- | ---: | ---: |
| Arıza | 196613 | P4 · 5 sn | 4,46 | 4,46 |
| Arıza | 196613 | P4 · kural | — | — |
| Arıza | 196613 | P6-v1 · 5 sn | 4,46 | 4,46 |
| Arıza | 196613 | P6-v0 · 5 sn | 4,46 | 4,46 |
| Arıza | 196613 | P6-v1 · ortak | — | — |
| Arıza | 196613 | P6-v0 · ortak | — | — |
| Arıza · geç faz | 196613 | P4 · 5 sn | 8,44 | 8,44 |
| Arıza · geç faz | 196613 | P4 · kural | 8,44 | 8,44 |
| Arıza · geç faz | 196613 | P6-v1 · 5 sn | 8,44 | 8,44 |
| Arıza · geç faz | 196613 | P6-v0 · 5 sn | 8,44 | 8,44 |
| Arıza · geç faz | 196613 | P6-v1 · ortak | 8,44 | 8,44 |
| Arıza · geç faz | 196613 | P6-v0 · ortak | 8,44 | 8,44 |
| Arıza | 262147 | P4 · 5 sn | 10,67 | 10,67 |
| Arıza | 262147 | P4 · kural | — | — |
| Arıza | 262147 | P6-v1 · 5 sn | 10,67 | 10,67 |
| Arıza | 262147 | P6-v0 · 5 sn | 10,67 | 10,67 |
| Arıza | 262147 | P6-v1 · ortak | — | — |
| Arıza | 262147 | P6-v0 · ortak | — | — |
| Arıza · geç faz | 262147 | P4 · 5 sn | 8,43 | 8,43 |
| Arıza · geç faz | 262147 | P4 · kural | 8,43 | 8,43 |
| Arıza · geç faz | 262147 | P6-v1 · 5 sn | 8,44 | 8,44 |
| Arıza · geç faz | 262147 | P6-v0 · 5 sn | 8,44 | 8,44 |
| Arıza · geç faz | 262147 | P6-v1 · ortak | 8,43 | 8,43 |
| Arıza · geç faz | 262147 | P6-v0 · ortak | 8,44 | 8,44 |

Kararlı senaryodaki ilk 49 istek ile aynı tohumlu tek-rota kontrolü eşleştirildi. Bu kontrol yalnız kararlı P6-v1 sabit TTL rotasını kapsar.

| Tohum | Paylaşımlı / tek-rota HTTP P95 (ms) | Paylaşımlı / tek-rota DNS P95 (ms) | Hata |
| ---: | ---: | ---: | ---: |
| 196613 | 29,51 / 24,51 | 10,28 / 4,44 | 0 / 0 |
| 262147 | 27,97 / 23,67 | 6,20 / 3,54 | 0 / 0 |

[Eşleşmiş farklar](nihai-eslesmis-farklar.csv) · [TTL dağılımı](ttl-dagilimi.csv) · [Pareto grafiği](nihai-pareto.svg) · [Arıza grafiği](05-ariza.svg) · [Arıza zamanları](ariza-zamanlari.csv)
[P6-v2 çevrimdışı teşhisi](../diagnosis/RAPOR.md)

## Teslim doğrulaması

98 otomatik test geçti. Ham kayıtlarda tüm yetkili DNS kararları doğru istemci DNS penceresi ve TTL ile eşleşti. Sabit TTL karşılaştırma rotalarında 5 saniye korundu. P6-v0 ve P6-v1 aday maliyetleri bağımsız olarak yeniden toplandı ve seçimler kayıtla eşleşti. Deney sonrası iki P6 rotasında yetkili DNS ve Unbound üzerinden toplam sekiz DNS/HTTP kontrolü başarılı oldu. Üç backend sağlıklı bırakıldı. NetEm kök kuralları ve yapay HTTP gecikmesi dosyası bulunmadı. Önceki deney klasörleri korunmuştur.
