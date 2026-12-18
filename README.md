# NetPulse-DNS

NetPulse-DNS, HTTP sunucusu seçimini DNS A yanıtları ve resolver önbelleği üzerinden inceleyen bir araştırma prototipidir. Docker laboratuvarındaki A, B ve C sunucularının gecikmesi ve erişilebilirliği düzenli ölçülür. İstemci, DNS yanıtında aldığı IP’ye doğrudan HTTP bağlantısı kurar.

## Mimari

```text
İstemci ── DNS ──► Unbound ── cache miss ──► Yetkili DNS (P1–P6)
   │                   │                          ▲
   │                   └─ A kaydı ve TTL          │ Tamamlanmış ölçüm turu
   │                                              │
   └────── HTTP ──► A / B / C ◄─ TCP ve HTTP ── Ölçüm servisi
```

Yerel Unbound, `lab.test` sorgularını yetkili DNS’e iletir ve önbellekteki TTL’nin kalan süresini bildirir. DNS adları aynı ölçüm turlarını paylaşır ve her adın politika durumu bağımsızdır. Ölçüm servisi üç sunucuyu paralel yoklar, tamamlanmış turları atomik olarak yayımlar ve son sekiz turu tutar. Sağlık durumu `UNKNOWN`, `UP` veya `DOWN` olabilir.

- **TCP bağlantı süresi**, ilk bağlantının kurulma süresidir.
- **HTTP TTFB**, ayrı HTTP bağlantısı kurulduktan sonra `/health` isteğinin gönderilmeye başlanması ile ilk yanıt baytının alınması arasındaki süredir. Sağlık başarısı HTTP 200, geçerli JSON ve beklenen sunucu kimliğini gerektirir.

| Politika | Ölçüm ve seçim |
| --- | --- |
| P1 | Tüm sunucular arasında Round Robin. Varsayılan `app.lab.test` rotası. |
| P2 | Güncel `UP` sunucular arasında Round Robin. |
| P3 | Son başarılı TCP bağlantı süresine göre seçim. `p3-ttfb` rotası HTTP TTFB kullanır. |
| P4 | EWMA ve sabit histerezis. `p4` TCP kullanır. `p4-fixed`, `p4-rule` ve `p4-ttl30` HTTP TTFB kullanır. |
| P5 | Aynı turdaki HTTP TTFB farklarından tek yönlü CUSUM. `p5` sabit, `p5-rule` kural tabanlı TTL kullanır. |
| P6-v1 | Mevcut P6 yöntemi. `p6` HTTP TTFB düzey tahmini, belirsizlik, risk ve sorgu maliyetinden sunucu ile TTL’yi birlikte seçer. `p6-fixed` ufku 5 saniyeye sabitler. |
| P6-v0 | Bileşen karşılaştırması. V1 ile aynı Kalman durumu, risk ve sağlık kurallarını kullanır. Maliyetten yalnız belirsizlik terimini çıkarır. `p6-v0-fixed` ufku 5 saniyeye sabitler. |

Tablodaki kısa rota adları `.lab.test` ile tamamlanır. **P6-v2** eşzamanlı TTFB farklarıyla çevrimdışı değerlendirildi. Arşivdeki test edilen kararları değiştirmediği için çalışma zamanı politikası olarak eklenmedi.

P4, yeni ölçüme EWMA’da 0,3 ağırlık verir. Uygun bir alternatif mevcut sunucudan %10’dan fazla iyiyse geçiş yapar. P5, geçmiş eşzamanlı farkların ölçeğini kullanarak yeni kazancı standartlaştırır ve birikim eşik değerini geçince aday değiştirir. P6, Kalman düzey filtresinde `R = 4 ms²` kullanır. Süreç gürültüsü `q`, ardışık TTFB örneklerinden kestirilir. Karar maliyeti
`J = μ + λ√(P + qτ/2) + rτ/2 + c_q/τ` biçimindedir. `P` karar anına taşınmış varyans, `r` ms/sn cinsinden risk, `c_q = 60 ms·sn` ise sorgu yükü katsayısıdır. V1 için `λ=1`, v0 için `λ=0`. Dinamik aday TTL’ler 5, 10, 15 ve 30 saniyedir. Kural tabanlı TTL, art arda dört başarılı ve kararlı ölçümde 30 saniye, diğer durumlarda 5 saniye verir.

## Kurulum ve demo

Depo kökünde, PowerShell ile çalıştırın. Python 3.11 veya üzeri, Docker Compose ve Linux konteynerleri gerekir. Windows’ta Docker Desktop’ın Linux motorunu kullanın.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev,analysis]"
python -m pytest -q

