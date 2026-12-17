# P6-v2 çevrimdışı karar teşhisi

**Karar.** P6-v2 çalışma zamanına eklenmedi. Eşzamanlı farklar ortak ölçüm gürültüsünü hesaba katmak için uygun veri sağlıyor. Ancak gürültüden ayrılan süreç varyansı iki arşiv arasında kararlı bulunmadı ve iki kestirimle yeniden puanlanan 36 kararın hiçbirinde v2 terimi P6-v0 seçimini değiştirmedi.

## Fark varyansı

Önceki iki arşivdeki 42 koşunun planı ve kayıtları okundu. Karşılaştırılabilir kararlı, yakın ve dalgalanma rejimlerindeki 18 koşu kestirimde kullanıldı. A–B, A–C ve B–C farkları yalnız aynı tamamlanmış turun iki başarılı TTFB örneğinden oluşturuldu. Isınma çıkarıldı. Dalgalanma için NetEm komutunun kaydedilmiş etkisinden sonra iki saniye beklenerek ölçüm serisi başlatıldı. Durum değişikliklerini durağan jitter ile birleştirmek, müdahale adımının büyüklüğünü süreç gürültüsü olarak sayabilirdi.

`V(k)` aynı koşuda `d(t+k)-d(t)` farklarının popülasyon varyansıdır. Aradaki eksik veya başarısız turlar ve monotonik zaman çizelgesindeki atlanmış periyotlar elendi. Bir koşunun sonuyla diğer koşunun başı birleştirilmedi. Aşağıdaki havuzlarda önce her fark kendi koşusu içinde oluşturuldu. `Δt=2 sn`.

| Arşiv | Rejim ve çift | n(1)/n(4) | V(1) / V(2) / V(4) (ms²) | V(4)/V(1) | Ham q_d (ms²/sn) |
| --- | --- | ---: | ---: | ---: | ---: |
| İlk 24 | Kararlı A–B | 16/7 | 0,724 / 0,444 / 0,577 | 0,797 | −0,016 |
| İlk 24 | Yakın A–B | 15/6 | 0,235 / 0,098 / 0,187 | 0,794 | −0,004 |
| İlk 24 | Dalgalanma A–B | 39/30 | 393,030 / 340,352 / 363,901 | 0,926 | −3,320 |
| Takip 18 | Kararlı A–B | 138/129 | 1,395 / 1,378 / 1,417 | 1,016 | 0,005 |
| Takip 18 | Yakın A–B | 139/130 | 0,189 / 0,184 / 0,180 | 0,949 | −0,002 |
| Takip 18 | Dalgalanma A–B | 129/120 | 451,033 / 420,262 / 568,034 | 1,259 | 21,992 |
| Takip 18 | Dalgalanma A–C | 129/120 | 448,302 / 422,116 / 568,892 | 1,269 | 22,469 |
| Takip 18 | Dalgalanma B–C | 129/120 | 0,714 / 0,760 / 0,720 | 1,008 | −0,001 |

`V(k)≈2R_d+q_d·k·Δt` doğrusu üç gecikme üzerinden eşit ağırlıkla kestirildi. Negatif eğimler teşhis için saklandı ve çevrimdışı Kalman hesabında sıfıra sınırlandı. Dalgalı A–B için ilk arşivden `R_d=182,88 ms²` ve `q_d=0`, takip arşivinden `R_d=188,57 ms²` ve `q_d=21,99 ms²/sn` çıktı. Yalnız üç gecikmeyle dalgalanmanın sürekli bir rastgele yürüyüşten, düzenli korelasyondan veya örneklem değişiminden geldiği kesinleşmiyor. Örneğin yeni arşivde A–B için V(2), V(1)'den düşük. Tekrar oranları 1,63, 0,81 ve 1,43. 1,2 sabit bir kabul eşiği olarak kullanılmadı. Gecikmeli farklar üst üste binerek aynı ölçümleri paylaşır. Örnek adetleri bağımsız gözlem sayıları değildir.

Takip yakın A–B fark artışının birinci gecikmedeki aşırı basıklığı 2,32, dalgalı A–B'ninki −0,13. İlk değer Gaussian ile uyuşmazlık için bir işaret, ikinci değer tek başına Gaussian doğrulaması değil. Ölçüm gürültüsü bağımsız ve süreç artışları sabit varyanslı olsaydı model beklenen varyansın artan ve doğrusal olmasını gerektirirdi. Kayıtlar bu varsayımları tüm rejimlerde desteklemiyor. [Tüm çiftler ve tekrarlar](ttfb-fark-varyansi.csv) · [TTFB fark serileri](ttfb-fark-serileri.csv) · [Varyans grafiği](ttfb-fark-varyansi.svg)

## Çevrimdışı karar ve gerçekleşen probe karşılaştırması

Takip arşivinin 36 kararına iki ayrı kalibrasyon uygulandı. Her adayın referansı, karar anında kayıtlı en düşük tahminli diğer hazır sunucuydu. (d_{ij}) doğrudan Kalman ile filtrelendi ve karar sonrasındaki örnekler maliyete sokulmadı. Normal pozitif-parça hesabının TTL penceresi ortalamasından başlangıç değeri çıkarıldı. Kayıttaki `μ+rτ/2+c_q/τ` korundu. İlk arşivle kalibrasyon arşivler arası bir kontrol, takip arşiviyle kalibrasyon ise örnek içi duyarlılık kontrolü. İkisinde de v0 ve varsayımsal v2 aynı sunucuya aynı TTL’yi verdi (36/36). Dalgalanmaya müdahale öncesindeki A/B profili yakın rejim örnekleriyle işlendi. Bu bir laboratuvar teşhis varsayımıdır ve çalışma zamanına taşınmadı.

Takip dalgalanmasının dokuz tam gözlem penceresinde yaklaşık gerçekleşen artım ortalaması **4,16 ms** oldu. İlk arşiv kalibrasyonu ortalama **0,00 ms**, takip kalibrasyonu **2,30 ms** öngördü. Ortalama mutlak hatalar sırasıyla **4,16 ve 2,24 ms**. Gerçekleşen değer, aynı tur pozitif farklarının pencere ortalamasından karar anındaki son eşleşmiş probe farkının pozitif kısmını çıkartır. Bu tanım tek gürültülü başlangıç ölçümüne duyarlıdır. Kayıt sonunda kapanmayan pencereler hata hesabına dahil edilmedi. Kararlı ve yakın rejimde puanlanabilen pencerelerde seçilen adayın gözlenen pozitif fark artımı sıfırdı.

Bu yeniden puanlama, farklı TTL'nin sonraki sorgu saatlerini ve erişilen sunucuyu nasıl değiştireceğini simüle etmez. İstemci P95'i, hata oranı veya DNS yükünde iyileşmeyi kanıtlamaz. [Kararlar ve tam probe pencereleri](p6-esik-oncesi-cevrimdisi.csv)
