# NetPulse-DNS

**Gecikme ve Erişilebilirlik Farkındalıklı DNS Tabanlı Dinamik Sunucu Yönlendirme Sistemi**

NetPulse-DNS, kontrollü bir Docker laboratuvarında DNS A yanıtları aracılığıyla uygulama sunucusu seçimini karşılaştırmak için geliştirilen bir araştırma prototipidir. DNS servisi Python ve `dnslib` ile yazılmıştır. İstemci, seçilen IP adresindeki HTTP uygulamasına **doğrudan** bağlanır; DNS servisi HTTP trafiğini taşımaz.

## Çalışan bileşenler

- Üç bağımsız HTTP backend (`app-a`, `app-b`, `app-c`).
- UDP 1053 üzerinden `app.lab.test` için A kaydı üreten Python DNS servisi.
- DNS sorgularından bağımsız çalışan **prober**: paralel ve atomik ölçüm turları, TCP bağlantı süresi, HTTP TTFB ve `/health` doğrulaması.
- Erişilebilirlik durum makinesi: `UNKNOWN`, `UP`, `DOWN`; `k_fail` ardışık başarısızlıkta DOWN, `k_rise` ardışık başarıda DOWN'dan UP'a dönüş.
- **P1:** Sağlık durumuna bakmadan Round Robin.
- **P2:** Yalnızca UP sunucular arasında Round Robin.
- **P3:** UP sunucular arasında en düşük *son başarılı TCP connect süresi*.
- **P4:** Her başarılı prober ölçümünde EWMA ile yumuşatılmış TCP connect süresi ve **sabit histerezis** kullanarak kararlı sunucu seçimi. Seçili sunucu DOWN olduğunda eşik beklenmeden diğer çalışan sunucuya geçilir.
- **P5:** Eşzamanlı HTTP TTFB farklarını standartlaştırıp biriktiren CUSUM.
- **P6:** HTTP TTFB tahmini ve önbellek ufku maliyetine göre sunucu ile TTL'yi birlikte seçer.
- `tc netem` ile backend çıkış trafiğine kontrollü gecikme, jitter ve paket kaybı ekleme (`tools/netem.ps1`).
- DNS + HTTP istemci doğrulaması ve otomatik testler.

Kısa laboratuvar senaryoları işlevsel doğrulama içindir. Nihai performans karşılaştırması için tekrarlı deneyler ve parametre kalibrasyonu gerekir.

## Mimari

```text
İstemci ---- DNS A sorgusu ----> Python DNS servisi ----> P1 / P2 / P3 / P4 kararı
   |                                      ^                       |
   |                                      |                       |
   |                            Prober + sağlık durumu ----------+
   |                            TCP connect + HTTP /health
   |                                      |
   +------ doğrudan HTTP -------------> A / B / C backend
```

Prober her turda bütün sunucuları paralel ölçer. Tur başlangıçları monotonik saate göre planlanır. Önceki tur bir zaman dilimine taşarsa kaçırılan başlangıç atlanır. DNS, yeni tur tamamlanana kadar önceki turun snapshot'ını kullanır. Bellekte son sekiz tamamlanmış tur tutulur ve `observe(round)` geri çağrısı her tamamlanmış tur için bir kez çalışabilir.

TCP ölçümü ilk bağlantının kurulma süresidir. HTTP TTFB, ikinci bağlantı kurulduktan sonra `/health` isteğinin gönderilmeye başlanması ile ilk yanıt baytının alınması arasındaki süredir. HTTP zaman aşımı ikinci bağlantı, istek ve gövde okuması için ortak bir bütçedir. Sağlık başarısı için HTTP 200, geçerli JSON ve beklenen sunucu kimliği gerekir. P3 ve P4, TCP değerini kullanır.

## Gereksinimler

- Windows: Docker Desktop (Linux containers / WSL2) ve Docker Compose v2.
- İlk imaj derlemesi sırasında Python imajları ve bağımlılıklarını indirmek için internet erişimi.
- Yerel Python testleri için: Python 3.11+ ve `pip install -e ".[dev]"`.

## Başlatma ve temel test

PowerShell'de `D:\NetPulse-DNS` dizinindeyken:

```powershell
docker compose config
docker compose up -d --build
docker compose ps
docker compose run --rm client
```

