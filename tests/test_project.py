import csv
from collections import Counter
from datetime import date
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from activity_analysis import (
    HOURS,
    compare_strength_timing,
    cosine_matrix,
    load_profiles,
    summarize_pairs,
)
from scripts.prepare_data import (
    DayData,
    Sample,
    Watch,
    allocate,
    collect_samples,
    count_overlaps,
    read_instant,
    split_energy,
)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (
            "2030-01-01T09:50:00+03:00",
            "2030-01-01T10:10:00+03:00",
            [(1, 9, 10), (1, 10, 10)],
        ),
        (
            "2030-01-01T23:50:00+03:00",
            "2030-01-02T00:10:00+03:00",
            [(1, 23, 10), (2, 0, 10)],
        ),
        (
            "2030-01-01T10:00:00+03:00",
            "2030-01-01T10:00:00+03:00",
            [(1, 10, 20)],
        ),
        (
            "2030-01-01T09:30:00+03:00",
            "2030-01-01T10:00:00+03:00",
            [(1, 9, 20)],
        ),
        (
            "2030-01-01T09:45:00+05:00",
            "2030-01-01T12:15:00+05:00",
            [(1, 7, 2), (1, 8, 8), (1, 9, 8), (1, 10, 2)],
        ),
    ],
)
def test_energy_boundaries(start: str, end: str, expected: list) -> None:
    """
    Разнести энергию по местным часам и сохранить общую сумму.
    """

    sample = Sample(
        read_instant(start),
        read_instant(end),
        20,
        ("Test Watch", "Watch0"),
    )
    pieces = list(split_energy(sample, ZoneInfo("Europe/Moscow")))
    assert [(day.day, hour, energy) for day, hour, _, _, energy in pieces] == expected
    assert sum(piece[-1] for piece in pieces) == pytest.approx(sample.kcal)


def test_repeated_local_hour() -> None:
    """
    Сложить повторяющийся локальный час при переходе на зимнее время.
    """

    sample = Sample(
        read_instant("2026-11-01T01:30:00-04:00"),
        read_instant("2026-11-01T02:30:00-05:00"),
        30,
        ("Test Watch", "Watch0"),
    )
    pieces = list(split_energy(sample, ZoneInfo("America/New_York")))
    assert [(hour, value) for _, hour, _, _, value in pieces] == [
        (1, 7.5),
        (1, 15),
        (2, 7.5),
    ]


def test_duplicate_overlap_and_local_gym_date(tmp_path: Path) -> None:
    """
    Различить дубли и перекрытия, применив дату тренировки в часовом поясе.
    """

    record = (
        '<Record type="HKQuantityTypeIdentifierActiveEnergyBurned" '
        'sourceName="Test Watch" device="hardware:Watch0,1" unit="kcal" value="20" '
        'startDate="2030-01-01 10:00:00 +0300" endDate="2030-01-01 10:20:00 +0300"/>'
    )
    other = record.replace("Watch0", "Watch1").replace("10:00:00", "10:10:00")
    phone = record.replace("Watch0", "iPhone0")
    workout = (
        "<Workout "
        'workoutActivityType="HKWorkoutActivityTypeTraditionalStrengthTraining" '
        'startDate="2029-12-31 23:30:00 +0000"/>'
    )
    earlier = workout.replace(
        "2029-12-31 23:30:00 +0000",
        "2030-01-01 00:20:00 +0300",
    )
    path = tmp_path / "export.zip"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "apple_health_export/export.xml",
            f"<HealthData>{record}{record}{other}{phone}{workout}{earlier}</HealthData>",
        )
    day = date(2030, 1, 1)
    days = {day: DayData()}
    zone = ZoneInfo("Europe/Moscow")
    end = date(2030, 1, 2)
    sources = [Watch("Watch0", day, end), Watch("Watch1", day, end)]
    starts = {}
    samples, gym, _ = collect_samples(path, days, zone, sources, gym_starts=starts)
    assert len(samples) == 2
    assert gym == {day}
    assert starts[day].astimezone(zone).hour == 0
    assert allocate(samples, days, zone, sources) == Counter({day: 1})
    assert days[day].bins[10] == [20, 20]
    assert count_overlaps(days[day]) == (1, 1)


def test_cosines() -> None:
    """
    Сравнить одинаковые, пропорциональные и непересекающиеся профили.
    """

    values = np.array([[1.0, 0], [1, 0], [3, 0], [0, 1]])
    similarity = cosine_matrix(values)
    np.testing.assert_array_equal(similarity[0], [1, 1, 1, 0])


def test_zero_vector_is_excluded(tmp_path: Path) -> None:
    """
    Убрать нулевой профиль на входе анализа.
    """

    path = tmp_path / "daily_activity.csv"
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["date", "is_gym", *HOURS])
        writer.writerow(["2030-01-01", 0, *([0] * 24)])
        writer.writerow(["2030-01-02", 1, *([1] * 24)])
    kept, excluded = load_profiles(path)
    assert kept["date"].tolist() == [pd.Timestamp("2030-01-02")]
    assert excluded["reason"].tolist() == ["zero_energy"]


def test_pairs_are_counted_once() -> None:
    """
    Посчитать по одной паре внутри каждой группы и четыре смешанные пары.
    """

    similarity = np.eye(4)
    similarity[0, 1] = similarity[1, 0] = 0.8
    table, delta = summarize_pairs(similarity, np.array([1, 1, 0, 0]))
    assert table["Число пар"].tolist() == [1, 4, 1]
    assert delta == pytest.approx(0.8)


def test_strength_alignment_across_midnight() -> None:
    """
    Совместить одинаковые профили с пиками у разных часов начала.
    """

    days = pd.date_range("2030-01-01", periods=2)
    values = np.zeros((2, 24))
    values[0, [23, 0]] = [10, 3]
    values[1, [1, 2]] = [10, 3]
    profiles = pd.DataFrame(values, columns=HOURS).assign(date=days, is_gym=1)
    sessions = pd.DataFrame({"date": days, "start_hour": [23, 1]})
    pairs = compare_strength_timing(profiles, sessions)

    assert pairs.at[0, "gap_hours"] == 2
    assert pairs.at[0, "clock_similarity"] == pytest.approx(0)
    assert pairs.at[0, "aligned_similarity"] == pytest.approx(1)
