import argparse
import csv
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from math import fsum, isclose, isfinite
from pathlib import Path, PurePosixPath
from typing import Final
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from defusedxml.ElementTree import iterparse

ENERGY: Final = "HKQuantityTypeIdentifierActiveEnergyBurned"
STAND: Final = "HKCategoryTypeIdentifierAppleStandHour"
GYM_TYPES: Final = {
    "HKWorkoutActivityTypeTraditionalStrengthTraining",
    "HKWorkoutActivityTypeFunctionalStrengthTraining",
}
HOUR: Final = timedelta(hours=1)
DAY: Final = timedelta(days=1)


@dataclass(frozen=True)
class Watch:
    """
    Источник часов и интервал его использования `[start, end)`.
    """

    selector: str
    start: date
    end: date

    def matches(self, source: tuple[str, str], day: date) -> bool:
        """
        Проверить имя источника или код семейства устройства.
        """

        return self.start <= day < self.end and self.selector in source


@dataclass(frozen=True)
class Sample:
    """
    Запись энергии с абсолютными границами интервала.
    """

    start: datetime
    end: datetime
    kcal: float
    source: tuple[str, str]


@dataclass
class DayData:
    """
    Почасовая энергия и признаки наблюдения за датой.
    """

    bins: dict[int, list[float]] = field(default_factory=lambda: defaultdict(list))
    spans: list[tuple[datetime, datetime, tuple[str, str]]] = field(
        default_factory=list,
    )
    stand_hours: set[int] = field(default_factory=set)


def health_elements(path: Path) -> Iterator[tuple[str, dict[str, str]]]:
    """
    Читать верхний уровень HealthData, освобождая обработанные элементы.
    """

    if path.suffix.lower() == ".zip":
        with ZipFile(path) as archive:
            members = [
                name
                for name in archive.namelist()
                if PurePosixPath(name).name == "export.xml"
            ]
            if len(members) != 1:
                msg = "В ZIP должен быть ровно один файл export.xml."
                raise ValueError(msg)
            with archive.open(members[0]) as stream:
                yield from xml_elements(stream)
    else:
        with path.open("rb") as stream:
            yield from xml_elements(stream)


def xml_elements(stream) -> Iterator[tuple[str, dict[str, str]]]:
    """
    Возвращать атрибуты записей без вложенных измерений и метаданных.
    """

    events = iterparse(stream, events=("start", "end"))
    _, root = next(events)
    if root.tag != "HealthData":
        msg = "Ожидался XML с корневым элементом HealthData."
        raise ValueError(msg)
    depth = 0
    for event, node in events:
        if event == "start":
            depth += 1
            continue
        if depth == 1:
            yield node.tag, node.attrib
            root.clear()
        depth -= 1


def read_instant(value: str) -> datetime:
    """
    Преобразовать ISO-отметку со смещением в UTC.
    """

    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        msg = "В отметке времени отсутствует смещение от UTC."
        raise ValueError(msg)
    return instant.astimezone(UTC)


def source_key(attrs: dict[str, str]) -> tuple[str, str]:
    """
    Выделить имя источника и семейство устройства из атрибутов Apple.
    """

    device = re.search(r"\bhardware:\s*([^,>]+)", attrs.get("device", ""))
    hardware = device[1].strip() if device else ""
    return attrs.get("sourceName", "").replace("\u00a0", " "), hardware


def to_kcal(value: str, unit: str) -> float:
    """
    Преобразовать известную единицу энергии в активные килокалории.
    """

    if unit not in {"kcal", "kJ"}:
        msg = "У выбранного источника встретилась неподдерживаемая единица энергии."
        raise ValueError(msg)
    amount = float(value)
    if not isfinite(amount) or amount < 0:
        msg = "Энергия должна быть конечным неотрицательным числом."
        raise ValueError(msg)
    return amount if unit == "kcal" else amount / 4.184


