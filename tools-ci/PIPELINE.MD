# E2E пайплайн через Windows/Python tools

## Статус

Это основной операторский путь для рабочей Windows-машины без обязательного WSL
или Docker. Точка входа - `.venv/Scripts/simple-deploy.exe`; runner использует
Windows Python, Git, Node/npm, Git Bash и Windows OpenSSH.

Общий продуктовый процесс описан в `../PIPELINE.MD`. Legacy-вариант через
Ansible/WSL описан в `../legacy/ansible-ci/PIPELINE.MD`.

## Конфигурация

Основные локальные файлы:

- `tools-ci/.env` - пути к репозиториям, VM, домены, директории деплоя и build settings.
- `tools-ci/local.secrets.env` - секреты PostgreSQL для DB VM.
- `tools-ci/windows_pipeline.local.json` - service steps, management commands, healthcheck
  и Outlook email.

Локальное состояние SQL baseline хранится в
`local_state/simple_deploy.sqlite3` и не коммитится. Для каждого контура
`dev`, `test`, `prod` хранится backend commit, от которого следующий build
строит schema SQL-диапазон. В этой же SQLite-базе runner хранит историю build
attempts и deploy attempts: успешные build попадают в `releases`, упавшие build
фиксируются в `build_attempts`, упавшие deploy - в `deployment_attempts` без
сдвига baseline.

В этой же SQLite-базе есть таблицы `local_jobs`, `external_requests` и
`worker_heartbeat`.
Они используются web/API v1: локальные jobs отражают queued/running/terminal
операции, созданные через API или CLI-совместимый runner, а external requests -
заявки TEST/PROD и ручную фиксацию внешнего процесса. `worker_heartbeat`
показывает operator UI, запущен ли локальный polling worker и какую job он
обрабатывает.

## Команды оператора

Первичная инициализация baseline:

```json
{
  "initial_schema_baselines": {
    "dev": {
      "build_version": "bootstrap-dev",
      "backend_commit": "<dev_backend_commit>"
    },
    "test": {
      "build_version": "bootstrap-test",
      "backend_commit": "<test_backend_commit>"
    },
    "prod": {
      "build_version": "bootstrap-prod",
      "backend_commit": "<prod_backend_commit>"
    }
  }
}
```

```bash
.venv/Scripts/simple-deploy.exe set-baseline --contour dev
.venv/Scripts/simple-deploy.exe set-baseline --contour test
.venv/Scripts/simple-deploy.exe set-baseline --contour prod
```

Если есть локальный manifest уже примененного релиза:

```bash
.venv/Scripts/simple-deploy.exe set-baseline --contour test --build-version <previous_successful_release_version>
```

`--backend-commit` остается legacy/recovery override для случаев, когда нет
registry release row, release manifest или настроенного bootstrap baseline.

Обычная проверка и сборка:

```bash
.venv/Scripts/simple-deploy.exe dry-run
.venv/Scripts/simple-deploy.exe build
```

Деплой уже собранного релиза:

```bash
.venv/Scripts/simple-deploy.exe deploy --contour dev --latest
.venv/Scripts/simple-deploy.exe deploy --contour dev --build-version <version>
```

Полный локальный цикл:

```bash
.venv/Scripts/simple-deploy.exe pipeline --contour dev
```

Web/API и local worker на Windows:

```bat
.\start-simple-deploy.bat
```

Ручной эквивалент:

```bash
.venv/Scripts/python.exe -m uvicorn simple_deploy.web.app:app --app-dir tools-ci --host 127.0.0.1 --port 8000
.venv/Scripts/simple-deploy.exe worker --poll-interval 2
```

`POST /api/jobs` только создает queued job в SQLite. Выполнение делает
отдельный `simple-deploy worker`, который атомарно забирает queued jobs,
пишет job log и обновляет heartbeat для `/api/worker`. Разовый режим
`.venv/Scripts/simple-deploy.exe worker --once` удобен для проверки очереди и
возвращает отдельный idle exit code, если queued jobs нет.