Varsayılan **P1** ile altı ayrı sorguda şu seçim sırası beklenir: `A, B, C, A, B, C`. Docker'da gerçek IP adresleri `config/lab.yaml` ve `compose.yaml` içinde sabittir:

| Backend | IP | HTTP portu |
|---|---|---|
| A | `172.29.123.11` | 8000 |
| B | `172.29.123.12` | 8000 |
| C | `172.29.123.13` | 8000 |

Her sorgu için dönen IP'ye HTTP `/health` isteği gönderilir ve sunucunun kimliği doğrulanır. Örneğin:

```text
DNS: dns:1053 | name: app.lab.test
No  Chosen IP        Backend  Health
1   172.29.123.11    A        UP
2   172.29.123.12    B        UP
3   172.29.123.13    C        UP
4   172.29.123.11    A        UP
5   172.29.123.12    B        UP
6   172.29.123.13    C        UP
```

Bu **beklenen örnek çıktı**, yeni kodun kullanıcı bilgisayarında çalıştırılmış sonucu değildir. Aynı anda başka DNS istemcileri sorgu gönderirse P1 sıralamasının ilk elemanı kayabilir.

## Prober ölçümlerini inceleme

```powershell
docker compose logs --tail=30 dns
```

Örnek log alanları: `backend=A`, `status=UP`, `tcp_connect_ms=0.312`, `success=True`. Bunlar örnek değerlerdir; gerçek gecikmeler bilgisayarına göre değişir. Sunucu durumu değiştiğinde ayrıca `health_change backend=B UP->DOWN` kaydı görünür.

`config/lab.yaml` içindeki prober ayarları:

```yaml
probe:
  interval_seconds: 2
  timeout_seconds: 1
  http_port: 8000
  k_fail: 2
  k_rise: 2
```

Başlangıçta sunucu durumu UNKNOWN'dur; ilk başarılı kontrolde UP yapılır. UP olan sunucu 2 art arda başarısız kontrolün ardından DOWN olur. DOWN sunucu 2 art arda başarılı kontrolden sonra yeniden UP olur. Bütün sunucular kullanılamazsa **P2, P3 ve P4 SERVFAIL** yanıtı üretir; hiçbir IP uydurulmaz. P1 sağlık durumuna bakmaz.

Son başarılı ölçümün yaşı `k_fail × interval_seconds + 2 × timeout_seconds` sınırına ulaştığında (varsayılan 6 saniye), ilgili UP snapshot karar için UNKNOWN sayılır ve gecikmeleri temizlenir. Ham geçmiş korunur. Uzun aradan sonraki ilk başarılı TCP ölçümü yeni bir EWMA başlatır.

## P2: erişilebilirlik farkındalıklı Round Robin

PowerShell'de DNS konteynerinin politika seçimini değiştir:

```powershell
$env:NETPULSE_POLICY = "p2"
docker compose up -d --no-deps --force-recreate dns
docker compose run --rm client
```

`app-b` sunucusunu durdur ve sağlık kontrolünün arızayı saptamasına izin ver:

```powershell
docker compose stop app-b
Start-Sleep -Seconds 7
docker compose logs --tail=25 dns
docker compose run --rm --no-deps client python /app/tools/smoke_test.py --count 8
```

Bu denemede başarılı DNS yanıtlarında **yalnızca A ve C** bulunmalıdır; B'nin IP adresi dönmemelidir. Burada `--no-deps` önemlidir: Compose'un durmuş `app-b` servisini test istemcisini başlatırken yanlışlıkla yeniden başlatmasını önler.

Sunucuyu tekrar başlat ve düzelmeyi gözle:

```powershell
docker compose start app-b
Start-Sleep -Seconds 7
docker compose logs --tail=25 dns
```

## P3: son ölçülen en düşük TCP bağlantı süresi

```powershell
$env:NETPULSE_POLICY = "p3"
docker compose up -d --no-deps --force-recreate dns
docker compose run --rm client
docker compose logs --tail=25 dns
```

P3, güncel UP sunucuların son **başarılı TCP bağlantı sürelerine** göre en düşüğü seçer. Bütün backend'ler aynı yerel Docker ağında olduğundan gecikmeler birbirine çok yakın olabilir. Bu yüzden şu anda seçilen sunucunun hep aynı kalması veya değişmesi tek başına performans karşılaştırması sayılmaz. Kontrollü `tc netem` deneylerinde bunu ölçülebilir hâle getireceğiz.

