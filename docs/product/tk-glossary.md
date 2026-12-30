# Словарь туркменского интерфейса

Тексты лежат в `web/public/locales/tk`. Перевод сделан машиной по источникам, указанным ниже, и ждет проверки владельца. До одобрения языка нет в списке языков.

## Вопросы владельцу

Первый вариант уже стоит в интерфейсе. Если он подходит, отвечать не нужно; иначе напишите номер вопроса и второй вариант или свое слово. Самые заметные слова идут первыми.

| № | Что | Сейчас | Другой вариант |
| --- | --- | --- | --- |
| 1 | Кнопки: полная форма или короткая? | Ýatda saklamak, Pozmak, Girmek | Ýatda sakla, Poz, Gir |
| 2 | Прямой эфир в меню | Göni ýaýlym | Onlaýn |
| 3 | Страница событий и само событие | Wakalar, waka | Hadysalar, hadysa |
| 4 | Тревога (важное событие: человек, машина) | Duýduryş | Howsala |
| 5 | Обнаружение (менее важное событие) | Anyklama | Ýüze çykarma |
| 6 | Скачать | Ýükläp almak | Göçürip almak |
| 7 | Сохранить | Ýatda saklamak | Saklamak |
| 8 | Удалить | Pozmak | Öçürmek (сейчас это «выключить») |
| 9 | Отмена | Ýatyrmak | Goýbolsun etmek |
| 10 | Пароль | Parol | Açar sözi |
| 11 | Включить | Işletmek (камеру), Açmak (функцию) | Везде Açmak |
| 12 | Уведомление | Bildiriş | Habarnama |
| 13 | Запись | Ýazgy | Wideoýazgy |
| 14 | Снимок с камеры | Surat | Kadr |
| 15 | Фильтр | Süzgüç | Filtr |
| 16 | Роль «Наблюдатель»: только смотрит | Gözegçi | Synçy |
| 17 | Номерной знак | Ulag belgisi | Döwlet belgisi |
| 18 | Папка, куда собирают видео по одному случаю | Bukja | Iş |
| 19 | Ошибка | Ýalňyşlyk | Säwlik |
| 20 | Объект (человек, машина, животное) | Obýekt | Zat |
| 21 | Поток видео | Akym | Potok |
| 22 | Журнал работы системы | Žurnal | Gündelik |
| 23 | Раздел «Умные функции» (лица, номера) | Akylly funksiýalar | Goşmaça mümkinçilikler |
| 24 | Экспорт: сделать файл из записи | Eksport | Faýla çykarmak |
| 25 | Кнопка «Сбросить»: вернуть фильтр или настройку как было. «Очистить» остается Arassalamak | Başa gaýtarmak | Dikeltmek |
| 26 | Короткое видео из записи, которое показывают вместо полной | Gysga wideo | Deslapky görnüş |
| 27 | Фильтр сообщений системы: «Предупреждение», рядом с «Ошибка» и «Информация» | Üns beriň | Duýduryş (это же слово у нас значит «тревога») |
| 28 | Пометка события «Возможная угроза» | Howp bolmagy mümkin | Howply ýagdaý |
| 29 | Указание для ИИ: что ему написать о событии | Görkezme | Sorag |
| 30 | Откалибровать поворотную камеру: она сама измеряет свои движения | Kalibrlemek | Sazlamak |

## Как открыть язык для проверки

Добавьте к адресу `?language=tk`, например `http://адрес:5000/?language=tk`. Браузер запомнит выбор, параметр из адреса исчезнет. Чтобы вернуться, выберите любой язык в меню «Dil».

## Как показать язык клиентам

В файле `web/src/lib/const.ts` перенесите `"tk"` из `hiddenLanguageKeys` в `supportedLanguageKeys`. После этого язык появится в меню и будет выбираться сам, если браузер настроен на туркменский.

## Правила

- Современный литературный туркменский язык, латиница. К пользователю обращаемся на «siz».
- Кнопка: одно или два слова, глагол в форме на `-mak` / `-mek`. В тексте и подсказках: `saýlaň`, `giriziň`.
- К подстановкам вида `{{name}}` не приклеиваем падежные окончания: гармония гласных зависит от слова, которое подставится. Перестраиваем фразу: `Kamera pozuldy: {{cameraName}}`.
- После числа существительное в единственном числе: `3 kamera`.
- Одну вещь везде называем одним словом.

## Термины

Уверенность: «высокая» значит, что слово встретилось в источнике в том же смысле; «средняя», что слово есть в языке, но смысл в интерфейсе подобран нами или варианты расходятся; «низкая», что подтверждения не нашли. Числа в столбце «Источник» ведут к списку ниже.