`build` и `pipeline` собирают только schema SQL из Django-миграций. Скрипты
данных из docs не копируются, не проверяются обычным `dry-run` и не входят в
новые архивы. Отдельный SQL source и разовый процесс сборки/применения отложены
в `PRODUCT_BACKLOG.MD`. Старые `--include-data-sql`,
`--skip-data-sql-artifacts` и `SIMPLE_DEPLOY_INCLUDE_DATA_SQL` не включают data SQL.
`pipeline` отклоняет запрос применения data SQL до начала любых фаз.

Фиксация внешнего TEST/PROD результата:

```bash
.venv/Scripts/simple-deploy.exe mark-applied --contour test --build-version <successful_release_version>
.venv/Scripts/simple-deploy.exe mark-failed --contour test --build-version <failed_release_version> --error "описание ошибки"
```

## Dry-run

`dry-run` не меняет VM и не запускает сборку. Он проверяет:

- обязательные значения `tools-ci/.env` и наличие `tools-ci/local.secrets.env`;
- локальные backend/frontend source и target репозитории; совпадение source и
  target запрещено с учётом регистра Windows и junction/symlink;
- `BACKEND_APP_ROOT_DIR`, `manage.py`, backend requirements и импорт
  `BACKEND_DJANGO_SETTINGS_MODULE`, если backend venv уже есть;
- baseline каждого контура из существующей SQLite: SHA должен находиться в
  backend source и быть предком локальной ветки `dev` (кроме `--app-only`);
  проверка не создаёт БД, не меняет baseline и не выполняет fetch; после
  переписывания истории используется `remap_commits`;
- наличие maintenance stub archive, если `maintenance_stub_enabled=true`;
- доступность origin URL без интерактивного `git ls-remote`;
- Windows-команды `git`, `node`, `npm`, `ssh`, `scp` и путь к Git Bash;
- SSH-доступ к app VM и DB VM;
- права записи в staging, backend/frontend release paths и backup path;
- наличие `APP_WORKDIR`, venv activate script и `manage.py`;
- доступность `psql` и реальный PostgreSQL login на DB VM;
- sudo-разрешения для service steps без выполнения самих сервисных команд;
- HTTP endpoint DEV-стенда, если healthcheck включен;
- настройки Outlook email, если уведомление включено.

Каждая проверка печатается как `PASS`, `FAIL`, `WARN` или `SKIP`.

## Build

`build` подготавливает frontend `.env` файлы, запускает существующий сборщик
`tools-ci/builder/create_release.py` и создает директорию релиза.

Результат build:

- backend runtime archive;
- frontend runtime archives для DEV, TEST и PROD;
- schema SQL-архивы `db_schema_dev_*`, `db_schema_test_*`, `db_schema_prod_*`;
- архивы `actions_roles_<contour>_r_<version>.tar.gz` для DEV/TEST/PROD;
- `release_manifest.json` с commit SHA и `db_schema_metadata`.

Schema SQL генерируется offline по Git-диапазону `baseline..HEAD` backend source
repo. Если baseline хотя бы одного контура не задан, build должен завершиться
ошибкой до упаковки релиза.

## Deploy

`deploy` выбирает релиз по `--latest` или `--build-version`, выбирает schema
SQL-архив по `--contour` и выполняет порядок:

До удалённых операций проверяется объявленный в manifest actions/roles архив
выбранного контура: scope, версия, имена двух файлов, SHA256 и JSON.

1. DB data update preflight cleanup на DB VM: остановка хвостов
   `run_all_update_parallel_*.sh`, `run_all_set_default_parallel_*.sh` и их
   `psql` процессов после прерванного deploy, затем завершение PostgreSQL
   backend-ов с `application_name=simple-deploy-data-update`.
2. Создание remote staging-директории на app VM.
3. Загрузка backend/frontend/maintenance-stub и выбранного actions/roles
   архива через `scp`.
