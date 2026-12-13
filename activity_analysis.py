from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd
from numpy.typing import NDArray

HOURS: Final = [f"h{hour:02}" for hour in range(24)]
PAIR_NAMES: Final = ["Зал – зал", "Зал – без силовой", "Без силовой – без силовой"]


def load_profiles(path: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Прочитать CSV и проверить почасовые профили.
    """

    return validate_profiles(pd.read_csv(path))


def validate_profiles(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Проверить поля и выделить пустые и нулевые профили.
    """

    frame = frame.copy()
    fields = ["date", "is_gym", *HOURS]
    if list(frame.columns) != fields:
        msg = "Ожидались колонки date,is_gym,h00,…,h23 в указанном порядке."
        raise ValueError(msg)
    frame["date"] = pd.to_datetime(frame["date"], format="%Y-%m-%d")
    if frame["date"].isna().any() or frame["date"].duplicated().any():
        msg = "Даты должны быть заполнены и уникальны."
        raise ValueError(msg)
    if not frame["is_gym"].isin([0, 1]).all():
        msg = "is_gym должен содержать только 0 или 1."
        raise ValueError(msg)

    frame[HOURS] = frame[HOURS].apply(pd.to_numeric)
    values = frame[HOURS].to_numpy(dtype=float)
    if (values < 0).any() or np.isinf(values).any():
        msg = "Почасовые значения должны быть конечными и неотрицательными."
        raise ValueError(msg)
    has_missing = frame[HOURS].isna().any(axis=1)
    is_zero = frame[HOURS].eq(0).all(axis=1)
    rejected = frame.loc[has_missing | is_zero, ["date"]].copy()
    rejected["reason"] = np.where(
        has_missing[rejected.index],
        "missing_hours",
        "zero_energy",
    )
    kept = frame.loc[~(has_missing | is_zero)].copy()
    kept["total_kcal"] = kept[HOURS].sum(axis=1)
    kept = kept.sort_values(["is_gym", "date"], ascending=[False, True])
    return kept.reset_index(drop=True), rejected


def cosine_matrix(values: NDArray[np.float64]) -> NDArray[np.float64]:
    """
    Нормировать ненулевые строки по L2 и взять их скалярные произведения.
    """

    norms = np.linalg.norm(values, axis=1, keepdims=True)
    if (norms == 0).any():
        msg = "Косинусное сходство для нулевого профиля не определено."
        raise ValueError(msg)
    z = values / norms
    return np.clip(z @ z.T, 0, 1)


def summarize_pairs(
    similarity: NDArray[np.float64],
    gym: NDArray[np.int64],
) -> tuple[pd.DataFrame, float]:
    """
    Посчитать медианы и квартили для трёх типов уникальных пар.
    """

    left, right = np.triu_indices(len(gym), k=1)
    labels = gym[left] + gym[right]
    pairs = similarity[left, right]
    rows = []
    for code, name in zip((2, 1, 0), PAIR_NAMES, strict=True):
        values = pairs[labels == code]
        q25, median, q75 = (
            np.quantile(values, [0.25, 0.50, 0.75]) if values.size else [np.nan] * 3
        )
        rows.append((name, values.size, q25, median, q75))

    table = pd.DataFrame(rows, columns=["Пара", "Число пар", "P25", "Медиана", "P75"])
    medians = table["Медиана"]
    return table, float(medians.iloc[0] - medians.iloc[1])


def compare_profiles(frame: pd.DataFrame) -> tuple[pd.DataFrame, float]:
    """
    Повторить сравнение на подвыборке дневных профилей.
    """

    return summarize_pairs(
        cosine_matrix(frame[HOURS].to_numpy(dtype=float)),
        frame["is_gym"].to_numpy(dtype=int),
    )


def compare_strength_timing(
    profiles: pd.DataFrame,
    sessions: pd.DataFrame,
) -> pd.DataFrame:
    """
    Сравнить пары силовых дней до и после сдвига к часу начала силовой.
    """

    gym = profiles.loc[profiles["is_gym"].eq(1)].merge(
        sessions[["date", "start_hour"]],
        on="date",
        validate="one_to_one",
    )
    if not gym["start_hour"].isin(range(24)).all():
        msg = "Час начала силовой должен быть целым числом от 0 до 23."
        raise ValueError(msg)

    values = gym[HOURS].to_numpy(dtype=float)
    start_hours = gym["start_hour"].to_numpy(dtype=int)
    relative_hours = (start_hours[:, None] + np.arange(-12, 12)) % 24
    aligned = np.take_along_axis(values, relative_hours, axis=1)
    left, right = np.triu_indices(len(gym), k=1)
    gap = np.abs(start_hours[left] - start_hours[right])
    return pd.DataFrame(
        {
            "gap_hours": np.minimum(gap, 24 - gap),
            "clock_similarity": cosine_matrix(values)[left, right],
            "aligned_similarity": cosine_matrix(aligned)[left, right],
        },
    )
