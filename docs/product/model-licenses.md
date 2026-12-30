# Лицензии моделей, которые система скачивает или поставляет

> Это не юридическая консультация. Для продажи продукта лицензии должен
> подтвердить юрист. Каждая строка таблицы заново проверена 30.12.2026 по
> карточке модели, репозиторию-источнику и условиям обучающих данных.
> Части самой программы: [component-licenses.md](component-licenses.md).

Лицензии считаются по **исходной модели**, а не по репозиторию, который лишь
передал сконвертированный файл: репозиторий может иметь свою лицензию (например,
MIT), но веса могут остаться под другой.

| Функция | Файл | Ближайший источник | Оригинальная модель и её лицензия | Можно продавать |
| --- | --- | --- | --- | --- |
| Умный поиск (умолчание), текст | `text_model_fp16.onnx` | [jinaai/jina-clip-v1](https://huggingface.co/jinaai/jina-clip-v1) | [Jina CLIP v1](https://huggingface.co/jinaai/jina-clip-v1), Apache-2.0 (карточка модели). По [статье авторов](https://arxiv.org/abs/2405.20204) обучена на LAION-400M, [ShareGPT4V](https://huggingface.co/datasets/Lin-Chen/ShareGPT4V) (CC BY-NC 4.0) и [MS MARCO](https://microsoft.github.io/msmarco/) («non-commercial research purposes only») | **неясно**: лицензия файла продажу разрешает, часть обучающих данных некоммерческая; вопрос юристу, см. пункт 3 ниже |
| Умный поиск (умолчание), картинки | `vision_model_quantized.onnx` / `vision_model_fp16.onnx`, `preprocessor_config.json`, `tokenizer/` | [jinaai/jina-clip-v1](https://huggingface.co/jinaai/jina-clip-v1) | та же модель, см. строку выше | **неясно**, как выше |
| Умный поиск (вариант v2) | `jina-clip-v2-model_fp16.onnx`, `jina-clip-v2-tokenizer`, `preprocessor_config.json` | [jinaai/jina-clip-v2](https://huggingface.co/jinaai/jina-clip-v2) | [Jina CLIP v2](https://huggingface.co/jinaai/jina-clip-v2), CC-BY-NC-4.0 (карточка модели) | **нет** (некоммерческая) |
| Лица, распознавание (малая модель) | `facenet.tflite` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx), Apache-2.0 | В репозитории лежит только файл лицензии, откуда взяты веса и на чём они обучены, там **не сказано**. У известной открытой версии [FaceNet](https://github.com/davidsandberg/facenet) данные CASIA-WebFace и VGGFace2, раньше также часть MS-Celeb-1M, все собраны для исследований; связь с нашим файлом не доказана | **неясно** (до ответа юриста считать «нет») |
| Лица, распознавание (большая модель) | `arcface.onnx` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx), Apache-2.0 | Источник файла в репозитории **не указан**. ArcFace создан в проекте [InsightFace](https://github.com/deepinsight/insightface), и там сказано: модели, обученные на их данных, доступны только для некоммерческих исследований; за лицензией просят обращаться к авторам | **нет** (без письменной лицензии InsightFace) |
| Лица, поиск лиц | `facedet.onnx` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx) | [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) из OpenCV Zoo, MIT (каталог модели); обучена на [WIDER FACE](http://shuoyang1213.me/WIDERFACE/), на странице которого указана лицензия CC BY-NC-ND (некоммерческая) | **неясно**, вопрос юристу (до ответа считать «нет») |
| Лица, ориентиры | `landmarkdet.yaml` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx), Apache-2.0 | Размер файла до байта (56 375 857) совпадает с `lbfmodel.yaml` из [kurnianggoro/GSOC2017](https://github.com/kurnianggoro/GSOC2017/tree/master/data). В том репозитории **нет никакой лицензии**, на каких снимках обучена модель, не проверено | **неясно**, ближе к «нет»: разрешения на файл не найдено |
| Номера, поиск текста на табличке | `detection_v5-small.onnx` / `detection_v3-large.onnx` | [hawkeye217/paddleocr-onnx](https://github.com/hawkeye217/paddleocr-onnx), Apache-2.0, переведены программой paddle2onnx | PP-OCRv5 и PP-OCRv3 от [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), Apache-2.0; обучающие данные полностью не раскрыты | да |
| Номера, чтение символов | `classification.onnx`, `recognition_v4.onnx`, `ppocr_keys_v1.txt` | [hawkeye217/paddleocr-onnx](https://github.com/hawkeye217/paddleocr-onnx), Apache-2.0 | от [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), Apache-2.0 (чтение PP-OCRv4; версия модели поворота текста в источнике не указана); обучающие данные полностью не раскрыты | да |
| Номера, таблички без Frigate+ | `yolov9-256-license-plates.onnx` | [hawkeye217/yolov9-license-plates](https://github.com/hawkeye217/yolov9-license-plates), MIT; веса взяты из [ankandrew/open-image-models](https://github.com/ankandrew/open-image-models), MIT | Исходный [YOLOv9](https://github.com/WongKinYiu/yolov9) под GPL-3.0; каким кодом и на каких снимках обучены эти веса, в источнике не сказано | **неясно** |
| Расшифровка речи (sherpa) | `encoder-*.onnx`, `decoder-*.onnx`, `joiner-*.onnx`, `tokens.txt` | [csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26), Apache-2.0 | [Zengwei/icefall-asr-librispeech-streaming-zipformer-2023-05-17](https://huggingface.co/Zengwei/icefall-asr-librispeech-streaming-zipformer-2023-05-17), Apache-2.0; обучена на [LibriSpeech](https://www.openslr.org/12), CC BY 4.0. Понимает только английский | да, с указанием авторства LibriSpeech |
| Расшифровка речи (whisper) | модель `small` (скачивает faster-whisper) | [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small), MIT | [OpenAI Whisper](https://github.com/openai/whisper): в README сказано, что код и веса под MIT; обучающие данные не раскрыты | да |
| Птицы, классификация | `bird.tflite`, `birdmap.txt` | [google-coral/test_data](https://github.com/google-coral/test_data), Apache-2.0 | `mobilenet_v2_1.0_224_inat_bird_quant`: по имени файла MobileNetV2 на данных iNaturalist. Условия [набора 2017 года](https://github.com/visipedia/inat_comp/blob/master/2017/README.md): «only for non-commercial research and educational purposes» | **неясно** |
| Поиск объектов на CPU (в образе) | `/cpu_model.tflite` | [google-coral/test_data](https://github.com/google-coral/test_data), Apache-2.0 | [SSDLite MobileDet](https://coral.ai/models/object-detection/), обучена на [COCO](https://cocodataset.org/#termsofuse), см. пункт 5 ниже. Google пишет, что модели Coral только для демонстрации, не для готового продукта: это о качестве, не запрет | да, с указанием авторства COCO |
| Поиск объектов на Coral (в образе) | `/edgetpu_model.tflite` | [google-coral/test_data](https://github.com/google-coral/test_data), Apache-2.0 | та же модель для Edge TPU | да, с указанием авторства COCO |
| Поиск объектов OpenVINO (в образе) | `/openvino-model/ssdlite_mobilenet_v2.xml/.bin`, `coco_91cl_bkgr.txt` | [TensorFlow 1 detection model zoo](https://github.com/tensorflow/models/blob/master/research/object_detection/g3doc/tf1_detection_zoo.md), `ssdlite_mobilenet_v2_coco_2018_05_09`, преобразуется при сборке образа; список классов из [Open Model Zoo](https://github.com/openvinotoolkit/open_model_zoo), Apache-2.0 | ssdlite_mobilenet_v2 от Google, репозиторий под Apache-2.0, отдельной лицензии для весов на странице нет; обучена на COCO | да, с указанием авторства COCO |
| Звуки (в образе) | `/cpu_audio_model.tflite` | [Kaggle, google/yamnet](https://www.kaggle.com/models/google/yamnet), вариант `classification-tflite`, Apache-2.0 | [YAMNet](https://github.com/tensorflow/models/tree/master/research/audioset/yamnet) от Google. Обучена на [AudioSet](https://research.google.com/audioset/download.html): разметка под CC BY 4.0, список классов под CC BY-SA 4.0, сами звуки из роликов YouTube и принадлежат их авторам | да, с указанием авторства AudioSet |
| Своя модель классификации, начальные веса | `mobilenet_v2_weights.h5` или веса Keras `imagenet`, скачиваются при обучении | [Keras Applications](https://keras.io/api/applications/) (`storage.googleapis.com/tensorflow/keras-applications/mobilenet_v2/`) | MobileNetV2 от Google; код Keras под Apache-2.0, отдельной лицензии для весов на странице нет. Обучена на ImageNet, условия [набора](https://image-net.org/challenges/LSVRC/2012/2012-downloads.php): «only for non-commercial research and educational purposes» | **неясно**, вопрос юристу |

## Выводы для продукта

1. Категория «нет»: jina-clip-v2 (CC-BY-NC-4.0) и большая модель лиц
   (InsightFace, только исследования). Они не включаются в комплект.
2. Категория «неясно»: малая модель лиц, поиск лиц (YuNet/WIDER FACE),
   ориентиры лиц (LBF), детектор номеров YOLOv9 и птицы (iNaturalist). Пока
   ответ «неясно», файл в комплект не включаем и считаем ответом «нет».
   Эти функции и функции из пункта 1 выключены: без
   `allow_restricted_models: true` в config.yml система отказывается их
   включить и объясняет причину. Действующая установка запускается с
   выключенной функцией и заметкой, а её данные и настройки остаются.
   Запрет действует для общих настроек, для настроек каждой камеры и для
   профилей камер, в том числе для изменений без сохранения. Причину отказа
   программа показывает на языке пользователя, по-русски или по-английски.
3. **Нужно решение: две модели «неясно» настройкой ещё не закрыты.** Это
   умный поиск по умолчанию (jina v1) и начальные веса для своей
   классификации (MobileNetV2/ImageNet). Причина та же, что у YuNet: сам файл
   разрешён к продаже, но среди обучающих данных есть некоммерческие. Мерка
   должна быть одна. Либо юрист подтверждает, что решает лицензия файла, и
   тогда вопрос снимается и для YuNet, либо обе функции тоже закрываем.
4. Общий вопрос юристу: переходит ли запрет на коммерческое использование
   обучающих данных на готовую модель, если её автор сам выпустил модель под
   MIT или Apache-2.0? От ответа зависят YuNet, jina v1 и MobileNetV2. На
   модели InsightFace, jina v2, LBF и YOLOv9 этот ответ не влияет: там вопрос в
   лицензии самой модели или в её отсутствии.
5. Остальное (PaddleOCR, речь sherpa и whisper, звуки YAMNet, детекторы
   объектов) по указанным лицензиям можно продавать. В документации продукта
   нужно назвать авторов LibriSpeech, AudioSet и COCO. У COCO и AudioSet
   лицензия CC BY 4.0 относится к разметке, а снимки и звуки принадлежат их
   авторам. Это юристу тоже стоит подтвердить.
6. Репозиторий-передатчик со своей «мягкой» лицензией (MIT/Apache-2.0)
   проблему не решает: решает лицензия исходных весов и обучающих данных.
7. К каждой модели в комплекте прикладываем текст её лицензии (Apache-2.0 или
   MIT) и строку об авторах.

## Поиск лиц без распознавания

Поиск лиц тоже закрыт настройкой `allow_restricted_models`, даже если лица
никто не распознаёт. Причина: YuNet сама обучена на WIDER FACE с некоммерческой
лицензией, и до ответа юриста её нельзя считать разрешённой к продаже, см.
[model-alternatives.md](model-alternatives.md). Замена только модели
распознавания вопрос поэтому не снимает.

Отдельного режима «только поиск лиц» в программе нет: YuNet загружается только
вместе с распознаванием лиц (`face_recognition.enabled`), поэтому одна настройка
закрывает и то и другое. Если такой режим появится, он должен попасть под ту же
настройку.

Метка «лицо» от собственной модели клиента, например Frigate+, под эту настройку
не попадает: это другая модель, и условия её лицензии нужно смотреть отдельно.

## Модели для особого оборудования

В таблицу не входят модели, которые программа скачивает только при выборе
ускорителя другой фирмы. Перед продажей такого комплекта их нужно проверить
отдельно. Уже видно, что с ними не просто: для Hailo по умолчанию скачивается
YOLOv6n, а исходный [YOLOv6](https://github.com/meituan/YOLOv6) под GPL-3.0; для
MemryX скачиваются YOLOv9 (исходный код под GPL-3.0) или YOLO-NAS (о её особой
лицензии программа сама предупреждает при выборе Rockchip). Комплекты с процессором и графикой
Intel, NVIDIA через ONNX и Coral этих файлов не скачивают.