## P4: EWMA ve sabit histerezis

P4 sunucu seçiminde prober'ın başarılı TCP örneklerinden hesapladığı **EWMA** değerini kullanır:

`S(t) = alpha * x(t) + (1-alpha) * S(t-1)`

İlk başarılı ölçüm başlangıç EWMA değeri olarak alınır. Varsayılan `alpha=0.3` ve `hysteresis_fraction=0.10` değerleri `config/lab.yaml` içinden ayarlanabilir. Bu değerler deney başlangıç parametreleridir, optimize edildikleri iddia edilmez. Seçili sunucu A yerine yeni aday B ancak `EWMA_B < (1-h) * EWMA_A` olduğunda seçilir. Küçük bir avantaj seçim değiştirmez. A DOWN olduğunda ise bu koşul beklenmez; sağlık durumunda UP olan bir başka sunucu seçilir. Bütün sunucular DOWN ise SERVFAIL verilir. DNS sorgularının sıklığı EWMA'nın güncelleme sıklığını etkilemez.

Yeni EWMA değerleri tur tamamlandığında birlikte görünür. Histerezis kararı her DNS adı için ayrı olarak sorgu anında değerlendirilir. P1 ve P2 sayaçları sorgu başına ilerler.

Önce `NETPULSE_POLICY=p4` etkinleştirip yalnızca DNS servisini yeniden oluşturabilirsin:

```powershell
$env:NETPULSE_POLICY = "p4"
docker compose up -d --build --no-deps --force-recreate dns
docker compose logs --tail=12 dns
```

Loglarda `policy=p4`, `tcp_connect_ms` ve `ewma_ms` alanları görünmelidir. P4 gerçek bir sunucu değişikliği yaptığında `selection_change policy=p4 ...` kaydı oluşturur. Seçimin aynı kaldığı sorgular için böyle bir kayıt üretilmez.

Tekrarlanabilir bir kontrol için netem profillerini uygula:

```powershell
.\tools\netem.ps1 -Action set -Backend a -DelayMs 40
.\tools\netem.ps1 -Action set -Backend b -DelayMs 43
.\tools\netem.ps1 -Action set -Backend c -DelayMs 80
Start-Sleep -Seconds 12
docker compose run --rm --no-deps client python /app/tools/smoke_test.py --count 6 --interval 2.5
```

P4'ün ilk seçiminde genellikle A beklenir. Ardından A'yı biraz yavaşlatıp B'yi biraz hızlandır:

```powershell
.\tools\netem.ps1 -Action set -Backend a -DelayMs 44
.\tools\netem.ps1 -Action set -Backend b -DelayMs 40
Start-Sleep -Seconds 12
docker compose run --rm --no-deps client python /app/tools/smoke_test.py --count 6 --interval 2.5
```

B'nin avantajı yaklaşık %9 ise **P4'ün A'da kalması** beklenebilir; gerçek kararda ham netem ayarları değil prober'ın ölçtüğü EWMA değerleri belirleyicidir. Bu testte mutlak seçim veya sonuç garantisi yoktur; loglarla doğrulanmalıdır. B lehine büyük fark oluşturursan P4'ün geçiş yapması gerekir:

```powershell
.\tools\netem.ps1 -Action set -Backend a -DelayMs 80
.\tools\netem.ps1 -Action set -Backend b -DelayMs 10
Start-Sleep -Seconds 12
docker compose run --rm --no-deps client python /app/tools/smoke_test.py --count 6 --interval 2.5
docker compose logs --since=2m dns | Select-String -Pattern "selection_change|query=app.lab.test"
```

Deney sonunda netem'i temizle:

```powershell
.\tools\netem.ps1 -Action reset
```

## Kontrollü ağ koşulları (`tc netem`)

Aynı Docker ağındaki TCP bağlantı süreleri çok küçük ve birbirine yakındır. P3 politikasını daha belirgin gecikme farklarıyla sınamak için backend konteynerlerinin **çıkış** (`eth0`) trafiğine `tc netem` uygularız. `iproute2` backend imajında bulunur; `NET_ADMIN` yetkisi yalnızca deneydeki backend konteynerlerine tanımlanır. Netem UDP DNS trafiğini doğrudan değiştirmez: sunucudan çıkan TCP SYN-ACK/HTTP paketlerine etki eder. Bu sayede prober'ın ölçtüğü TCP connect süresi değişebilir. Eklenen tek-yönlü gecikme, ölçülen TCP süresinin birebir aynısı olmak zorunda değildir.

