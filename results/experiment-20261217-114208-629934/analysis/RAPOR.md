# NetPulse-DNS hedefli doğrulama

18 koşuda 9702 istemci isteği, 1405 yetkili karar ve 254 başarısız istek kaydedildi.
İstemci HTTP süresi yeni TCP bağlantısı ve gövde okumasını içeriyor.
İlk bayt süresi TCP bağlantısı kurulduktan sonra başlar. Gövde süresi HTTP başlıklarından sonra başlar.
Başarısız istekler gecikme özetleri dışında yer alır.

## P4 kural TTL ve P6

| Senaryo | P4 / P6 P95 (ms) | P4 / P6 hata | P4 / P6 yetkili sorgu |
| --- | ---: | ---: | ---: |
| Kararlı | 27,09 / 27,72 | 0 / 0 | 12 / 12 |
| Yakın performans | 78,13 / 79,13 | 0 / 0 | 12 / 12 |
| Dalgalanma | 90,32 / 80,24 | 0 / 0 | 25 / 12 |
| Ani değişim | 263,16 / 263,45 | 0 / 0 | 12 / 12 |
| Arıza | 26,06 / 26,66 | 30 / 30 | 12 / 12 |
| Arıza · geç faz | 114,26 / 113,76 | 18 / 18 | 12 / 12 |

## Kararlı ve yakın senaryoda istemci ölçüm aşamaları

Her koşuda P4 TTFB sabit ve P5 kural rotalarının A'ya yaptığı en uzun başarılı istek gösteriliyor. Sayılar eski istemci kayıtlarını geriye dönük olarak aşamalara ayırmaz.

| Senaryo | Tohum | Politika ve istek | TCP / ilk bayt / gövde / toplam HTTP (ms) |
| --- | ---: | --- | ---: |
| Kararlı | 104729 | P5 · kural · 1 | 16,00 / 14,22 / 1,45 / 31,87 |
| Yakın performans | 104729 | P4 · 5 sn · 1 | 71,72 / 36,74 / 0,85 / 109,76 |
| Kararlı | 130363 | P5 · kural · 1 | 20,46 / 12,79 / 0,47 / 33,93 |
| Yakın performans | 130363 | P5 · kural · 1 | 68,34 / 37,67 / 0,19 / 106,37 |
| Kararlı | 155921 | P5 · kural · 47 | 15,45 / 24,32 / 0,04 / 39,95 |
| Yakın performans | 155921 | P5 · kural · 1 | 69,66 / 38,57 / 0,05 / 108,48 |

## Arıza fazları

Kalan TTL, arıza öncesindeki son yetkili karardan hesaplanan yaklaşık süredir.

| Faz | Tohum | A durdu / DOWN oldu (istemci başlangıcından sn) | P6'nın adresi / kalan TTL (sn) | P1 / P2 / P6 HTTP hata |
| --- | ---: | ---: | ---: | ---: |
| Arıza | 104729 | 8,23 / 12,90 | A / 21,79 | 2 / 0 / 10 |
| Arıza · geç faz | 104729 | 54,25 / 58,95 | A / 7,00 | 5 / 5 / 6 |
| Arıza | 130363 | 8,26 / 12,50 | A / 21,75 | 2 / 0 / 10 |
| Arıza · geç faz | 130363 | 54,22 / 59,04 | A / 7,04 | 5 / 5 / 6 |
| Arıza | 155921 | 8,22 / 12,97 | A / 21,80 | 2 / 0 / 10 |
| Arıza · geç faz | 155921 | 54,22 / 58,97 | A / 7,04 | 5 / 5 / 6 |

## Tahmin doğruluğu

Tahmin karar anındaki Kalman TTFB düzeyidir. Sapma, gerçekleşen eksi tahmindir. Tam pencere hem probe hem istemci kayıt sınırı içinde biter. Hata ölçütleri başarılı probe'lara koşulludur. Tüm probe'lar başarısızsa gecikme hatası hesaplanmaz.

| Senaryo | Tam / eksik | Tam pencerelerde erişilemeyen probe | MAE / sapma (ms) | Hatasız pencere MAE / sapma (ms) |
| --- | ---: | ---: | ---: | ---: |
| Kararlı | 9 / 3 | 0/132 | 0,23 / 0,19 | 0,23 / 0,19 |
| Yakın performans | 9 / 3 | 0/133 | 0,16 / 0,01 | 0,16 / 0,01 |
| Dalgalanma | 9 / 3 | 0/121 | 4,83 / 2,99 | 4,83 / 2,99 |
| Ani değişim | 9 / 3 | 0/133 | 23,55 / 23,26 | 23,55 / 23,26 |
| Arıza | 9 / 3 | 18/133 | 0,29 / 0,02 | 0,40 / 0,06 |
| Arıza · geç faz | 9 / 3 | 9/133 | 0,28 / -0,14 | 0,12 / 0,02 |
| Tümü | 54 / 18 | 27/785 | 4,89 / 4,39 | 5,46 / 4,97 |

