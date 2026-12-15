# Установка и эксплуатация release-1.0

Требуется Python 3.12+. Релиз `school-lab` имеет версию `1.0.0` и не требует
дополнительных пакетов для работы. Сеть, модель, Docker и внешняя БД не нужны.

## Установка из wheel

Скопируйте wheel, `data/assignments.json`, `data/extensions.jsonl` и при необходимости
каталог `examples` в отдельную рабочую папку. Для установки без сети:

```bash
python -m venv .venv
```

Активируйте окружение: в PowerShell ` .\.venv\Scripts\Activate.ps1`,
в Bash `source .venv/bin/activate`. Если PowerShell запрещает активацию,
вызывайте ` .\.venv\Scripts\python.exe` вместо `python`.

```bash
python -m pip install --no-index --no-deps school_lab-1.0.0-py3-none-any.whl
python -m school --help
school-lab --help
```

Для разработки из исходников:

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python -m ruff check .
python -m mypy src
python -m build --no-isolation
```

Данные и документация поставляются в исходном архиве; wheel содержит пакет и CLI.

## Сквозной сценарий

В `data/extensions.jsonl` есть две синтетические сдачи, одна из них с AI-декларацией.
Анализатор выдаёт основания и `review_required`, преподаватель вводит решение.

```bash
python -m school pipeline data/extensions.jsonl --assignments data/assignments.json --db data/release.sqlite3 --analyzer declaration --idempotency-key demo
python -m school status --db data/release.sqlite3
```

Скопируйте `job_id` сдачи `extra-001` из вывода в команды ниже:

```bash
python -m school report JOB_ID --db data/release.sqlite3
python -m school decide JOB_ID --db data/release.sqlite3 --teacher-id teacher-1 --outcome needs_clarification --rationale "Объясните, как проверялся результат помощника."
python -m school decisions JOB_ID --db data/release.sqlite3
python -m school feedback JOB_ID --db data/release.sqlite3 --student-id student-001
```

Второе решение, например `no_issue`, сохраняется отдельной записью. Для
`policy_violation` требуется `--rationale` с объяснением преподавателя.
Это публичная обратная связь студенту: не добавляйте в rationale закрытые заметки.
Score не преобразуется в решение автоматически.

## Повторы и восстановление

По умолчанию `max_attempts=3`, `backoff=0.1`, `jitter=0.05`, `seed=42`, `timeout=10`.
Число попыток включает первую. Перед повтором № n+1 задержка равна
`min(60, backoff * 2**(n-1)) + Uniform(0, jitter)`. Jitter определяется seed
и номером попытки, поэтому воспроизводится после перезапуска.
Допустимо 1..20 попыток; backoff и jitter - от 0 до 60 секунд, конечные числа.

```bash
python -m school pipeline data/extensions.jsonl --assignments data/assignments.json --db data/retry.sqlite3 --plugin school.plugins:UnavailableAnalyzer --analyzer unavailable --analyzer length --idempotency-key retry-demo --max-attempts 3 --backoff 0.1 --jitter 0.05 --seed 42
```

Команда завершится с кодом `1`: у `unavailable` три неудачные попытки,
у `length` - успешные отчёты. Постоянную ошибку показывает
`--plugin school.plugins:BrokenAnalyzer --analyzer broken`.
Неверная схема сдачи отбрасывается до постановки; постоянные ошибки не повторяются.

Два опыта crash выполняйте на разных новых файлах БД:

```bash
python -m school pipeline data/extensions.jsonl --assignments data/assignments.json --db data/crash-compute.sqlite3 --analyzer length --idempotency-key crash-demo --crash-at after-compute
python -m school resume --db data/crash-compute.sqlite3
python -m school pipeline data/extensions.jsonl --assignments data/assignments.json --db data/crash-save.sqlite3 --analyzer length --idempotency-key crash-demo --crash-at after-save
python -m school resume --db data/crash-save.sqlite3
```

Аварийные команды намеренно завершают процесс кодами `86` и `87`. В первом опыте
незавершённая попытка остаётся в истории как `interrupted`. Во втором готовый
отчёт пропускается. Остальные сохранённые задания продолжаются. Повтор `resume`
после успеха не запускает готовые задания заново. После исчерпания бюджета
потребуется новый ключ; бюджет не сбрасывается перезапуском.

`pipeline` сначала сохраняет весь пакет, затем выполняет незавершённые задания
журнала. `resume` использует уже сохранённый контекст. Отмена проверяется перед
попыткой и сохранением: работающий plugin может продолжаться до возврата или
тайм-аута. `Ctrl+C` останавливает текущую попытку; оставшиеся `pending` доступны
для `resume`. При аварийном завершении ОС следующий запуск выполняет восстановление.

## Диагностика

```bash
python -m school diagnostics --db data/release.sqlite3 --output reports/lab4/diagnostics.json --log reports/lab4/events.jsonl
```

Сводка содержит число заданий по статусам, число попыток и повторов, суммарное
время попыток и события. Время ожидания backoff не входит в сумму. У прерванной
попытки длительность оценивается до момента обнаружения сбоя и включает простой.
JSONL экспортируется целиком; повтор экспорта заменяет файл, записи в БД сохраняются.
Журнал содержит correlation_id, job_id, attempt_no, status, duration_ms, error_code,
analyzer_id, analyzer_version и created_at. Исходный код и текст исключений в него
не попадают. Ошибки: `dependency_unavailable`, `database_unavailable`, `invalid_code`,
`invalid_report`, `permanent_error`, `timeout`, `interrupted`, `attempts_exhausted`.

Коды CLI: `0` - все задания журнала успешны; `1` - ошибки записей/заданий/постановки;
`2` - ошибка конфигурации или доступа к БД; `130` - Ctrl+C. Для нового эксперимента
удобно использовать отдельную БД, иначе сводка включает старые неудачные задания.

## Backup и restore

```bash
python -m school backup backups/release.sqlite3 --db data/release.sqlite3
python -m school restore backups/release.sqlite3 --db data/restored.sqlite3
python -m school diagnostics --db data/restored.sqlite3
```

Используется SQLite backup API, проверяются целостность и внешние ключи.
Файл назначения должен отсутствовать. Restore выполняйте при остановленном
исполнителе в новый файл; затем укажите новый путь в `--db`. Обычное копирование
открытого файла БД не используется. Резервная копия содержит сдачи и решения,
поэтому доступ к ней должен быть таким же, как к основной БД.

## Воспроизводимость

```bash
python scripts/check_failures.py
python scripts/verify_release.py dist/school_lab-1.0.0-py3-none-any.whl
```

Первая команда сохраняет сценарии и время в `reports/lab4/failures.json`.
Вторая создаёт чистый venv во временной папке вне проекта, устанавливает wheel
через `--no-index --no-deps` и проверяет CLI, решения, backup/restore и внешний plugin.
Команды, пути, коды завершения и результат сохраняются в `reports/lab4/release_check.json`.

## Модель доступа и границы

Это локальный учебный прототип с доверенным пользователем ОС. Ввод student_id
проверяет соответствие сдаче, но не удостоверяет личность. Пользователь с доступом
к файлу БД может читать сдачи и вводить решения; серверной авторизации нет.
Результаты анализатора не доказывают авторство, плагиат или нарушение политики.

Сдачи обрабатываются как текст. Дочерний процесс позволяет ограничить время plugin,
но не является песочницей. Загружайте только доверенные plugin. Побочные эффекты
внешних сервисов, процессы-потомки plugin, большой масштаб и сетевое файловое
хранилище не поддерживаются. Для проверки используется синтетический корпус.