PowerShell'i proje kökünde (`D:\NetPulse-DNS`) aç; yapılandırmayı ilk kez eklediysen backend imajlarını yeniden oluştur:

```powershell
docker compose up -d --build --force-recreate
$env:NETPULSE_POLICY = "p3"
docker compose up -d --no-deps --force-recreate dns
```

P3 için açıkça farklı gecikmeler uygula:

```powershell
.\tools\netem.ps1 -Action set -Backend a -DelayMs 10
.\tools\netem.ps1 -Action set -Backend b -DelayMs 40
.\tools\netem.ps1 -Action set -Backend c -DelayMs 80
.\tools\netem.ps1 -Action show
```

Yeni ölçümlerin tamamlanmasının ardından (prober aralığı yaklaşık iki saniye):

```powershell
Start-Sleep -Seconds 7
docker compose logs --tail=18 dns
docker compose run --rm --no-deps client python /app/tools/smoke_test.py --count 9 --interval 2.5
```

Bu koşullarda **A** en düşük TCP connect süresini sağlıyorsa P3 onu seçmelidir. Gecikme profilini değiştirip seçimin uyum sağlamasını kontrol et:

```powershell
.\tools\netem.ps1 -Action set -Backend a -DelayMs 80
.\tools\netem.ps1 -Action set -Backend c -DelayMs 10
Start-Sleep -Seconds 7
docker compose run --rm --no-deps client python /app/tools/smoke_test.py --count 9 --interval 2.5
```

Profil değişikliğinden sonra **C** en düşük ölçülmüş TCP connect süresine sahipse seçim C'ye kaymalıdır. Kullanılan TCP connect süresi **ICMP RTT değildir**. DNS cevabındaki TTL (5 saniye), bu örnek test istemcisinin her sorguda doğrudan DNS'ye gitmesini etkilemez; önbellek deneyi ayrı kurulacaktır.

Jitter örneği (henüz resmi E5 deney serisi değildir):

```powershell
.\tools\netem.ps1 -Action set -Backend b -DelayMs 40 -JitterMs 10
```

Deney sonunda **netem kurallarını temizle**; bunlar silinmeden sonraki ölçümler etkilenir:

```powershell
.\tools\netem.ps1 -Action reset
.\tools\netem.ps1 -Action show
```

`tc` komutu `Operation not permitted` hatası verirse mevcut konteynerlerde `NET_ADMIN` yetkisiyle yeniden oluşturma adımını yaptığından emin ol. `Unknown qdisc "netem"` gibi hata mesajları varsa Docker Desktop'ın Linux çekirdek desteğini ayrıca kontrol et. Bu yapılandırma yalnızca kontrollü Docker laboratuvarı içindir; üretim sunucularına ek yetki verilmesi amaçlanmaz.

Çalışmanı bitirirken:

```powershell
Remove-Item Env:NETPULSE_POLICY -ErrorAction SilentlyContinue
docker compose down
```

## Unbound ve otomatik deneyler

Yetkili DNS, Windows'ta `127.0.0.1:1053/UDP` adresinde çalışır. Unbound `127.0.0.1:1153` üzerinden UDP/TCP sorgularını kabul eder. `lab.test` bölgesini yetkili DNS'e iletir ve gelen TTL'yi geri sayar. `prefetch` ve `serve-expired` kapalıdır. [Unbound yapılandırması](https://unbound.docs.nlnetlabs.nl/en/latest/manpages/unbound.conf.html)

```powershell
docker compose --profile tools build
docker compose up -d --wait
docker compose run --rm --no-deps -e DNS_HOST=unbound -e DNS_NAME=p6.lab.test client
python tools/experiment.py all
```

`all` yerine `stable`, `jitter`, `near`, `gradual`, `step`, `outage`, `gray` veya `ttl` kullanılabilir. `--routes` sorgulanacak adları seçer. Her senaryo temiz önbellek ve yeni politika durumuyla başlar. İstemci her DNS yanıtındaki IP'ye yeni bir HTTP bağlantısı kurar. Senaryo komutları yalnızca iş yükünü ve ağ koşullarını etkiler. `gray` senaryosu A'nın HTTP yanıtına 200 ms ekler ve TCP bağlantısı kurulabilir kalır.

