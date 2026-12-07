# Product Backlog

Этот файл отделяет новые продуктовые срезы от рефакторинга старой
release/deploy функциональности. Задачи ниже не являются критериями завершения
`REFACTORING_PLAN.MD`: их стоит брать только после того, как старые CLI/process
сценарии подтверждены на новой архитектуре.
Подробные постановки и история работ хранятся в
[agents/decisions](agents/decisions/README.md); backlog ссылается на актуальные
планы задач.

## Приоритетные срезы

### Контурные архивы actions и ролей

Статус: реализовано в builder и Windows deploy runner; проверено локально.
[Решение 0002](<agents/decisions/0002 - Контурные архивы actions и ролей.md>),
[актуальная постановка и план](agents/decisions/0002-actions-roles/work-plan.md).

Дополнить этап build упаковкой актуальных JSON из backend source в три архива
для DEV/TEST/PROD. Дополнить этап deploy доставкой двух файлов из архива
выбранного контура в существующий `fixtures/app_users/short/` корня backend.

Состав архивов, критерии проверки и открытые детали реализации ведутся в плане.

### Отдельный источник и разовое применение SQL из docs

Статус: отложено. Новые release build содержат schema SQL из Django-миграций;
data SQL из docs в них не входят. Подключение нового SQL-репозитория сейчас не
реализуется, существующие source/target пути приложения не меняются.

Будущий срез должен отделить постоянный schema release flow от разовых
операций с данными:

- настроить отдельный SQL source repo и каталог скриптов, явно проверять их
  наличие вместо успешной сборки пустого пакета;
- сделать самостоятельную сборку data SQL с собственным commit источника,
  manifest, списком выбранных скриптов и порядком выполнения;
- сделать отдельное явное применение такого пакета с аудитом результата;
- сохранить проверки идемпотентности, разметку `kind/order/parallel` и
  разделение insert/update/set_default;
- не включать data SQL автоматически в release build/pipeline и не двигать
  schema baseline после разового применения данных;
- сохранить чтение ранее выпущенных data SQL-архивов через legacy deploy.

### TEST/PROD external requests в API/UI

Цель: дать оператору web/API-поверхность для заявок на внешнее продвижение
релиза на TEST/PROD.

Текущая база уже есть: SQLite `external_requests`, registry commands/read
models, DTO и read-only API. Следующий продуктовый срез должен добавить
mutation API/UI только через тонкий application service поверх существующих
registry commands, чтобы `web/app.py` не начал напрямую владеть use case
логикой.

Минимальная приемка:

- создать TEST/PROD заявку из UI/API;
- обновить статус, внешний id и ошибку;
- увидеть заявку в release/detail или dashboard контексте;
- сохранить существующие CLI-команды `mark-applied` и `mark-failed` как
  основной ручной fallback.

### Release contents / change set

Цель: показать оператору, что именно входит в релиз перед применением или
передачей на TEST/PROD.

Первый срез должен быть read-only: commits/source snapshot, manifest artifacts,
SQL/app части и связь с текущими contour baselines. Интеграцию с issue tracker
не добавлять до отдельного решения.

Минимальная приемка:

- read model собирается без изменения release/deploy поведения;
- UI/API показывает содержимое релиза по `build_version`;
- отсутствующий manifest или неполные artifacts отображаются как диагностическое
  состояние, а не как новый deploy failure.

### Bundle validation pipeline

Цель: оформить проверку release bundle как отдельный job/use case до
размещения на контур.

Первый срез должен переиспользовать уже существующие manifest/artifact/runtime
checks и не менять `ContourState`, `ReleasePlacement` или baseline. Глубокие
доменные сущности вводить только когда появится конкретный validation сценарий.

Минимальная приемка:

- validation job запускается через тот же worker контур;
- результат виден в jobs/API/UI;
- проверка не выполняет deploy side effects;
- ошибки bundle-а диагностируются до попытки применения.

### Schema artifact baseline guard

Цель: не дать применить или вручную отметить SQL artifact, если его исходный
baseline не совпадает с текущим baseline контура.

Минимальная приемка:

- metadata release/schema artifact хранит source backend commit и target
  backend commit по контуру;
- deploy и `mark-applied` сравнивают source commit artifact-а с текущим
  baseline контура до сдвига состояния;
- mismatch падает с понятной оператору подсказкой: пересобрать release от
  текущего baseline или выбрать совместимую сборку;
- существующий bootstrap/recovery flow `set-baseline` остается явным и
  аудитируемым через registry state.

### Operator UX

Дополнительные улучшения UI стоит вести как отдельные маленькие срезы:

- страницы release detail и job history;
- фильтры и сохраненные представления;
- подсказки по recovery после failed job;
- операционный экран web + worker health.

### Scheduled local jobs via worker

Цель: создавать local jobs с временем запуска без внешнего Windows Task
Scheduler.

Текущий worker исполняет уже созданные `queued` jobs. Для расписания достаточно
добавить к job поле `run_after`: worker должен claim-ить только jobs, у которых
`run_after` пустой или уже наступил. Это сохраняет один executor-контур и не
вводит отдельный scheduler-сервис.

Минимальная приемка:

- `POST /api/jobs` принимает optional `run_after` в UTC;
- React форма создания job позволяет указать дату и время запуска;
- worker не запускает future jobs раньше `run_after`;
- UI показывает future queued jobs как ожидающие запуска;
- cancel/requeue имеют явное правило сохранения или сброса `run_after`.

### Optional web/worker autostart supervisor

Цель: при необходимости поднимать `web` и `worker` после логина или старта
машины без возвращения старого Task Scheduler pipeline.

Это не должно запускать `pipeline` по расписанию. Допустимая роль внешнего
supervisor-а - только держать процессы `uvicorn` и `simple-deploy worker`
запущенными.

Минимальная приемка:

- есть инструкция autostart для `web` и `worker`;
- supervisor не создает deploy jobs сам;
- основной путь остается ручным CLI/API созданием jobs и постоянным worker
executor-ом.

## Правила ведения backlog

- Не смешивать новые продуктовые задачи с критериями завершения рефакторинга.
- Не вводить глубокие DDD-сущности без конкретного сценария использования.
- Для mutation API добавлять application service boundary, если операция
  меняет release/job/request состояние.
- CLI должен оставаться основным и аварийным путем, пока отдельным решением не
  принято обратное.
