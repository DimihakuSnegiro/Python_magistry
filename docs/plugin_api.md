# API анализаторов

Plugin - доверенный Python-код, установленный в том же окружении, что и приложение.
CLI загружает фабрику по имени `package.module:ClassName`. Сдача студента никогда
не используется как имя модуля и не исполняется.
Импорт и конструктор фабрики должны быть без вывода и побочных эффектов.

## Контракт

Фабрика вызывается без аргументов и возвращает объект с тремя атрибутами:

```python
analyzer_id: str
analyzer_version: str

def analyze(self, submission: Submission, context: AnalysisContext) -> AnalysisReport:
    ...
```

`analyzer_id` уникален в реестре. `analyzer_version` - непустая строка;
меняйте её при изменении алгоритма. Состояние объекта между попытками не сохраняется:
каждая попытка запускает новый процесс и новую фабрику.

Для отчёта используйте `school.reports.make_report()`. Он заполняет идентификаторы,
время, хеш сдачи и конфигурации, затем проверяет результат. `Finding` содержит
`kind`, необязательный `score`, кортеж `Evidence` и непустое `explanation`.
Допустимые `kind`: `similarity`, `rubric_feedback`, `processing_error`.
Числовой score находится в диапазоне 0..1. Evidence ссылается на существующие
строки `text` или `code` текущей сдачи; нумерация начинается с 1.

Plugin возвращает только `AnalysisReport`. Решение `TeacherDecision` вводит
преподаватель отдельной командой. Внешние побочные эффекты plugin не предусмотрены.

## Пример

Готовый пример: [review_plugin.py](../examples/review_plugin.py).
Он проверяет наличие пояснения и выставляет `review_required`, когда пояснения нет.

Из корня проекта в PowerShell:

```powershell
$env:PYTHONPATH = (Resolve-Path examples).Path
python -m school pipeline data/extensions.jsonl --assignments data/assignments.json --db data/plugin.sqlite3 --plugin review_plugin:ExplanationHintAnalyzer --analyzer explanation_hint --idempotency-key plugin-demo
```

В Bash: `PYTHONPATH=examples python -m school pipeline ...`.
Внешний plugin также можно установить отдельным пакетом. Его модуль должен быть
доступен и родительскому процессу, и дочернему процессу `spawn`, включая `resume`.
Относительный `PYTHONPATH` лучше заменить абсолютным путём.

Несколько `--plugin` и `--analyzer` можно передать за один запуск. Встроенные
анализаторы повторно регистрировать не нужно. Старые команды `analyze` используют
прежний реестр; загрузка внешних модулей реализована в `pipeline`.

## Ошибки и повторы

| Ошибка | Повтор |
|---|---|
| `school.errors.TransientAnalysisFailure` | До `max_attempts` |
| `OSError`, недоступная зависимость | До `max_attempts` |
| Тайм-аут | До `max_attempts` |
| `SyntaxError`, невалидный результат | Нет |
| `AnalysisFailure`, другая ошибка plugin | Нет |

В журнал попадают безопасные коды ошибок. Текст исключения не сохраняется:
он может содержать код сдачи, адрес сервиса или секрет. Для диагностики используйте
`job_id`, `analyzer_id`, версию и `error_code`.
Python-вывод `analyze()` в stdout/stderr отбрасывается в дочернем процессе,
чтобы `print()` plugin не повреждал JSON CLI и не раскрывал содержимое сдачи.

Для демонстрации включены `school.plugins:BrokenAnalyzer` с постоянной ошибкой
и `school.plugins:UnavailableAnalyzer` с временной ошибкой. Они не требуют сети.

## Проверка контракта

```bash
python -m pytest tests/test_release_cli.py -q -k external_plugin
```

Тест создаёт пример через реестр, проверяет отчёт, запускает его в дочернем процессе
и через CLI. `scripts/verify_release.py` отдельно проверяет этот plugin с установленным
wheel вне исходного каталога.

В плане сохраняются имя фабрики и ожидаемая версия. Если после перезапуска plugin
вернул другую версию, попытка завершается `invalid_report`. Для новой версии анализа
используйте новый ключ. Фиксация `analyzer_version` не заменяет проверку содержимого
внешнего пакета; версии его зависимостей должен закрепить разработчик plugin.
