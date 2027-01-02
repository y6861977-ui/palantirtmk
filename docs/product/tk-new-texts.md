# Туркменский: новые тексты для следующей проверки

## Уточнения PR 65 от 2 января, требуют проверки носителем

Язык остаётся скрытым. Во всех формах сохраняется `{{count}}`; после числа используется единственное число.

| Ключи | Русский смысл | Туркменский черновик |
| --- | --- | --- |
| `views/explore:searchUnavailable.description` | Поиск по камере, дате и объекту работает; недоступен только текст и похожие события | Kamera, sene we obýekt boýunça gözleg işleýär. Diňe tekst boýunça we meňzeş wakalary gözlemek elýeterli däl. |
| `views/explore:searchUnavailable.useFilters` | Показать события | Wakalary görkezmek |
| `views/live:recording.offCount_one/other` | Запись выключена у указанного числа камер | Ýazgy öçürilen: {{count}} kamera |
| `views/live:motion.offCount_one/other` | Определение движения выключено у указанного числа камер | Hereketi anyklamak öçürilen: {{count}} kamera |
| `views/settings:menu.globalReview`, `menu.cameraConfigReview` | Правила событий, не архив записей | Waka düzgünleri |
| `components/dialog:export.multi.title_one/other`, `exportButton_one/other` | Экспорт указанного числа событий | {{count}} wakany eksport etmek |

## Вопросы владельца от сверки 30.12.2026 (сначала самое заметное)

Проверка всей папки `web/public/locales/tk` по словарю. Помимо этой таблицы
исправлено: неформальные побудительные формы в быстрых ответах чата
(«aýdyp ber» → «aýdyp beriň» и ещё пять); словарь пополнен строкой
«notice (журнал) = habarnama». Турецких привычек в этой порции не нашлось:
проверены слова-маркеры (çok, ama, için, gibi, sonra и дальше по списку) —
нулевые совпадения; орфография вариантов (ä/a, ý/y и пр.) согласована.

| Где в программе | Русский | Сейчас по-туркменски | Другой вариант | Почему неуверен |
| --- | --- | --- | --- | --- |
| Чип фильтров на «Ulgam»: ярлык уровня | Предупреждение | Üns beriň | Duýduryş (занято «alert») / Habar-düýäni | Глагол вместо существительного рядом с существительными «Ýalňyşlyk», «Maglumat»; вопрос 27 в словаре открыт |
| Страница «Ulgam», раздел «Habarnamalar» (заголовок, пустые состояния) | Уведомления / Нет уведомлений | Habarnamalar / Habarnama ýok | — (слово единственное подходящее) | Пуш-уведомление у нас «bildiriş»; здесь «habarnama». В словарь добавлено, но стоит подтвердить, что пары не перепутают |
| Чат, кнопка «Расскажи подробнее» (после исправления на вежливую форму) | Расскажи подробнее об этом | Bu barada giňişleýin aýdyp beriň | Bu barada jikme-jik aýdyp beriň | «giňišleýin» = официально «подробно» (mejlis.gov.tm), «jikme-jik» = «детально» в остальном интерфейсе; два слова для одного понятия |
| Чат, стартовый запрос | Что произошло, пока меня не было? | Men ýok wagtym näme boldy? | Men ýok wagtymda näme boldy? | Разговорный порядок слов; оба варианта встречаются, владелец выберет естественный |
| Чат, настройка | Действия, которые помощник может выполнить без запроса | Kömekçiniň soraman edip bilýän hereketleri | Kömekçiniň rugsat soraň ýaly edip bilýän hereketleri | «soraman» = «не спрашивая», редкое образование; длинная альтернатива тяжеловесна |
| «Sazlamalar → Ýygnaýjylyk» (media sync) | Предел безопасности | Howpsuzlyk çägi | Gorag çägi | «howpsuzlyk» = безопасность/охрана; здесь смысл «защитный лимит, выше которого стираем» |
| Звуки в фильтрах (191 название) | — (показывается русский текст) | — (ключи удалены, fallback на ru) | — | Ожидает решения владельца по списку звуков; не ошибка, напоминание |

Ниже — прежняя таблица второй порции (проверена, вопросы закрыты или
перенесены выше).

Это список второй порции перевода. Первая порция уже на странице проверки, здесь только то, что добавлено или изменено после нее. Перевод машинный, его еще никто не проверял.

В столбце «Вопрос» стоит номер вопроса из [словаря](tk-glossary.md). После ответа владельца найдите здесь все строки с этим номером и поменяйте слово в файле `web/public/locales/tk`, ключ указан в первом столбце. Вопрос 1 (форма кнопки) отмечен только у кнопок. Одинаковые настройки общие и настройки камеры показаны один раз.

## Экран смены первого пароля (`components/auth.json`, 2.01.2027)

Черновик, носитель языка не проверял. Слова «parol», «ýatda saklamak», «çykmak»
и «arhiw» взяты из словаря. Не уверены: «paroly saýlamak» (придумать пароль),
«parol täzelenende» (при сбросе пароля; в словаре для сброса «başa gaýtarmak»,
о пароле так не говорят) и «ýatda saklap dowam etmek» на кнопке.

| Ключ | Русский | Туркменский |
| --- | --- | --- |
| `firstPassword.title` | Придумайте свой пароль | Öz parolyňyzy saýlaň |
| `firstPassword.description` | Вы вошли с первым паролем. Его создала программа при установке или сбросе. Замените его своим, и откроются камеры и архив. | Siz ilkinji parol bilen girdiňiz. Ony programma gurlanda ýa-da parol täzelenende programma döretdi. Ony öz parolyňyz bilen çalşyň, şonda kameralar we arhiw açylar. |
| `firstPassword.old` | Старый пароль | Köne parol |
| `firstPassword.oldHint` | Тот, что программа показала при установке или сбросе. | Programma gurlanda ýa-da parol täzelenende görkezilen parol. |
| `firstPassword.new` | Новый пароль | Täze parol |
| `firstPassword.newHint` | Не меньше 12 символов. Не берите простые слова, годы и ряды клавиш. | Azyndan 12 belgi. Ýönekeý sözleri, ýyllary we klawişleriň hataryny ulanmaň. |
| `firstPassword.repeat` | Повторите новый пароль | Täze paroly gaýtadan giriziň |
| `firstPassword.save` | Сохранить и продолжить | Ýatda saklap dowam etmek |
| `firstPassword.logout` | Выйти | Çykmak |
| `firstPassword.errors.oldRequired` | Введите старый пароль | Köne paroly giriziň |
| `firstPassword.errors.oldWrong` | Старый пароль неверный | Köne parol nädogry |
| `firstPassword.errors.notSaved` | Пароль не сохранён. Проверьте связь с сервером и свободное место на его диске, потом попробуйте снова. | Parol ýatda saklanmady. Serwer bilen aragatnaşygy we onuň diskindäki boş ýeri barlaň, soňra gaýtadan synanyşyň. |
| `firstPassword.errors.same` | Новый пароль должен отличаться от старого | Täze parol köne paroldan tapawutly bolmaly |

## Настройки камеры и общие настройки (`config/cameras.json`, те же ключи есть в `config/global.json`)

