# Приём учебных работ и расширяемые анализаторы

Лабораторная работа № 1 по направлению **Python Core**. Приложение принимает работы из JSONL, проверяет данные и запускает анализаторы. Хранилище работает в памяти одного процесса. Присланный код обрабатывается как текст.

## Установка

Требуется Python 3.12 или новее. Команды выполняются из корня проекта.

```bash
python -m pip install -e ".[dev]"
```

## Запуск

Импорт корректного набора — 12 принятых работ.

```bash
python -m school import data/submissions.jsonl
```

Импорт набора с ошибками — 2 принятые работы, 1 дубликат и 11 ошибок. Ожидаемый код завершения — `1`.

```bash
python -m school import data/invalid_submissions.jsonl
```

Анализ работ — 24 отчёта от анализаторов `length` и `template`.

```bash
python -m school analyze data/submissions.jsonl --assignments data/assignments.json
```

Проверка AI-деклараций.

```bash
python -m school analyze data/extensions.jsonl --assignments data/assignments.json --analyzer declaration
```

| Анализатор | Назначение |
|---|---|
| `length` | Подсчёт непустых строк текста и кода |
| `template` | Поиск точных совпадений с разрешённым шаблоном |
| `declaration` | Проверка заполненности `tool` и `purpose` при `used=true`, флаг ручной проверки |
| `missing_explanation` | Выявление кода без текстового объяснения |

Команда `analyze` импортирует и анализирует данные за один запуск. Повторный ID с тем же содержимым считается дубликатом, с другим содержимым вызывает `conflict`.

## Проверки и сборка

```bash
python -m pytest -q
python -m ruff check .
python -m mypy src
python -m build --no-isolation
```

Сборка создаёт wheel и исходный архив в `dist/`.

## Документация

- [Отчёт по ЛР 1](reports/report_lab1.md)
- [Использование ИИ](AI_USAGE.md)
