# NetPulse-DNS

**Gecikme ve Erişilebilirlik Farkındalıklı DNS Tabanlı Dinamik Sunucu Yönlendirme Sistemi**

NetPulse-DNS, değişen ağ koşullarında istemcilerin uygun sunuculara DNS üzerinden yönlendirilmesini inceleyen deneysel bir araştırma projesidir.

Sunucu gecikmelerindeki değişimler, erişilebilirlik sorunları ve önbelleğe alınmış DNS yanıtlarının güncelliğini kaybetmesi istemci performansını düşürebilir. Bu çalışma, sunucu seçimi ile DNS kayıtlarının önbellekte kalma süresi (TTL) arasındaki ilişkiyi inceler. Docker tabanlı laboratuvarda üç HTTP sunucusunun gecikmesi ve erişilebilirliği düzenli olarak ölçülür. Yönlendirme politikaları kontrollü ağ koşullarında karşılaştırılır.

## Mimari

```mermaid
flowchart TD
    client["İstemci"]
    resolver["Unbound DNS Resolver"]
    cache["DNS önbelleği"]
    probe["Ölçüm servisi"]
    servers["A, B ve C HTTP sunucuları"]

    subgraph authoritative["Yetkili DNS sunucusu"]
        policies["P1–P6 yönlendirme politikaları"]
    end

    client -->|DNS A sorgusu| resolver
    resolver -->|Kaydı ara| cache
    cache -->|İsabet varsa A kaydı ve kalan TTL| resolver
    resolver -->|Önbellek kaçırması| authoritative
    authoritative -->|A kaydı ve TTL| resolver
    resolver -->|A kaydını TTL ile sakla| cache
    resolver -->|DNS yanıtı ve kalan TTL| client
    client -->|Seçilen IP adresine doğrudan HTTP| servers
    probe -->|TCP ve HTTP TTFB ölçümleri| servers
    probe -->|Tamamlanmış ölçüm turu| policies
```

Unbound, `lab.test` sorgusunu önbellekte geçerli bir kayıt varsa doğrudan yanıtlar. Önbellek kaçırmasında sorguyu yetkili DNS’e iletir. Ölçüm servisi üç sunucuya eş zamanlı sağlık kontrolleri uygular. Her ölçüm turunun sonuçlarını atomik olarak, bir bütün hâlinde paylaşır ve son sekiz turu saklar. DNS adları aynı ölçüm turlarını paylaşır ve her adın politika durumu bağımsızdır. Sunucu sağlığı `UNKNOWN`, `UP` veya `DOWN` olarak izlenir.

- **TCP bağlantı süresi**, ilk bağlantının kurulma süresidir.
- **HTTP TTFB**, ayrı HTTP bağlantısı kurulduktan sonra `/health` isteğinin gönderilmeye başlanması ile ilk yanıt baytının alınması arasındaki süredir. Sağlık başarısı HTTP 200, geçerli JSON ve beklenen sunucu kimliğini gerektirir.

| Politika | Ölçüm ve seçim |
| --- | --- |
| P1 | Tüm sunucular arasında Round Robin. Varsayılan `app.lab.test` rotası. |
| P2 | Güncel `UP` sunucular arasında Round Robin. |
| P3 | Son başarılı TCP bağlantı süresine göre seçim. `p3-ttfb` rotası HTTP TTFB kullanır. |
| P4 | EWMA ve sabit histerezis. `p4` TCP kullanır. `p4-fixed`, `p4-rule` ve `p4-ttl30` HTTP TTFB kullanır. |
| P5 | Aynı turdaki HTTP TTFB farklarından tek yönlü CUSUM. `p5` sabit, `p5-rule` kural tabanlı TTL kullanır. |
| P6-v1 | Mevcut P6 yöntemi. `p6`, HTTP TTFB düzey tahmini, belirsizlik, risk ve DNS sorgu maliyetine göre sunucuyu ve TTL’yi birlikte seçer. `p6-fixed` TTL değerini 5 saniyeye sabitler. |
| P6-v0 | Belirsizlik teriminin etkisini ölçen karşılaştırma sürümü. V1 ile aynı Kalman durumunu, risk hesabını ve sağlık kurallarını kullanır. Belirsizlik terimi maliyet hesabından çıkarılır. `p6-v0-fixed` TTL değerini 5 saniyeye sabitler. |

Tablodaki kısa rota adları `.lab.test` ile tamamlanır. **P6-v2** eşzamanlı TTFB farklarıyla çevrimdışı değerlendirildi. Arşivdeki test edilen kararları değiştirmediği için çalışma zamanı politikası olarak eklenmedi.

P4, yeni ölçüme EWMA’da 0,3 ağırlık verir. Uygun bir alternatifin EWMA gecikmesi mevcut sunucununkinden %10’dan fazla düşükse geçiş yapar. P5, aynı turda ölçülen gecikme farkını geçmiş farkların ölçeğine göre standartlaştırır. CUSUM birikimi eşiği aştığında sunucu seçimini değiştirir.

P6’nın Kalman filtresinde ölçüm gürültüsü varyansı `R = 4 ms²` olarak ayarlanır. Süreç gürültüsü `q`, ardışık TTFB ölçümlerinden kestirilir. P6, uygun sunucu ve TTL çiftleri için şu maliyeti hesaplar:

`J = μ + λ√(P + qτ/2) + rτ/2 + c_q/τ`

