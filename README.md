# Приём учебных работ и анализ сходства

Лабораторные работы № 1 и № 2 по направлению **Python Core**. Приложение принимает работы из JSONL, проверяет данные, запускает анализаторы и сравнивает код токеновым и AST-методом. Хранилище работает в памяти одного процесса. Присланный код обрабатывается как текст.

## Установка

Требуется Python 3.12 или новее. Команды выполняются из корня проекта.

В текущей Windows-среде `python` в PATH указывает на Python 3.10. Для проверки использован Python 3.14.2. Перед запуском команд выберите интерпретатор 3.12+; установленный здесь Python 3.14 можно вызвать в PowerShell так:

```powershell
& "C:\Users\sneg2\AppData\Local\Programs\Python\Python314\python.exe" -m school --help
```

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

## ЛР 2: сходство кода

Сравнение всех подходящих пар токеновым методом:

```bash
python -m school compare data/lab2/submissions.jsonl --assignments data/lab2/assignments.json --method token
```

Три ближайшие работы для заданной сдачи по AST:

```bash
python -m school compare data/lab2/submissions.jsonl --assignments data/lab2/assignments.json --method ast --submission-id task-01-base --top-k 3
```

Сравниваются сдачи одного задания разных студентов. Версии одного студента перечисляются отдельно в `revision_pairs`. Точные блоки разрешённого шаблона исключаются из признаков и попадают в `template_evidence`. Обычный `evidence` показывает исходные строки общих признаков. `score=null` означает недостаток данных или ошибку обработки. `review_required` означает необходимость ручного разбора.

Оба метода вычисляют Jaccard: `token` использует множества токеновых 3-грамм, `ast` — множества поддеревьев с нормализацией имён. Порог команды `compare` по умолчанию равен `0.8`. Сходство не устанавливает авторство или нарушение.

Учебный корпус содержит **60 синтетических сдач и 66 размеченных пар**. Происхождение и семейства хранятся отдельно, чтобы формат сдачи ЛР 1 оставался прежним. Настройка и оценка содержат по 33 пары без пересечения семейств.

Воспроизводимая оценка с выбором порогов только на настройке:

```bash
python -m school evaluate data/lab2 --output reports/lab2/quality.json
```

Замеры времени и памяти до и после оптимизации, по три повтора для каждого размера и метода:

```bash
python -m school profile-similarity --sizes 100 1000 5000 --repeat 3 --seed 42 --output-dir reports/lab2
```

Измеряется чтение, валидация, построение полного индекса и три запроса ко всем кандидатам. Это `3 * (N - 1)` сравнений. Полный перебор всех пар в этот замер не входит. Память измеряется через `tracemalloc`; индекс растёт с корпусом.

Дополнительный разрешённый шаблон и новая версия конфигурации:

```bash
python -m school compare data/lab2/submissions.jsonl --assignments data/lab2/assignments.json --method token --submission-id task-04-template_formatted_a --threshold 0.15151515151515152 --template data/lab2/template_extra.txt --config-version 2 --output reports/lab2/template_v2.json
```

Параметр `--template` можно повторять. Содержимое шаблонов, порог, метод и версия входят в `config_hash`. Пересоздание корпуса: `python scripts/generate_corpus.py`.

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
- [Отчёт по ЛР 2: методы, качество, измерения и ограничения](reports/report_lab2.md)
- [Результаты качества](reports/lab2/quality.json)
- [Результаты производительности](reports/lab2/performance.json)
- [Использование ИИ](AI_USAGE.md)