| Английский | Русский | Туркменский | Пояснение | Уверенность | Источник | Вопрос |
| --- | --- | --- | --- | --- | --- | --- |
| live view | прямой эфир | göni ýaýlym | «göni ýaýlymda» есть в статье о видеонаблюдении | средняя | 5 | 2 |
| camera | камера | kamera | | высокая | 5, 6 | |
| camera group | группа камер | kamera topary | | высокая | 1 | |
| archive | архив | arhiw | все прошлые записи | высокая | 7 | |
| History (page) | История | Taryh | название страницы | средняя | 2 | |
| timeline | шкала времени | wagt çyzygy | буквально «линия времени» | средняя | нет | |
| recording | запись | ýazgy | и процесс, и результат | высокая | 5, 6, 8 | 13 |
| review (page) | обзор событий | Wakalar | в туркменском «обзор» не понятен, назвали по содержанию | средняя | 5 | 3 |
| event, review item | событие | waka | | средняя | 5, 7 | |
| alert | тревога | duýduryş | в Telegram это слово значит «предупреждение» | средняя | 1, 5, 6 | 4 |
| detection | обнаружение | anyklama | глагол anyklamak есть в статье | средняя | 5 | 5 |
| notification | уведомление | bildiriş | | высокая | 9, 14 | 12 |
| notice (журнал на странице «Ulgam») | уведомление (список проблем) | habarnama | отдельно от push-уведомления bildiriş | средняя | нет | |
| motion | движение | hereket | | высокая | 5, 6 | |
| motion search | поиск по движению | hereket gözlegi | | средняя | 1 | |
| object | объект | obýekt | | средняя | нет | 20 |
| zone | зона | zolak | «giriş zolaklary» у охранной фирмы | средняя | 7 | |
| mask | маска | maska | закрытая область кадра | средняя | нет | |
| retention | срок хранения | saklanyş möhleti | | высокая | 8 | |
| stream | поток | akym | «wideo akymy» | средняя | 7 | 21 |
| main stream | основной поток | esasy akym | | средняя | 7 | |
| sub stream | дополнительный поток | goşmaça akym | | средняя | 7 | |
| restream | рестрим | gaýtadan ýaýlym | только в настройках go2rtc | низкая | нет | |
| input, output arguments | параметры ввода, вывода | giriş, çykyş parametrleri | только в настройках FFmpeg | средняя | нет | |
| hardware acceleration | аппаратное ускорение | enjam tizleşdirmesi | | средняя | нет | |
| bitrate | битрейт | tizlik (kbit/s) | назвали по смыслу | средняя | нет | |
| stationary object | неподвижный объект | duran obýekt | | средняя | нет | |
| prompt (AI) | промпт | görkezme | буквально «указание» | низкая | нет | 29 |
| calibrate | откалибровать | kalibrlemek | | средняя | нет | 30 |
| compatibility | совместимость | laýyklyk | | средняя | 16 | |
| trusted proxy | доверенный прокси | ygtybarly proksi serwer | | средняя | 16 | |
| header (HTTP) | заголовок | sözbaşy (header) | английское слово оставлено в скобках | средняя | нет | |
| certificate, key | сертификат, ключ | sertifikat, açar | | средняя | нет | |
| transcoded stream | перекодированный поток | öwrülen akym | только в настройках | низкая | нет | |
| resolution | разрешение | şekiliň ölçegi | понятнее, чем буквальное слово | средняя | нет | |
| frame | кадр | kadr | | высокая | 8 | |
| frame rate | частота кадров | kadr ýygylygy, kadr/s | | высокая | 8 | |
| quality | качество | hil | | высокая | 8 | |
| sound, audio | звук | ses | | высокая | 1 | |
| two-way talk | двусторонняя связь | ikitaraplaýyn ses | | средняя | нет | |
| export | экспорт | eksport | | средняя | нет | 24 |
| download | скачать | ýükläp almak | в Galkynysh: göçürip almak | высокая | 1, 8, 14 | 6 |
| upload | загрузить | ýüklemek | | высокая | 1 | |
| case | случай | bukja | буквально «папка» | низкая | нет | 18 |
| search | поиск | gözleg | | высокая | 1, 2 | |
| Explore (page) | Поиск событий | Gözleg | | средняя | 2 | |
| semantic search | поиск по смыслу | many boýunça gözleg | | средняя | нет | |
| find similar | найти похожие | meňzeşlerini tapmak | | средняя | нет | |
| filter | фильтр | süzgüç | | средняя | 2 | 15 |
| label | метка | bellik | | средняя | нет | |
| sub label | дополнительная метка | goşmaça bellik | | средняя | нет | |
| attribute | признак | alamat | | низкая | нет | |
| snapshot | снимок | surat | | средняя | 1 | 14 |
| thumbnail | миниатюра | kiçi surat | | средняя | 2 | |
| preview | превью | gysga wideo | короткое видео из записи; прежний вариант «deslapky görnüş» убран | средняя | нет | 26 |
| score, confidence | оценка, точность | takyklyk | | средняя | нет | |
| bounding box | рамка | çarçuwa | | средняя | нет | |
| timestamp | отметка времени | sene we wagt | | высокая | 3 | |
| face recognition | распознавание лиц | ýüz tanamak | «ýüzüni tanap» | высокая | 5 | |
| face library | библиотека лиц | Ýüzler | | средняя | 5 | |
| license plate | номерной знак | ulag belgisi | | средняя | нет | 17 |
| license plate recognition | распознавание номеров | ulag belgisini tanamak | | средняя | 5 | |
| enrichments | умные функции | akylly funksiýalar | | средняя | нет | 23 |
| generative AI | генеративный ИИ | emeli aň | | высокая | 5 | |
| classification | классификация | klassifikasiýa | | средняя | нет | |
| class | класс | synp | | средняя | нет | |
| model | модель | model | | высокая | нет | |
| train | обучить | öwretmek | | средняя | нет | |
| detector | детектор | detektor | в продаже также «datçik» | средняя | 6 | |
| motion sensor | датчик движения | hereket datçigi | в интерфейсе не используется | высокая | 6 | |
| trigger | триггер | trigger | простого слова не нашли | низкая | нет | |
| tracking | отслеживание | yzarlama | | средняя | нет | |
| autotracking | автослежение | awtomatik yzarlama | | средняя | нет | |
| pan, tilt, zoom | поворот, приближение | öwürmek, ýakynlaşdyrmak | | средняя | нет | |
| sign in | войти | girmek | | высокая | 9, 11 | |
| sign out | выйти | çykmak | | высокая | 11 | |
| username | имя пользователя | ulanyjy ady | | высокая | 2 | |
| password | пароль | parol | в банке: açar sözi | высокая | 1, 2, 12 | 10 |
| user | пользователь | ulanyjy | | высокая | 2, 8 | |
| account | учетная запись | hasap | | средняя | 2 | |
| role | роль | rol | | средняя | нет | |
| administrator | администратор | administrator | | высокая | 2 | |
| viewer (role) | наблюдатель | gözegçi | может звучать как «контролер» | низкая | нет | 16 |
| access denied | доступ запрещен | giriş gadagan | | средняя | 2 | |
| settings | настройки | sazlamalar | | высокая | 1, 13 | |
| configuration | конфигурация | konfigurasiýa | | средняя | 2 | |
| save | сохранить | ýatda saklamak | | средняя | 1, 15 | 1, 7 |
| cancel | отмена | ýatyrmak | MediaWiki: goýbolsun etmek | средняя | 1, 2, 15 | 9 |
| delete | удалить | pozmak | MediaWiki: öçürmek | высокая | 1, 2, 15 | 8 |
| add | добавить | goşmak | | высокая | 1, 9 | |
| edit | изменить | üýtgetmek | | высокая | 1 | |
| apply | применить | ulanmak | | средняя | нет | |
| undo | отменить изменения | yzyna almak | | средняя | 2 | |
| reset | сбросить | başa gaýtarmak | в длинном тексте: başdaky ýagdaýyna getirmek; не путать с «очистить» | средняя | нет | 25 |
| clear | очистить | arassalamak | | высокая | 1 | |
| copy | копировать | göçürmek | | высокая | 1 | |
| share | поделиться | paýlaşmak | | высокая | 1 | |
| close | закрыть | ýapmak | | высокая | 1 | |
| back | назад | yza | | высокая | 1 | |
| next | далее | indiki | | средняя | 2 | |
| enable | включить | işletmek (камеру), açmak (функцию) | разделение на два слова выбрали мы | средняя | нет | 11 |
| disable | выключить | öçürmek | | высокая | 11 | |
| on, off | вкл., выкл. | açyk, öçük | | высокая | 1, 4 | |
| error | ошибка | ýalňyşlyk | | высокая | 13 | 19 |
| warning | предупреждение | üns beriň | буквально «обратите внимание» | низкая | нет | 27 |
| security concern | возможная угроза | howp bolmagy mümkin | «возможна опасность» | средняя | нет | 28 |
| retry | повторить | gaýtadan synanyşmak | | высокая | 1 | |
| loading | загрузка | ýüklenýär | | средняя | нет | |
| restart | перезапустить | täzeden işletmek | | средняя | 1 | |
| reload | обновить | täzelemek | | высокая | 1 | |
| system | система | ulgam | | высокая | 5, 6 | |
| health | состояние системы | ulgamyň ýagdaýy | | средняя | нет | |
| logs | журналы | žurnallar | MediaWiki: gündelik | средняя | 2 | 22 |
| storage, disk | хранилище, диск | disk, boş ýer | | средняя | нет | |
| CPU, GPU, RAM | процессор, видеокарта, память | prosessor, wideokarta, operatiw ýat | | средняя | нет | |
| network | сеть | tor | | высокая | 10 | |
| low-bandwidth mode | экономичный режим | haýal internet tertibi | назвали по смыслу | средняя | нет | |
| maintenance | обслуживание | tehniki hyzmat | | средняя | 6 | |
| profile | профиль | profil | | высокая | 1 | |
| light, dark mode | светлая, темная тема | açyk, garaňky görnüş | | средняя | 4 | |
| language | язык | dil | | высокая | 1, 2 | |
| video surveillance | видеонаблюдение | wideogözegçilik | в статье раздельно: wideo gözegçilik | высокая | 5 | |

