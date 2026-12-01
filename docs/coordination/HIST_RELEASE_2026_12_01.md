# HIST teslim etabı

1 Aralık 2026. Kullanıcı daha önce ertelenen HIST sisteminin uygulanmasını,
testlerden sonra commit/push ve sürüm oluşturulmasını, en sonda Workbench
EXE'sinin açılmasını istedi. Kasım ayında korunan `codex/deferred-hist-job-20261121`
ref'i tasarım ve kod kaynağıdır. Eski prototip ve eski kabul sonuçları bugünkü
birleşik Server veya Workbench paketinin kabulü sayılmaz.

HIST, Query History ekranındaki istemci sorgu listesinden ayrı bir sunucu
işlem günlüğüdür. İzlenen şemalarda başarılı, journal'a alınabilen satır
değişiklikleri transaction bazında bir revision üretir. Parent kimlikleri
sunucudan gelir. Rollback, başarısız statement ve savepoint geri dönüşleri
revision'a sızmamalıdır. Şemaya opt-in yapmadan önce kaynak tablo tipi, kayıt
boyutu, bağımlılıklar ve mevcut binlog/GTID profili denetlenir.

Kabul sırası:

1. Ayrı veri dizininde katalog kurulumu ve kapalı/açık HIST profilleri.
2. Native COMMIT/ROLLBACK, savepoint ve restart, typed/binary satır imajları,
   PREVIEW/APPLY receipt ve conflict/stale plan sonuçları.
3. Katalog ve uygulama yetkilerinin ayrı oturumlarda sınanması.
4. `hist_sdk_acceptance` ile paketli Python SDK ve Classic CLI karşılaştırması.
   İki SQL statement içeren bir commit için tek revision, bound LOG/SHOW,
   UTF-8 imaj, rollback ve `620009` public / `62009` native hata kodu.
5. Gerçek paketli Workbench EXE'de HIST sekmesi, parent çizgileri, revision
   ayrıntısı ve plan akışı. Kabul edilmemiş komutlar UI'da çalıştırılamaz.
6. Kaydedilmiş kullanıcı bağlantı portu, kalıcı Server argümanı ve AI worker
   portunu karşılaştır. İzole fixture portları yalnız fixture'a aittir. Mevcut
   binlog/GTID ayarını bir test profilinin gereği diye değiştirme.

Classic CLI, Workbench ve mevcut wire SDK native SQL yolunu kullanır. Yeni
HIST SQL grameri kendi başına tel protokolü veya SDK sürüm artışı gerektirmez.
Python SDK kabulünde 0.3.0 wheel ayrı ortamda kurulur ve gerçek native TLS
gateway'e bağlanır. Eski SDK'nin legacy History RPC yüzeyi bağımsızdır.

```powershell
.\out\hist-sdk-venv\Scripts\python.exe -B -m compatibility.tests.hist_sdk_acceptance --mysqld <birlesik-mysqld.exe>
.\out\hist-sdk-venv\Scripts\python.exe -B -m compatibility.tests.hist_sdk_acceptance --mysqld <birlesik-mysqld.exe> --local-binlog
```

Branch, remote FETCH, MERGE, SYNC/JOB ve AI attribution için yalnız güncel
binary üzerinde geçen testlerin kapsadığı capability ilan edilir. Korunan
WIP'teki iki sunuculu FETCH ve large UTF-8 kanıtları bu aşamada karşılaştırma
verisidir. Canlı kullanıcı veritabanı, profili, worker ve kayıtlı portlar test
fixture'larının hedefi değildir.

## Doğrulama sonuçları

- İlk birleşik Server adayı derlendi. Frozen runtime
  `out/hist-release-runtime` altında, `mysqld.exe` SHA-256
  `6c71bb8db5e88fb6e13a841a11ac281172d37b9d2a219bdf722bdfac4bb8cbe2`.
  101 kaynak dosyası snapshot manifestine karşı doğrulandı.
- İlk adayın Python SDK 0.3.0 wheel ve Classic CLI kabulü geçti. Aynı
  revision için `HIST LOG` ve `HIST SHOW` çıktıları karşılaştırıldı.
  Prepared transaction, UTF-8 satır imajı, rollback ve hata kimliği
  doğrulandı. ROW/GTID profiliyle AI `COMMIT ASYNC` bütünleşik sınaması
  sunucuyu durdurdu. İlk aday release için elendi.
- PASS: Düzeltilen birleşik native Server `out/hist-release-runtime-v2`
  altında donduruldu. `mysqld.exe` SHA-256
  `a569ec316593d25781871f56a318c9fc012d6082cd8b6d3d88cd53b0060c38f0`.
  Patch snapshot'ına karşı 101 kaynak dosyası tekrar doğrulandı.
- PASS: Bu binary'de native aynı transaction/ebeveyn ilişkisi, rollback ve
  savepoint, journal hatasında atomiklik, güvenli restart ve zorla kapatmadan
  kurtarma, revert/restore önizleme, eski plan, idempotent makbuz, event/ACK,
  tag ve binlog koruması. Kanıt `out/hist-release-v2-hist_native_acceptance.log`.
- PASS: Katalog güvenlik kabulünde sınırlı kullanıcı, çakışan/sonradan değişen
  iç hesap, ALTER DEFINER ve grant koruması. İki SQL modunda yeniden kurulum
  ve eklemeli `parent2` geçişi mevcut revizyonları korudu. Kanıt
  `out/hist-release-v2-hist_catalog_security.log`.