docker compose --profile tools config --quiet
docker compose --profile tools build
docker compose up -d --wait
docker compose run --rm --no-deps -e DNS_NAME=p1.lab.test client
docker compose run --rm --no-deps -e DNS_HOST=unbound -e DNS_NAME=p6.lab.test client
```

Yetkili DNS, ana makinede `127.0.0.1:1053/UDP`, Unbound ise `127.0.0.1:1153` üzerinden erişilebilir. Laboratuvar alt ağı `172.29.123.0/24` başka bir yerel ağla çakışırsa Compose, DNS ve Unbound ağ ayarları birlikte güncellenmelidir. Yetkili prototip UDP A sorgularını ve temel bölge yanıtlarını destekler. Resolver’ın TCP desteği ayrı bir katmandır.

Canlı izleme için `python tools/dashboard.py` komutunu çalıştırıp [127.0.0.1:8088](http://127.0.0.1:8088) adresini açın. Panel, Docker’daki DNS olay kaydını okur. Bir adın yeni kararlarını görmek için o ada sorgu gönderin. Arşiv görüntülemek için `--log <yetkili-kayit.jsonl>` kullanılabilir. Manuel NetEm kontrolü için `tools/netem.ps1` betiğinin `show`, `set` ve `reset` işlemleri vardır.

## Deney arşivleri ve yeniden analiz

Arşivler koşu planını, DNS/Unbound yapılandırma kopyalarını, istemci ve yetkili DNS JSONL kayıtlarını, müdahale zamanlarını, CSV tablolarını ve grafikleri içerir. Tohumlu kayıtlar `seed-*` altında, tohumsuz kayıtlar doğrudan deney dizinindedir.

| Arşiv | Tasarım | İstemci isteği | Yetkili karar |
| --- | --- | ---: | ---: |
| [İlk deney](results/experiment-20261215-171144-0904c0/analysis/RAPOR.md) | 24 koşu, P1–P6 ve TTL stratejileri | 5.220 | 899 |
| [Takip deneyi](results/experiment-20261217-114208-629934/analysis/RAPOR.md) | 18 uzun koşu, P6 tahmin pencereleri ve farklı arıza fazları | 9.702 | 1.405 |
| [Nihai deney](results/experiment-20261217-175322-46cce1/analysis/RAPOR.md) | 12 ana koşu ve iki tek-rota kontrolü, P4/P6-v0/P6-v1 | 10.538 | 1.341 |

Dinamik dalgalanma koşulunda P6-v1, eşit 5 saniye TTL altında v0’dan daha düşük P95 verdi. Durağan jitter kontrolünde dinamik v1 daha çok yetkili sorgu üretti ve P95 avantajı göstermedi. Erken arızada yalnız başarılı isteklerin P95’i hataları gizleyebildiği için gecikme, başarısızlık oranı ve 1.000 ms hata cezası içeren birleşik maliyet ayrı raporlandı. Az sayıda tekrar ve ortak Docker ağı, sonuçların genellenmesini sınırlar.

Mevcut arşivleri analiz etmek için Docker başlatmak gerekmez. Aşağıdaki komutlar sonuçları ayrı bir dizine yazar. Analiz aracı bulunmayan senaryolara özgü grafikleri atlar ve oluşturduğu özeti `OTOMATIK-OZET.md` adıyla kaydeder.

```powershell
python tools/analyze.py results/experiment-20261215-171144-0904c0 --output results/yeniden-analiz/ilk
python tools/analyze.py results/experiment-20261217-114208-629934 --output results/yeniden-analiz/takip
python tools/analyze.py results/experiment-20261217-175322-46cce1 --output results/yeniden-analiz/nihai
```

Eşzamanlı TTFB farkları, gecikmeli varyans ve varsayımsal P6-v2 kararları için arşiv teşhisi:

```powershell
python -m tools.diagnose_pairs results/experiment-20261215-171144-0904c0 `
  results/experiment-20261217-114208-629934 results/yeniden-analiz/p6-teshis --plot
```

[P6-v2 teşhis raporu](results/experiment-20261217-175322-46cce1/diagnosis/RAPOR.md), çevrimdışı karşılaştırmanın kapsamını ve sınırlarını açıklar.

### Yeni bir deney koşusu

Docker imajları hazır ve mevcut yapay gecikme kuralları temizken aşağıdaki profiller kullanılabilir. Çalıştırıcı her koşu için yeni politika durumu ve resolver önbelleğiyle başlar. Kayıtları zaman damgalı yeni bir `results/experiment-*` dizinine yazar.

```powershell
python tools/experiment.py all --interval 1.25 --http-timeout 1 `
  --seeds 104729 130363 155921 `
  --routes p1.lab.test p2.lab.test p3.lab.test p4.lab.test p5.lab.test p6.lab.test `
    p4-fixed.lab.test p4-rule.lab.test p5-rule.lab.test p6-fixed.lab.test
python tools/experiment.py followup --seeds 104729 130363 155921 --interval 1.25 --http-timeout 1
python tools/experiment.py final --seeds 196613 262147 --interval 1.25 --http-timeout 1
```

`stable` veya `jitter` gibi tek bir senaryo da seçilebilir. İstemci kayıtlarında `http_ms` toplam HTTP süresidir. Yeni kayıtlarda TCP, HTTP ilk bayt ve gövde okuma süreleri ayrı alanlarda yer alır. Resolver isabeti, aynı ad ve istemci sorgu penceresinde yetkili karar görülmeyen olumlu DNS yanıtından çıkarılır.