## Источники

1. Telegram, туркменский перевод: <https://translations.telegram.org/tk/android/>
2. MediaWiki (Википедия), туркменские тексты: <https://github.com/wikimedia/mediawiki/blob/master/languages/i18n/tk.json>
3. Unicode CLDR, даты и языки: <https://github.com/unicode-org/cldr-json>
4. WordPress, туркменский перевод: <https://translate.wordpress.org/projects/wp/dev/tuk/>
5. Ashgabat Times, статья об электронной безопасности: <https://ashgabattimes.com/index.php/tm/2025/12/elektron-howpsuzlyk-dowrun-mohum-talabydyr/>
6. ModulX, продажа камер в Туркменистане: <https://modulx.me/tk/cctv>
7. Dogrulyk HJ, охранная фирма: <https://dogrulyk.com/tm/>
8. Galkynysh LTD, видеонаблюдение: <https://galkynysh-ltd.com/service/4?lang=tm>
9. Turkmenportal: <https://turkmenportal.com/tm/articles/950>
10. Türkmentelekom: <https://telecom.tm/tk>
11. TMCELL: <https://tmcell.tm/ussd>
12. Halkbank, мобильный банк: <https://www.halkbank.gov.tm/tm/mobilebanking>
13. RysgalPay, инструкция: <https://www.rysgalbank.com.tm/storage/files/Content_files_tm/Use%20case%20RysgalPay_tm.pdf>
14. EGOVTM, государственное приложение: <https://apps.apple.com/uy/app/egovtm/id1596104956>
15. Espero, инструкция (менее официальный источник): <https://espero.live/tk/guide>
16. Туркменско-английский словарь Корпуса мира, на сайте детской библиотеки Туркменистана: <https://chagalar-kitaphana.gov.tm/media/ebook/2025/04/06/EnglishTurkmen_Dictionary.pdf>
17. Туркменский орфографический словарь hunspell (только написание): <https://github.com/nazartm/turkmen-spell-check-dictionary>
18. Англо-туркменский словарь SIL International, 2014: <https://chagalar-kitaphana.gov.tm/media/ebook/2025/04/07/I%C5%88lis%C3%A7eT%C3%BCrkmen%C3%A7e_s%C3%B6zl%C3%BCk-2014.pdf>

## Что не переведено

Вместо непереведенного текста показывается русский, а если нет и его, английский.

Без перевода 240 строк из 5262. Полный список с причинами лежит в [tk-new-texts.md](tk-new-texts.md).

- `audio.json`, 191 из 500: редкие инструменты, стили музыки и шумы, для которых мы не нашли слова ни в словаре, ни в туркменском тексте.
- `config/global.json` (17 из 775) и `config/cameras.json` (10 из 522): поля для инженера и поля, которых нет на экране.
- `views/settings.json`, 22 из 1441: в основном имена вроде `NVIDIA GPU` и `VAAPI`.

## Даты и числа

Названия месяцев и дней взяты из Unicode CLDR и лежат в `web/src/lib/date-locale/tk.ts`, потому что в date-fns туркменского нет. Проверено 29 декабря 2026 года: Chromium 161 и Firefox 162 знают правило множественного числа для `tk`, а даты для `tk` знает только Firefox. Chromium молча берет язык браузера. Поэтому даты форматируем через date-fns. Если браузер не знает правила множественного числа, i18next берет форму `_other`, она верна для любого числа, кроме единицы.
