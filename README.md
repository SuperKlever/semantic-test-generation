# Semantic Test Generation

## Описание проекта

Semantic Test Generation - программный инструмент для генерации и оценки семантических API-тестов для FastAPI-проектов. Проект подготовлен для воспроизведения результатов практики: в репозитории размещены исходный код инструмента, очищенный датасет из 28 проектов, сгенерированные тесты и команды для повторного запуска экспериментов.

Основной сценарий использует LLM-агента. Агент анализирует OpenAPI-спецификацию и текстовое описание проекта, генерирует pytest/Schemathesis-тесты, после чего раннер запускает их на исходной версии приложения и на мутациях. Метрики показывают, запустились ли тесты на мутированном коде и были ли мутации отловлены.

## Возможности

- генерация семантических pytest/Schemathesis-тестов с использованием LLM;
- запуск тестов для `original_code/app.py` и вариантов из `mutations/`;
- сохранение логов сервера, pytest-логов, JUnit XML и `semantic_trace.jsonl`;
- построение `run_report.json`, `semantic_diff_report.json` и batch-отчетов;
- расчет метрик по успешным запускам мутаций и отловленным мутациям;
- построение CSV/JSON/PNG-отчетов для анализа и презентации результатов;
- воспроизводимый датасет из 28 FastAPI-проектов.

## Структура репозитория

```text
semantic-test-generation/
├── datasets/consolidated_projects/        # 28 FastAPI-проектов для экспериментов
├── src/semantic_test_generation/agent/     # LLM-агент генерации тестов
├── src/semantic_test_generation/runner/    # запуск тестов, diff-анализ и метрики
├── .env.example                           # шаблон переменных окружения без секретов
├── .gitignore                             # исключение секретов и runtime-артефактов
├── pyproject.toml                         # зависимости Poetry
└── README.md
```

Каждый проект в `datasets/consolidated_projects/<ProjectName>/` имеет структуру:

```text
original_code/app.py                       # исходная версия FastAPI-сервиса
mutations/app_mutation_*.py                # мутированные версии сервиса
mutations/mutations_dataset.json           # метаданные мутаций
project_docs/api_specification.yaml        # OpenAPI-спецификация
project_docs/project_description.json      # текстовое описание сервиса
generated_tests/schemathesis_semantic_tests.py
generated_tests/test_generation_report.json
```

## Требования

- Python `>=3.10`;
- Poetry;
- LLM API-ключ для генерации новых тестов;

## Установка

Установить зависимости проекта:

```powershell
poetry install
```

## Конфигурация

Создать локальный `.env` из шаблона:

| Переменная | Назначение |
| --- | --- |
| `API_KEY` | ключ OpenAI-compatible API для LLM-генерации |
| `BASE_URL` | OpenAI-compatible endpoint, если используется не стандартный провайдер |
| `MODEL` | имя LLM-модели |
| `API_BASE_URL` | URL тестируемого FastAPI-сервиса; при запуске раннер задает его автоматически |

## Основные сценарии запуска

### 1. Сгенерировать тесты для одного проекта

Пример для `Calculator-Python-FastAPI`:

```powershell
poetry run python .\src\semantic_test_generation\agent\cli.py `
  --project Calculator-Python-FastAPI `
  --projects-root .\datasets\consolidated_projects
```

### 2. Запустить тесты для одного проекта

Запуск original-кода и всех мутаций одного проекта:

```powershell
poetry run python .\src\semantic_test_generation\runner\orchestrator.py `
  --project Calculator-Python-FastAPI `
  --projects-root .\datasets\consolidated_projects `
  --server-poetry-dir .\datasets\consolidated_projects `
  --compatibility-precheck `
  --logs-root .\logs_single
```

### 3. Запустить тесты по всем проектам в папке

```powershell
poetry run python .\src\semantic_test_generation\runner\orchestrator.py `
  --all `
  --projects-root .\datasets\consolidated_projects `
  --server-poetry-dir .\datasets\consolidated_projects `
  --compatibility-precheck `
  --no-fail-fast-system-errors `
  --logs-root .\logs
```

### 4. Посчитать метрики и построить графики

Метрики для последней сессии:

```powershell
poetry run python .\src\semantic_test_generation\runner\metrics_report.py --latest --logs-root .\logs
```

Метрики для конкретной сессии:

```powershell
poetry run python .\src\semantic_test_generation\runner\metrics_report.py `
  --batch-session 20260422_194904 `
  --logs-root .\logs
```

## Метрики

Проект считает следующие показатели:

| Метрика | Смысл |
| --- | --- |
| `mutation_run_success_count` | сколько мутаций проекта успешно запустились |
| `mutation_run_success_rate_percent` | процент успешно запущенных мутаций проекта |
| `mutation_caught_count` | сколько мутаций проекта были отловлены тестами |
| `mutation_caught_rate_percent` | процент отловленных мутаций проекта |
| `mutation_system_error_count` | сколько мутаций проекта завершились системной ошибкой |

Глобальные метрики:

| Метрика | Смысл |
| --- | --- |
| `mutation_run_success_percent` | процент успешно запущенных мутаций по всему датасету |
| `mutation_detection_percent` | процент отловленных мутаций по всему датасету |
| `average_successful_mutation_run_percent_per_project` | средний процент успешных запусков мутаций по проектам |
| `average_caught_mutation_percent_per_project` | средний процент отловленных мутаций по проектам |

Скрипт `.\src\semantic_test_generation\runner\metrics_report.py` строит три графика:

- `mutation_run_success_by_project.png` - успешные запуски мутаций по проектам;
- `mutation_detection_by_project.png` - отловленные мутации по проектам;
- `average_mutation_summary.png` - средние процентные показатели по датасету.