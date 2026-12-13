# Почасовая активность в дни с силовой

Исследование одного человека. Сравниваем, насколько похожи распределения активных ккал по 24 часам в парах «зал — зал» и «зал — без записанной силовой». В [analysis.ipynb](analysis.ipynb) есть тепловая карта, два почасовых профиля, сводка по парам, проверки устойчивости и вывод.

## Тетрадка и данные

В Git хранится тетрадка с кодом, скрипт подготовки и синтетический XML для проверки. Реальные CSV передаются отдельно. Для запуска положите `daily_activity.csv` в папку `data/` рядом с тетрадкой. Отчёт качества, даты изменения режима и файлы сверки положите туда же. В первой ячейке можно сменить папку или задать её через `ACTIVITY_DATA_DIR`.

Если CSV доступны по прямым HTTPS-ссылкам, задайте в `ACTIVITY_DATA_DIR` общий адрес папки с файлами. Для Hugging Face это адрес вида `https://huggingface.co/datasets/OWNER/DATASET/resolve/main`. Для закрытого датасета участники с доступом могут скачать файлы в `data/` из интерфейса Hugging Face или командой `hf download OWNER/DATASET --repo-type dataset --local-dir data` после входа. Тетрадка прочитает скачанные CSV локально. [Документация Hugging Face](https://huggingface.co/docs/hub/datasets-downloading)

## Запуск на синтетическом примере

Нужны Python 3.12+ и [uv](https://docs.astral.sh/uv/). Запускайте из корня проекта.

```sh
uv sync --locked
uv run --locked python scripts/prepare_data.py examples/synthetic_health.xml \
  --start 2030-01-01 --end 2030-01-08 --watch Watch0 --output local/synthetic
ACTIVITY_DATA_DIR=local/synthetic ACTIVITY_DATA_LABEL="Синтетический пример" \
  uv run --locked jupyter lab analysis.ipynb
```

В Jupyter выполните все ячейки сверху вниз. Для исполнения из терминала:

```sh
ACTIVITY_DATA_DIR=local/synthetic ACTIVITY_DATA_LABEL="Синтетический пример" \
  uv run --locked jupyter nbconvert --to notebook --execute analysis.ipynb \
  --output-dir local --output analysis-synthetic.ipynb
```

```sh
uv run --locked pytest
uv run --locked ruff check
uv run --locked ruff format --check
uv run --locked pre-commit install
```

## Подключение реальных данных

1. Поместите XML или ZIP в локальную папку. Архив из приложения «Здоровье» содержит `export.xml`. [Инструкция Apple](https://support.apple.com/guide/iphone/share-your-health-data-iph5ede58c3d/27/ios/27)
2. Зафиксируйте окно завершённых суток. `--start` включается, `--end` исключается. Часовой пояс по умолчанию `Europe/Moscow`. Сначала запустите инвентаризацию и проверьте локальный `inventory.csv`.

   ```sh
   uv run --locked python scripts/prepare_data.py apple_health_export/export.xml \
     --start 2026-11-12 --end 2026-12-12 --timezone Europe/Moscow \
     --inspect --output local/real
   ```

3. Повторите команду без `--inspect`, указав `--watch` с кодом из `hardware_family` или именем из `source_name`. Можно задать несколько селекторов. Для смены устройства укажите диапазоны в виде `--watch 'КОД@2026-11-12:2026-12-02'`. Границы применяются к локальным суткам, правая граница исключается. Если силовая записана под общим типом, передайте `--gym-dates local/gym_dates.csv` с единственным столбцом `date`. Этот список дополняет явные силовые.
4. Положите готовый `daily_activity.csv` в `local/real/`, если уже подготовили его другим способом. Отчёт качества и файлы сверки ноутбук подхватывает из той же папки.

   ```sh
   ACTIVITY_DATA_DIR=local/real uv run --locked jupyter nbconvert \
     --to notebook --execute analysis.ipynb \
     --output-dir local --output analysis-real.ipynb
   ```

Откройте `local/analysis-real.ipynb` с готовыми результатами. Для интерактивного прогона используйте `ACTIVITY_DATA_DIR=local/real uv run --locked jupyter lab analysis.ipynb`. Папки `data/` и `local/` исключены из Git. Перед сохранением исходного ноутбука после прогона на реальных данных очистите выводы ячеек.

## Формат файлов

| Файл | Поля |
|---|---|
| `daily_activity.csv` | `date` в формате ГГГГ-ММ-ДД, `is_gym` 0 или 1, `h00`–`h23` в активных ккал. Одна строка на локальные сутки. `h09` соответствует 09:00–10:00. |
| `quality.csv` | `date`, `included`, `reason`, `energy_hours` с записями энергии, `coverage_hours` и `coverage_method`, `strict_eligible`, `duplicate_records`, `overlap_segments` и `cross_source_overlap_segments`. Содержит все даты окна. |
| `inventory.csv` | `tag`, `type`, `source_name`, `hardware_family`, `unit`, `count`. Источники, единицы и типы записей, начавшихся в окне. |
| `activity_summary.csv` | `date`, `apple_active_kcal`. Суточная активная энергия из сводки Apple. |
| `fitness.csv` | `date`, `fitness_active_kcal`. Необязательные 2–3 значения кольца Move из Fitness. |
| `context_days.csv` | `date`, `reason`. Необязательные даты поездок или других изменений режима для проверки устойчивости. |

## Правила подготовки и ограничения

- XML разбирается потоково. Используется `Active Energy Burned` выбранных Apple Watch. Телефон и калории из записей тренировок в почасовые суммы не входят. Поддерживаются ккал и кДж. [Документация HealthKit](https://developer.apple.com/documentation/healthkit/hkquantitytypeidentifier/activeenergyburned)
- Интервалы разбиваются по локальным часам и полуночи пропорционально длительности пересечения. Отметки с нулевой длительностью идут в час начала. Повторяющийся час при переводе часов складывается в одну корзину, пропущенный час заполняется по общему правилу. Сумма проверяется до применения границ окна и устройства.
- Дубль — совпадение источника, границ в абсолютном времени и величины измеренной энергии после перевода в ккал. Положительные интервалы, оставшиеся с перекрытием, диагностируются по датам. День с таким перекрытием исключается, в отчёте отдельно видны пересечения между источниками.
- Покрытие оценивается по наличию записей Apple Stand Hour, включая Stood и Idle. Они служат признаком наблюдения часа. Если по всему окну у выбранных часов таких записей нет, применяется приближение по наличию энергетической записи. Базовый порог — 10 наблюдавшихся часов и хотя бы по одному в блоках 06–12, 12–18 и 18–24. Строгий порог — 16 часов и хотя бы два в каждом блоке. Пустые и полностью нулевые дни исключаются. В оставшихся днях ноль в часе без записи может означать пропуск.
- `is_gym=1` задаёт локальная дата начала традиционной или функциональной силовой либо подтверждённая ручная дата. `is_gym=0` означает отсутствие записанной силовой и допускает другие тренировки.
- Косинус сравнивает форму профиля, поэтому суточная энергия показана отдельно. Единица наблюдения — день. Пары делят дни, поэтому сравнение медиан описательное. Режим дня, время тренировки, поездки и ношение часов могут менять результаты. Для поездок все профили по-прежнему приведены к выбранному часовому поясу.
