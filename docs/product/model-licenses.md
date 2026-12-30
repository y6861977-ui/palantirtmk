# Лицензии моделей, которые система скачивает или поставляет

> Это не юридическая консультация. Для продажи продукта лицензии должен
> подтвердить юрист. Таблица проверена 30.12.2026 по карточкам моделей и
> репозиториям-источникам (ссылки ниже).

Лицензии считаются по **исходной модели**, а не по репозиторию, который лишь
передал сконвертированный файл: репозиторий может иметь свою лицензию (например,
MIT), но веса могут остаться под другой.

| Функция | Файл | Ближайший источник | Оригинальная модель и её лицензия | Можно продавать |
| --- | --- | --- | --- | --- |
| Умный поиск (умолчание), текст | `text_model_fp16.onnx` | [jinaai/jina-clip-v1](https://huggingface.co/jinaai/jina-clip-v1) | [Jina CLIP v1](https://huggingface.co/jinaai/jina-clip-v1), Apache-2.0 (карточка модели) | да |
| Умный поиск (умолчание), картинки | `vision_model_quantized.onnx` / `vision_model_fp16.onnx`, `preprocessor_config.json`, `tokenizer/` | [jinaai/jina-clip-v1](https://huggingface.co/jinaai/jina-clip-v1) | [Jina CLIP v1](https://huggingface.co/jinaai/jina-clip-v1), Apache-2.0 (карточка модели) | да |
| Умный поиск (вариант v2) | `jina-clip-v2-model_fp16.onnx`, `jina-clip-v2-tokenizer`, `preprocessor_config.json` | [jinaai/jina-clip-v2](https://huggingface.co/jinaai/jina-clip-v2) | [Jina CLIP v2](https://huggingface.co/jinaai/jina-clip-v2), CC-BY-NC-4.0 (карточка модели) | **нет** (некоммерческая) |
| Лица, распознавание (малая модель) | `facenet.tflite` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx), Apache-2.0 | Веса FaceNet, дообученные на [MS-Celeb-1M](https://arxiv.org/abs/1607.08221): датасет только для исследований, Microsoft его изъяла; происхождение переданного файла не прослежено | **неясно** (считать «нет», пока юрист не подтвердит) |
| Лица, распознавание (большая модель) | `arcface.onnx` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx), Apache-2.0 | [InsightFace](https://github.com/deepinsight/insightface): в README сказано, что модели, обученные на их данных, доступны только для некоммерческих исследований | **нет** |
| Лица, поиск лиц | `facedet.onnx` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx) | [YuNet](https://github.com/opencv/opencv_zoo) из OpenCV Zoo, Apache-2.0 (LICENSE репозитория) | да |
| Лица, ориентиры | `landmarkdet.yaml` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx) | LBF-модель OpenCV, обучена на Helen/LFPW/300W/AFLW; лицензия обучающих данных и самого файла в источнике не названа однозначно | **неясно** |
| Номера, поиск табличек | `detection_v5-small.onnx` / `detection_v3-large.onnx` | [hawkeye217/paddleocr-onnx](https://github.com/hawkeye217/paddleocr-onnx), Apache-2.0 | PP-OCRv3/v5 от [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), Apache-2.0 (LICENSE репозитория) | да |
| Номера, чтение символов | `classification.onnx`, `recognition_v4.onnx`, `ppocr_keys_v1.txt` | [hawkeye217/paddleocr-onnx](https://github.com/hawkeye217/paddleocr-onnx), Apache-2.0 | PP-OCRv4 от [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), Apache-2.0 (LICENSE репозитория) | да |
| Номера, таблички без Frigate+ | `yolov9-256-license-plates.onnx` | [hawkeye217/yolov9-license-plates](https://github.com/hawkeye217/yolov9-license-plates), MIT; веса взяты из [ankandrew/open-image-models](https://github.com/ankandrew/open-image-models), MIT | Исходный [YOLOv9](https://github.com/WongKinYiu/yolov9) распространяется под GPL-3.0; происхождение конкретных весов (MIT в промежуточном репозитории против GPL-3.0 исходного кода) не прослежено | **неясно** |
| Расшифровка речи (sherpa) | `encoder-*.onnx`, `decoder-*.onnx`, `joiner-*.onnx`, `tokens.txt` | [csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26), Apache-2.0 | Zipformer из рецептов [k2-fsa/icefall](https://github.com/k2-fsa/icefall), Apache-2.0; обучен на [LibriSpeech](https://www.openslr.org/12), CC BY 4.0 (коммерческое использование с указанием авторства) | да (с указанием авторства LibriSpeech) |
| Расшифровка речи (whisper) | модель `small` (скачивает faster-whisper) | [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small), MIT | [OpenAI Whisper small](https://github.com/openai/whisper), MIT (код и веса) | да |
| Птицы, классификация | `bird.tflite`, `birdmap.txt` | [google-coral/test_data](https://github.com/google-coral/test_data), Apache-2.0 | MobileNetV2 (Apache-2.0), обучен на [iNaturalist 2017](https://github.com/visipedia/inat_comp): данные iNaturalist под CC BY-NC 4.0 (некоммерческие) | **неясно** |
| Поиск объектов на CPU (в образе) | `/cpu_model.tflite` | [google-coral/test_data](https://github.com/google-coral/test_data), Apache-2.0 | ssdlite_mobiledet, обучен на [COCO](https://cocodataset.org), CC BY 4.0 (коммерческое использование с указанием авторства) | да |
| Поиск объектов на Coral (в образе) | `/edgetpu_model.tflite` | [google-coral/test_data](https://github.com/google-coral/test_data), Apache-2.0 | ssdlite_mobiledet, обучен на COCO, CC BY 4.0 | да |
| Поиск объектов OpenVINO (в образе) | `/openvino-model/ssdlite_mobilenet_v2.xml/.bin`, `coco_91cl_bkgr.txt` | [TensorFlow detection model zoo](https://github.com/tensorflow/models/blob/master/research/object_detection/g3doc/tf2_detection_zoo.md) (собирается в образе) | ssdlite_mobilenet_v2, Apache-2.0; обучен на COCO, CC BY 4.0 | да |

## Выводы для продукта

1. Категория «неясно» существует и в ней реальные файлы: малая модель лиц
   (FaceNet/MS-Celeb-1M), ориентиры лиц (LBF), детектор номеров YOLOv9 и
   классификация птиц (iNaturalist). Пока ответ «неясно», файл в комплект
   для клиентов не включаем и считаем ответом «нет».
2. Категория «нет»: jina-clip-v2 (CC-BY-NC-4.0) и большая модель лиц
   (InsightFace, только исследования). Они не включаются в комплект и не
   должны включаться случайно: без `allow_restricted_models: true` в
   config.yml проверка конфигурации отказывает с понятным текстом, а
   действующая установка запускается с выключенной функцией и заметкой.
3. Всё остальное (умный поиск jina v1, лица YuNet, номера PaddleOCR,
   речь sherpa/whisper, детекторы объектов) можно продавать; для LibriSpeech
   и COCO нужно указание авторства в документации продукта.
4. Репозиторий-передатчик со своей «мягкой» лицензией (MIT/Apache-2.0)
   проблему не решает — решает лицензия исходных весов и обучающих данных.
