# Словарь русского интерфейса

Интерфейс читают владельцы магазинов, сотрудники офиса и охранники, а не инженеры. Пишем просто и коротко; одну вещь везде называем одним словом. Тексты лежат в `web/public/locales/ru`. Команда `npm run i18n:check-ru` (входит в `npm run lint`) завершается с ошибкой, если у английского ключа нет русского текста.

## Термины

| Английский | Русский | Пояснение |
| --- | --- | --- |
| camera | камера | группа камер — camera group |
| live view | просмотр в реальном времени | в меню коротко: прямой эфир |
| archive | архив | все прошлые записи вместе |
| History (page) | История | название страницы, не «архив» |
| recording | запись | и процесс, и результат |
| event | событие | |
| review (page) | обзор событий, обзор | не «проверка» и не «просмотр» |
| review item | элемент обзора | |
| alert | тревога | не «оповещение» и не «предупреждение» |
| detection | обнаружение | не «детекция» |
| notification | уведомление | сообщение на устройство; тревогу так не называем |
| motion | движение | |
| motion search | поиск по движению | |
| retention | хранение, срок хранения | не «удержание» и не «сохранение» |
| zone | зона | |
| mask | маска | |
| stream | поток | не «стрим» |
| main stream, sub stream | основной поток, дополнительный поток | не «субпоток» и не «подпоток» |
| restream | рестрим | только в настройках go2rtc |
| transcoded stream | перекодированный поток | |
| export | экспорт, экспортировать | создаёт файл на сервере |
| download | скачать | сохраняет файл на устройство; не «загрузить» |
| upload | загрузить | |
| case | случай | группа экспортов |
| tracked object | отслеживаемый объект | |
| Explore (page) | Поиск событий | |
| label, sub label | метка, дополнительная метка | не «ярлык» и не «подметка» |
| snapshot | снимок | |
| thumbnail | миниатюра | |
| preview | превью | |
| face library | библиотека лиц | |
| license plate | номерной знак, номер | |
| audio transcription | расшифровка аудио | не «транскрипция» |
| enrichments | умные функции | лица, номера, птицы, поиск по смыслу; не «обогащения» |
| detector | детектор | процесс, в котором работает модель обнаружения |
| detection model | модель обнаружения | |
| scene | сцена | по сцене камера выбирает модель |
| hardware acceleration | аппаратное ускорение | |
| preset | предустановка | |
| profile | профиль | |
| override | переопределение | не «перезапись» |
| health (tab) | состояние | |
| notice | замечание | строка на вкладке «Состояние» |
| logs | логи | |
| restart | перезапуск | о сервере; «перезагрузка» — о странице в браузере |
| settings, configuration | настройки, конфигурация | «конфигурация» — файл и значения в нём |
| administrator, viewer | администратор, наблюдатель | |
| generative AI provider | провайдер GenAI | |

## Правила

- Не переводим названия продуктов и протоколов: Frigate+, go2rtc, FFmpeg, MQTT, ONVIF, PTZ, RTSP, WebRTC, MSE, JSMpeg, Birdseye, GenAI, Home Assistant.
- Не переводим ключи и значения конфигурации, которые человек вводит или видит в файле: `record_sub`, `detect`, `active_objects`, `small`, `/dev/shm`.
- Если текст называет настройку, страницу или кнопку, берём её точное русское название в кавычках «…».
- Подстановки вида `{{count}}`, теги и переносы строк оставляем как в английском.
- Для множественного числа нужны все четыре формы: `_one` (1, 21), `_few` (2–4), `_many` (5–20), `_other` (дробные). `_one` работает и для 21, и для 31, поэтому число в тексте оставляем.
- К читателю обращаемся на «вы», с маленькой буквы. Описание переключателя говорит, что он делает: «Включить…», а не «Включите…».

## Что ещё не переведено

В `web/scripts/check-ru-locale.mjs` перечислены 38 форм, отложенных из-за работы над интерфейсом в запросе на слияние 14 (он меняет те же файлы): 35 в `views/live.json`, `videoUnavailable` в `components/player.json`, `menu.language.srLatn` и `menu.live.cameras.count_other` в `common.json`. Готовый перевод в `views/live.json` пока говорит «детекция» и «транскрипция», а один текст в `components/player.json` — «стрим».

## Тексты с названием Frigate

Список для будущей смены названия: 163 английских текста называют Frigate как продукт или его сервер. В русских текстах название сохранено. Тексты, где есть только сервис Frigate+ или техническое значение, не включены.

