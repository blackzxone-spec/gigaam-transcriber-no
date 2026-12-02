# GigaAM Transcriber

Нативное десктопное GUI-приложение на Python для Linux / Wayland (Hyprland).
Извлекает аудиодорожку из `.mp4`, конвертирует её в моно WAV 16 кГц и транскрибирует
через уже запущенный локальный сервис **GigaAM-v4** по Unix-сокету — без загрузки
второй копии модели в память. Результат сохраняется в `.txt` (чистый текст),
`.md` (с метаданными) и `.mp3` (извлечённое аудио для видеофайлов).

## Возможности

- Выбор исходного файла `.mp4` / `.mp3` через диалог выбора или drag-and-drop в окно.
- Выбор папки сохранения и выходных форматов (TXT, Markdown, MP3).
- Обработка в фоновом потоке: прогресс-бар, статус шага, лог, область просмотра текста.
- Длинные записи автоматически режутся на перекрывающиеся фрагменты (по умолчанию 25 с + 2 с перекрытия) и склеиваются.
- Кнопки «Копировать в буфер» (`wl-copy`) и «Открыть папку результата».

## Зависимости

- Python 3 (с PyGObject: `python-gobject`, GTK4 и Libadwaita — пакеты `gtk4` / `libadwaita` в Arch/CachyOS)
- `ffmpeg` и `ffprobe`
- `wl-clipboard` (для копирования текста в буфер обмена под Wayland)
- Работающий сервис `gigaam-dictate.service` (юнит systemd --user, см. ниже)

## Установка / запуск

Скрипт-обёртка и ярлык не входят в репозиторий как исполняемые файлы — установите их вручную:

```bash
cp templates/gigaam-studio ~/.local/bin/gigaam-studio && chmod +x ~/.local/bin/gigaam-studio
cp templates/gigaam-studio.desktop ~/.local/share/applications/gigaam-studio.desktop
update-desktop-database ~/.local/share/applications   # если утилита установлена
```

Запуск: из меню приложений — «GigaAM Transcriber»; из консоли — `gigaam-studio`
или напрямую `python3 app.py`.

## Структура проекта

- `app.py` — нативное GUI (GTK4 + Libadwaita), запуск пайплайна в фоновом потоке.
- `audio_pipeline.py` — бэкенд: проверка инструментов, извлечение MP3, конвертация WAV,
  разбиение на фрагменты, отправка по сокету `gigaam-dictate.sock`, склейка текста, запись TXT/MD.
- `templates/gigaam-studio` — скрипт-обёртка (проверка сервиса + запуск приложения).
- `templates/gigaam-studio.desktop` — шаблон ярлыка меню приложений.

## Протокол GigaAM-v4

Сервис слушает сокет `$XDG_RUNTIME_DIR/gigaam-dictate.sock` (AF_UNIX, SOCK_STREAM):
клиент отправляет JSON `{"wav": "<путь к WAV>"}` и получает ответ
`{"ok": true, "text": "..."}` или `{"ok": false, "error": "..."}`.
Модель загружается один раз в сервисе и не дублируется в приложении.

## CLI-режим

```bash
python3 audio_pipeline.py <файл.mp4|mp3> [-o папка] [--max-chunk 25] [--overlap 2]
```