- PASS: Prepared binary protokolünde 1.200.000 ve 2.600.000 bayt UTF-8
  satır imajı ve hash eşitliği. 8 MiB sınırı aşılınca kaynak ve journal
  birlikte geri döndü. Kanıt `out/hist-release-v2-hist_large_native_acceptance.log`.
- PASS: Replikasyonsuz ROW/GTID profilinde diskten çözülen binlog'da iş
  satırı, HIST revizyonu ve `COMMIT ASYNC` AI kuyruğu aynı transaction'da.
  Apply makbuzu/revizyonu/kaynak satırı birlikte yazıldı. Savepoint, rollback,
  çapraz şema FK koruması ve `sql_safe_updates` doğrulandı. Kanıt
  `out/hist-release-v2-hist_local_binlog_acceptance.log`.
- PASS: Python ebeveyn grafiği için 12 birim testi. Kanıt `out/hist-graph-tests.log`.
- PASS: Bu binary'ye ayrı gerçek TLS gateway ve kurulu Python 0.3.0 wheel
  ile binlog kapalı ve bağımsız ROW/GTID profillerinde bağlanıldı. Classic CLI
  ile `HIST LOG/SHOW` eşitliği, parametre bağlama, UTF-8 imaj, transaction,
  rollback ve native hata kimliği iki profilde de doğrulandı. İki fixture da
  temiz kapandı. Kanıt `out/hist-release/sdk-cli.log`.
- PASS: Yayımlanmış 0.3.0 Python wheel ayrı `out/hist-sdk-venv` ortamına
  kuruldu ve yeni SDK kabul betiği önceki Build10 üzerinde gerçek TLS ve
  Classic CLI karşılaştırmasını geçti. Bu karşılaştırma eski binary'de şema
  opt-in seçeneği olmadan yapıldı. Kanıt `out/hist-sdk-baseline-v2.log`.
- İlk taslak koşu, test fixture'ının eski yeniden başlatma izin listesinde
  HIST seçeneği olmadığından katalog kurulumu sonrasında durdu. İkinci koşu
  katalogları ilk uygulama yazısından önce kurdu ve fixture temiz kapandı.
- PASS: Fixture'ın izin listesi HIST seçenekleriyle güncellendikten sonra
  Build10 karşılaştırması katalog kurulumu ve temiz restart da dahil yeniden
  geçti. Kanıt `out/hist-sdk-maintenance-baseline.log`.
- PASS: Workbench 0.4.0 tam derleme, 38 Python kontrolü, 145 editör ve 12 SQL
  splitter testi, offscreen kabul, paketli gerçek TLS AI çalışma alanı ve
  126 PE / 19 assembly bağımlılığı denetimi. İlk C++/CLI wrapper derlemesi
  gerekli eski assembly bulunmadığından durdu. Bağımlılık derlenip ikinci
  derlemede gerekli projeler tamamlandı.
- PASS: Dağıtılan Workbench paketi bağımsız ROW/GTID TLS fixture'ında açıldı.
  HIST sekmesi ebeveyn ağacını ve tipli farkı ana oturumdan gösterdi. Native
  önizlemeden revert ve satır restore uygulandı. Oturumun güvenli güncelleme
  ayarı korundu. Kanıt Workbench `out/hist-release/workbench-hist.log`.
  İlk önizleme/uygulama denemesinde `sql_safe_updates` koşuluna takılan
  catalog DML düzeltildi. `LIMIT 1` sonrasında da journal birincil anahtarında
  ASCII dönüştürmesi engel oluyordu. Katalog değişkenleri indeksin ASCII
  türüyle eşlendi ve dağıtılan paketle tekrar koşuldu.
- PASS: Server 0.6.0 Windows x64 arşivinde payload hash'leri, boş veri
  dizininde başlangıç, TLS, bakım profili ve restart, kabul edilen kabiliyetler,
  tipli Knowledge ve kısa SQL. Kanıt `out/hist-release/server-package-v2.log`.
- PASS: 60 Server AI birim testi, Release wrapper derlemesi ve üç CLI testi.
  Kanıt `out/hist-release/server-ai-unit.log` ve `wrapper-tests.log`.
- PASS: Kurulu Workbench `test` portu, Server kalıcı portu ve worker SQL portu
  aynı 41754 örneğine ait. Sunucu UUID, binlog/GTID profili ve worker canlılığı
  kontrol edildi. `ai_exam_demo` izleme adayı mevcut InnoDB PK tablosudur.
- PASS: Server 0.6.0 mevcut veri dizini, UUID ve ROW/GTID profiliyle 41754
  portunda devreye alındı. Kapalı sunucudan alınan yedekte 207 dosya hash'i
  doğrulandı. Dört mevcut uygulama tablosunun satır sayısı ve sağlaması aynı
  kaldı. HIST yalnız `new_db_for_ai` şemasında açıldı ve native durum sorgusu
  Apply kabiliyetini bildirdi. Kalıcı başlatıcının `-ValidateOnly` kontrolü
  geçti. AI worker aynı portta yeniden bağlandı. Kanıt
  `out/hist-release/live-acceptance.json` ve `out/hist-release/deploy-hist.log`.
