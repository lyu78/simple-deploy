# Documentation

Единая точка входа в человеческую документацию `simple-deploy`.

## Решения и планы задач

- [Реестр решений](../agents/decisions/README.md) — нумерованные decisions,
  актуальные `work-plan.md`, ревью и материалы исследований.
- [Правила работы агентов](../AGENTS.md) — порядок исследования, ведения
  планов и проверок; [общие правила разработки](../DEVELOPMENT_RULES.MD) —
  требования к коду, документации, веткам и коммитам.

## Runbooks

- `runbooks/manual-sql-release-run.md` - ручное применение schema и data SQL
  artifacts из release bundle на DB VM.
- `runbooks/remap-runner-commits.md` - предварительная проверка и перенос
  baseline рабочего runner-а по commit-map после переписывания source history.
- `runbooks/legacy-ansible-local-contour.md` - legacy обновление локального
  контура через Ansible.

## SQL

- `sql/data-script-markup.md` - контракт разметки data SQL-скриптов backend
  repo.
- `sql/data-validation-rules.md` - read-only правила проверки идемпотентности и
  бизнес-ключей data SQL.

## Tasks

- `tasks/data-sql-markup-remediation.md` - разовое рабочее задание по
  исправлению разметки SQL-скриптов data migration.

## Diagrams

Диаграммы SQL release flow лежат в `diagrams/sql-release/`:

- `release-sql-migrations-flow.puml` - общий pipeline от dry-run до
  DEV/TEST/PROD.
- `release-sql-migrations-build-dev.puml` - сборка и DEV-размещение.
- `release-sql-migrations-test-prod.puml` - продвижение релиза на TEST и PROD.