`results/experiment-*/` altında istemci sonuçları, müdahale zamanları ve yetkili DNS olayları saklanır. İstemci kaydı kalan TTL, seçilen IP, gerçek HTTP sunucu kimliği, DNS ve HTTP süreleri ile hataları içerir. Yetkili DNS kaydı senaryonun `run_id` değerine göre dışa aktarılır. Süresi dolmamış bir resolver kaydı, yetkili DNS yeni bir sunucu seçse de istemciyi önceki IP'ye gönderebilir.

### Nihai karşılaştırmayı yeniden üretme

```powershell
python tools/experiment.py all --interval 1.25 --http-timeout 1 `
  --seeds 104729 130363 155921 `
  --routes p1.lab.test p2.lab.test p3.lab.test p4.lab.test p5.lab.test p6.lab.test `
    p4-fixed.lab.test p4-rule.lab.test p5-rule.lab.test p6-fixed.lab.test
python -m pip install -e ".[analysis]"
python tools/analyze.py "results/experiment-<tarih>-<kimlik>"
```

Çalıştırıcı, ilk koşudan önce planı ve DNS/Unbound yapılandırmalarını sonuç dizinine kopyalar. Her tohum sekiz senaryoyu baştan çalıştırır. Tohum dalgalanma senaryosundaki NetEm rastgeleliğine uygulanır. `ttl` senaryosu sabit 30 saniyelik P4 adını da sorgular. Docker'ın gerçek durma ve başlama zamanları, sağlık turu ve istemci zamanlarından ayrı kaydedilir.

`analysis/` altındaki CSV'ler koşu ve senaryo sonuçlarını, havuzlanmış sonuçları, TTL dağılımını, arıza zamanlarını ve P6–P4 kural TTL eşleşmelerini içerir. HTTP ortalama, medyan ve P95 yalnızca başarılı HTTP sürelerinden hesaplanır. Resolver isabetleri, aynı DNS adı ve istemci sorgu zaman penceresinde yetkili sorgu görülmeyen başarılı DNS yanıtlarından hesaplanır. P1/P2 sunucu değişim sayıları doğal Round Robin adımlarını içerir.

Teknik denetim sonrası hedefli doğrulama için istemci imajını güncelleyin ve `followup` profilini kullanın. Profil 94 saniyelik kararlı, yakın, dalgalı, basamak ve iki arıza fazından oluşur. Üç tekrar, servis başlatma ve temizleme dahil yaklaşık yarım saat sürer.

```powershell
docker compose --profile tools build client
python tools/experiment.py followup --seeds 104729 130363 155921 --interval 1.25 --http-timeout 1
python tools/analyze.py "results/experiment-<tarih>-<kimlik>"
```

Yeni istemci JSONL'si `http_ms` toplam süresini korur. `tcp_connect_ms` TCP kurulumunu, `http_ttfb_ms` TCP kurulduktan sonraki ilk baytı ve `http_body_ms` başlık ayrıştırıldıktan sonraki uygulama okumasını gösterir. Tamamlanmamış aşamalar `null` kalır. Başlık ayrıştırma ve JSON işleme gibi süreler toplamda bulunur. Bu alanları içermeyen eski kayıtlar analiz edilebilir.

`p6-tahmin-ozeti.csv` tam ve sansürlü TTL pencerelerini, gerçekleşen probe TTFB sapmasını, MAE'yi ve erişilemeyen probe sayılarını ayrı verir. Duyarlılık tablosu, kayıtlı adayları 0, 30, 60 ve 90 ms·sn DNS maliyetleriyle yeniden puanlar. P6'nın çalışma zamanı parametreleri aynı kalır.

Nihai deneyde kullanılan **P6-v1** mevcut P6'dır. **P6-v0**, aynı Kalman durumu ve sağlık kurallarıyla yalnızca belirsizlik cezasını çıkaran karşılaştırma rotasıdır. P6-v2 arşivdeki eşzamanlı TTFB farklarıyla çevrimdışı sınandı. Karar farkı görülmediği için ayrı bir çalışma zamanı politikası olarak eklenmedi.

```powershell
docker compose build dns
python tools/experiment.py final --seeds 196613 262147 --interval 1.25 --http-timeout 1
python tools/analyze.py "results/experiment-<tarih>-<kimlik>"
```

`final` profili iki tohumla altı 180 saniyelik senaryo ve tohum başına 60 saniyelik tek-rota kontrolü çalıştırır. Sabit TTL rota kıyasında her politika 5 saniye kullanır. Aynı politikanın dinamik ve sabit TTL sonuçları ayrı eşleştirilir. Birleşik istemci maliyeti başarısız istekleri 1.000 ms ile ağırlıklandırır. Ham başarısızlık oranı ve yalnız başarılı HTTP gecikmeleri ayrı kalır.

### P5 ve P6 kararları

P5, her tur ve alternatif için `d = TTFB_mevcut − TTFB_aday` farkını kullanır. Önceki sekiz tura bakar ve en az üç eşzamanlı çiftten ölçek çıkarır. `σ = max(1 ms, std(d_geçmiş))`, `z = clip(d/σ, −3, 3)` ve `C = max(0, C + z − 0,5)`. `C > 5` olduğunda en yüksek birikime sahip adaya geçer ve birikimleri sıfırlar. Mevcut sunucu uygunluğunu kaybederse sağlıklı alternatife doğrudan geçer.

P6, düzey-Kalman filtresinde yeni ölçüm gelmeden önce varyansa `q Δt` ekler. `K = P⁻/(P⁻ + R)`, `μ = μ + K(x − μ)` ve `P = (1 − K)P⁻`. `R = 4 ms²`. Süreç varyansı `q`, peş peşe TTFB değişimlerinden uyarlanır ve 1–2500 ms²/s aralığına sınırlandırılır.

P6, `τ ∈ {5, 10, 15, 30} s` için `J = μ + λ√(P + qτ/2) + rτ/2 + c_q/τ` maliyetini en aza indirir. `λ = 1` ve `c_q = 60 ms·s`. `r` son performans sapması ve ardışık hatalardan elde edilen ms/s cinsinden risk göstergesidir. Her maliyet terimi ms cinsindendir. Üç başarılı ölçümü olan bir aday bulunana kadar en hızlı gözlem ve kısa TTL ile başlanır. Karar JSONL'sinde aday çiftlerin maliyetleri ve seçim gerekçesi bulunur. Parametreler `config/lab.yaml` içindedir.

Adil karşılaştırma için `p4-fixed`, `p4-rule`, `p5-rule`, `p6-fixed` ve `p6` adları aynı HTTP TTFB örneklerini kullanır. Kural tabanlı TTL, dört başarılı ve kararlı turda 30 saniye, diğer koşullarda 5 saniye verir. `p6-fixed` sunucuları yalnızca 5 saniye ufkunda karşılaştırır. `p4-ttl30` sabit 30 saniyelik ek karşılaştırmadır. `p3.lab.test` ve `p4.lab.test` TCP tabanlı seçimlerini sürdürür.

## Canlı izleme

Compose servisleri çalışırken `python tools/dashboard.py` komutunu çalıştır ve [yerel izleme ekranını](http://127.0.0.1:8088) aç. Ekran, DNS konteynerinin olay kaydını okur ve kendi DNS sorgularını üretmez. Politika kararları ilgili adlar sorgulandıkça görünür. `--log <dosya.jsonl>` seçeneğiyle dışa aktarılmış ölçümler de incelenebilir.

## Proje yapısı

```text
NetPulse-DNS/
├── compose.yaml                  Konteynerler, IP'ler ve servis sağlığı
├── config/
│   └── lab.yaml                  DNS, prober ve backend ayarları
├── docker/
│   ├── dns.Dockerfile
│   └── backend.Dockerfile
├── src/netpulse_dns/
│   ├── __main__.py
│   ├── config.py                 Yapılandırma ve doğrulama
│   ├── dns_server.py             UDP DNS A sorgu/yanıt işleme
│   ├── prober.py                 TCP/HTTP ölçümleri ve sağlık durumları
│   └── policies/
│       ├── round_robin.py        P1
│       ├── health_aware_rr.py    P2
│       ├── min_latency.py       P3
│       └── ewma_hysteresis.py   P4
├── services/backend/app.py       Backend HTTP uygulaması
├── tools/
│   ├── smoke_test.py             Uçtan uca DNS + HTTP kontrolü
│   ├── experiment.py             Tekrarlı NetEm deneyleri
│   ├── analyze.py                CSV ve akademik grafikler
│   ├── dashboard.py / .html      Yerel izleme
│   └── netem.ps1                 Ağ koşulları uygulama/sıfırlama
├── tests/                       Otomatik birim testleri
└── pyproject.toml                Paket tanımı ve bağımlılıklar
```

## Birim testleri

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m pytest -q
```