- `common.json` (8): `time.untilForRestart`, `field.internalID`, `menu.documentation.label`, `menu.restart`, `role.desc`, `accessDenied.documentTitle`, `notFound.documentTitle`, `error.staleDesc`
- `components/auth.json` (1): `form.firstTimeLogin`
- `components/dialog.json` (5): `restart.title`, `restart.description`, `restart.restarting.title`, `recording.shareTimestamp.description`, `recording.shareTimestamp.shareTitle`
- `config/cameras.json` (4): `friendly_name.description`, `onvif.autotracking.calibrate_on_startup.description`, `onvif.ignore_time_mismatch.description`, `zones.friendly_name.description`
- `config/global.json` (22): `safe_mode.description`, `environment_vars.description`, `auth.enabled.description`, `auth.cookie_secure.description`, `database.description`, `database.path.description`, `mqtt.topic_prefix.description`, `networking.description`, `networking.ipv6.description`, `networking.ipv6.enabled.description`, `networking.listen.internal.description`, `networking.listen.external.description`, `proxy.description`, `proxy.header_map.description`, `proxy.header_map.role_map.description`, `telemetry.analytics.description`, `telemetry.version_check.description`, `tls.description`, `tls.enabled.description`, `audio_transcription.model.description`, `onvif.autotracking.calibrate_on_startup.description`, `onvif.ignore_time_mismatch.description`
- `views/chat.json` (3): `documentTitle`, `title`, `approval.desc`
- `views/classificationModel.json` (3): `documentTitle`, `toast.error.trainingFailed`, `wizard.step3.generating.description`
- `views/configEditor.json` (2): `documentTitle`, `safeModeDescription`
- `views/events.json` (2): `documentTitle`, `recordings.documentTitle`
- `views/explore.json` (6): `documentTitle`, `exploreIsUnavailable.downloadingModels.context`, `exploreIsUnavailable.downloadingModels.error`, `details.item.tips.hasMissingObjects`, `details.item.toast.success.audioTranscription`, `details.description.aiTips`
- `views/exports.json` (1): `documentTitle`
- `views/faceLibrary.json` (1): `documentTitle`
- `views/live.json` (6): `documentTitle.default`, `documentTitle.withCamera`, `stream.lowBandwidth.force.desc`, `stream.technology.description`, `noCameras.description`, `noCameras.default.description`
- `views/motionSearch.json` (1): `documentTitle`
- `views/replay.json` (3): `description`, `page.preparingClipDesc`, `page.configurationDesc`
- `views/settings.json` (68): `analyticsPreview.desc`, `documentTitle.default`, `documentTitle.authentication`, `documentTitle.cameraManagement`, `documentTitle.cameraReview`, `documentTitle.enrichments`, `documentTitle.masksAndZones`, `documentTitle.motionTuner`, `documentTitle.object`, `documentTitle.general`, `documentTitle.globalConfig`, `documentTitle.cameraConfig`, `documentTitle.frigatePlus`, `documentTitle.detectorsAndModel`, `documentTitle.notifications`, `documentTitle.maintenance`, `documentTitle.profiles`, `button.overriddenLiveTooltip`, `general.backupRestore.importDialog.desc`, `general.backupRestore.importDialog.exportedFrom`, `general.toast.error.importWrongType`, `general.toast.error.importUnsupportedVersion`, `enrichments.semanticSearch.desc`, `enrichments.faceRecognition.desc`, `enrichments.licensePlateRecognition.desc`, `enrichments.toast.success`, `cameraWizard.description`, `cameraWizard.step4.ffmpegModuleDescription`, `cameraManagement.streams.description`, `cameraManagement.streams.enableSuccess`, `cameraManagement.streams.details.description`, `cameraManagement.streams.details.friendlyNameHelp`, `cameraManagement.cameraType.saveSuccess`, `cameraManagement.clone.toast.successWithRestart`, `cameraManagement.clone.toast.successMultiWithRestart_one`, `cameraManagement.clone.toast.successMultiWithRestart_other`, `cameraReview.object_descriptions.desc`, `cameraReview.review_descriptions.desc`, `cameraReview.review.desc`, `cameraReview.reviewClassification.desc`, `cameraReview.reviewClassification.toast.success`, `masksAndZones.zones.documentTitle`, `masksAndZones.motionMasks.documentTitle`, `masksAndZones.objectMasks.documentTitle`, `motionDetectionTuner.desc.title`, `debug.detectorDesc`, `users.management.desc`, `users.dialog.createUser.desc`, `roles.management.desc`, `notification.notificationSettings.desc`, `notification.notificationUnavailable.desc`, `notification.notificationUnavailable.descPwa`, `notification.toast.success.registered`, `frigatePlus.description`, `frigatePlus.toast.success`, `triggers.dialog.form.actions.desc`, `maintenance.sync.desc`, `maintenance.regionGrid.desc`, `maintenance.regionGrid.clearConfirmDesc`, `configForm.ffmpegArgs.autoDescription`, `toast.go2rtcSyncFailed`, `toast.successRestartRequired`, `toast.saveAllSuccessRestartRequired_one`, `toast.saveAllSuccessRestartRequired_other`, `configMessages.review.genaiImageSourceRecordingsRecordDisabled`, `configMessages.review.genaiImageSourceRecordingsRecordRuntimeDisabled`, `configMessages.detect.resolutionNotProbed`, `configMessages.model.optimizedFor320`
- `views/setup.json` (11): `setupWizard.welcome.title`, `setupWizard.account.descriptionSignedIn`, `setupWizard.account.descriptionAnonymous`, `setupWizard.hwaccel.autoNone`, `setupWizard.hwaccel.recommendFailed`, `setupWizard.detector.description`, `setupWizard.recording.modes.events.description`, `setupWizard.recording.retentionHint.events`, `setupWizard.complete.description`, `setupWizard.complete.restartNotice`, `setupWizard.complete.restarting`
- `views/system.json` (16): `documentTitle.cameras`, `documentTitle.storage`, `documentTitle.general`, `documentTitle.enrichments`, `documentTitle.logs.frigate`, `documentTitle.logs.go2rtc`, `documentTitle.logs.nginx`, `documentTitle.logs.websocket`, `documentTitle.health`, `health.notices.empty`, `health.notices.kinds.object_processing_behind`, `health.notices.kinds.update_available`, `health.notices.kinds.analytics_prompt`, `health.hardware.justStarted`, `storage.recordings.tips`, `storage.cameraStorage.unused.tips`

## Английские тексты, которые вводят в заблуждение

Русский текст уже исправлен, английский надо поправить вместе со сменой названия.

- `config/global.json`, `lpr.known_plates.description`: «List of plates or regexes to specially track or alert on.» обещает тревогу, но номер из списка только получает заданное имя. Предлагаемый текст: «Known plates or regexes, grouped by name. A recognized plate that matches is shown under that name.» Тот же текст стоит в описании поля `known_plates` в `frigate/config/classification.py`.
