# HIST işlem geçmişi

HIST, izleme açılmış şemalardaki başarılı satır değişikliklerini transaction
bazında saklar. Bir transaction'ın `INSERT`, `UPDATE` ve `DELETE` işlemleri aynı
revizyonda görünür. Revizyonun ebeveyni ve satır kimlikleri sunucu tarafından
atanır. Workbench'te **Sorgu geçmişi** istemcinin gönderdiği sorguları,
**HIST - İşlem geçmişi** ise bu sunucu revizyonlarını gösterir.

Bir yönetici, kullanacağı Server sürümünün paketindeki `hist_catalog.sql`,
`hist_plans.sql` ve `hist_events.sql` dosyalarını bu sırayla uygulayıp ilk hatada
durur. Kataloglar hazır olduktan sonra `sdp_hist_sql=ON` ve
`sdp_hist_schemas=satis,stok` ayarlarıyla izlenecek şemaları açıkça seçer.
Örnek şema adlarını kendi şemalarıyla değiştirir. Bunun için kayıtlı bağlantı
portunu, kullanıcı verisini veya mevcut sunucu kimliğini değiştirmek gerekmez.

Binlog kullanan bağımsız sunucularda mevcut `ROW` ve GTID profiliyle
`sdp_hist_local_binlog=ON` ayarını da ekleyin. Bu profil replikasyonsuz
örnekler içindir. Sunucu, kaynak satır ve HIST revizyonunu aynı GTID
transaction'ında binlog'a yazar. Binlog kapalı profilde bu ayar gerekmez.

İzlenen tablolar InnoDB ve açık birincil anahtar kullanır. Generated column,
yabancı anahtar, TIMESTAMP ve XA içeren izlenen yazılar hata ile durur.
İzlenen bir tabloya yabancı anahtarla bağlı şema dışı tablolardaki ebeveyn
yazıları da durdurulur. İlk `CREATE TABLE` kullanılabilir. İzlenen tablolarda
`ALTER`, `DROP`, `RENAME` ve `TRUNCATE` ve izlenen veritabanlarında `DROP` ve
`ALTER`, `620013` hatasıyla durur. Şema bakımını planlarken bu sınırı göz
önünde bulundurun. Satır imajları 8 MiB transaction bütçesine tabidir.
HIST açıldığı andan itibaren revizyon üretir. Fiziksel kurtarma ve saklama için
mevcut yedekleme politikasını uygulayın.

1. Workbench'te sunucuya bağlanın. **Sorgu geçmişi** sekmesinin sağındaki
   **HIST - İşlem geçmişi** sekmesini açın.
2. **Revizyon ağacı** görünümünde bir düğüm seçip **Revizyonu incele** düğmesine
   basın. Satır imajları **Sütun farkları** bölümünde, sunucu belgesi **Ayrıntı**
   bölümünde görünür.
3. İki revizyonu karşılaştırmak için ilk düğümde **Başlangıç olarak seç**
   düğmesine basın, ikinciyi seçip **Sütun farklarını gör** düğmesine basın.
4. Bir işlemi geri almak için **Geri almayı önizle**, tek satırı geri yüklemek
   için **Satır yüklemeyi önizle** düğmesini kullanın. Önizlemedeki farklar,
   plan ve çakışmaları inceleyin. Ardından **Planı uygula** ile onaylayın.

SQL editörü veya Classic CLI'da aynı komutları çalıştırabilirsiniz.

```sql
HIST STATUS;
HIST LOG LIMIT 30;
HIST LAST;
```

`HIST LOG` içindeki 32 karakterli revizyon kimliğini ayrıntı ve fark sorgularında
kullanın. Aşağıdaki örnekte kimliklerin yerine kendi revizyonlarınızı yazın.

```sql
HIST SHOW 'onceki_revizyon_kimligi';
HIST DIFF 'onceki_revizyon_kimligi' TO 'sonraki_revizyon_kimligi';
```

Bir işlemi geri almak için önce `HIST REVERT 'revizyon_kimligi' PREVIEW`
çalıştırın. Tek satırı eski imajına getirmek için
`HIST RESTORE 'revizyon_kimligi' ROW 'satir_kimligi' PREVIEW` kullanın. Önizlemede
işlemleri ve çakışmaları inceleyin. Uygulanabilir planı, plan sahibinin aynı
yetkili bağlantısından `HIST APPLY 'plan_kimligi'` ile çalıştırın. İlgili satır,
şema veya yetki değişirse yeni önizleme gerekebilir. Başarıyla tamamlanmış aynı
planın tekrarında sunucu mevcut makbuzu döndürür. Kayıp yanıttan sonra bilinmeyen
işlemleri körlemesine yeniden göndermeyin.

SDK'nin native SQL bağlantısında `HIST LOG LIMIT ?` ve `HIST SHOW ?` kullanarak
limit ve kimliği parametre olarak bağlayabilirsiniz. Sonuç tek `hist` JSON
sütunudur. Geçmişi okuyan hesap, journal'daki satır imajlarını görebildiği
için bu yetkiyi izlenen bütün şemaların geçmişine erişmesi gereken yöneticilere
verin. Uygulama hesabının normal DML işlemlerinin kayda alınması için HIST
kataloğuna yazma yetkisi gerekmez. `HIST STATUS` kurulu ve oturuma görünür
HIST bileşenlerini bildirir. Önizleme ve uygulama sırasında sunucu ilgili
tablo erişimini ayrıca denetler.

Bu sürümün revizyon ağacı `main` üzerindeki gerçek ebeveyn ilişkilerini gösterir.
Yeni dal, uzak geçmiş aktarımı, merge ve zamanlanan senkronizasyon bu sürümde
kapalıdır. `HIST STATUS` bu kabiliyetlerin durumunu gösterir.