Burada `μ` tahmin edilen TTFB düzeyi, `P` karar anına taşınmış varyans, `τ` aday TTL ve `r` ms/sn cinsinden risk katsayısıdır. DNS sorgu yükü katsayısı `c_q = 60 ms·sn` değerindedir. V1 için `λ = 1`, v0 için `λ = 0`. Dinamik TTL adayları 5, 10, 15 ve 30 saniyedir. Kural tabanlı TTL, art arda dört başarılı ve kararlı ölçümde 30 saniye, diğer durumlarda 5 saniye verir.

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

## Deney kapsamı ve sonuçlar

| Doğrulanan ölçüt | Sayı |
| --- | ---: |
| Başarılı otomatik test | 101 |
| Ana deney koşusu | 54 |
| Ek yük kontrolü | 2 |
| İstemci isteği | 25.460 |
| Yetkili DNS kararı | 3.645 |
| Ham JSONL dosyası | 168 |

Arşivler koşu planını, DNS ve Unbound yapılandırmalarını, istemci ve yetkili DNS kayıtlarını, müdahale zamanlarını, CSV tablolarını ve grafikleri içerir. Rastgelelik tohumu kullanılan deney kayıtları `seed-*` altında saklanır. Diğer kayıtlar doğrudan deney dizinindedir.

| Arşiv | Tasarım | İstemci isteği | Yetkili karar |
| --- | --- | ---: | ---: |
| [İlk deney](results/experiment-20261215-171144-0904c0/analysis/RAPOR.md) | 24 koşuda P1–P6 politikaları ve TTL stratejileri | 5.220 | 899 |
| [Takip deneyi](results/experiment-20261217-114208-629934/analysis/RAPOR.md) | 18 uzun koşuda P6 tahmin pencereleri ve arızanın önbellek süresinin farklı anlarında başlaması | 9.702 | 1.405 |
| [Nihai deney](results/experiment-20261217-175322-46cce1/analysis/RAPOR.md) | P4, P6-v0 ve P6-v1 için 12 ana koşu. İki ek yük kontrolünün her birinde yalnızca tek yönlendirme politikası çalıştırıldı. | 10.538 | 1.341 |

### Yönlendirme politikalarının performansı

![İlk deneyde P1–P6 politikaları ve varyantları için başarılı HTTP isteklerinin ortalama ve P95 gecikmeleri](results/experiment-20261215-171144-0904c0/analysis/01-gecikme.png)

İlk 24 koşuda başarılı HTTP isteklerinin ortalama ve P95 gecikmeleri karşılaştırılır. İşaretler ayrı NetEm tekrarlarını gösterir.

### TTL, gecikme ve DNS sorgu yükü

![Sabit ve dinamik TTL kullanan seçili rotalar için P95 HTTP gecikmesi ve 100 istemci isteği başına yetkili DNS sorgusu](results/experiment-20261215-171144-0904c0/analysis/08-odunlesim.png)

Sabit 5 saniyelik, kural tabanlı ve P6’nın ortak seçimle belirlediği TTL’ler, 100 istemci isteği başına yetkili DNS sorgusu ve başarılı HTTP isteklerinin P95 gecikmesi üzerinden karşılaştırılır.

### Nihai deneyin Pareto karşılaştırması

![Altı nihai deney senaryosunda yetkili DNS sorgu yükü ile birleşik istemci maliyeti arasındaki Pareto karşılaştırması](results/experiment-20261217-175322-46cce1/analysis/nihai-pareto.png)

Her panel bir senaryoyu gösterir. Yatay eksen 100 istemci isteği başına yetkili DNS sorgusunu, düşey eksen ise başarısız istekleri 1.000 ms ceza ile hesaba katan birleşik istemci maliyetini gösterir. Çarpı işaretleri Pareto sınırındaki yapılandırmaları belirtir.

Dinamik dalgalanma koşulunda, her iki sürüm de 5 saniye TTL kullanırken P6-v1’in P95 gecikmesi v0’dan düşüktü. Durağan jitter kontrolünde dinamik v1 daha çok yetkili sorgu üretti ve P95 gecikmesini düşürmedi. Erken arızada başarılı isteklerin P95’i ile başarısızlık oranı farklı sonuçlar verebildi. Bu yüzden raporlar gecikmeyi, başarısızlık oranını ve birleşik maliyeti ayrı gösterir. Az sayıda tekrar ve ortak Docker ağı, sonuçların genellenmesini sınırlar.

## Arşivleri yeniden analiz etme

Mevcut arşivleri analiz etmek için Docker başlatmak gerekmez. Aşağıdaki komutlar sonuçları ayrı bir dizine yazar. Analiz aracı bulunmayan senaryolara özgü grafikleri atlar ve oluşturduğu özeti `OTOMATIK-OZET.md` adıyla kaydeder.

```powershell
python tools/analyze.py results/experiment-20261215-171144-0904c0 --output results/yeniden-analiz/ilk
python tools/analyze.py results/experiment-20261217-114208-629934 --output results/yeniden-analiz/takip
python tools/analyze.py results/experiment-20261217-175322-46cce1 --output results/yeniden-analiz/nihai
```

Eşzamanlı TTFB farkları, gecikmeli varyans ve varsayımsal P6-v2 kararları aşağıdaki komutla çevrimdışı incelenebilir.

```powershell
python -m tools.diagnose_pairs results/experiment-20261215-171144-0904c0 `
  results/experiment-20261217-114208-629934 results/yeniden-analiz/p6-teshis --plot
```

[P6-v2 teşhis raporu](results/experiment-20261217-175322-46cce1/diagnosis/RAPOR.md), çevrimdışı karşılaştırmanın kapsamını ve sınırlarını açıklar.

## Deneyleri yeniden çalıştırma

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