| Ключ | Русский | Туркменский | Вопрос |
| --- | --- | --- | --- |
| `audio.filters.description` | Настройки фильтров для каждого типа аудиофайлов, такие как пороговые значения, используются для уменьшения количества ложных срабатываний. | Aýry-aýry ses görnüşleri üçin süzgüçler, mysal üçin ýalňyş anyklamagy azaldýan takyklyk çägi. | 5, 15 |
| `audio.enabled_in_config.label` | Исходное состояние звука | Ses anyklamagyň başdaky ýagdaýy | 5 |
| `audio.enabled_in_config.description` | Указывает, было ли изначально включено обнаружение звука в статическом конфигурационном файле. | Konfigurasiýa faýlynda ses anyklamagyň açyk bolandygyny görkezýär. | 5, 11 |
| `audio.num_threads.label` | Потоки обработки звука | Anyklama akymlarynyň sany (CPU threads) | 5, 21 |
| `audio.num_threads.description` | Количество потоков, используемых для обработки обнаружения звука. | Ses anyklamak üçin ulanylýan prosessor akymlarynyň sany (threads). | 5, 21 |
| `audio_transcription.enabled.description` | Включить или отключить расшифровку аудиособытий, запускаемую вручную. | Ses wakalaryny el bilen tekste öwürmegi açmak ýa-da öçürmek. | 3, 11 |
| `audio_transcription.enabled_in_config.label` | Исходное состояние расшифровки | Tekste öwürmegiň başdaky ýagdaýy |  |
| `audio_transcription.live_enabled.label` | Расшифровка в реальном времени | Göni ýaýlymda tekste öwürmek | 2 |
| `audio_transcription.live_enabled.description` | Включить потоковую расшифровку аудио в режиме реального времени по мере его поступления. | Sesi gelşi ýaly, göni ýaýlymda tekste öwürmek. | 2 |
| `detect.scene.description` | Окружение в поле зрения камеры, используемое для выбора запускаемой на ней модели из числа настроенных. Камеры со значением 'default' используют модель, для которой задана сцена 'default'. | Bu kameranyň görýän ýeriniň görnüşi. Oňa görä sazlanan modelleriň haýsysynyň işlejekdigi saýlanýar. «default» galdyrylan kameralarda sahnasy «default» bolan model işleýär. |  |
| `detect.min_initialized.label` | Минимальное количество кадров инициализации | Yzarlamaga başlamak üçin kadr sany |  |
| `detect.min_initialized.description` | Количество последовательных срабатываний обнаружения, необходимых для создания отслеживаемого объекта. Увеличьте это значение, чтобы уменьшить количество ложных инициализаций. Значение по умолчанию: частота кадров, деленная на 2. | Obýekti yzarlap başlamak üçin onuň yzly-yzyna näçe gezek anyklanmalydygy. Ýalňyş anyklama köp bolsa, köpeldiň. Başdaky baha: sekuntdaky kadr sanynyň ýarysy. | 5, 20 |
| `detect.max_disappeared.label` | Максимум кадров без объекта | Obýektiň görünmeýän kadrlarynyň iň köp sany | 20 |
| `detect.max_disappeared.description` | Количество кадров без обнаружения до того, как отслеживаемый объект будет считаться исчезнувшим. | Obýekt şunça kadrda anyklanmasa, ol giden hasaplanýar. | 5, 20 |
| `detect.stationary.label` | Конфигурация стационарных объектов | Gozganman duran obýektler | 20 |
| `detect.stationary.description` | Настройки для обнаружения и управления объектами, которые остаются неподвижными в течение определенного периода времени. | Belli bir wagtlap gozganman duran obýektleri anyklamagyň we dolandyrmagyň sazlamalary. | 5, 20 |
| `detect.stationary.interval.label` | Стационарный интервал | Duran obýekti barlamagyň aralygy | 20 |
| `detect.stationary.interval.description` | Как часто (в кадрах) запускать проверку обнаружения для подтверждения неподвижного объекта. | Duran obýektiň ýerindedigini barlamak üçin näçe kadrdan bir anyklama geçirilýändigi. | 5, 20 |
| `detect.stationary.threshold.label` | Стационарный порог | Duran hasaplanmagyň çägi |  |
| `detect.stationary.threshold.description` | Количество кадров без изменения положения, необходимое для того, чтобы пометить объект как неподвижный. | Obýektiň duran hasaplanmagy üçin ýeriniň näçe kadrda üýtgemeli däldigi. | 20 |
| `detect.stationary.max_frames.description` | Ограничивает продолжительность отслеживания стационарных объектов, прежде чем они будут отброшены. | Duran obýektiň näçe wagtlap yzarlanýandygyny çäklendirýär. | 20 |
| `detect.stationary.max_frames.default.label` | Максимальное количество кадров по умолчанию | Iň köp kadr (umumy baha) |  |
| `detect.stationary.max_frames.default.description` | Максимальное количество кадров по умолчанию для отслеживания неподвижного объекта перед остановкой. | Duran obýekti yzarlamak bes edilýänçä geçýän iň köp kadr sany. | 20 |
| `detect.stationary.max_frames.objects.label` | Максимальное количество кадров объекта | Aýry-aýry obýektler üçin iň köp kadr | 20 |
| `detect.stationary.max_frames.objects.description` | Переопределения для каждого объекта для максимального количества кадров для отслеживания неподвижных объектов. | Aýry-aýry duran obýektleri yzarlamagyň iň köp kadr sany. | 20 |
| `detect.stationary.classifier.label` | Включить визуальный классификатор | Duran obýekti şekil boýunça barlamak | 20 |
| `detect.stationary.classifier.description` | Используйте визуальный классификатор для обнаружения действительно неподвижных объектов даже при дрожании ограничивающих рамок. | Çarçuwa titrese-de, obýektiň hakykatdan duranyny şekil boýunça anyklamak. | 5, 20 |
| `detect.annotation_offset.label` | Смещение аннотации | Bellikleriň süýşmesi |  |
| `detect.annotation_offset.description` | На сколько миллисекунд сдвинуть аннотации обнаружения, чтобы рамки на хронологии точнее совпадали с записью; значение может быть положительным или отрицательным. | Wagt çyzygyndaky çarçuwalar ýazga gabat geler ýaly, anyklama bellikleriniň näçe millisekunt süýşürilýändigi. Baha položitel ýa-da otrisatel bolup biler. | 5, 13 |
| `ffmpeg.path.label` | Путь FFmpeg | FFmpeg-iň ýeri |  |
| `ffmpeg.path.description` | Версия FFmpeg. В состав программы входит одна версия, поэтому оставьте «default». | Ulanyljak FFmpeg wersiýasy. Programma bir wersiýa bilen gelýär, şonuň üçin «default» goýuň. |  |
| `ffmpeg.global_args.label` | Глобальные аргументы FFmpeg | FFmpeg-iň umumy parametrleri |  |
| `ffmpeg.global_args.description` | Глобальные аргументы, передаваемые процессам FFmpeg. | FFmpeg proseslerine berilýän umumy parametrler. |  |
| `ffmpeg.hwaccel_args.label` | Аргументы аппаратного ускорения | Enjam tizleşdirmesiniň parametrleri |  |
| `ffmpeg.hwaccel_args.description` | Аргументы аппаратного ускорения для FFmpeg. Рекомендуется использовать предустановки, зависящие от поставщика. | FFmpeg üçin enjam tizleşdirmesiniň parametrleri. Enjamyňyza laýyk taýýar sazlamany ulanmak maslahat berilýär. |  |
| `ffmpeg.input_args.label` | Входные аргументы | Giriş parametrleri |  |
| `ffmpeg.input_args.description` | Входные аргументы, применяемые к входным потокам FFmpeg. | FFmpeg-iň giriş akymlaryna ulanylýan parametrler. | 21 |
| `ffmpeg.output_args.label` | Выходные аргументы | Çykyş parametrleri |  |
| `ffmpeg.output_args.description` | Выходные аргументы по умолчанию, используемые для различных ролей FFmpeg, таких как обнаружение и запись. | FFmpeg-iň «detect» we «record» ýaly rollary üçin adaty çykyş parametrleri. |  |
| `ffmpeg.output_args.detect.label` | Выходные аргументы обнаружения | Anyklamanyň çykyş parametrleri | 5 |
| `ffmpeg.output_args.detect.description` | Выходные аргументы по умолчанию для потоков роли обнуружения. | «detect» rolly akymlar üçin adaty çykyş parametrleri. | 21 |
| `ffmpeg.output_args.record.label` | Выходные аргументы записи | Ýazgynyň çykyş parametrleri | 13 |
| `ffmpeg.output_args.record.description` | Выходные аргументы по умолчанию для потоков роли запись. | «record» rolly akymlar üçin adaty çykyş parametrleri. | 21 |
| `ffmpeg.output_args.record_sub.label` | Аргументы вывода для записи дополнительного потока | Goşmaça akymyň ýazgysynyň çykyş parametrleri | 13, 21 |
| `ffmpeg.output_args.record_sub.description` | Аргументы вывода для потоков с ролью record_sub. Если не заданы, используются аргументы вывода для записи (record). | «record_sub» rolly akymlar üçin çykyş parametrleri. Görkezilmese, ýazgynyň çykyş parametrleri ulanylýar. | 13, 21 |
| `ffmpeg.retry_interval.label` | Интервал повтора FFmpeg | FFmpeg-iň gaýtadan birikýän wagty |  |
| `ffmpeg.retry_interval.description` | Секунды ожидания перед повторным подключением потока камеры после сбоя. По умолчанию 10. | Kameranyň akymy kesilenden soň gaýtadan birikmezden öň näçe sekunt garaşylýandygy. Başdaky baha 10. | 21 |
| `ffmpeg.apple_compatibility.label` | Совместимость с Apple | Apple enjamlary bilen laýyklyk |  |
| `ffmpeg.apple_compatibility.description` | Включить тегирование HEVC для лучшей совместимости с плеерами Apple при записи H.265. | H.265 ýazgysy Apple enjamlarynda gowy oýnalar ýaly HEVC belligini goşmak. | 13 |
| `ffmpeg.gpu.label` | Индекс GPU | Wideokartanyň belgisi |  |
| `ffmpeg.gpu.description` | Индекс GPU по умолчанию, используемый для аппаратного ускорения, если он доступен. | Enjam tizleşdirmesi üçin ulanylýan wideokartanyň tertip belgisi. |  |
| `ffmpeg.inputs.label` | Входные потоки камеры | Kameranyň giriş akymlary | 21 |
| `ffmpeg.inputs.description` | Список определений входного потока (пути и роли) для этой камеры. | Bu kameranyň giriş akymlarynyň sanawy (salgylary we rollary). | 21 |
| `ffmpeg.inputs.path.label` | Входной путь | Akymyň salgysy | 21 |
| `ffmpeg.inputs.path.description` | URL или путь входного потока камеры. | Kameranyň giriş akymynyň URL salgysy ýa-da ýoly. | 21 |
| `ffmpeg.inputs.roles.label` | Роли входного потока | Akymyň rollary | 21 |
| `ffmpeg.inputs.roles.description` | Роли для этого входного потока. | Bu giriş akymynyň rollary. | 21 |
| `ffmpeg.inputs.global_args.description` | Глобальные аргументы FFmpeg для этого входного потока. | Bu giriş akymy üçin FFmpeg-iň umumy parametrleri. | 21 |
| `ffmpeg.inputs.hwaccel_args.description` | Аргументы аппаратного ускорения для этого входного потока. | Bu giriş akymy üçin enjam tizleşdirmesiniň parametrleri. | 21 |
| `ffmpeg.inputs.input_args.description` | Входные аргументы именно для этого потока. | Diňe şu akym üçin giriş parametrleri. | 21 |
| `live.streams.description` | Сопоставление настроенных имён потоков с именами restream/go2rtc для просмотра в реальном времени. | Sazlanan akym atlarynyň göni ýaýlymda ulanylýan go2rtc atlaryna gabatlygy. | 2, 21 |
| `live.transcode.description` | Потоки прямой трансляции пониженного качества, перекодируемые go2rtc по запросу. | Gerek bolanda go2rtc tarapyndan öwrülýän, hili pes göni ýaýlym akymlary. | 2, 21 |
| `live.transcode.enabled.description` | Добавить потоки прямой трансляции пониженного качества, которые go2rtc перекодирует в реальном времени во время просмотра. | Biri görýän wagty go2rtc tarapyndan öwrülýän, hili pes göni ýaýlym akymlaryny goşmak. | 2, 21 |
| `live.transcode.source.description` | Поток go2rtc для перекодирования. По умолчанию используется первый поток прямой трансляции. | Öwrüljek go2rtc akymy. Görkezilmese, göni ýaýlymyň birinji akymy ulanylýar. | 2, 21 |
| `live.transcode.qualities.label` | Уровни качества | Hiller |  |
| `live.transcode.qualities.description` | Для каждого уровня качества добавляется один перекодированный поток. | Her hil üçin bir öwrülen akym goşulýar. | 21 |
| `live.transcode.qualities.height.description` | Высота выходного изображения в пикселях; ширина определяется соотношением сторон исходного изображения. | Şekiliň beýikligi (piksel). Ini asyl akymyň taraplar gatnaşygyna görä saýlanýar. | 21 |
| `live.transcode.qualities.bitrate.label` | Битрейт | Tizligi |  |
| `live.transcode.qualities.bitrate.description` | Целевой и максимальный битрейт видео в кбит/с. | Wideonyň maksat edilýän we iň ýokary tizligi (kbit/s). |  |
| `live.height.description` | Высота (в пикселях) для отображения jsmpeg-потока в веб-интерфейсе; должна быть &lt;= высоты потока обнаружения. | jsmpeg göni ýaýlymynyň interfeýsdäki beýikligi (piksel). Anyklama akymynyň beýikliginden uly bolmaly däl. | 2, 5, 21 |
| `live.quality.description` | Качество кодирования потока jsmpeg (1: наивысшее, 31: наинизшее). | jsmpeg akymynyň hili (1 iň ýokary, 31 iň pes). | 21 |
| `lpr.expire_time.label` | Время истечения (сек) | Ýatdan aýrylýan wagty (sekunt) |  |
| `lpr.expire_time.description` | Время в секундах, после которого невидимый номер удаляется из трекера (только для выделенных LPR-камер). | Ulag belgisi şunça sekunt görünmese, yzarlamadan aýrylýar (diňe ulag belgisi üçin niýetlenen kameralarda). | 17 |
| `motion.lightning_threshold.description` | Порог для обнаружения и игнорирования кратковременных всплесков освещения (ниже - более чувствительно, значения от 0,3 до 1,0). Обнаружение движения при этом не отключается полностью; порог лишь заставляет детектор прекратить анализ дополнительных кадров после превышения порога. Во время этих событий по-прежнему создаются записи на основе движения. | Ýyldyrym ýaly gysga ýagtylyk üýtgemesini anyklap, hasaba almazlygyň çägi (pes baha has duýgur, 0.3 bilen 1.0 aralygynda). Bu hereket anyklamagy doly öçürmeýär: çäkden geçilende diňe indiki kadrlar seljerilmeýär. Şeýle wagtda hem hereketli ýazgy döredilýär. | 5, 13 |
| `motion.skip_motion_threshold.label` | Порог пропуска движения | Hereketi hasaba almazlyk çägi |  |
| `motion.skip_motion_threshold.description` | Если задано значение от 0.0 до 1.0 и за один кадр изменяется большая доля изображения, детектор не вернет области движения и сразу выполнит повторную калибровку. Это снижает нагрузку на CPU и число ложных срабатываний во время молний, гроз и т. п., но может пропустить реальные события, например автотрекинг объекта PTZ-камерой. Компромисс состоит в выборе между потерей нескольких мегабайт записи и просмотром пары коротких клипов. Оставьте параметр незаданным (None), чтобы отключить эту функцию. | 0.0 bilen 1.0 aralygynda baha goýulsa we bir kadrda şekiliň şundan köp bölegi üýtgese, hereket hasaba alynmaýar we anyklama derrew täzeden sazlanýar. Bu ýyldyrym we tupan wagtynda prosessoryň ýüküni we ýalňyş anyklamany azaldyp biler, ýöne hakyky wakany sypdyrmak hem mümkin, mysal üçin PTZ kamera obýekti yzarlaýan wagty. Ýagny ýa birnäçe megabaýt ýazgy ýitýär, ýa-da birnäçe gysga wideo görmeli bolýar. Öçürmek üçin boş goýuň. | 3, 5, 13, 20, 26 |
| `motion.mask.description` | Упорядоченные координаты x,y, определяющие многоугольник маски движения, используемый для включения/исключения областей. | Hereket maskasynyň köpburçlugynyň x,y koordinatalary, tertip boýunça. |  |
| `motion.mqtt_off_delay.label` | MQTT задержка выключения | MQTT «off» ýagdaýynyň gijikmesi |  |
| `motion.mqtt_off_delay.description` | Секунды ожидания после последнего движения перед публикацией состояния «выключено» MQTT. | Soňky hereketden näçe sekunt soň MQTT-e «off» ýagdaýynyň iberilýändigi. |  |
| `motion.enabled_in_config.label` | Исходное состояние движения | Hereket anyklamagyň başdaky ýagdaýy | 5 |
| `motion.enabled_in_config.description` | Указывает, было ли включено обнаружение движения в исходной статической конфигурации. | Konfigurasiýa faýlynda hereket anyklamagyň açyk bolandygyny görkezýär. | 5, 11 |
| `objects.genai.prompt.label` | Промпт описания | Beýan üçin görkezme | 29 |
| `objects.genai.prompt.description` | Шаблон промпта по умолчанию для генерации описаний с помощью GenAI. | Emeli aň beýan döredende ulanylýan adaty görkezme. | 29 |
| `objects.genai.object_prompts.label` | Промпты по объектам | Obýektler üçin görkezmeler | 20 |
| `objects.genai.object_prompts.description` | Промпты для отдельных объектов, чтобы настроить вывод GenAI для конкретных меток. | Aýry-aýry obýektler üçin emeli aňa berilýän görkezmeler. | 20 |
| `objects.genai.debug_save_thumbnails.description` | Сохранять миниатюры, отправляемые в GenAI, для отладки и просмотра. | Barlag üçin emeli aňa iberilen kiçi suratlary saklamak. | 14 |
| `objects.genai.send_triggers.label` | Триггеры GenAI | Emeli aňa ibermegiň şertleri |  |
| `objects.genai.send_triggers.description` | Определяет, когда кадры должны отправляться на GenAI (по окончании, после обновлений и т. д.). | Kadrlaryň emeli aňa haçan iberilýändigi (yzarlama gutaranda, täzelenenden soň we ş.m.). |  |
| `objects.genai.send_triggers.tracked_object_end.label` | Отправить в конце | Gutaranda ibermek |  |
| `objects.genai.send_triggers.tracked_object_end.description` | Отправлять запрос в GenAI, когда отслеживание объекта завершилось. | Obýekti yzarlamak gutaranda emeli aňa sorag ibermek. | 20 |
| `objects.genai.send_triggers.after_significant_updates.label` | Ранний триггер GenAI | Emeli aňa ir ibermek |  |
| `objects.genai.send_triggers.after_significant_updates.description` | Отправьте запрос GenAI после указанного количества существенных обновлений отслеживаемого объекта. | Yzarlanýan obýektde görkezilen sanda uly üýtgeşme bolandan soň emeli aňa sorag ibermek. | 20 |
| `objects.genai.enabled_in_config.label` | Исходное состояние GenAI | Emeli aňyň başdaky ýagdaýy |  |
| `objects.genai.enabled_in_config.description` | Указывает, был ли включен GenAI в исходной статической конфигурации. | Konfigurasiýa faýlynda emeli aňyň açyk bolandygyny görkezýär. | 11 |
| `record.export.description` | Настройки, используемые при экспорте записей, такие как ускоренная съёмка (таймлапс) и аппаратное ускорение. | Eksport sazlamalary, mysal üçin tizleşdirilen wideo we enjam tizleşdirmesi. | 24 |
| `record.export.hwaccel_args.label` | Аргументы аппаратного ускорения для экспорта | Eksport üçin enjam tizleşdirmesiniň parametrleri | 24 |
| `record.export.hwaccel_args.description` | Аргументы аппаратного ускорения, используемые для операций экспорта/перекодирования. | Eksport etmekde we wideony öwürmekde ulanylýan enjam tizleşdirmesiniň parametrleri. | 24 |
| `record.export.chapters.label` | Метаданные глав для встраивания в экспортированные записи | Eksport edilen wideonyň içindäki bölümler | 24 |
| `record.enabled_in_config.label` | Исходное состояние записи | Ýazgynyň başdaky ýagdaýy | 13 |
| `record.enabled_in_config.description` | Указывает, была ли запись включена в исходной статической конфигурации. | Konfigurasiýa faýlynda ýazgynyň açyk bolandygyny görkezýär. | 11, 13 |
| `review.alerts.enabled_in_config.label` | Исходное состояние тревог | Duýduryşlaryň başdaky ýagdaýy | 4 |
| `review.alerts.enabled_in_config.description` | Отслеживает, были ли тревоги изначально включены в статической конфигурации. | Konfigurasiýa faýlynda duýduryşlaryň açyk bolandygyny görkezýär. | 4, 11 |
| `review.detections.enabled_in_config.label` | Исходное состояние обнаружений | Anyklamalaryň başdaky ýagdaýy | 5 |
| `review.detections.enabled_in_config.description` | Отслеживает, были ли изначально включены обнаружения в статической конфигурации. | Konfigurasiýa faýlynda anyklamalaryň açyk bolandygyny görkezýär. | 5, 11 |
| `review.genai.image_source.label` | Источник изображений для обзора | Wakanyň suratlarynyň çeşmesi | 3, 14 |
| `review.genai.image_source.description` | Источник изображений, отправляемых в GenAI ('preview' или 'recordings'); 'recordings' использует кадры более высокого качества, но больше токенов. | Emeli aňa iberilýän suratlaryň çeşmesi («preview» ýa-da «recordings»). «recordings» kadrlarynyň hili ýokary, ýöne köp token sarp edýär. | 14 |
| `review.genai.additional_concerns.label` | На что обратить внимание | Goşmaça üns berilmeli zatlar |  |
| `review.genai.additional_concerns.description` | Дополнительные замечания, которые GenAI должен учитывать при оценке активности на этой камере. | Bu kameradaky wakalara baha berlende emeli aňyň üns bermeli goşmaça bellikleriniň sanawy. | 3 |
| `review.genai.debug_save_thumbnails.label` | Сохранить миниатюры | Kiçi suratlary saklamak | 14 |
| `review.genai.debug_save_thumbnails.description` | Сохранять миниатюры, отправленные провайдеру GenAI, для отладки и проверки. | Barlag üçin emeli aňa iberilýän kiçi suratlary saklamak. | 14 |
| `review.genai.enabled_in_config.description` | Отслеживает, были ли описания обзора GenAI изначально включены в статической конфигурации. | Konfigurasiýa faýlynda wakalaryň emeli aň beýanynyň açyk bolandygyny görkezýär. | 3, 11 |
| `review.genai.frame_mode.label` | Подача кадров | Kadrlaryň berlişi |  |
| `review.genai.frame_mode.description` | Как кадры передаются модели. 'frames': сначала промпт, затем кадры; подходит моделям, которые сами хорошо следят за последовательностью. 'annotated_frames': каждый кадр подписан, а между кадрами добавлены заметки об отслеживаемых объектах; помогает моделям, которые путаются, когда действие повторяется или идёт в обратную сторону. | Kadrlaryň modele nähili berilýändigi. «frames» ilki görkezmäni, soň kadrlary iberýär: bu kadrlaryň yzygiderliligine özi gowy düşünýän modellere laýyk. «annotated_frames» her kadry belgileýär we obýekt yzarlamasyndan alnan bellikleri goşýar: bu gaýtalanýan ýa-da yzyna gaýdýan hereketde ýalňyşýan modellere kömek edýär. | 20 |
| `review.genai.response_style.label` | Стиль ответа | Jogabyň ýazuw usuly |  |
| `review.genai.response_style.description` | Готовый стиль текста для описаний обзора. От него зависят тон и подробность заголовка, сводки и описания сцены, которые видит пользователь; 'default' оставляет встроенный промпт без изменений. | Emeli aň beýanlarynyň ýazuw usuly. Taýýar usullar sözbaşynyň, gysga mazmunyň we sahna beýanynyň äheňini we jikme-jikligini üýtgedýär. «default» içki görkezmäni üýtgetmeýär. |  |
| `review.genai.activity_context_prompt.label` | Промпт контекста активности | Ýagdaý barada görkezme | 29 |
| `review.genai.activity_context_prompt.description` | Пользовательский промпт, описывающий, какая активность считается подозрительной, а какая нет, для контекста сводок GenAI. | Emeli aň dogry netije çykarar ýaly, nämäniň şübheli, nämäniň adaty hereketdigini düşündirýän öz görkezmäňiz. |  |
| `semantic_search.triggers.description` | Действия и критерии соответствия для триггеров семантического поиска, специфичных для камеры. | Bu kameranyň many boýunça gözleg triggerleriniň hereketleri we şertleri. |  |
| `semantic_search.triggers.friendly_name.description` | Необязательное понятное имя, отображаемое в пользовательском интерфейсе для этого триггера. | Triggeriň interfeýsde görünýän ady (hökman däl). |  |
| `semantic_search.triggers.enabled.description` | Включить или отключить этот триггер семантического поиска. | Bu many boýunça gözleg triggerini açmak ýa-da öçürmek. | 11 |
| `semantic_search.triggers.type.description` | Тип триггера: 'thumbnail' (совпадение с изображением) или 'description' (совпадение с текстом). | Triggeriň görnüşi: «thumbnail» (surat boýunça) ýa-da «description» (tekst boýunça). | 14 |
| `semantic_search.triggers.data.description` | Текстовая фраза или идентификатор миниатюры для сопоставления с отслеживаемыми объектами. | Yzarlanýan obýektler bilen deňeşdirilýän tekst ýa-da kiçi suratyň ID belgisi. | 14, 20 |
| `semantic_search.triggers.threshold.description` | Минимальный показатель сходства (0-1), необходимый для активации этого триггера. | Triggeriň işlemegi üçin iň pes meňzeşlik (0-1). |  |
| `semantic_search.triggers.actions.description` | Список действий при срабатывании триггера (notification, sub_label, attribute). | Trigger işlände ýerine ýetirilýän hereketleriň sanawy (notification, sub_label, attribute). |  |
| `timestamp_style.format.description` | Строка формата даты и времени, используемая для меток времени (коды формата даты и времени Python). | Suratdaky sene we wagtyň görnüşi (Python sene kodlary). | 14 |
| `timestamp_style.effect.description` | Визуальный эффект для текста метки времени (нет, сплошной, тень). | Sene we wagt ýazgysynyň görnüşi (none, solid, shadow). | 13 |
| `best_image_timeout.label` | Таймаут лучшего кадра | Iň gowy surata garaşmak | 14 |
| `best_image_timeout.description` | Как долго ждать кадр с наибольшей уверенностью. | Takyklygy iň ýokary surata näçe wagt garaşylýandygy. | 14 |
| `mqtt.enabled.label` | Отправлять изображение | Surat ibermek | 14 |
| `mqtt.enabled.description` | Включить публикацию снимков объектов в MQTT-топики этой камеры. | Bu kamerada obýektleriň suratyny MQTT temalaryna ibermegi açmak. | 11, 14, 20 |
| `mqtt.timestamp.label` | Добавить временную метку | Sene we wagt goşmak |  |
| `mqtt.timestamp.description` | Накладывать временную метку на изображения, публикуемые в MQTT. | MQTT-e iberilýän suratlara sene we wagt ýazmak. | 14 |
| `mqtt.bounding_box.label` | Добавить ограничивающую рамку | Çarçuwa goşmak |  |
| `mqtt.bounding_box.description` | Рисовать ограничивающие рамки на изображениях, публикуемых в MQTT. | MQTT-e iberilýän suratlarda çarçuwa çyzmak. | 14 |
| `mqtt.crop.label` | Обрезать изображение | Suraty kesmek | 14 |
| `mqtt.crop.description` | Обрезать изображения, публикуемые в MQTT, по ограничивающей рамке обнаруженного объекта. | MQTT-e iberilýän suratlary anyklanan obýektiň çarçuwasy boýunça kesmek. | 5, 14, 20 |
| `mqtt.height.label` | Высота изображения | Suratyň beýikligi | 14 |
| `mqtt.height.description` | Высота (в пикселях) для изменения размера изображений, публикуемых в MQTT. | MQTT-e iberilýän suratlaryň beýikligi (piksel). | 14 |
| `mqtt.required_zones.label` | Обязательные зоны | Hökmany zolaklar |  |
| `mqtt.required_zones.description` | Зоны, в которые должен войти объект, чтобы изображение было опубликовано в MQTT. | MQTT-e surat iberilmegi üçin obýektiň girmeli zolaklary. | 14, 20 |
| `mqtt.quality.label` | Качество JPEG | JPEG hili |  |
| `mqtt.quality.description` | Качество JPEG изображений, публикуемых в MQTT (0-100). | MQTT-e iberilýän suratlaryň JPEG hili (0-100). | 14 |
| `notifications.ttl.label` | Доставка уведомлений | Bildirişiň garaşýan wagty | 12 |
| `notifications.ttl.description` | Что делает push-сервис с уведомлением об активной тревоге, если ваше устройство недоступно. «Сразу»: доставить немедленно или отбросить. «Надёжно»: повторять попытки до 30 секунд. Уведомление об окончании тревоги всегда хранится до часа. | Duýduryş dowam edýän wagty iberilen bildirişiň enjamyňyz elýeterli däl bolsa näme edilýändigi. «Immediate» bildirişi derrew ýetirýär ýa-da ýatyrýar. «Reliable» ony 30 sekunda çenli gaýtalap iberýär. Duýduryş gutaranda iberilýän bildiriş hemişe bir sagada çenli saklanýar. | 4, 9, 12 |
| `notifications.enabled_in_config.label` | Исходное состояние уведомлений | Bildirişleriň başdaky ýagdaýy | 12 |
| `notifications.enabled_in_config.description` | Указывает, были ли уведомления включены в исходной статической конфигурации. | Konfigurasiýa faýlynda bildirişleriň açyk bolandygyny görkezýär. | 11, 12 |
| `onvif.host.label` | Хост ONVIF | ONVIF hosty |  |
| `onvif.host.description` | Хост (и дополнительная схема) для службы ONVIF для этой камеры. | Bu kameranyň ONVIF hyzmatynyň hosty (http:// ýa-da https:// hem goşup bolýar). |  |
| `onvif.port.label` | Порт ONVIF | ONVIF porty |  |
| `onvif.port.description` | Номер порта для службы ONVIF. | ONVIF hyzmatynyň port belgisi. |  |
| `onvif.user.label` | Имя пользователя ONVIF | ONVIF ulanyjy ady |  |
| `onvif.user.description` | Имя пользователя для аутентификации ONVIF; на некоторых устройствах требуется администратор для ONVIF. | ONVIF üçin ulanyjy ady. Käbir enjamlarda ONVIF üçin administrator gerek. |  |
| `onvif.password.label` | Пароль ONVIF | ONVIF paroly | 10 |
| `onvif.password.description` | Пароль для аутентификации ONVIF. | ONVIF üçin parol. | 10 |
| `onvif.tls_insecure.label` | Отключить проверку TLS | TLS barlagyny öçürmek |  |
| `onvif.tls_insecure.description` | Пропустить проверку TLS и отключить дайджест-аутентификацию для ONVIF (небезопасно; использовать только в безопасных сетях). | ONVIF üçin TLS barlagyny we «digest» girişini öçürmek (howply: diňe ygtybarly torda ulanyň). |  |
| `onvif.profile.label` | Профиль ONVIF | ONVIF profili |  |
| `onvif.profile.description` | Конкретный медиа-профиль ONVIF, используемый для элемента управления PTZ, соответствующий токену или имени. Если этот параметр не установлен, автоматически выбирается первый профиль с действительной конфигурацией PTZ. | PTZ dolandyrmak üçin ulanylýan ONVIF media profili, tokeni ýa-da ady boýunça. Görkezilmese, PTZ sazlamasy dogry bolan birinji profil özi saýlanýar. |  |
| `onvif.autotracking.calibrate_on_startup.label` | Калибровка при запуске | Işe girende kalibrlemek | 30 |
| `onvif.autotracking.calibrate_on_startup.description` | Измерять скорость моторов PTZ при запуске, чтобы точнее отслеживать объекты. После калибровки Frigate запишет в конфигурацию movement_weights. | Yzarlama takyk bolar ýaly, işe girende PTZ hereketlendirijileriniň tizligini ölçemek. Kalibrlemeden soň Frigate konfigurasiýadaky movement_weights bahasyny özi täzeleýär. | 30 |
| `onvif.autotracking.zooming.description` | Управляет масштабированием: отключено (только поворот и наклон), абсолютное (самый совместимый режим) или относительное (одновременный поворот, наклон и масштабирование). | Ýakynlaşdyrmagyň tertibi: disabled (diňe çepe-saga we ýokary-aşak öwürmek), absolute (köp kamera laýyk) ýa-da relative (çepe-saga, ýokary-aşak öwürmek we ýakynlaşdyrmak bir wagtda). |  |
| `onvif.autotracking.zoom_factor.label` | Уровень масштабирования | Ýakynlaşdyrma derejesi |  |
| `onvif.autotracking.zoom_factor.description` | Уровень зума на отслеживаемых объектах. Меньшие значения оставляют в кадре больше сцены; большие приближают сильнее, но могут потерять объект. Значения от 0.1 до 0.75. | Yzarlanýan obýektiň näçe ýakynlaşdyrylýandygy. Pes bahada sahnanyň köp bölegi görünýär. Ýokary bahada obýekt ýakyn görünýär, ýöne ony ýitirmek mümkin. Baha 0.1 bilen 0.75 aralygynda. | 20 |
| `onvif.autotracking.return_preset.label` | Предустановка для возврата | Gaýdyp barmaly ýagdaý |  |
| `onvif.autotracking.return_preset.description` | Имя предустановки ONVIF, настроенное в прошивке камеры, к которому можно вернуться после завершения отслеживания. | Yzarlama gutaranda kameranyň gaýdyp barýan, kamerada sazlanan ONVIF ýagdaýynyň ady. |  |
| `onvif.autotracking.timeout.label` | Тайм-аут возврата | Gaýdyp barmazdan öň garaşmak |  |
| `onvif.autotracking.timeout.description` | Подождите это количество секунд после потери отслеживания, прежде чем возвращать камеру в заданное положение. | Obýekt ýitenden soň kameranyň taýýar ýagdaýa gaýdyp barmazdan öň näçe sekunt garaşýandygy. | 20 |
| `onvif.autotracking.movement_weights.label` | Вес движения | Hereket koeffisiýentleri |  |
| `onvif.autotracking.movement_weights.description` | Калибровочные значения автоматически генерируются при калибровке камеры. Не вносите изменения вручную. | Kamera kalibrlenende özi döreýän bahalar. El bilen üýtgetmäň. | 30 |
| `onvif.autotracking.enabled_in_config.label` | Исходное состояние автотрека | Awtomatik yzarlamanyň başdaky ýagdaýy |  |
| `onvif.autotracking.enabled_in_config.description` | Внутреннее поле для отслеживания того, включено ли в конфигурации автоотслеживание. | Konfigurasiýada awtomatik yzarlamanyň açyk bolandygyny görkezýän içki meýdança. | 11 |
| `onvif.ignore_time_mismatch.label` | Игнорировать несоответствие времени | Wagtyň tapawudyny hasaba almazlyk |  |
| `onvif.ignore_time_mismatch.description` | Игнорировать расхождение времени между камерой и сервером Frigate при обмене по ONVIF. | ONVIF aragatnaşygynda kamera bilen Frigate serweriniň wagtynyň tapawudyny hasaba almazlyk. |  |
| `zones.enabled_in_config.label` | Исходное состояние зоны. | Zolagyň başdaky ýagdaýy |  |
| `zones.coordinates.description` | Координаты многоугольника зоны. Можно задать строкой через запятую или списком строк. Координаты должны быть относительными (0-1) или абсолютными (устаревший вариант). | Zolagyň ýerini görkezýän köpburçlugyň koordinatalary. Otur bilen bölünen setir ýa-da setirleriň sanawy bolup biler. Koordinatalar 0 bilen 1 aralygynda ýa-da pikselde (köne usul) ýazylýar. |  |
| `zones.distances.label` | Реальные расстояния | Hakyky aralyklar |  |
| `zones.distances.description` | Необязательные реальные длины сторон четырёхугольника зоны для расчёта скорости или расстояния. Если заданы, должно быть ровно 4 значения. | Tizligi ýa-da aralygy hasaplamak üçin dörtburç zolagyň her tarapynyň hakyky uzynlygy (hökman däl). Görkezilse, takyk 4 baha bolmaly. |  |
| `enabled_in_config.label` | Исходное состояние камеры | Kameranyň başdaky ýagdaýy |  |
| `enabled_in_config.description` | Сохраняет исходное состояние камеры. | Kameranyň başdaky ýagdaýyny saklaýar. |  |

## Только общие настройки (`config/global.json`)

| Ключ | Русский | Туркменский | Вопрос |
| --- | --- | --- | --- |
| `version.description` | Число или строка версии текущей конфигурации, которая может использоваться для определения миграций или форматирования изменений. | Konfigurasiýanyň wersiýasy (san ýa-da setir). Köne görnüşden geçişi we format üýtgemesini anyklamaga kömek edýär. | 5 |
| `environment_vars.description` | Пары ключ/значения для переменных окружения которые необходимо задать для процесса Frigate в Home Assistant OS. Пользователи, которые не исползуют HAOS должны испольовать переменные окружения в Docker. | Home Assistant OS-da Frigate prosesi üçin gurşaw üýtgeýjileri (ady we bahasy). Başga ulgamlarda Docker-iň gurşaw üýtgeýjilerini ulanyň. |  |
| `logger.default.description` | Стандартный глобальный уровень логирования (debug, info, warning, error). | Žurnalyň adaty jikme-jikligi (debug, info, warning, error). | 22 |
| `logger.logs.label` | Уровень логирования для каждого процесса | Aýry prosesler üçin žurnal derejesi | 22 |
| `logger.logs.description` | Переопределение уровня логирования отдельных компонентов для увеличения или уменьшения детализации конкретных модулей. | Aýry bölekler üçin žurnalyň jikme-jikligini artdyrmak ýa-da azaltmak. | 22 |
| `auth.enabled.description` | Включить встроенную аутентификацию для интерфейса Frigate. | Frigate interfeýsine öz ulanyjy ady we paroly bilen girmegi açmak. | 10, 11 |
| `auth.reset_admin_password.description` | Если выбрано, сбросить пароль администратора при запуске и отобразить новый пароль в логе. | Açyk bolsa, Frigate işe girende administratoryň paroly täzelenýär we täze parol žurnala ýazylýar. | 10, 11, 22 |
| `auth.cookie_name.label` | Имя куки JWT | JWT cookie-niň ady |  |
| `auth.cookie_name.description` | Имя куки, используемого для хранения JWT токена для стандартной аутенфикации. | Giriş üçin JWT tokenini saklaýan cookie-niň ady. |  |
| `auth.cookie_secure.label` | Защищённый cookie (secure) | Cookie-niň «secure» belligi |  |
| `auth.cookie_secure.description` | Всегда ставить флаг secure для cookie входа. При работе через TLS Frigate ставит его сам; включите, если TLS завершается на обратном прокси перед Frigate. Если прокси подключается к TLS-порту Frigate, открывать Frigate в браузере нужно по HTTPS, иначе войти не получится. | Giriş cookie-sine hemişe «secure» belligini goýmak. TLS açyk bolsa, Frigate muny özi edýär. TLS Frigate-iň öňündäki proksi serwerde gutarýan bolsa, açyň. TLS portuna birikýän proksi Frigate-i brauzerlere HTTPS arkaly bermeli. | 11 |
| `auth.session_length.description` | Длина сессии в секундах для JWT сессий. | JWT sessiýasynyň dowamlylygy (sekunt). |  |
| `auth.refresh_time.label` | Окно обновления сессии | Sessiýany uzaltmagyň wagty |  |
| `auth.refresh_time.description` | Когда сессия в стольки секундах от истечения, обновить её обратно к полной длительности. | Sessiýanyň gutarmagyna şunça sekunt galanda, ol ýene doly möhlete uzaldylýar. |  |
| `auth.failed_login_rate_limit.label` | Ограничение неудачных попыток входа | Giriş synanyşyklarynyň çägi |  |
| `auth.failed_login_rate_limit.description` | Правила ограничения частоты неудачных попыток входа для снижения риска перебора паролей. | Paroly saýlap tapmagyň öňüni almak üçin şowsuz giriş synanyşyklaryny çäklendirýän düzgünler. | 10 |
| `auth.trusted_proxies.label` | Доверенные прокси | Ygtybarly proksi serwerler |  |
| `auth.trusted_proxies.description` | Список IP доверенных прокси, используемых при определении IP клиента для ограничения частоты запросов. | Synanyşyklar çäklendirilende ulanyjynyň IP salgysyny anyklamak üçin ygtybarly proksi serwerleriň IP salgylary. | 5 |
| `auth.roles.label` | Сопоставления ролей | Rollaryň kameralary |  |
| `auth.roles.description` | Сопоставление ролей со списками камер. Пустой список даёт роли доступ ко всем камерам. | Rollaryň haýsy kameralary görýändigi. Sanaw boş bolsa, rol ähli kameralary görýär. |  |
| `auth.admin_first_time_login.label` | Флаг первого входа администратора | Administratoryň ilkinji girişi |  |
| `auth.admin_first_time_login.description` | Если включено, интерфейс может показать ссылку со справкой на странице входа о том, как войти после сброса пароля администратора. | Açyk bolsa, giriş sahypasynda administratoryň paroly täzelenenden soň nähili girmelidigini düşündirýän salgy görkezilip bilner. | 10, 11 |
| `database.path.label` | Путь к базе данных | Maglumat bazasynyň ýeri |  |
| `database.path.description` | Путь файловой системы, где будет храниться файл базы данных Frigate SQLite. | Frigate-iň SQLite maglumat bazasynyň faýlynyň saklanýan ýeri. |  |
| `mqtt.enabled.description` | Включить или отключить интеграцию MQTT для состояния, событий и снимков. | Ýagdaýlary, wakalary we suratlary MQTT arkaly ibermegi açmak ýa-da öçürmek. | 3, 11, 14 |
| `mqtt.host.label` | Хост MQTT | MQTT hosty |  |
| `mqtt.host.description` | Имя хоста или IP-адрес брокера MQTT. | MQTT serweriniň host ady ýa-da IP salgysy. |  |
| `mqtt.port.label` | Порт MQTT | MQTT porty |  |
| `mqtt.port.description` | Порт брокера MQTT (обычно 1883 для обычного MQTT). | MQTT serweriniň porty (adaty MQTT üçin köplenç 1883). |  |
| `mqtt.topic_prefix.label` | Префикс топика | Temanyň başy |  |
| `mqtt.topic_prefix.description` | Префикс топика MQTT для всех топиков Frigate; должен быть уникальным при запуске нескольких экземпляров. | Frigate-iň ähli MQTT temalarynyň başynda goýulýan söz. Birnäçe Frigate işleýän bolsa, her birinde başga bolmaly. |  |
| `mqtt.client_id.label` | Идентификатор клиента | Müşderi belgisi (Client ID) |  |
| `mqtt.client_id.description` | Идентификатор клиента, используемый при подключении к брокеру MQTT; должно быть уникальным для каждого экземпляра. | MQTT serwerine birikmek üçin belgi. Her Frigate-de başga bolmaly. |  |
| `mqtt.stats_interval.label` | Интервал статистики | Statistikany ibermegiň aralygy |  |
| `mqtt.stats_interval.description` | Интервал в секундах для публикации статистики системы и камеры в MQTT. | Ulgamyň we kameralaryň statistikasynyň näçe sekuntdan bir MQTT-e iberilýändigi. |  |
| `mqtt.user.description` | Необязательное имя пользователя MQTT; можно задать через переменные среды или секреты. | MQTT ulanyjy ady (hökman däl). Gurşaw üýtgeýjileri ýa-da «secrets» arkaly hem berip bolýar. |  |
| `mqtt.password.description` | Дополнительный пароль MQTT; могут быть предоставлены через переменные среды или секреты. | MQTT paroly (hökman däl). Gurşaw üýtgeýjileri ýa-da «secrets» arkaly hem berip bolýar. | 10 |
| `mqtt.tls_ca_certs.label` | TLS Сертификаты CA | TLS CA sertifikatlary |  |
| `mqtt.tls_ca_certs.description` | Путь к сертификату CA для подключений TLS к брокеру (для самозаверяющих сертификатов). | Serwere TLS arkaly birikmek üçin CA sertifikatynyň ýeri (sertifikat öz-özünden gol çekilen bolsa). |  |
| `mqtt.tls_client_cert.label` | Сертификат клиента | Müşderi sertifikaty |  |
| `mqtt.tls_client_cert.description` | Путь сертификата клиента для взаимной аутентификации TLS; не устанавливайте пользователя/пароль при использовании клиентских сертификатов. | Iki taraplaýyn TLS barlagy üçin müşderi sertifikatynyň ýeri. Sertifikat ulanylsa, ulanyjy adyny we paroly ýazmaň. | 10 |
| `mqtt.tls_client_key.label` | Ключ клиента | Müşderi açary |  |
| `mqtt.tls_client_key.description` | Путь закрытого ключа для сертификата клиента. | Müşderi sertifikatynyň gizlin açarynyň ýeri. |  |
| `mqtt.tls_insecure.label` | TLS небезопасно | Howpsuz däl TLS |  |
| `mqtt.tls_insecure.description` | Разрешите небезопасные соединения TLS, пропустив проверку имени хоста (не рекомендуется). | Host adyny barlamazdan TLS birikmesine rugsat bermek (maslahat berilmeýär). |  |
| `mqtt.qos.description` | Уровень качества обслуживания для публикаций/подписок MQTT (0, 1 или 2). | MQTT iberişiniň we kabul edişiniň hyzmat derejesi (Quality of Service: 0, 1 ýa-da 2). |  |
| `networking.ipv6.label` | Конфигурация IPv6 | IPv6 sazlamalary |  |
| `networking.ipv6.description` | Специальные настройки IPv6 для сетевых служб Frigate. | Frigate-iň tor hyzmatlary üçin IPv6 sazlamalary. |  |
| `networking.ipv6.enabled.description` | Включить поддержку IPv6 для сервисов Frigate (API и UI), где это применимо. | Mümkin bolan ýerlerde Frigate hyzmatlary (API we interfeýs) üçin IPv6 açmak. | 11 |
| `networking.listen.label` | Конфигурация прослушиваемых портов | Diňlenýän portlaryň sazlamalary |  |
| `networking.listen.description` | Конфигурация внутренних и внешних портов прослушивания. Это для продвинутых пользователей. В большинстве случаев рекомендуется изменить раздел портов в файле компоновки Docker. | Içki we daşky portlaryň sazlamalary. Bu tejribeli ulanyjylar üçin. Köp ýagdaýda munuň ýerine Docker compose faýlynyň «ports» bölümini üýtgetmek maslahat berilýär. |  |
| `networking.listen.internal.label` | Внутренний порт | Içki port |  |
| `networking.listen.internal.description` | Внутренний порт прослушивания для Frigate (по умолчанию 5000). | Frigate-iň içki porty (başdaky baha 5000). |  |
| `networking.listen.external.label` | Внешний порт | Daşky port |  |
| `networking.listen.external.description` | Внешний порт прослушивания для Frigate (по умолчанию 8971). | Frigate-iň daşky porty (başdaky baha 8971). |  |
| `proxy.header_map.label` | Сопоставление заголовков | Sözbaşylaryň gabatlygy |  |
| `proxy.header_map.description` | Сопоставление входящих заголовков прокси с полями пользователя и роли Frigate для аутентификации через прокси. | Proksi serwerden gelýän sözbaşylaryň (header) Frigate-iň ulanyjy we rol meýdançalaryna gabatlygy. |  |
| `proxy.header_map.user.label` | Заголовок пользователя | Ulanyjy sözbaşysy |  |
| `proxy.header_map.user.description` | Заголовок, содержащий аутентифицированное имя пользователя, предоставленное вышестоящим прокси-сервером. | Proksi serweriň barlan ulanyjysynyň adyny saklaýan sözbaşy (header). |  |
| `proxy.header_map.role.label` | Заголовок роли | Rol sözbaşysy |  |
| `proxy.header_map.role.description` | Заголовок с ролью или группами аутентифицированного пользователя от upstream-прокси. | Proksi serweriň barlan ulanyjysynyň roluny ýa-da toparlaryny saklaýan sözbaşy (header). |  |
| `proxy.header_map.role_map.label` | Сопоставление ролей | Rollaryň gabatlygy |  |
| `proxy.header_map.role_map.description` | Сопоставление значений групп из upstream с ролями Frigate (например, группы администраторов: с ролью admin). | Proksi serwerdäki toparlaryň Frigate rollaryna gabatlygy (mysal üçin, administratorlar topary «admin» roluna). |  |
| `proxy.logout_url.label` | URL выхода | Çykyş salgysy |  |
| `proxy.logout_url.description` | URL для перенаправления пользователей при выходе из системы через прокси. | Ulanyjy proksi arkaly çykanda açylýan URL salgy. | 11 |
| `proxy.auth_secret.label` | Секрет прокси | Proksiniň gizlin açary |  |
| `proxy.auth_secret.description` | Необязательный секрет проверяется по заголовку X-Proxy-Secret для проверки доверенных прокси. | Ygtybarly proksini barlamak üçin X-Proxy-Secret sözbaşysy bilen deňeşdirilýän gizlin açar (hökman däl). |  |
| `proxy.default_role.description` | Роль по умолчанию для пользователей, вошедших через прокси, если ни одно сопоставление ролей не подошло. Укажите 'none', чтобы закрыть доступ пользователям без сопоставления. | Rol gabatlygy tapylmadyk proksi ulanyjylaryna berilýän rol. Beýle ulanyjylara girişi gadagan etmek üçin «none» goýuň. |  |
| `proxy.separator.label` | Символ-разделитель | Bölüji belgi |  |
| `proxy.separator.description` | Символ, используемый для разделения нескольких значений, указанных в заголовках прокси. | Proksi sözbaşylarynda birnäçe bahany bölýän belgi. |  |
| `telemetry.analytics.description` | Раз в день отправлять один анонимный отчёт об использовании, чтобы разработчики Frigate понимали, что поддерживать. Пока настройка выключена, ничего не отправляется. | Frigate-i ösdürýänlere nämäni goldamalydygyny çözmäge kömek etmek üçin günde bir gezek ulanylyş barada anonim hasabat ibermek. Bu açylýança hiç zat iberilmeýär. | 11 |
| `telemetry.network_interfaces.label` | Сетевые интерфейсы | Tor interfeýsleri |  |
| `telemetry.network_interfaces.description` | Список префиксов имен сетевых интерфейсов для отслеживания статистики пропускной способности. | Maglumat tizligi ölçenýän tor interfeýsleriniň atlarynyň başy. |  |
| `telemetry.stats.description` | Опции для включения/выключения сбора различной статистики системы и GPU. | Ulgamyň we wideokartanyň statistikasyny ýygnamagy açýan ýa-da öçürýän sazlamalar. | 11 |
| `telemetry.stats.amd_gpu_stats.label` | Статистика AMD GPU | AMD wideokartasynyň statistikasy |  |
| `telemetry.stats.amd_gpu_stats.description` | Включить сбор статистики AMD GPU, если GPU AMD присутствует. | AMD wideokartasy bar bolsa, onuň statistikasyny ýygnamak. |  |
| `telemetry.stats.intel_gpu_stats.label` | Статистика Intel GPU | Intel wideokartasynyň statistikasy |  |
| `telemetry.stats.intel_gpu_stats.description` | Включить сбор статистики Intel GPU, если GPU Intel присутствует. | Intel wideokartasy bar bolsa, onuň statistikasyny ýygnamak. |  |
| `telemetry.stats.network_bandwidth.label` | Пропускная способность сети | Toruň maglumat tizligi |  |
| `telemetry.stats.network_bandwidth.description` | Включить мониторинг сетевой пропускной способности по процессам для FFmpeg камер и детекторов (требуются capabilities). | Kameralaryň ffmpeg prosesleriniň we detektorlaryň maglumat tizligini aýratynlykda ölçemek (goşmaça ulgam rugsady gerek). |  |
| `telemetry.stats.intel_gpu_device.label` | Устройство Intel GPU | Intel wideokarta enjamy |  |
| `telemetry.stats.intel_gpu_device.description` | Адрес шины PCI или путь к устройству DRM (например, /dev/dri/card1), используемый для закрепления статистики Intel GPU на конкретном устройстве, если их несколько. | Birnäçe Intel wideokartasy bar bolsa, statistikasy alynjak enjamyň PCI salgysy ýa-da DRM ýoly (mysal üçin /dev/dri/card1). |  |
| `telemetry.version_check.description` | Включить внешнюю проверку наличия более новой версии Frigate. | Frigate-iň täze wersiýasynyň çykandygyny internet arkaly barlamak. |  |
| `tls.enabled.description` | Включить TLS для веб-интерфейса и API Frigate на настроенном TLS-порту. | Görkezilen TLS portunda Frigate-iň interfeýsi we API üçin TLS açmak. | 11 |
| `models.scene.label` | Сцена модели | Modeliň sahnasy |  |
| `models.scene.description` | Название окружения камеры, для которого предназначена модель, например thermal. Камеры выбирают модель по соответствующему значению параметра detect.scene. Если параметр не задан, используется модель default. | Bu modeliň haýsy görnüşli ýerdäki kameralar üçin niýetlenendigi, mysal üçin «thermal». Kamera modeli detect.scene bahasynyň gabat gelmegi boýunça saýlaýar. Baha görkezilmedik kameralarda «default» model ulanylýar. |  |
| `models.devices.description` | Оборудование, на котором работает модель, в виде '&lt;detector>' или '&lt;detector>:&lt;device>' (например, 'edgetpu:pci:0' или 'openvino:GPU'). Если указать одно устройство несколько раз, на нём запустится несколько процессов обнаружения. | Modeliň işleýän enjamlary, «&lt;detector>» ýa-da «&lt;detector>:&lt;device>» görnüşinde (mysal üçin «edgetpu:pci:0» ýa-da «openvino:GPU»). Bir enjam birnäçe gezek ýazylsa, onda goşmaça anyklama prosesleri işleýär. | 5 |
| `models.path.label` | Путь к своей модели обнаружения объектов | Öz anyklama modeliňiziň ýeri | 5 |
| `models.path.description` | Путь к файлу своей модели обнаружения (или plus://&lt;model_id> для моделей Frigate+). | Öz anyklama modeliňiziň faýlynyň ýeri (Frigate+ modelleri üçin plus://&lt;model_id>). | 5 |
| `models.labelmap_path.label` | Карта меток для своей модели обнаружения | Öz detektoryňyzyň bellikler faýly |  |
| `models.labelmap_path.description` | Путь к файлу карты меток, который сопоставляет номера классов с текстовыми метками для детектора. | Detektoryň san görnüşindäki synplaryny bellik atlaryna öwürýän faýlyň ýeri. |  |
| `models.width.label` | Ширина входа модели обнаружения | Modele berilýän şekiliň ini |  |
| `models.width.description` | Ширина входного тензора модели в пикселях. | Modele berilýän şekiliň ini (piksel). |  |
| `models.height.label` | Высота входа модели обнаружения | Modele berilýän şekiliň beýikligi |  |
| `models.height.description` | Высота входного тензора модели в пикселях. | Modele berilýän şekiliň beýikligi (piksel). |  |
| `models.labelmap.label` | Настройка карты меток | Bellikler sanawyny üýtgetmek |  |
| `models.labelmap.description` | Замены и переназначения, которые добавляются к стандартной карте меток. | Adaty bellikler sanawyna goşulýan ýa-da onuň ýerine ulanylýan ýazgylar. | 13 |
| `models.attributes_map.label` | Связь меток объектов с метками атрибутов | Obýektleriň alamatlary | 20 |
| `models.attributes_map.description` | Какие метки атрибутов относятся к меткам объектов; нужно для добавления сведений к объекту (например, 'car' -> ['license_plate']). | Obýekt bellikleriniň alamat belliklerine gabatlygy (mysal üçin 'car' -> ['license_plate']). | 20 |
| `models.input_pixel_format.label` | Цветовой формат пикселей на входе модели | Modele berilýän şekiliň reňk görnüşi |  |
| `models.input_pixel_format.description` | Цветовое пространство пикселей, которое ожидает модель: 'rgb', 'bgr' или 'yuv'. | Modeliň garaşýan reňk görnüşi: «rgb», «bgr» ýa-da «yuv». |  |
| `models.model_type.label` | Тип модели обнаружения объектов | Anyklama modeliniň görnüşi | 5 |
| `models.model_type.description` | Архитектура модели (ssd, yolox, yolonas, yolo-generic, rfdetr, dfine); некоторые детекторы используют её для оптимизации. | Modeliň gurluşynyň görnüşi (ssd, yolox, yolonas, yolo-generic, rfdetr, dfine). Käbir detektorlar muny işi tizleşdirmek üçin ulanýar. |  |
| `genai.api_key.description` | Ключ API, необходимый некоторым поставщикам (также может быть установлен через переменные среды). | Käbir prowaýderler üçin gerek bolan API açary (gurşaw üýtgeýjileri arkaly hem berip bolýar). |  |
| `genai.base_url.label` | Базовый URL | Esasy URL salgy |  |
| `genai.base_url.description` | Базовый URL для self-hosted или совместимых провайдеров (например, экземпляр Ollama). | Öz serweriňizde işleýän ýa-da laýyk gelýän prowaýderiň esasy URL salgysy (mysal üçin Ollama). |  |
| `genai.model.description` | Модель провайдера для генерации описаний или сводок. | Beýan we gysga mazmun döretmek üçin prowaýderiň ulanylýan modeli. |  |
| `genai.provider.description` | Провайдер GenAI (например: ollama, gemini, openai). | Ulanylýan emeli aň prowaýderi (mysal üçin: ollama, gemini, openai). |  |
| `genai.roles.description` | Роли GenAI (chat, descriptions, embeddings, transcribe); на каждую роль один провайдер. По умолчанию назначены chat, descriptions и embeddings; transcribe нужно указать отдельно. | Emeli aňyň rollary (chat, descriptions, embeddings, transcribe). Her rolda bir prowaýder bolýar. Başda diňe chat, descriptions we embeddings berilýär, transcribe roluny özüňiz goşmaly. |  |
| `genai.provider_options.label` | Параметры провайдера | Prowaýderiň sazlamalary |  |
| `genai.provider_options.description` | Дополнительные параметры конкретного провайдера для клиента GenAI. | Emeli aň müşderisine berilýän, prowaýdere degişli goşmaça sazlamalar. |  |
| `genai.runtime_options.label` | Параметры времени выполнения | Işleýän wagtyndaky sazlamalar |  |
| `genai.runtime_options.description` | Параметры выполнения, передаваемые провайдеру при каждом запросе инференса. | Her soragda prowaýdere berilýän sazlamalar. |  |
| `birdseye.restream.label` | Рестрим RTSP | RTSP gaýtadan ýaýlymy |  |
| `birdseye.restream.description` | Повторно транслировать вывод Birdseye в канал RTSP; включение этого параметра обеспечит непрерывную работу Birdseye. | Birdseye görnüşini RTSP akymy hökmünde gaýtadan ýaýlyma bermek. Açylsa, Birdseye üznüksiz işleýär. | 11, 21 |
| `birdseye.width.description` | Выходная ширина (в пикселях) составного кадра Birdseye. | Birdseye şekiliniň ini (piksel). |  |
| `birdseye.height.description` | Выходная высота (в пикселях) составного кадра Birdseye. | Birdseye şekiliniň beýikligi (piksel). |  |
| `birdseye.quality.label` | Качество кодирования | Şekiliň hili |  |
| `birdseye.quality.description` | Качество кодирования для канала Birdseye mpeg1 (1 самое высокое качество, 31 самое низкое). | Birdseye-iň mpeg1 akymynyň hili (1 iň ýokary, 31 iň pes). | 21 |
| `birdseye.inactivity_threshold.label` | Порог неактивности | Hereketsizlik çägi |  |
| `birdseye.inactivity_threshold.description` | Секунды бездействия, после которых камера перестанет отображаться в Birdseye. | Kamerada şunça sekunt hereket bolmasa, ol Birdseye görnüşinden aýrylýar. |  |
| `birdseye.layout.description` | Варианты компоновки композиции Birdseye. | Kameralaryň Birdseye görnüşinde ýerleşişiniň sazlamalary. |  |
| `birdseye.layout.scaling_factor.label` | Коэффициент масштабирования | Ulaltma koeffisiýenti |  |
| `birdseye.layout.scaling_factor.description` | Коэффициент масштабирования, используемый калькулятором макета (диапазон от 1,0 до 5,0). | Kameralaryň ýerleşişi hasaplananda ulanylýan ulaltma koeffisiýenti (1.0 bilen 5.0 aralygynda). |  |
| `birdseye.layout.max_cameras.description` | Максимальное количество камер для одновременного отображения в Birdseye; показывает самые последние камеры. | Birdseye görnüşinde bir wagtda görkezilýän kameralaryň iň köp sany. Iň soňky işjeň kameralar görkezilýär. |  |
| `birdseye.idle_heartbeat_fps.label` | Частота кадров в простое | Hereketsiz wagtdaky kadr/s |  |
| `birdseye.idle_heartbeat_fps.description` | Количество кадров в секунду для повторной отправки последнего составленного кадра Birdseye в режиме ожидания; установите значение 0, чтобы отключить. | Hereket ýok wagty Birdseye-iň soňky kadrynyň sekuntda näçe gezek gaýtadan iberilýändigi. Öçürmek üçin 0 goýuň. |  |
| `objects.filters_attribute.label` | Фильтры атрибутов | Alamat süzgüçleri | 15 |
| `objects.filters_attribute.description` | К обнаруженным атрибутам применяются фильтры для уменьшения ложных срабатываний (площадь, соотношение, достоверность). | Ýalňyş anyklamagy azaltmak üçin anyklanan alamatlara ulanylýan süzgüçler (meýdan, gatnaşyk, takyklyk). | 5, 15 |
| `objects.filters_attribute.min_area.label` | Минимальная площадь атрибута | Alamatyň iň kiçi meýdany |  |
| `objects.filters_attribute.min_area.description` | Минимальная площадь ограничивающей рамки (в пикселях или процентах), необходимая для этого атрибута. Может быть в пикселях (целое число) или в процентах (плавающее значение от 0,000001 до 0,99). | Bu alamatyň çarçuwasynyň iň kiçi meýdany. Pikselde (bitin san) ýa-da kadryň bölegi hökmünde (0.000001 bilen 0.99 aralygynda) görkeziň. |  |
| `objects.filters_attribute.max_area.label` | Максимальная площадь атрибута | Alamatyň iň uly meýdany |  |
| `objects.filters_attribute.max_area.description` | Максимальная площадь ограничивающей рамки (в пикселях или процентах), разрешенная для этого атрибута. Может быть в пикселях (целое число) или в процентах (плавающее значение от 0,000001 до 0,99). | Bu alamatyň çarçuwasynyň iň uly meýdany. Pikselde (bitin san) ýa-da kadryň bölegi hökmünde (0.000001 bilen 0.99 aralygynda) görkeziň. |  |
| `objects.filters_attribute.threshold.description` | Средний порог достоверности обнаружения, необходимый для того, чтобы атрибут считался истинно положительным. | Alamatyň dogry anyklanan hasaplanmagy üçin ortaça takyklyk. | 5 |
| `objects.filters_attribute.min_score.description` | Минимальная достоверность обнаружения одного кадра, необходимая для связи этого атрибута с его родительским объектом. | Bu alamatyň öz obýektine degişli hasaplanmagy üçin bir kadrdaky iň pes takyklyk. | 20 |
| `audio_transcription.enabled.description` | Включить или отключить автоматическую расшифровку звука для всех камер; можно переопределить для каждой камеры. | Ähli kameralarda sesi awtomatik tekste öwürmegi açmak ýa-da öçürmek. Her kamera üçin aýratyn sazlap bolýar. | 11 |
| `audio_transcription.language.description` | Код языка для расшифровки или перевода (например, 'en' для английского) либо 'auto', чтобы модель определила язык сама. Список кодов: https://whisper-api.com/docs/languages/. | Tekste öwürmegiň ýa-da terjimäniň dil kody (mysal üçin iňlis dili üçin «en»). «auto» goýulsa, dili modeliň özi anyklaýar. Goldanýan dil kodlary: https://whisper-api.com/docs/languages/ | 5 |
| `audio_transcription.model.label` | Модель расшифровки аудио или имя провайдера GenAI | Tekste öwürýän model ýa-da emeli aň prowaýderiniň ady |  |
| `audio_transcription.model.description` | Чем расшифровывать речь: 'whisper': встроенные локальные модели Frigate; либо имя провайдера GenAI с ролью transcribe. | Sesi tekste öwürýän ulgam: Frigate-iň içki modelleri üçin «whisper» ýa-da «transcribe» rolly emeli aň prowaýderiniň ady. |  |
| `audio_transcription.device.label` | Устройство расшифровки | Tekste öwürýän enjam |  |
| `audio_transcription.device.description` | Ключ устройства (CPU/GPU) для запуска модели расшифровки. В настоящее время для расшифровки поддерживаются только графические процессоры NVIDIA CUDA. | Tekste öwürýän modeliň işleýän enjamy (CPU/GPU). Häzir diňe NVIDIA CUDA wideokartalary goldanýar. |  |
| `audio_transcription.model_size.description` | Размер модели, который будет использоваться для расшифровки аудиособытий в автономном режиме. | Ses wakalaryny tekste öwürýän modeliň ölçegi. | 3 |
| `classification.bird.label` | Конфигурация классификации птиц | Guşlaryň klassifikasiýasy |  |
| `classification.bird.description` | Настройки, специфичные для моделей классификации птиц. | Guşlary tanaýan modeliň sazlamalary. |  |
| `classification.bird.enabled.description` | Включить или отключить классификацию птиц. | Guşlaryň klassifikasiýasyny açmak ýa-da öçürmek. | 11 |
| `classification.bird.threshold.label` | Минимальный балл | Iň pes takyklyk |  |
| `classification.bird.threshold.description` | Минимальный классификационный балл, необходимый для принятия классификации птиц. | Guşuň görnüşiniň kabul edilmegi üçin iň pes takyklyk. |  |
| `classification.custom.label` | Пользовательские модели классификации | Öz klassifikasiýa modelleriňiz |  |
| `classification.custom.description` | Конфигурация пользовательских моделей классификации, используемых для обнаружения объектов или состояний. | Obýektleri ýa-da ýagdaýlary tanaýan öz modelleriňiziň sazlamalary. | 20 |
| `classification.custom.enabled.label` | Включить модель | Modeli açmak | 11 |
| `classification.custom.enabled.description` | Включить или отключить пользовательскую модель классификации. | Öz klassifikasiýa modeliňizi açmak ýa-da öçürmek. | 11 |
| `classification.custom.name.label` | Название модели | Modeliň ady |  |
| `classification.custom.name.description` | Идентификатор используемой пользовательской модели классификации. | Ulanyljak klassifikasiýa modeliniň ady. |  |
| `classification.custom.threshold.label` | Порог оценки | Takyklyk çägi |  |
| `classification.custom.threshold.description` | Порог оценки, используемый для изменения состояния классификации. | Klassifikasiýa ýagdaýynyň üýtgemegi üçin gerek takyklyk. |  |
| `classification.custom.save_attempts.label` | Сколько попыток хранить | Saklanýan surat sany | 14 |
| `classification.custom.save_attempts.description` | Сколько попыток классификации сохранять для UI недавних классификаций. | Soňky klassifikasiýalar sahypasy üçin näçe suratyň saklanýandygy. | 14 |
| `classification.custom.object_config.objects.label` | Классифицировать объекты | Klassifikasiýa edilýän obýektler | 20 |
| `classification.custom.object_config.objects.description` | Список типов объектов для классификации объектов. | Klassifikasiýa edilýän obýekt görnüşleriniň sanawy. | 20 |
| `classification.custom.object_config.classification_type.label` | Тип классификации | Klassifikasiýanyň görnüşi |  |
| `classification.custom.object_config.classification_type.description` | Примененный тип классификации: 'sub_label' (добавляет sub_label) или другие поддерживаемые типы. | Klassifikasiýanyň görnüşi: «sub_label» (goşmaça bellik goşýar) ýa-da başga goldanýan görnüş. |  |
| `classification.custom.state_config.cameras.label` | Камеры для классификации | Klassifikasiýa kameralary |  |
| `classification.custom.state_config.cameras.description` | Обрезка для каждой камеры и настройки для классификации состояний. | Ýagdaý klassifikasiýasy üçin her kameranyň kesilýän ýeri we sazlamalary. |  |
| `classification.custom.state_config.cameras.crop.label` | Область классификации | Klassifikasiýa edilýän ýer |  |
| `classification.custom.state_config.cameras.crop.description` | Координаты обрезки для запуска классификации на этой камере. | Bu kameranyň şekilinden klassifikasiýa üçin kesilýän ýeriň koordinatalary. |  |
| `classification.custom.state_config.motion.label` | Запуск по движению | Hereket bolanda işlemek |  |
| `classification.custom.state_config.motion.description` | Если включено, запускать классификацию при обнаружении движения внутри указанной области обрезки. | Açyk bolsa, görkezilen ýerde hereket anyklananda klassifikasiýa geçirilýär. | 5, 11 |
| `classification.custom.state_config.interval.label` | Классификационный интервал | Klassifikasiýanyň aralygy |  |
| `classification.custom.state_config.interval.description` | Интервал (в секундах) между периодическими запусками классификации для определения состояния. | Ýagdaý klassifikasiýasynyň näçe sekuntdan bir geçirilýändigi. |  |
| `semantic_search.enabled.description` | Включить или отключить семантический поиск. | Many boýunça gözlegi açmak ýa-da öçürmek. | 11 |
| `semantic_search.reindex.label` | Переиндексация при запуске | Işe girende täzeden indekslemek |  |
| `semantic_search.reindex.description` | Запустить полную переиндексацию исторических отслеживаемых объектов в базу эмбеддингов. | Öň yzarlanan ähli obýektleri embedding bazasynda täzeden indekslemek. | 20 |
| `semantic_search.model.label` | Модель семантического поиска или имя провайдера GenAI | Many boýunça gözlegiň modeli ýa-da emeli aň prowaýderiniň ady |  |
| `semantic_search.model.description` | Модель эмбеддингов для семантического поиска (например, 'jinav1') или имя провайдера GenAI с ролью embeddings. | Many boýunça gözlegde ulanylýan embedding modeli (mysal üçin «jinav1») ýa-da «embeddings» rolly emeli aň prowaýderiniň ady. |  |
| `semantic_search.model_size.description` | Выберите размер модели; 'small' работает на CPU, а для 'large' обычно требуется GPU. | Modeliň ölçegi: «small» prosessorda işleýär, «large» üçin köplenç wideokarta gerek. |  |
| `semantic_search.device.description` | Это переопределение, нацеленное на конкретное устройство. См. https://onnxruntime.ai/docs/execution-providers/ для получения дополнительной информации. | Belli bir enjamy saýlamak üçin. Goşmaça maglumat: https://onnxruntime.ai/docs/execution-providers/ |  |
| `face_recognition.model_size.description` | Размер модели для эмбеддингов лиц (small/large); для large может потребоваться GPU. | Ýüz embeddingi üçin modeliň ölçegi (small/large). Uly model üçin wideokarta gerek bolup biler. |  |
| `face_recognition.unknown_score.label` | Порог неизвестного лица | Näbelli ýüzüň çägi |  |
| `face_recognition.unknown_score.description` | Порог расстояния, ниже которого лицо считается потенциальным совпадением (выше = строже). | Ýüzüň mümkin bolan gabat gelme hasaplanýan çägi (ýokary baha has berk). |  |
| `face_recognition.detection_threshold.description` | Минимальная достоверность обнаружения, необходимая для того, чтобы считать обнаружение лица действительным. | Ýüzüň anyklanan hasaplanmagy üçin iň pes takyklyk. | 5 |
| `face_recognition.recognition_threshold.description` | Порог расстояния эмбеддингов лиц, при котором два лица считаются совпадающими. | Iki ýüzüň bir adamyňky hasaplanýan embedding aralygynyň çägi. |  |
| `face_recognition.min_faces.label` | Минимум лиц | Tanamalaryň iň az sany |  |
| `face_recognition.min_faces.description` | Минимальное число распознаваний лица перед применением распознанной дополнительной метки к человеку. | Adama ýüz boýunça goşmaça bellik goýulmagy üçin ýüzüň iň az näçe gezek tanalmalydygy. |  |
| `face_recognition.save_attempts.description` | Число попыток распознавания лиц, сохраняемых для UI недавнего распознавания. | Soňky tanamalar sahypasy üçin saklanýan ýüz suratlarynyň sany. | 14 |
| `face_recognition.blur_confidence_filter.label` | Фильтр достоверности размытия | Bulaşyk suratlar üçin süzgüç | 14, 15 |
| `face_recognition.blur_confidence_filter.description` | Корректирует оценки уверенности с учётом размытия изображения, чтобы снизить ложные срабатывания на лицах низкого качества. | Hili pes ýüz suratlarynda ýalňyş tanamagy azaltmak üçin suratyň bulaşyklygyna görä takyklygy üýtgetmek. | 14 |
| `lpr.model_size.description` | Размер модели для обнаружения и распознавания текста. Большинству пользователей подходит 'small'. | Teksti anyklaýan we tanaýan modeliň ölçegi. Köp ulanyjylara «small» laýyk. | 5 |
| `lpr.detection_threshold.description` | Порог достоверности обнаружения для запуска OCR на предполагаемом номере. | Ulag belgisine meňzeş ýerde teksti okap başlamak üçin iň pes takyklyk. | 17 |
| `lpr.recognition_threshold.description` | Порог уверенности, необходимый для присвоения распознанного текста номера как дополнительной метки. | Okalan ulag belgisiniň goşmaça bellik hökmünde goşulmagy üçin iň pes takyklyk. | 17 |
| `lpr.format.label` | Regex формата номера | Ulag belgisiniň görnüşi (regex) | 17 |
| `lpr.format.description` | Необязательное регулярное выражение для проверки распознанных строк номеров на соответствие ожидаемому формату. | Okalan ulag belgisiniň garaşylýan görnüşe gabat gelýändigini barlaýan regex (hökman däl). | 17 |
| `lpr.match_distance.label` | Допустимое расстояние совпадения | Rugsat berilýän tapawut |  |
| `lpr.match_distance.description` | Сколько несовпадающих символов допускается при сравнении обнаруженных номеров с известными. | Okalan ulag belgisi belli belgiler bilen deňeşdirilende näçe harpyň ýa-da sanyň tapawutlanyp biljekdigi. | 17 |
| `lpr.known_plates.description` | Список известных номеров или регулярных выражений. Распознанный номер из списка показывается под заданным именем. | Aýratyn yzarlanýan ýa-da duýduryş berilýän ulag belgileriniň ýa-da regexleriň sanawy. | 4, 17 |
| `lpr.debug_save_plates.label` | Сохранять отладочные кропы номеров | Barlag üçin ulag belgilerini saklamak | 17 |
| `lpr.debug_save_plates.description` | Сохранять кропы номерных знаков для отладки производительности LPR. | Ulag belgisini tanamagy barlamak üçin belgileriň kesilen suratlaryny saklamak. | 14, 17 |
| `lpr.replace_rules.label` | Правила замены | Çalşyrma düzgünleri |  |
| `lpr.replace_rules.description` | Правила замены регулярных выражений, используемые для нормализации обнаруженных строк номеров перед сопоставлением. | Okalan ulag belgilerini deňeşdirmezden öň düzedýän regex çalşyrma düzgünleri. | 17 |
| `lpr.replace_rules.pattern.label` | Шаблон регулярного выражения | Regex nusgasy |  |
| `lpr.replace_rules.replacement.label` | Строка замены | Ýerine goýulýan tekst |  |
| `profiles.description` | Определения именованных профилей с понятными именами. Профили камер должны ссылаться на имена, определенные здесь. | Profilleriň sanawy we görünýän atlary. Kamera profillerinde diňe şu ýerdäki atlar ulanylyp bilner. |  |
| `active_profile.description` | Имя текущего активного профиля. Только runtime, не сохраняется в YAML. | Häzir işjeň profiliň ady. Diňe işleýän wagty ulanylýar, YAML faýlyna ýazylmaýar. |  |

## Страница настроек (`views/settings.json`)

| Ключ | Русский | Туркменский | Вопрос |
| --- | --- | --- | --- |
| `configForm.ffmpegArgs.sameAsFfmpeg` | Как аппаратное ускорение FFmpeg | FFmpeg-iň enjam tizleşdirmesi ýaly |  |
| `configForm.ffmpegArgs.sameAsRecord` | Как выходные аргументы записи | Ýazgynyň çykyş parametrleri ýaly | 13 |
| `configForm.ffmpegArgs.presetLabels.preset-http-jpeg-generic` | HTTP JPEG (универсальный) | HTTP JPEG (umumy) |  |
| `configForm.ffmpegArgs.presetLabels.preset-http-mjpeg-generic` | HTTP MJPEG (универсальный) | HTTP MJPEG (umumy) |  |
| `configForm.ffmpegArgs.presetLabels.preset-http-reolink` | HTTP: камеры Reolink | HTTP, Reolink kameralary |  |
| `configForm.ffmpegArgs.presetLabels.preset-rtmp-generic` | RTMP (универсальный) | RTMP (umumy) |  |
| `configForm.ffmpegArgs.presetLabels.preset-rtsp-generic` | RTSP (универсальный) | RTSP (umumy) |  |
| `configForm.ffmpegArgs.presetLabels.preset-rtsp-restream` | RTSP: рестрим из go2rtc | RTSP, go2rtc gaýtadan ýaýlymy |  |
| `configForm.ffmpegArgs.presetLabels.preset-rtsp-restream-low-latency` | RTSP: рестрим из go2rtc (низкая задержка) | RTSP, go2rtc gaýtadan ýaýlymy (az gijikme) |  |
| `configForm.ffmpegArgs.presetLabels.preset-record-generic` | Запись (универсальная, без звука) | Ýazgy (umumy, sessiz) | 13 |
| `configForm.ffmpegArgs.presetLabels.preset-record-generic-audio-copy` | Запись (универсальная + копирование аудио) | Ýazgy (umumy, ses üýtgedilmeýär) | 13 |
| `configForm.ffmpegArgs.presetLabels.preset-record-generic-audio-aac` | Запись (универсальная + аудио в AAC) | Ýazgy (umumy, ses AAC görnüşine öwrülýär) | 13 |
| `configForm.ffmpegArgs.presetLabels.preset-record-mjpeg` | Запись: камеры MJPEG | Ýazgy, MJPEG kameralary | 13 |
| `configForm.ffmpegArgs.presetLabels.preset-record-jpeg` | Запись: камеры JPEG | Ýazgy, JPEG kameralary | 13 |
| `configForm.ffmpegArgs.presetLabels.preset-record-ubiquiti` | Запись: камеры Ubiquiti | Ýazgy, Ubiquiti kameralary | 13 |
| `configForm.cameraInputs.sourceMode.restream` | Рестрим (go2rtc) | Gaýtadan ýaýlym (go2rtc) |  |
| `configForm.cameraInputs.sourceMode.go2rtcStreamLabel` | go2rtc поток | go2rtc akymy | 21 |
| `configForm.cameraInputs.sourceMode.go2rtcStreamPlaceholder` | Выберите поток go2rtc | go2rtc akymyny saýlaň | 21 |
| `configForm.cameraInputs.sourceMode.noGo2rtcStreams` | Потоки go2rtc не настроены | Sazlanan go2rtc akymy ýok | 21 |
| `configForm.genaiRoles.options.embeddings` | Встраивание | Embedding |  |
| `go2rtcStreams.addStream` | Добавить поток | Akym goşmak | 1, 21 |
| `go2rtcStreams.streamName` | Название потока | Akymyň ady | 21 |
| `go2rtcStreams.ffmpeg.audioCopy` | Копировать | Üýtgetmezden geçirmek | 1 |
| `go2rtcStreams.ffmpeg.audioExclude` | Исключать | Aýyrmak | 1 |
| `users.dialog.passwordSetting.reasons.empty` | Введите пароль | Parol ýazyň |  |
| `users.dialog.passwordSetting.reasons.too_short` | Пароль слишком короткий, нужно не меньше 12 символов | Parol gaty gysga, azyndan 12 belgi gerek |  |
| `users.dialog.passwordSetting.reasons.repeated` | В пароле повторяются одни и те же символы. Придумайте другой | Parolda şol bir belgiler gaýtalanýar. Başga parol saýlaň |  |
| `users.dialog.passwordSetting.reasons.predictable` | Пароль легко угадать. Не используйте простые слова, годы, числа подряд и ряды клавиш | Bu paroly tapmak aňsat. Ýönekeý sözleri, ýyllary, yzygiderli sanlary we klawişleriň hataryny ulanmaň |  |
| `users.dialog.passwordSetting.reasons.product_name` | В пароле не должно быть названия программы | Parolda programmanyň ady bolmaly däl |  |
| `users.dialog.passwordSetting.reasons.username` | В пароле не должно быть имени пользователя | Parolda ulanyjy ady bolmaly däl |  |

## Замечания о диске и записи (`views/system.json`)

| Ключ | Русский | Туркменский | Вопрос |
| --- | --- | --- | --- |
| `health.notices.kinds.storage_space_low` | Диск почти заполнен (свободно {{free_gb}} ГБ), и удаление старых записей не помогает. Запись может остановиться. Удалите с диска посторонние файлы или поставьте диск больше | Disk dolup barýar (boş ýer: {{free_gb}} GB), köne ýazgylary pozmak kömek etmeýär. Ýazgy bes edilip bilner. Diskden artykmaç faýllary pozuň ýa-da uly disk goýuň | 8, 13 |
| `health.notices.kinds.storage_retention_short` | Диск мал для выбранного срока хранения: нужно около {{needed_gb}} ГБ, а для записей есть {{available_gb}} ГБ. Самое старое видео будет удаляться раньше срока. Уменьшите срок хранения в настройках записи или поставьте диск больше | Saýlanan saklanyş möhleti üçin disk kiçi: takmynan {{needed_gb}} GB gerek, ýazgylar üçin {{available_gb}} GB bar. Iň köne wideo möhletinden öň pozular. Ýazgy sazlamalarynda saklanyş möhletini azaldyň ýa-da uly disk goýuň | 8, 13 |
| `health.notices.kinds.storage_filled_by_others` | Диск заполняют посторонние файлы: занято {{used_gb}} ГБ, из них записей только {{recordings_gb}} ГБ. В записи возможны пропуски. Удалите с диска посторонние файлы или остановите программу, которая их создает | Diski ýazgy däl faýllar doldurýar: {{used_gb}} GB ýer tutuldy, şondan diňe {{recordings_gb}} GB ýazgy. Ýazgyda boşluklar bolup biler. Diskden artykmaç faýllary pozuň ýa-da olary döredýän programmany togtadyň | 8, 13 |
| `health.notices.kinds.settings_disk_full` | Диск с настройками и базой данных заполнен. Видео записывается дальше, но новые записи появятся в архиве, только когда освободится место, а настройки изменить нельзя. Удалите лишние файлы с системного диска | Sazlamalaryň we maglumat bazasynyň diski doldy. Wideo ýazylmagyny dowam edýär, ýöne täze ýazgylar diňe ýer boşandan soň arhiwde görner, sazlamalary bolsa üýtgedip bolmaýar. Ulgam diskinden artykmaç faýllary pozuň | 8, 13 |
| `health.notices.kinds.recording_failed` | Проблема с записью. {{reason}} | Ýazgyda näsazlyk bar. {{reason}} | 13 |
| `health.notices.reasons.disk_full` | Диск заполнен, новое видео не сохраняется. Удалите с диска посторонние файлы или уменьшите срок хранения | Disk doldy, täze wideo saklanmaýar. Diskden artykmaç faýllary pozuň ýa-da saklanyş möhletini azaldyň | 7, 8 |
| `health.notices.reasons.disk_read_only` | Диск защищен от записи, новое видео не сохраняется. Часто это признак неисправного диска: перезагрузите компьютер, а если не поможет, замените диск | Diske ýazmak gadagan, täze wideo saklanmaýar. Köplenç bu diskiň bozulýandygynyň alamaty: kompýuteri täzeden işlediň, kömek etmese, diski çalşyň | 7 |
| `health.notices.reasons.disk_missing` | Диск для записей не подключен. Видео пока сохраняется на системный диск, где мало места. Проверьте кабель и питание диска, затем перезагрузите компьютер | Ýazgylar üçin disk birikdirilmedik. Wideo häzirlikçe ulgam diskinde saklanýar, ol ýerde ýer az. Diskiň kabelini we elektrik üpjünçiligini barlaň, soňra kompýuteri täzeden işlediň | 7, 13 |
| `health.notices.reasons.disk_error` | Диск не отвечает, новое видео не сохраняется. Проверьте кабель и питание диска, затем перезагрузите компьютер. Если не поможет, замените диск | Disk jogap bermeýär, täze wideo saklanmaýar. Diskiň kabelini we elektrik üpjünçiligini barlaň, soňra kompýuteri täzeden işlediň. Kömek etmese, diski çalşyň | 7 |
| `health.notices.reasons.system_disk_reserve` | Диск для записей не подключен, а системный диск почти заполнен, поэтому новое видео не сохраняется. Проверьте кабель и питание диска, затем перезагрузите компьютер | Ýazgylar üçin disk birikdirilmedik, ulgam diski bolsa dolup barýar, şonuň üçin täze wideo saklanmaýar. Diskiň kabelini we elektrik üpjünçiligini barlaň, soňra kompýuteri täzeden işlediň | 7, 13 |
| `health.notices.reasons.other` | Новое видео не удается сохранить на диск. Перезагрузите компьютер, а если не поможет, обратитесь к тому, кто устанавливал систему | Täze wideony diskde saklap bolmady. Kompýuteri täzeden işlediň, kömek etmese, ulgamy guran adama ýüz tutuň | 7 |

## Обучение модели (`views/classificationModel.json`)

| Ключ | Русский | Туркменский | Вопрос |
| --- | --- | --- | --- |
| `toast.error.noBaseWeights` | Модель не обучена: не удалось скачать начальные веса, без которых обучение невозможно. Подключите сервер к интернету и попробуйте ещё раз. Ваши изображения и прежняя модель не изменились. | Model öwredilmedi: öwretmek üçin gerek bolan başlangyç agramlary ýükläp alyp bolmady. Serweri internete birikdirip, gaýtadan synanyşyň. Suratlaryňyz we öňki model üýtgemedi. | «Веса» модели переведены дословно как «agramlar». Есть ли принятое слово? |

## Названия звуков (`audio.json`)

| Ключ | Русский | Туркменский | Вопрос |
| --- | --- | --- | --- |
| `synthetic_singing` | Синтетическое пение | Emeli aýdym sesi |  |
| `rapping` | Рэп | Rap |  |
| `groan` | Стон | Iňňildi |  |
| `throat_clearing` | Прочистка горла | Bokurdagy arassalamak |  |
| `sniff` | Нюхание | Burnuny çekmek |  |
| `shuffle` | Шаркание | Aýagyny süýremek |  |
| `chewing` | Жевание | Çeýnemek |  |
| `biting` | Кусание | Dişlemek |  |
| `gargling` | Полоскание горла | Bokurdagy çaýkamak |  |
| `burping` | Отрыжка | Gägirmek |  |
| `hands` | Руки | Eller |  |
| `cheering` | Ликование | Şowhun |  |
| `applause` | Аплодисменты | El çarpyşmalar |  |
| `bow_wow` | Гавканье | Itiň sesi |  |
| `whimper_dog` | Собачий скулеж | Itiň çyňsamagy |  |
| `purr` | Мурлыканье | Pişigiň hyrlamagy |  |
| `clip_clop` | Цоканье | At toýnagynyň sesi |  |
| `neigh` | Ржание | Atyň kişňemegi |  |
| `moo` | Мычание | Sygryň sesi |  |
| `cowbell` | Коровий колокольчик | Malyň jaňy |  |
| `oink` | Хрюканье | Doňzuň sesi |  |
| `bleat` | Блеяние | Mälemek |  |
| `fowl` | Домашняя птица | Öý guşlary |  |
| `cluck` | Кудахтанье | Towugyň sesi |  |
| `cock_a_doodle_doo` | Кукареканье | Horazyň gygyrmagy |  |
| `gobble` | Бормотание индейки | Hindi towugynyň sesi |  |
| `quack` | Кряканье | Ördegiň sesi |  |
| `honk` | Гоготание | Gazyň sesi |  |
| `roaring_cats` | Рычащие кошки | Ýyrtyjy pişikler |  |
| `roar` | Рык | Arlamak |  |
| `chirp` | Чириканье | Guşuň jürküldisi |  |
| `caw` | Карканье | Garganyň sesi |  |
| `hoot` | Уханье | Baýguşuň sesi |  |
| `flapping_wings` | Хлопание крыльев | Ganat kakmak |  |
| `rats` | Крысы | Alakalar |  |
| `buzz` | Жужжание | Wyzzyldy |  |
| `croak` | Кваканье | Gurbaganyň sesi |  |
| `whale_vocalization` | Пение кита | Kitiň sesi |  |
| `bass_guitar` | Бас-гитара | Bas-gitara |  |
| `acoustic_guitar` | Акустическая гитара | Akustiki gitara |  |
| `mandolin` | Мандолина | Mandolina |  |
| `keyboard` | Клавиатура | Klawişli saz guraly |  |
| `electric_piano` | Электропианино | Elektrik pianino |  |
| `organ` | Орган | Organ |  |
| `electronic_organ` | Электроорган | Elektron organ |  |
| `synthesizer` | Синтезатор | Sintezator |  |
| `percussion` | Ударные инструменты | Urlup çalynýan saz guraly |  |
| `drum_kit` | Ударная установка | Deprekler toplumy |  |
| `bass_drum` | Бас-барабан | Uly deprek |  |
| `double_bass` | Контрабас | Kontrabas |  |
| `wind_instrument` | Духовой инструмент | Üflenip çalynýan saz guraly |  |
| `saxophone` | Саксофон | Saksofon |  |
| `clarinet` | Кларнет | Klarnet |  |
| `harp` | Арфа | Arfa |  |
| `church_bell` | Церковный колокол | Buthananyň jaňy |  |
| `accordion` | Аккордеон | Akkordeon |  |
| `pop_music` | Поп-музыка | Pop saz |  |
| `hip_hop_music` | Хип-хоп | Hip-hop |  |
| `rock_music` | Рок-музыка | Rok saz |  |
| `country` | Кантри | Kantri |  |
| `folk_music` | Фолк-музыка | Halk sazy |  |
| `middle_eastern_music` | Ближневосточная музыка | Ýakyn Gündogaryň sazy |  |
| `jazz` | Джаз | Jaz |  |
| `disco` | Диско | Disko |  |
| `classical_music` | Классическая музыка | Klassyky saz |  |
| `opera` | Опера | Opera |  |
| `electronic_music` | Электронная музыка | Elektron saz |  |
| `electronic_dance_music` | Электронная танцевальная музыка | Elektron tans sazy |  |
| `music_of_latin_america` | Латиноамериканская музыка | Latyn Amerikasynyň sazy |  |
| `music_for_children` | Детская музыка | Çagalar üçin saz |  |
| `vocal_music` | Вокальная музыка | Wokal saz |  |
| `music_of_africa` | Африканская музыка | Afrikanyň sazy |  |
| `christian_music` | Христианская музыка | Hristian sazy |  |
| `music_of_asia` | Азиатская музыка | Aziýanyň sazy |  |
| `traditional_music` | Традиционная музыка | Däp bolan saz |  |
| `background_music` | Фоновая музыка | Fon sazy |  |
| `soundtrack_music` | Саундтрек | Filmiň sazy |  |
| `video_game_music` | Музыка из видеоигр | Wideooýnuň sazy |  |
| `christmas_music` | Рождественская музыка | Roždestwo sazy |  |
| `dance_music` | Танцевальная музыка | Tans sazy |  |
| `wedding_music` | Свадебная музыка | Toý sazy |  |
| `happy_music` | Весёлая музыка | Şadyýan saz |  |
| `sad_music` | Грустная музыка | Gamgyn saz |  |
| `tender_music` | Нежная музыка | Näzik saz |  |
| `exciting_music` | Энергичная музыка | Joşgunly saz |  |
| `angry_music` | Агрессивная музыка | Gaharly saz |  |
| `scary_music` | Жуткая музыка | Gorkunç saz |  |
| `raindrop` | Капли дождя | Ýagyş damjasy |  |
| `stream` | Поток | Akar suw |  |
| `waterfall` | Водопад | Şaglawuk |  |
| `ocean` | Океан | Okean |  |
| `waves` | Волны | Tolkunlar |  |
| `steam` | Пар | Bug |  |
| `crackle` | Потрескивание | Oduň şatyrdysy |  |
| `sailboat` | Парусник | Ýelkenli gaýyk |  |
| `rowboat` | Вёсельная лодка | Kürekli gaýyk |  |
| `motorboat` | Моторная лодка | Motorly gaýyk |  |
| `power_windows` | Электростеклоподъемники | Awtoulagyň elektrik aýnasy |  |
| `skidding` | Занос | Awtoulagyň typmagy |  |
| `tire_squeal` | Визг шин | Tekerleriň jygyldysy |  |
| `race_car` | Гоночный автомобиль | Ýaryş awtoulagy |  |
| `air_brake` | Пневматический тормоз | Howa tormozy |  |
| `reversing_beeps` | Сигнал заднего хода | Yza sürülendäki signal |  |
| `ice_cream_truck` | Грузовик с мороженым | Doňdurma satýan awtoulag |  |
| `emergency_vehicle` | Транспорт экстренных служб | Gyssagly gulluk ulagy |  |
| `rail_transport` | Рельсовый транспорт | Demir ýol ulagy |  |
| `train_whistle` | Свисток поезда | Otlynyň sykylygy |  |
| `train_horn` | Гудок поезда | Otlynyň signaly |  |
| `railroad_car` | Железнодорожный вагон | Wagon |  |
| `train_wheels_squealing` | Визг колес поезда | Otly tekerleriniň jygyldysy |  |
| `aircraft_engine` | Двигатель воздушного судна | Uçaryň hereketlendirijisi |  |
| `jet_engine` | Реактивный двигатель | Reaktiw hereketlendiriji |  |
| `light_engine` | Легкий двигатель | Kiçi hereketlendiriji |  |
| `lawn_mower` | Газонокосилка | Ot orýan maşyn |  |
| `chainsaw` | Цепная пила | Motorly byçgy |  |
| `medium_engine` | Средний двигатель | Orta hereketlendiriji |  |
| `heavy_engine` | Тяжёлый двигатель | Uly hereketlendiriji |  |
| `idling` | Холостой ход | Hereketlendirijiniň boş işlemegi |  |
| `accelerating` | Ускорение | Tizlenmek |  |
| `sliding_door` | Раздвижная дверь | Süýşýän gapy |  |
| `slam` | Хлопок | Gapynyň şarkyldap ýapylmagy |  |
| `cupboard_open_or_close` | Открытие или закрытие шкафа | Şkafyň açylmagy ýa-da ýapylmagy | 11 |
| `cutlery` | Столовые приборы | Çemçe we çarşak |  |
| `chopping` | Нарезание | Dogramak |  |
| `frying` | Жарка | Gowurmak |  |
| `microwave_oven` | Микроволновка | Mikrotolkunly peç |  |
| `water_tap` | Водопроводный кран | Suw krany |  |
| `bathtub` | Ванна | Wanna |  |
| `hair_dryer` | Фен | Saç guradyjy |  |
| `toilet_flush` | Слив унитаза | Hajathananyň suwy |  |
| `toothbrush` | Зубная щетка | Diş çotgasy |  |
| `electric_toothbrush` | Электрическая зубная щетка | Elektrik diş çotgasy |  |
| `coin` | Монета | Teňňe |  |
| `electric_shaver` | Электробритва | Elektrik päki |  |
| `shuffling_cards` | Тасование карт | Kart garmak |  |
| `typing` | Печатание | Klawiaturada ýazmak |  |
| `typewriter` | Печатная машинка | Ýazuw maşynkasy |  |
| `writing` | Письмо | Ýazmak |  |
| `ringtone` | Рингтон | Jaňyň sazy |  |
| `telephone_dialing` | Набор телефонного номера | Telefon belgisini ýygnamak |  |
| `dial_tone` | Телефонный гудок | Telefonyň uzyn sesi |  |
| `busy_signal` | Сигнал занято | Telefonyň «meşgul» sesi |  |
| `civil_defense_siren` | Сирена гражданской обороны | Raýat goranyşynyň sirenasy |  |
| `whistle` | Свисток | Jürlewük |  |
| `mechanisms` | Механизмы | Mehanizmler |  |
| `mechanical_fan` | Механический вентилятор | Wentilýator |  |
| `sawing` | Распиловка | Byçgylamak |  |
| `power_tool` | Электроинструмент | Elektrik gural |  |
| `fusillade` | Оружейная очередь | Yzygider ok atylmagy |  |
| `artillery_fire` | Артиллерийский огонь | Top atylmagy |  |
| `cap_gun` | Игрушечный пистолет | Oýunjak sapança |  |
| `boom` | Бум | Gümmürdi |  |
| `sound_effect` | Звуковой эффект | Ses effekti |  |
| `environmental_noise` | Шум окружающей среды | Daşky galmagal |  |
| `liquid` | Жидкость | Suwuklyk |  |
| `splash` | Брызги | Suwuň syçramagy |  |
| `drip` | Капля | Suwuň damjalamagy |  |
| `pour` | Литьё | Guýmak |  |
| `fill` | Наполнение | Doldurmak |  |
| `spray` | Распыление | Pürkmek |  |
| `pump` | Насос | Nasos |  |
| `stir` | Перемешивание | Garmak |  |
| `boiling` | Кипение | Gaýnamak |  |
| `arrow` | Стрела | Ýaý oky |  |
| `basketball_bounce` | Отскок баскетбольного мяча | Basketbol topunyň sesi |  |
| `slap` | Шлепок | Şapbat |  |
| `whip` | Хлыст | Gamçy |  |
| `rub` | Трение | Sürtmek |  |
| `roll` | Качение | Togalanmak |  |
| `crushing` | Дробление | Owratmak |  |
| `tearing` | Разрывание | Ýyrtmak |  |
| `beep` | Бип | Gysga signal |  |
| `creak` | Скрипение | Jygyldy |  |
| `rumble` | Грохотать | Gürrüldi |  |
| `hum` | Гул | Güwwüldi |  |
| `inside` | Внутри | Jaýyň içi |  |
| `outside` | Снаружи | Daşary |  |
| `reverberation` | Реверберация | Sesiň ýaňlanmagy |  |
| `mains_hum` | Гул сети | Elektrik güwwüldisi |  |
| `distortion` | Искажение | Sesiň ýoýulmagy |  |

## Изменено в уже показанных текстах

На странице проверки еще стоят старые варианты.

| Файл и ключ | Было | Стало | Вопрос |
| --- | --- | --- | --- |
| `views/settings.json` `saveAllPreview.value.reset` | Arassalamak | Başdaky ýagdaý |  |
| `views/settings.json` `cameraManagement.clone.toast.successMulti_one` | Sazlamalar {{count}} kamera göçürildi | Sazlamalar göçürildi: {{count}} kamera |  |
| `views/settings.json` `cameraManagement.clone.toast.successMulti_other` | Sazlamalar {{count}} kamera göçürildi | Sazlamalar göçürildi: {{count}} kamera |  |
| `views/settings.json` `cameraManagement.clone.toast.successMultiWithRestart_one` | Sazlamalar {{count}} kamera göçürildi. Üýtgeşmeleriň hemmesiniň güýje girmegi üçin Frigate-i täzeden işlediň. | Sazlamalar göçürildi: {{count}} kamera. Üýtgeşmeleriň hemmesiniň güýje girmegi üçin Frigate-i täzeden işlediň. |  |
| `views/settings.json` `cameraManagement.clone.toast.successMultiWithRestart_other` | Sazlamalar {{count}} kamera göçürildi. Üýtgeşmeleriň hemmesiniň güýje girmegi üçin Frigate-i täzeden işlediň. | Sazlamalar göçürildi: {{count}} kamera. Üýtgeşmeleriň hemmesiniň güýje girmegi üçin Frigate-i täzeden işlediň. |  |
| `views/settings.json` `configMessages.review.genaiImageSourceRecordingsRecordDisabled` | Suratyň çeşmesi hökmünde «recordings» saýlanan, ýöne ýazgy öçük. Frigate deslapky görnüşiň suratlaryny ulanar. | Suratyň çeşmesi hökmünde «recordings» saýlanan, ýöne ýazgy öçük. Frigate gysga wideolaryň kadrlaryny ulanar. | 13, 14, 26 |
| `views/settings.json` `configMessages.review.genaiImageSourceRecordingsRecordRuntimeDisabled` | Suratyň çeşmesi hökmünde «recordings» saýlanan, ýöne ýazgy konfigurasiýada açyk bolsa-da, häzir bu kamerada öçürilen. Frigate deslapky görnüşiň suratlaryny ulanar. | Suratyň çeşmesi hökmünde «recordings» saýlanan, ýöne ýazgy konfigurasiýada açyk bolsa-da, häzir bu kamerada öçürilen. Frigate gysga wideolaryň kadrlaryny ulanar. | 11, 13, 14, 26 |
| `common.json` `button.reset` | Arassalamak | Başa gaýtarmak | 1, 25 |
| `components/player.json` `noPreviewFound` | Deslapky görnüş tapylmady | Gysga wideo tapylmady | 26 |
| `components/player.json` `noPreviewFoundFor` | Deslapky görnüş tapylmady: {{cameraName}} | Gysga wideo tapylmady: {{cameraName}} | 26 |
| `views/chat.json` `settings.always_allow.reset` | Arassalamak | Başa gaýtarmak | 1, 25 |

## Где слово выбрано с сомнением

Эти слова проверить в первую очередь.

- «görkezme» для промпта ИИ: буквально «указание». Устоявшегося слова не нашли.
- «başa gaýtarmak» для «Сбросить»: выбрали, чтобы отличать от «Очистить» (`arassalamak`).
- «gysga wideo» для превью: описание вместо термина.
- «kalibrlemek» (калибровать), «sözbaşy» (заголовок HTTP), «Hereket koeffisiýentleri» (веса движения PTZ).
- «sahna» для вида съемки, например тепловизора.
- В замечаниях о диске: «ulgam diski» (системный диск), «disk dolup barýar» (диск почти заполнен), «elektrik üpjünçiligi» (питание диска), «diske ýazmak gadagan» (диск защищен от записи), «näsazlyk» (проблема, неисправность), «artykmaç faýllar» (посторонние файлы).
- Названия звуков сверены со словарями (источники 16-18 в словаре терминов) и туркменской Википедией. Слова, которых там нет, возвращены к русскому тексту.

## Осталось без перевода

Показывается русский текст, а если его нет, английский.

### Имена и значения, переводить нечего (20)

- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-rpi-64-h264`: Raspberry Pi (H.264)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-rpi-64-h265`: Raspberry Pi (H.265)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-apple-silicon-h264`: Apple Silicon (H.264)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-apple-silicon-h265`: Apple Silicon (H.265)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-vaapi`: VAAPI (Intel/AMD GPU)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-intel-qsv-h264`: Intel QuickSync (H.264)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-intel-qsv-h265`: Intel QuickSync (H.265)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-nvidia`: NVIDIA GPU
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-jetson-h264`: NVIDIA Jetson (H.264)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-jetson-h265`: NVIDIA Jetson (H.265)
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-rkmpp`: Rockchip RKMPP
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-rtsp-udp`: RTSP - UDP
- `views/settings.json` `configForm.ffmpegArgs.presetLabels.preset-rtsp-blue-iris`: RTSP - Blue Iris
- `views/settings.json` `go2rtcStreams.ffmpeg.hardwareVaapi`: VAAPI
- `views/settings.json` `go2rtcStreams.ffmpeg.hardwareCuda`: CUDA
- `views/settings.json` `go2rtcStreams.ffmpeg.hardwareV4l2m2m`: V4L2 M2M
- `views/settings.json` `go2rtcStreams.ffmpeg.hardwareDxva2`: DXVA2
- `views/settings.json` `go2rtcStreams.ffmpeg.hardwareVideotoolbox`: VideoToolbox
- `views/settings.json` `detectionModels.scene.placeholder`: thermal
- `views/settings.json` `detectionModels.tabs.plus`: Frigate+

### Режимы приближения Absolute и Relative: не знаем принятого слова (2)

- `views/settings.json` `onvif.autotracking.zooming.absolute`: Absolute
- `views/settings.json` `onvif.autotracking.zooming.relative`: Relative

### Поля, которых нет на экране настроек (`hiddenFields`) (12)

- `config/cameras.json` `audio.labelmap.label`: Audio labelmap customization
- `config/cameras.json` `audio.labelmap.description`: Overrides or remapping entries to merge into the standard audio labelmap.
- `config/cameras.json` `motion.raw_mask.label`: Raw Mask
- `config/cameras.json` `objects.filters.raw_mask.label`: Raw Mask
- `config/cameras.json` `objects.raw_mask.label`: Raw Mask
- `config/cameras.json` `zones.filters.raw_mask.label`: Raw Mask
- `config/global.json` `audio.labelmap.label`: Audio labelmap customization
- `config/global.json` `audio.labelmap.description`: Overrides or remapping entries to merge into the standard audio labelmap.
- `config/global.json` `motion.raw_mask.label`: Raw Mask
- `config/global.json` `objects.filters.raw_mask.label`: Raw Mask
- `config/global.json` `objects.raw_mask.label`: Raw Mask
- `config/global.json` `objects.filters_attribute.raw_mask.label`: Raw Mask

### Технические поля: перевод был бы неуклюжим или выдуманным (15)

- `config/cameras.json` `motion.delta_alpha.label`: Delta alpha
- `config/cameras.json` `motion.delta_alpha.description`: Alpha blending factor used in frame differencing for motion calculation.
- `config/cameras.json` `motion.frame_alpha.label`: Frame alpha
- `config/cameras.json` `motion.frame_alpha.description`: Alpha value used when blending frames for motion preprocessing.
- `config/global.json` `auth.hash_iterations.label`: Hash iterations
- `config/global.json` `auth.hash_iterations.description`: Number of PBKDF2-SHA256 iterations to use when hashing user passwords.
- `config/global.json` `mqtt.qos.label`: MQTT QoS
- `config/global.json` `models.input_tensor.label`: Model Input Tensor Shape
- `config/global.json` `models.input_tensor.description`: Tensor format expected by the model: 'nhwc' or 'nchw'.
- `config/global.json` `models.input_dtype.label`: Model Input D Type
- `config/global.json` `models.input_dtype.description`: Data type of the model input tensor (for example 'float32').
- `config/global.json` `motion.delta_alpha.label`: Delta alpha
- `config/global.json` `motion.delta_alpha.description`: Alpha blending factor used in frame differencing for motion calculation.
- `config/global.json` `motion.frame_alpha.label`: Frame alpha
- `config/global.json` `motion.frame_alpha.description`: Alpha value used when blending frames for motion preprocessing.

### Звуки: нет слова, которое подтверждено словарем или текстом (191)

Babbling, Bellow, Whoop, Snicker, Yodeling, Chant, Mantra, Humming, Grunt, Wheeze, Gasp, Pant, Snort, Stomach Rumble, Hiccup, Fart, Finger Snapping, Heart Murmur, Chatter, Yip, Hiss, Caterwaul, Squawk, Coo, Patter, Cricket, Rattle, Plucked String Instrument, Electric Guitar, Steel Guitar, Tapping, Strum, Banjo, Sitar, Zither, Ukulele, Hammond Organ, Sampler, Harpsichord, Drum Machine, Snare Drum, Rimshot, Drum Roll, Timpani, Tabla, Cymbal, Hi-Hat, Wood Block, Tambourine, Maraca, Gong, Tubular Bells, Mallet Percussion, Marimba, Glockenspiel, Vibraphone, Steelpan, Brass Instrument, French Horn, Trumpet, Trombone, Bowed String Instrument, String Section, Pizzicato, Cello, Jingle Bell, Tuning Fork, Chime, Wind Chime, Harmonica, Bagpipes, Didgeridoo, Theremin, Singing Bowl, Scratching, Beatboxing, Heavy Metal, Punk Rock, Grunge, Progressive Rock, Rock and Roll, Psychedelic Rock, Rhythm and Blues, Soul Music, Reggae, Swing Music, Bluegrass, Funk, House Music, Techno, Dubstep, Drum and Bass, Electronica, Ambient Music, Trance Music, Salsa Music, Flamenco, Blues, New Age Music, A Capella, Afrobeat, Gospel Music, Carnatic Music, Music of Bollywood, Ska, Independent Music, Theme Music, Jingle, Rustling Leaves, Rain on Surface, Gurgling, Toot, Air Horn, Propeller, Fixed-Wing Aircraft, Skateboard, Dental Drill, Engine Knocking, Ding-Dong, Tap, Squeak, Drawer Open or Close, Blender, Sink, Zipper, Buzzer, Foghorn, Steam Whistle, Ratchet, Tick, Tick-Tock, Gears, Pulleys, Single-Lens Reflex Camera, Jackhammer, Filing, Sanding, Firecracker, Burst, Eruption, Chop, Splinter, Crack, Chink, Static, White Noise, Pink Noise, Field Recording, Chird, Change Ringing, Shofar, Slosh, Squish, Trickle, Gush, Sonar, Whoosh, Thump, Thunk, Electronic Tuner, Effects Unit, Chorus Effect, Bang, Whack, Smash, Bouncing, Flap, Scratch, Scrape, Crumpling, Ping, Ding, Clang, Squeal, Rustle, Whir, Clatter, Sizzle, Clicking, Clickety Clack, Plop, Zing, Boing, Crunch, Sine Wave, Harmonic, Chirp Tone, Pulse, Sidetone, Cacophony, Throbbing.


## Simple, часть 2 (30.12.2026)

Новые тексты `product.*`, `apiErrors.*`, `views/live:motion.*`, предупреждения записи,
роли потоков и незаполненные ранее ключи `stream.*` переведены как черновик.
Проверить: «Hereketi anyklamak» (определение движения), «Jikme-jik şkala»
(подробная шкала), «Pes hil» (низкое качество), «Goşmaça ýazgy» (дополнительная запись),
а также формулировки ошибок кодека и WebRTC. Переменные и технические названия сохранены.
Туркменский язык остаётся скрытым до проверки владельцем.


### Статусы камер после замечания M1

| Ключ `views/live` | Предложенный текст | Значение |
| --- | --- | --- |
| `cameraStatus.working` | Aragatnaşyk bar | На связи |
| `cameraStatus.offline` | Aragatnaşyk ýok | Нет связи |
| `cameraStatus.unknown` | Maglumat ýok | Нет данных |
| `cameraStatus.stale` | Maglumat köneldi | Данные устарели |
| `summary.source`, `summary.help.source` | Serwer kameradan wideo alýar. Ýazgynyň alnyp barylýandygyny Arhiwden barlaň. | Сервер получает видео, запись нужно проверять в архиве |
| `summary.statusInfo`, `summary.help.statusInfo` | Kamera ýagdaýy barada | О статусе камер |

Также обновлены формы `summary.all_*`, `summary.some_*`, `summary.offline_*`,
`summary.none`, `summary.group`, `summary.allOff`. Проверить формулировку
«Aragatnaşyk bar» и порядок числа камер; наличие связи не означает наличие записи.

Новые `views/explore:searchUnavailable.*`: «Akylly gözleg elýeterli däl» означает недоступный умный поиск; «Gaýtadan barlamak» означает повторную проверку. Причина отделена от доступности архива и камер. `common:product.modelService`: «Model hyzmaty» (сервис моделей), проверить термин.

### Полный список текстов второй части для проверки

Ниже черновые предложения, не одобренные носителем языка. Все изменённые туркменские строки второй части перечислены для проверки; технические переменные сохранены.

| Ключ | Русский смысл | Туркменский черновик |
| --- | --- | --- |
| `common.json:menu.language.srLatn` | Сербский (латиница) | Serbçe (latyn) |
| `common.json:role.desc` | Доступны камеры, архив, поиск и выгрузка видео. Настройки системы и пользователей доступны только администратору. | Kameralar, arhiw, gözleg we wideo ýüklemek elýeterli. Ulgam we ulanyjy sazlamalary diňe administrator üçin. |
| `common.json:product.name` | {{productName}} | {{productName}} |
| `common.json:product.about` | О программе | Programma barada |
| `common.json:product.basedOn` | На основе {{upstream}} | {{upstream}} esasynda |
| `common.json:product.license` | Лицензия MIT | MIT ygtyýarnamasy |
| `common.json:product.modelService` | Сервис моделей | Model hyzmaty |
| `common.json:apiErrors.actionLogUnavailable` | Журнал действий недоступен. Действие отменено. | Hereketler žurnaly elýeterli däl. Hereket ýatyryldy. |
| `common.json:apiErrors.passwordEmpty` | Введите пароль. | Paroly giriziň. |
| `common.json:apiErrors.passwordWeak` | Этот пароль легко угадать. Придумайте более надёжный пароль. | Bu paroly çaklamak aňsat. Has ygtybarly parol saýlaň. |
| `common.json:apiErrors.passwordProduct` | Пароль не должен содержать название программы. | Parolda programmanyň ady bolmaly däl. |
| `common.json:apiErrors.passwordUsername` | Пароль не должен содержать имя пользователя. | Parolda ulanyjynyň ady bolmaly däl. |
| `common.json:apiErrors.passwordLength` | Используйте не менее {{length}} символов. | Iň azyndan {{length}} nyşan ulanyň. |
| `components/auth.json:form.firstTimeLogin` | Если вы не знаете данные для входа, обратитесь к администратору. | Giriş maglumatlaryňyzy bilmeýän bolsaňyz, administratora ýüz tutuň. |
| `components/auth.json:form.errors.rateLimit` | Слишком много попыток входа. Подождите несколько минут и попробуйте снова. | Girmek üçin aşa köp synanyşyk edildi. Birnäçe minut garaşyň we gaýtadan synanyşyň. |
| `components/auth.json:form.errors.loginFailed` | Неверное имя пользователя или пароль. | Ulanyjynyň ady ýa-da paroly nädogry. |
| `views/explore.json:searchUnavailable.title` | Умный поиск недоступен | Akylly gözleg elýeterli däl |
| `views/explore.json:searchUnavailable.description` | Сервер не смог запустить умный поиск. Просмотр камер и архив доступны. Попросите администратора проверить сообщения о состоянии системы. | Serwer akylly gözlegi başladyp bilmedi. Kameralary görmek we arhiw elýeterli. Administratordan ulgamyň ýagdaýy baradaky bildirişleri barlamagy haýyş ediň. |
| `views/explore.json:searchUnavailable.retry` | Проверить снова | Gaýtadan barlamak |
| `views/explore.json:searchUnavailable.requestFailed` | Сервер не смог выполнить запрос. | Serwer haýyşy ýerine ýetirip bilmedi. |
| `views/live.json:twoWayTalk.requiresWebRTC` | Для разговора с камерой нужен WebRTC. | Kamera bilen gepleşmek üçin WebRTC gerek. |
| `views/live.json:twoWayTalk.error.microphone` | Нет доступа к микрофону. Проверьте разрешения браузера. | Mikrofona giriş ýok. Brauzeriň rugsatlaryny barlaň. |
| `views/live.json:twoWayTalk.error.refused` | Камера отклонила подключение для разговора. | Kamera gepleşik birikmesini ret etdi. |
| `views/live.json:recording.offWarning` | Запись выключена. Видео не сохраняется. | Ýazgy öçürilen. Wideo ýatda saklanmaýar. |
| `views/live.json:recording.configure` | Включить запись в настройках | Sazlamalarda ýazgyny açmak |
| `views/live.json:recording.enableFailed` | Не удалось включить запись. Проверьте настройки камеры и попробуйте снова. | Ýazgyny açyp bolmady. Kameranyň sazlamalaryny barlaň we gaýtadan synanyşyň. |
| `views/live.json:stream.auto.label` | Автоматически | Awtomatiki |
| `views/live.json:stream.auto.tips` | Выбирает поток по качеству соединения | Birikmäniň hiline görä akymy saýlaýar |
| `views/live.json:stream.auto.selected` | Автоматически · {{stream}} | Awtomatiki · {{stream}} |
| `views/live.json:stream.auto.floorLabel` | Низкое качество | Pes hil |
| `views/live.json:stream.auto.retry` | Попробовать высокое качество | Ýokary hili synap görmek |
| `views/live.json:stream.auto.reason.bandwidth` | Выбран {{stream}}: соединения недостаточно для более высокого качества | {{stream}} saýlandy: birikme has ýokary hil üçin ýeterlik däl |
| `views/live.json:stream.auto.reason.codec` | Выбран {{stream}}: браузер не поддерживает поток более высокого качества | {{stream}} saýlandy: brauzer has ýokary hilli akymy goldamaýar |
| `views/live.json:stream.auto.reason.saveData` | Выбран {{stream}}: включена экономия трафика | {{stream}} saýlandy: maglumat tygşytlamak açyk |
| `views/live.json:stream.auto.reason.floor` | Включено низкое качество: соединения недостаточно для других потоков | Pes hil açyldy: birikme beýleki akymlar üçin ýeterlik däl |
| `views/live.json:stream.debug.technology` | В режиме диагностики нельзя выбрать способ передачи видео. | Barlag tertibinde wideo geçiriş usulyny saýlap bolmaýar. |
| `views/live.json:stream.lowBandwidth.force.label` | Всегда использовать низкое качество | Hemişe pes hili ulanmak |
| `views/live.json:stream.lowBandwidth.force.desc` | Использовать встроенный поток низкого качества без звука. Подходит для медленного соединения. | Sessi bolmadyk pes hilli içerki akymy ulanmak. Haýal birikme üçin amatly. |
| `views/live.json:stream.metadata.loading` | Получение данных потока… | Akym maglumatlary alynýar… |
| `views/live.json:stream.mode` | Способ передачи видео | Wideo geçiriş usuly |
| `views/live.json:stream.technology.description` | Выберите способ передачи видео. При ошибках сети или воспроизведения качество может быть снижено автоматически. | Wideo geçiriş usulyny saýlaň. Tor ýa-da görkeziliş ýalňyşlygynda hil awtomatiki peseldilip bilner. |
| `views/live.json:stream.technology.tips.mse` | Рекомендуется: совместим с большинством устройств, плавное воспроизведение | Maslahat berilýär: enjamlaryň köpüsi bilen işleýär, wideo tekiz görkezilýär |
| `views/live.json:stream.technology.tips.webrtc` | Требует настройки, поддерживается не на всех устройствах | Sazlamak gerek, ähli enjamlar goldamaýar |
| `views/live.json:stream.technology.unavailable.browser` | Браузер не поддерживает WebRTC. | Brauzer WebRTC-ni goldamaýar. |
| `views/live.json:stream.technology.unavailable.not-configured` | WebRTC не настроен на сервере. | Serwerde WebRTC sazlanmadyk. |
| `views/live.json:stream.technology.unavailable.notConfiguredOptional` | Для этого способа просмотра нужно настроить WebRTC. | Bu görkeziliş usuly üçin WebRTC sazlanmaly. |
| `views/live.json:stream.technology.unavailable.unreachable` | Не удалось подключиться к WebRTC. Проверьте сеть и настройки сервера. | WebRTC birikmesi başa barmady. Tory we serweriň sazlamalaryny barlaň. |
| `views/live.json:stream.technology.unavailable.video-codec` | Браузер не поддерживает видеокодек этого потока через WebRTC. | Brauzer bu akymyň wideo kodegini WebRTC arkaly goldamaýar. |
| `views/live.json:stream.technology.unavailable.audio-codec` | WebRTC не поддерживает аудиокодек потока. В go2rtc требуется преобразование в opus или G.711. | WebRTC akymyň ses kodegini goldamaýar. go2rtc arkaly opus ýa-da G.711 görnüşine öwürmek gerek. |
| `views/live.json:stream.technology.unavailable.checking` | Проверка доступности WebRTC… | WebRTC elýeterliligi barlanýar… |
| `views/live.json:cameraStatus.working` | На связи | Aragatnaşyk bar |
| `views/live.json:cameraStatus.offline` | Нет связи | Aragatnaşyk ýok |
| `views/live.json:cameraStatus.unknown` | Нет данных | Maglumat ýok |
| `views/live.json:cameraStatus.stale` | Данные устарели | Maglumat köneldi |
| `views/live.json:summary.all_one` | Все камеры на связи: {{count}} | Ähli kameralar bilen aragatnaşyk bar: {{count}} |
| `views/live.json:summary.all_other` | Все камеры на связи: {{count}} | Ähli kameralar bilen aragatnaşyk bar: {{count}} |
| `views/live.json:summary.some_one` | На связи {{count}} камера из {{total}} | {{total}} kameradan {{count}} kamera bilen aragatnaşyk bar |
| `views/live.json:summary.some_other` | На связи {{count}} камеры из {{total}} | {{total}} kameradan {{count}} kamera bilen aragatnaşyk bar |
| `views/live.json:summary.none` | Нет связи ни с одной камерой | Hiç bir kamera bilen aragatnaşyk ýok |
| `views/live.json:summary.offline_one` | Нет связи: {{names}} | Aragatnaşyk ýok: {{names}} |
| `views/live.json:summary.offline_other` | Нет связи: {{names}} | Aragatnaşyk ýok: {{names}} |
| `views/live.json:summary.help.source` |  | Serwer kameradan wideo alýar. Ýazgynyň alnyp barylýandygyny Arhiwden barlaň. |
| `views/live.json:summary.help.statusInfo` |  | Kamera ýagdaýy barada |
| `views/live.json:summary.source` | Сервер получает видео с камеры. Идёт ли запись, смотрите в «Архиве». | Serwer kameradan wideo alýar. Ýazgynyň alnyp barylýandygyny Arhiwden barlaň. |
| `views/live.json:summary.group` | На связи: {{online}} из {{total}} | Aragatnaşyk bar: {{online}} / {{total}} |
| `views/live.json:summary.allOff` | Все камеры выключены | Ähli kameralar öçürilen |
| `views/live.json:summary.statusInfo` | О статусе камер | Kamera ýagdaýy barada |
| `views/live.json:motion.offWarning` | Определение движения выключено. После перезапуска оно останется выключенным. | Hereketi anyklamak öçürilen. Täzeden başladylandan soň hem öçük galar. |
| `views/live.json:motion.enable` | Включить определение движения | Hereketi anyklamagy açmak |
| `views/recording.json:detailStream` | Подробная шкала | Jikme-jik şkala |
| `views/settings.json:cameraWizard.save.success` | Камера «{{cameraName}}» сохранена и включена в настройках. Для применения всех изменений перезапустите сервер. | {{cameraName}} kamerasy ýatda saklandy we sazlamalarda işledildi. Ähli üýtgeşmeleri ulanmak üçin serweri täzeden başladyň. |
| `views/settings.json:cameraWizard.save.invalid` | Проверьте название камеры и потоки. | Kameranyň adyny we akymlaryny barlaň. |
| `views/settings.json:cameraWizard.recordingOff` | Камера не будет записывать видео. | Bu kamera wideo ýazmaz. |
| `views/settings.json:cameraWizard.roleLabels.detect` | Обнаружение | Anyklama |
| `views/settings.json:cameraWizard.roleLabels.record` | Запись | Ýazgy |
| `views/settings.json:cameraWizard.roleLabels.record_sub` | Дополнительная запись | Goşmaça ýazgy |
| `views/settings.json:cameraWizard.roleLabels.audio` | Звук | Ses |
| `views/settings.json:cameraWizard.autoRecordStream` | Для записи будет использоваться поток обнаружения. Другой поток для записи можно выбрать на предыдущем шаге. | Anyklama akymy ýazgy üçin hem ulanylar. Öňki ädimde başga ýazgy akymyny saýlap bilersiňiz. |
| `views/settings.json:cameraWizard.recordingStreamRequired` | Выберите основной поток для записи на предыдущем шаге или выключите запись. | Öňki ädimde esasy ýazgy akymyny saýlaň ýa-da ýazgyny öçüriň. |
| `views/settings.json:users.dialog.changeRole.roleInfo.viewerDesc` | Доступны камеры, архив, поиск и выгрузка видео. Настройки системы и пользователей доступны только администратору. | Kameralar, arhiw, gözleg we wideo ýüklemek elýeterli. Ulgam we ulanyjy sazlamalary diňe administrator üçin. |
| `views/system.json:health.notices.kinds.models_missing` | {{feature}} не работает: файлов модели {{files}} нет, и скачать их не удалось. Подключите компьютер к интернету или скопируйте файлы в {{folder}}. После этого функция включится сама | {{feature}} işlemeýär: {{files}} model faýllary ýok we olary ýükläp bolmady. Kompýuteri internete birikdiriň ýa-da faýllary {{folder}} papkasyna göçüriň. Soňra ol özi işläp başlar |
| `views/system.json:health.notices.kinds.models_damaged` | {{feature}} не работает: файлы модели {{files}} в {{folder}} не загружаются, скорее всего, они повреждены. Замените их или удалите, чтобы скачать снова. После этого функция включится сама | {{feature}} işlemeýär: {{folder}} papkasyndaky {{files}} model faýllary açylmady, olar zaýalanan bolmagy mümkin. Olary çalşyň ýa-da täzeden ýüklenmegi üçin pozuň. Soňra ol özi işläp başlar |
| `views/system.json:logs.title` | Подробности записи журнала | Žurnal ýazgysynyň jikme-jiklikleri |