4. Backup текущих директорий, если `backup_enabled: true`.
5. Service steps фазы `before_unpack`: обычно остановка backend/worker-сервисов,
   но не nginx, чтобы он отдавал maintenance-заглушку.
6. Распаковка maintenance-заглушки в `FRONTEND_RELEASE_PATH`.
7. HTTP-проверка `https://DEV_DOMAIN/`: страница должна содержать
   `maintenance_stub_verify_marker`, иначе DB-часть не стартует.
8. Загрузка и применение `summary_sql_<contour>_*.sql` на DB VM через `psql`
    с `ON_ERROR_STOP` и одной транзакцией.
9. Применение `run_all_insert_*.sql` и `run_all_update_parallel_*.sh`, если
   `data_sql_enabled=true` и передан `--include-data-migration-sql`.
   `kind=set_default` выполняется отдельным `run_all_set_default_parallel_*.sh`
   только при флагах
   `--include-data-migration-sql --include-set-default-sql`.
10. DB maintenance SQL/scripts фаз `before_unpack`, `before_migrate` и
   `after_migrate`, включая информационные SQL-отчеты в порядке `sql_scripts`.
11. Распаковка backend с `--strip-components=1`, затем установка двух JSON
    actions/roles в существующий `fixtures/app_users/short/` корня backend. SHA256
    доставленного архива проверяется через `sha256sum` до установки.
12. Service steps фазы `after_unpack`.
13. Django management-команды из `tools-ci/windows_pipeline.local.json` или дефолт:
    сначала `sync_action_role`, затем `migrate --fake` и компиляция `gunicorn.conf.py`.
14. Service steps фазы `after_migrate`.
15. Распаковка финального frontend поверх заглушки.
16. Service steps фазы `after_frontend_unpack`, например
    `sudo /bin/systemctl stop nginx`, затем `sudo /bin/systemctl start nginx`.
17. HTTP healthcheck и проверка `build_version` в портале.
18. Фиксация успешного применения контура в локальной SQLite-базе.
19. Outlook email об успешном deploy, если включен.

Каталог кода определяется по `APP_MANAGE_PY_PATH`, разрешённому относительно
`APP_WORKDIR`. В его родительском каталоге находится корень backend; назначение
JSON — существующий `fixtures/app_users/short/` в этом корне. Deploy не создаёт
каталог назначения. `ACTIONS_JSON_RELATIVE_PATH` приложения должен указывать на
`../fixtures/app_users/short/action.json`, `ROLES_JSON_RELATIVE_PATH` — на
`../fixtures/app_users/short/role_local.json`,
`../fixtures/app_users/short/role_test_codm.json` или
`../fixtures/app_users/short/role_prod_codm.json` своего контура.
Установка сохраняет соседние файлы и выполняется также в app-only режиме.

Для старых релизов без секции `artifacts.actions_roles` и без этих архивов
доставка JSON пропускается с сообщением `SKIP`. Объявленная секция делает
архив выбранного контура обязательным: отсутствующий или повреждённый пакет
не заменяется пакетом другого контура.

Если любой обязательный шаг завершается ошибкой, команда падает. Успешный
baseline двигается только после завершенного deploy или явной команды
`mark-applied`.

## Логи и расширения

Каждый запуск пишет вывод одновременно в консоль и в
`logs/<timestamp>-<command>.log`.

Основные точки расширения в `tools-ci/windows_pipeline.local.json`:

- `db_maintenance_sql` и `sql_scripts`;
- `management_commands`;
- `service_steps`;
- `healthcheck_commands`;
- `outlook_email_*`.

Практическая настройка runner и операционный запуск пары `web + worker`
описаны в `README.MD`. Внешний Windows Task Scheduler больше не является
поддерживаемым способом запуска `pipeline` по расписанию; будущие scheduled
local jobs ведутся в `../PRODUCT_BACKLOG.MD`.