def next_boundary(instant: datetime, zone: ZoneInfo) -> datetime:
    """
    Найти ближайшую границу локального часа или смену смещения.
    """

    local = instant.astimezone(zone)
    edge = (
        instant
        + HOUR
        - timedelta(
            minutes=local.minute,
            seconds=local.second,
            microseconds=local.microsecond,
        )
    )
    offset = local.utcoffset()
    if (edge - timedelta(microseconds=1)).astimezone(zone).utcoffset() == offset:
        return edge

    # Сдвиг внутри часа меняет границы корзин, в том числе при сдвиге на 30 минут.
    lower, upper = instant, edge
    while upper - lower > timedelta(microseconds=1):
        middle = lower + (upper - lower) // 2
        if middle.astimezone(zone).utcoffset() == offset:
            lower = middle
        else:
            upper = middle
    return upper


def split_energy(
    sample: Sample,
    zone: ZoneInfo,
) -> Iterator[tuple[date, int, datetime, datetime, float]]:
    """
    Разложить энергию по локальным часам пропорционально длительности.
    """

    start, end = sample.start, sample.end
    if end < start:
        msg = "Конец записи энергии предшествует её началу."
        raise ValueError(msg)
    if start == end:
        local = start.astimezone(zone)
        yield local.date(), local.hour, start, end, sample.kcal
        return

    duration = end - start
    while start < end:
        local = start.astimezone(zone)
        stop = min(end, next_boundary(start, zone))
        yield (
            local.date(),
            local.hour,
            start,
            stop,
            sample.kcal * ((stop - start) / duration),
        )
        start = stop


def inspect_export(path: Path, start: date, end: date, zone: ZoneInfo) -> Counter:
    """
    Подсчитать типы тренировок, измерений, устройств и единиц в окне.
    """

    counts: Counter[tuple[str, str, str, str, str]] = Counter()
    for tag, attrs in health_elements(path):
        kind = attrs.get("type")
        if tag != "Workout" and kind not in {ENERGY, STAND}:
            continue
        instant = read_instant(attrs["startDate"]).astimezone(zone)
        if start <= instant.date() < end:
            name, hardware = source_key(attrs)
            category = attrs["workoutActivityType"] if tag == "Workout" else kind
            counts[tag, category, name, hardware, attrs.get("unit", "")] += 1
    return counts


def collect_samples(
    path: Path,
    days: dict[date, DayData],
    zone: ZoneInfo,
    watches: list[Watch],
    *,
    gym_starts: dict[date, datetime] | None = None,
) -> tuple[Counter[Sample], set[date], dict[date, float]]:
    """
    Собрать силовые, наблюдения покрытия, суточные сводки и энергию часов.
    """

    samples: Counter[Sample] = Counter()
    gym: set[date] = set()
    summaries: dict[date, float] = {}
    first, last = min(days), max(days) + DAY
    for tag, attrs in health_elements(path):
        kind = attrs.get("type")
        if tag == "ActivitySummary":
            day = date.fromisoformat(attrs["dateComponents"])
            if day in days and attrs.get("activeEnergyBurned"):
                summaries[day] = to_kcal(
                    attrs["activeEnergyBurned"],
                    attrs["activeEnergyBurnedUnit"],
                )
        elif tag == "Workout" and attrs["workoutActivityType"] in GYM_TYPES:
            start = read_instant(attrs["startDate"])
            day = start.astimezone(zone).date()
            if day in days:
                gym.add(day)
                if gym_starts is not None:
                    gym_starts[day] = min(start, gym_starts.get(day, start))
        elif tag == "Record" and kind in {ENERGY, STAND}:
            collect_watch_record(attrs, days, zone, watches, (first, last), samples)
    return samples, gym, summaries


