# Лицензии моделей, которые система скачивает или поставляет

Проверено 30.12.2026 по карточкам моделей и репозиториям-источникам (ссылки ниже).
Лицензию смотрели в источнике; где источник её не называет, стоит «неясно».

| Функция | Файл | Источник | Лицензия | Можно продавать |
| --- | --- | --- | --- | --- |
| Умный поиск (умолчание), текст | `text_model_fp16.onnx` | [jinaai/jina-clip-v1](https://huggingface.co/jinaai/jina-clip-v1) | Apache-2.0 (карточка модели) | да |
| Умный поиск (умолчание), картинки | `vision_model_quantized.onnx` / `vision_model_fp16.onnx`, `preprocessor_config.json`, `tokenizer/` | [jinaai/jina-clip-v1](https://huggingface.co/jinaai/jina-clip-v1) | Apache-2.0 (карточка модели) | да |
| Умный поиск (вариант v2) | `jina-clip-v2-model_fp16.onnx`, `jina-clip-v2-tokenizer`, `preprocessor_config.json` | [jinaai/jina-clip-v2](https://huggingface.co/jinaai/jina-clip-v2) | CC-BY-NC-4.0 (карточка модели) | **нет** (некоммерческая) |
| Лица, распознавание (малая модель) | `facenet.tflite` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx) (релиз v1.0) | Apache-2.0 (LICENSE репозитория) | да |
| Лица, распознавание (большая модель) | `arcface.onnx` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx) (релиз v1.0) | Apache-2.0 (LICENSE репозитория) | да |
| Лица, поиск лиц и ориентиров | `facedet.onnx`, `landmarkdet.yaml` | [NickM-27/facenet-onnx](https://github.com/NickM-27/facenet-onnx) (релиз v1.0) | Apache-2.0 (LICENSE репозитория) | да |
| Номера, поиск табличек | `detection_v5-small.onnx` / `detection_v3-large.onnx` | [hawkeye217/paddleocr-onnx](https://github.com/hawkeye217/paddleocr-onnx) | Apache-2.0 (LICENSE репозитория) | да |
| Номера, чтение символов | `classification.onnx`, `recognition_v4.onnx`, `ppocr_keys_v1.txt` | [hawkeye217/paddleocr-onnx](https://github.com/hawkeye217/paddleocr-onnx) | Apache-2.0 (LICENSE репозитория) | да |
| Номера, таблички без Frigate+ | `yolov9-256-license-plates.onnx` | [hawkeye217/yolov9-license-plates](https://github.com/hawkeye217/yolov9-license-plates) | MIT (LICENSE репозитория) | да |
| Расшифровка речи (sherpa) | `encoder-*.onnx`, `decoder-*.onnx`, `joiner-*.onnx`, `tokens.txt` | [csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26) | Apache-2.0 (карточка модели) | да |
| Расшифровка речи (whisper) | модель `small` (скачивает faster-whisper) | [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) | MIT (карточка модели) | да |
| Птицы, классификация | `bird.tflite`, `birdmap.txt` | [google-coral/test_data](https://github.com/google-coral/test_data) | Apache-2.0 (LICENSE репозитория) | да |
| Поиск объектов на CPU (в образе) | `/cpu_model.tflite` | [google-coral/test_data](https://github.com/google-coral/test_data) | Apache-2.0 (LICENSE репозитория) | да |
| Поиск объектов на Coral (в образе) | `/edgetpu_model.tflite` | [google-coral/test_data](https://github.com/google-coral/test_data) | Apache-2.0 (LICENSE репозитория) | да |
| Поиск объектов OpenVINO (в образе) | `/openvino-model/ssdlite_mobilenet_v2.xml/.bin`, `coco_91cl_bkgr.txt` | [TensorFlow detection model zoo](https://github.com/tensorflow/models/blob/master/research/object_detection/g3doc/tf2_detection_zoo.md) (собирается в образе) | Apache-2.0 | да |

## Выводы для продукта

1. Всё, что система качает и поставляет по умолчанию, можно продавать, **кроме
   jina-clip-v2**: её лицензия CC-BY-NC-4.0 запрещает коммерческое
   использование. Она не должна включаться случайно (см. предложение в PR).
2. Модель умного поиска по умолчанию (jina-clip-v1) — Apache-2.0, её можно
   класть в набор для установки без интернета (`/config/model_cache/jinaai/
   jina-clip-v1/`): `text_model_fp16.onnx`, `vision_model_quantized.onnx`
   (или `vision_model_fp16.onnx` для large), `preprocessor_config.json` и
   папка `tokenizer/` с полным содержимым.
3. Лица, номера, птицы, речь и детекторы — Apache-2.0 или MIT, их тоже можно
   класть в набор; точные имена и пути — в `frigate/util/downloader.py`,
   `frigate/embeddings/onnx/*.py` и `frigate/data_processing/common/audio_transcription/model.py`.
4. «Неясно» в таблице нигде не понадобилось, но остаётся допустимым ответом
   для новых моделей: пока стоит «неясно», файл в комплект не включаем.