Kalıcı gecikme artışında ilk puanlanabilir pencerelerin MAE'si 69,87 ms (3 pencere), sonraki pencerelerin MAE'si 0,38 ms (6 pencere). Bu ayrım değişim anını içeren ufkun etkisini gösterir.

## DNS maliyeti duyarlılığı

Aşağıdaki sayılar aynı kaydedilmiş aday listelerinin yeniden puanlanmasından gelir. Başka TTL'lerin oluşturacağı yeni sorgu zamanları ve HTTP sonuçları ölçülmüş değildir.

| DNS maliyeti (ms·sn) | 5 sn | 10 sn | 15 sn | 30 sn | Kaydedilen karardan farklı sunucu |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 72 | 0 | 0 | 0 | 0 |
| 30 | 1 | 0 | 35 | 36 | 0 |
| 60 | 1 | 0 | 1 | 70 | 0 |
| 90 | 0 | 1 | 0 | 71 | 0 |

## Yorum ve sınırlamalar

P6 72 yetkili kararın 70'inde 30 saniye seçti. DNS maliyetini 60'tan 30 ms·sn'ye indiren çevrimdışı puanlama, 30 saniye seçimlerini 70'ten 36'ya düşürdü. Hiçbir puanlama seçilen sunucuyu değiştirmedi. Bu sonuç DNS maliyetinin bu kayıtlar üzerindeki etkisini gösteriyor. Yeni bir TTL ile oluşacak yük ve performans ayrıca ölçülmelidir.

Dalgalanmanın 155921 tekrarında sıra 126, A için t=31,26 sn'de 5 saniye TTL verdi. Önceki üç başarılı probe TTFB örneği 2,36, 0,80 ve 0,50 ms idi. Son örneğin TCP kurulumu 39,76 ms sürdü. Modelin 0,51 ms TTFB tahminine karşılık sonraki 5 saniyedeki başarılı probe ortalaması 34,87 ms oldu. Bu vaka kısa süreli TTFB düşüşüne modelin hızlı uyumunu gösteriyor. TCP ve HTTP TTFB ayrı bağlantı ölçümleri olduğu için aynı örnekteki iki süre birbirinin doğrulaması olarak kullanılamaz.

P6 ortak seçim dalgalanmada P4 kural TTL'ye göre hem P95'i hem sorgu sayısını düşürdü. Kararlı, yakın ve ani değişim koşullarında P4 kural TTL'nin P95'i daha düşüktü. Arıza hata sayıları eşitti. Geç arıza fazında hem P1 hem P2, yaklaşık 56,26. saniyede A'yı yayımladı. P2 bu kararı DOWN tespitinden önce verdi. Bu fazda üç tekrarda da görülen beşer hata sağlık kontrolünün önbellekteki yanıtı hemen geçersiz kılamadığını gösteriyor.

Kendini değerlendiren P6 için önce tahmin hatası ve erişilemezlik kaydı tutulması uygun. Ani bozulmada ilk ve sonraki pencerelerin MAE'si arasındaki fark, genel bir Kalman ağırlık sorunu yerine rejim değişimini işaret ediyor. Bu deneyler otomatik ağırlık ayarının ek yararını göstermiyor.

Tam pencerelerde hata ve erişilemezlik izleme ayrı tutulmalı. Aynı kayıtlarla ağırlık ayarlamak ve faydasını ölçmek genellenebilirlik sağlamaz. Önce bağımsız müdahale dizilerinde sabit politika referans alınmalı. Bir kez yayımlanan TTL mevcut cache kaydından geri alınamaz.

Tohumlar dalgalanma profilini etkiler. Eşzamanlı rotalar aynı laboratuvar yükünü paylaşır. Sonuçlar bu koşuların betimsel karşılaştırmasıdır.

## Son doğrulama

95 otomatik test geçti. 18 ayrı DNS süreç kimliği ve 956 tamamlanmış probe turu doğrulandı. Her yetkili karar bir istemci DNS penceresine ve yanıttaki TTL'ye eşleşti. 254 hatanın tamamı arıza fazlarında ve olumlu DNS yanıtından sonra oluştu. Docker sonunda üç uygulama ve yetkili DNS sağlıklıydı. Yetkili DNS ve Unbound üzerinden P6 için yapılan üçer DNS/HTTP isteği başarılı oldu. A, B ve C üzerinde kök NetEm kuralı veya yapay HTTP gecikme dosyası kalmadı. [Sabit koşu planı](../plan.json)

[Arıza grafiği](05-ariza.svg) · [Politika karşılaştırması](takip-karsilastirma.svg) · [İstemci aşamaları](istemci-asamalari.csv)
[P6 tahmini ve DNS maliyeti](takip-p6-tahmin-ve-duyarlilik.svg) · [TTL pencereleri](p6-pencereler.csv)