Birim testleri Docker ağını taklit etmez; kodun seçim ve durum geçişlerini doğrular. Gerçek entegrasyon, Docker üzerinde çalıştırılan test istemcisiyle kontrol edilir. `NETPULSE_POLICY` ortam değişkeni seçimi önceliklidir; değiştirilmezse `config/lab.yaml` içindeki `dns.policy` kullanılır.

### Named routing policies

`dns.names` can define additional DNS names with independent policy instances.
Each entry has `name`, `policy`, optional `ttl` (defaults to `dns.ttl`), and
`ttl_strategy` (fixed, rule or P6 decision). The existing `dns.name` / `dns.policy` fields remain
supported; if `dns.name` is omitted, the first entry becomes the primary name.
`NETPULSE_POLICY` overrides only the primary name. Each name has independent
policy state and uses the shared probe data.

For example, query the independent P1 name from the Docker client:

```powershell
docker compose run --rm --no-deps -e DNS_NAME=p1.lab.test client python /app/tools/smoke_test.py --count 6
```

The experiment client queries independent names at the same nominal rate.
Under load, shared backends can influence all policies.

### Structured event log

The DNS container writes JSON Lines to `/tmp/netpulse-events.jsonl`. Export it
before recreating or removing the container:

```powershell
New-Item -ItemType Directory -Force results | Out-Null
docker compose cp dns:/tmp/netpulse-events.jsonl results/events.jsonl
```