def collect_watch_record(
    attrs: dict[str, str],
    days: dict[date, DayData],
    zone: ZoneInfo,
    watches: list[Watch],
    window: tuple[date, date],
    samples: Counter[Sample],
) -> None:
    """
    Сохранить только измерения выбранных источников в заданном окне.
    """

    source = source_key(attrs)
    if not source[1].startswith("Watch"):
        return
    candidates = [watch for watch in watches if watch.selector in source]
    if not candidates:
        return

    start = read_instant(attrs["startDate"])
    local = start.astimezone(zone)
    if attrs["type"] == STAND:
        if local.date() in days and any(
            watch.matches(source, local.date()) for watch in candidates
        ):
            days[local.date()].stand_hours.add(local.hour)
        return

    stop = read_instant(attrs["endDate"])
    if local.date() < window[1] and stop.astimezone(zone).date() >= window[0]:
        if not any(
            local.date() < watch.end and stop.astimezone(zone).date() >= watch.start
            for watch in candidates
        ):
            return
        kcal = to_kcal(attrs["value"], attrs["unit"])
        samples[Sample(start, stop, kcal, source)] += 1


def allocate(
    samples: Counter[Sample],
    days: dict[date, DayData],
    zone: ZoneInfo,
    watches: list[Watch],
) -> Counter[date]:
    """
    Разложить записи по часам и подсчитать удалённые дубли по датам.
    """

    duplicates: Counter[date] = Counter()
    for sample, repeats in samples.items():
        pieces = list(split_energy(sample, zone))
        if not isclose(fsum(piece[-1] for piece in pieces), sample.kcal, abs_tol=1e-9):
            msg = "При разбиении записи не сохранилась сумма килокалорий."
            raise ArithmeticError(msg)
        touched = set()
        for day, hour, left, right, kcal in pieces:
            selected = any(watch.matches(sample.source, day) for watch in watches)
            if day not in days or not selected:
                continue
            touched.add(day)
            days[day].bins[hour].append(kcal)
            if left < right:
                days[day].spans.append((left, right, sample.source))
        if repeats > 1:
            for day in touched:
                duplicates[day] += repeats - 1
    return duplicates


def count_overlaps(day: DayData) -> tuple[int, int]:
    """
    Посчитать пересечения сегментов, в том числе между разными источниками.
    """

    latest: dict[tuple[str, str], datetime] = {}
    overlaps = cross_source = 0
    for left, right, source in sorted(day.spans):
        active = {seen for seen, stop in latest.items() if stop > left}
        overlaps += bool(active)
        cross_source += bool(active - {source})
        latest[source] = max(right, latest.get(source, right))
    return overlaps, cross_source


def coverage_passes(hours: set[int], *, strict: bool = False) -> bool:
    """
    Проверить распределение наблюдений по трём дневным частям.
    """

    minimum, per_part = (16, 2) if strict else (10, 1)
    return len(hours) >= minimum and all(
        len(hours.intersection(range(start, start + 6))) >= per_part
        for start in (6, 12, 18)
    )


def exclusion_reason(
    data: DayData, values: list[float], observed: set[int], overlaps: int
) -> str:
    """
    Вернуть основную причину исключения или пустую строку.
    """

    if not data.bins:
        return "no_energy_records"
    if not any(values):
        return "zero_energy"
    if overlaps:
        return "overlapping_energy"
    if not coverage_passes(observed):
        return "insufficient_coverage"
    return ""


def write_csv(path: Path, fields: list[str], rows) -> None:
    """
    Записать локальный CSV с заголовком, включая пустую таблицу.
    """

    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(rows)