For native execution set `NETPULSE_EVENT_LOG` to a writable file path. Each
process start generates a distinct run ID unless `NETPULSE_RUN_ID` is supplied.
Records have a schema version, sequence number, UTC timestamp and monotonic time.
`probe_sample` distinguishes the completed probe time from the last successful
measurement; a failed sample is not a new latency observation. `health_change`
records state transitions. `dns_decision` records each configured IN A question,
including SERVFAIL, the policy reason label, TTL and the snapshots used. The
reason label identifies the selection rule or the branch reported by P5/P6.
`selection_change` means a change in successive DNS answers for the same name
(including transitions to/from SERVFAIL), not migration of a client connection.
Initial answers are not counted as changes. The log is an intermediate input for
future experiments. `probe_round` stores the scheduled start, actual start and
finish times. Match it to the `probe_sample` and `dns_decision` events by
`run_id` and `round_id`. Each sample includes TCP connect, HTTP TTFB and
its monotonic time range. An HTTP error can still have a TCP time or TTFB.
`last_success_round_id` identifies measurements retained across a transient failure.
Logging errors are reported to the service log and measurements continue.

### DNS zone and negative answers

The laboratory is authoritative for `dns.zone` (`lab.test`); the default zone
for legacy configurations is the parent of `dns.name`. The zone apex returns
SOA and NS records, and `ns.lab.test` resolves to the configured
`dns.nameserver_address` (the DNS container, not an application backend).
`dns.negative_ttl` controls the SOA TTL and MINIMUM for NXDOMAIN and NODATA
(RFC 2308), independently of the routing TTL. Requests outside the zone are
refused. EDNS version 0 is accepted with an empty response OPT; unsupported
EDNS versions receive BADVERS. Unsupported opcodes receive NOTIMP.
These metadata queries do not consume routing decisions. This is still a small
UDP-only laboratory service, not a full authoritative DNS implementation;
TCP transport, DNSSEC, zone transfers and general EDNS options are not supported.

### Checking an expected DNS selection sequence

With all backends healthy and the `p1.lab.test` policy freshly started:

```powershell
docker compose run --rm --no-deps -e DNS_NAME=p1.lab.test client python /app/tools/smoke_test.py --count 6 --interval 1 --expect A,B,C,A,B,C
```

The client reports failed DNS or HTTP requests and continues the remaining
checks. It exits with status 1 if any request or expected selection fails.