def prepare(args: argparse.Namespace, zone: ZoneInfo) -> None:
    """
    Сформировать почасовой CSV, отчёт о качестве и суточные сводки Apple.
    """

    days = {
        args.start + index * DAY: DayData()
        for index in range((args.end - args.start).days)
    }
    watches = parse_watches(args.watch, args.start, args.end)
    gym_starts: dict[date, datetime] = {}
    samples, gym, summaries = collect_samples(
        args.export,
        days,
        zone,
        watches,
        gym_starts=gym_starts,
    )
    if args.gym_dates:
        with args.gym_dates.open(encoding="utf-8-sig", newline="") as stream:
            dates = csv.DictReader(stream)
            gym.update(date.fromisoformat(row["date"]) for row in dates)

    duplicates = allocate(samples, days, zone, watches)
    use_stand = any(data.stand_hours for data in days.values())
    method = "apple_stand_hour" if use_stand else "energy_record_hours"
    profiles, quality, sessions = [], [], []
    for day, data in days.items():
        values = [fsum(data.bins.get(hour, ())) for hour in range(24)]
        observed = data.stand_hours if use_stand else set(data.bins)
        overlaps, cross_source = count_overlaps(data)
        reason = exclusion_reason(data, values, observed, overlaps)
        quality.append(
            [
                day,
                int(not reason),
                reason,
                len(data.bins),
                len(observed),
                method,
                int(not reason and coverage_passes(observed, strict=True)),
                duplicates[day],
                overlaps,
                cross_source,
            ],
        )
        if not reason:
            profiles.append([day, int(day in gym), *values])
            if day in gym_starts:
                sessions.append([day, gym_starts[day].astimezone(zone).hour])

    write_csv(
        args.output / "daily_activity.csv",
        ["date", "is_gym", *(f"h{hour:02}" for hour in range(24))],
        profiles,
    )
    write_csv(
        args.output / "quality.csv",
        [
            "date",
            "included",
            "reason",
            "energy_hours",
            "coverage_hours",
            "coverage_method",
            "strict_eligible",
            "duplicate_records",
            "overlap_segments",
            "cross_source_overlap_segments",
        ],
        quality,
    )
    write_csv(
        args.output / "activity_summary.csv",
        ["date", "apple_active_kcal"],
        sorted(summaries.items()),
    )
    write_csv(
        args.output / "strength_sessions.csv",
        ["date", "start_hour"],
        sessions,
    )


def parse_watches(specs: list[str], start: date, end: date) -> list[Watch]:
    """
    Разобрать селекторы семейства или имени часов и необязательные даты.
    """

    watches = []
    for spec in specs:
        selector, marker, interval = spec.partition("@")
        if not marker:
            watches.append(Watch(selector, start, end))
            continue
        lower, upper = interval.split(":", maxsplit=1)
        watch = Watch(selector, date.fromisoformat(lower), date.fromisoformat(upper))
        if watch.start >= watch.end:
            msg = "В интервале источника начало должно предшествовать концу."
            raise ValueError(msg)
        watches.append(watch)
    return watches


def main() -> None:
    """
    Запустить инвентаризацию или подготовку из локального экспорта.
    """

    parser = argparse.ArgumentParser(description="Подготовка данных Apple Watch.")
    parser.add_argument("export", type=Path, help="Путь к XML или ZIP.")
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument(
        "--end",
        required=True,
        type=date.fromisoformat,
        help="Без этой даты.",
    )
    parser.add_argument("--timezone", default="Europe/Moscow")
    parser.add_argument(
        "--watch",
        action="append",
        metavar="ИСТОЧНИК[@НАЧАЛО:КОНЕЦ]",
        help="Семейство устройства из inventory.csv или точное имя источника.",
    )
    parser.add_argument("--gym-dates", type=Path, help="CSV с подтверждёнными датами.")
    parser.add_argument("--output", type=Path, default=Path("local/data"))
    parser.add_argument("--inspect", action="store_true")
    args = parser.parse_args()
    if args.start >= args.end:
        parser.error("--start должен предшествовать --end.")
    if not args.inspect and not args.watch:
        parser.error("Укажите --watch после проверки источников через --inspect.")

    zone = ZoneInfo(args.timezone)
    args.output.mkdir(parents=True, exist_ok=True)
    if args.inspect:
        counts = inspect_export(args.export, args.start, args.end, zone)
        write_csv(
            args.output / "inventory.csv",
            ["tag", "type", "source_name", "hardware_family", "unit", "count"],
            ((*key, count) for key, count in sorted(counts.items())),
        )
    else:
        prepare(args, zone)


if __name__ == "__main__":
    main()
