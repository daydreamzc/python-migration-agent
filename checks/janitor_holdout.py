import pandas as pd
from janitor import convert_unix_date

for raw, expected in (
    ([-2, 1_699_999_999, None], ["1969-12-31 23:59:58", "2023-11-14 22:13:19", None]),
    (
        [1_699_999_999_915, 1_699_999_999_000, None],
        ["2023-11-14 22:13:19.915", "2023-11-14 22:13:19", None],
    ),
    (
        [-2_208_988_800_000, -2_208_988_799_125, None],
        ["1900-01-01", "1900-01-01 00:00:00.875", None],
    ),
):
    frame = pd.DataFrame({"epoch": raw, "unchanged": [8, 9, 4]}, index=[3, 7, 1])
    result = convert_unix_date(frame, "epoch")
    assert result is frame
    assert result.index.tolist() == [3, 7, 1] and result["unchanged"].tolist() == [
        8,
        9,
        4,
    ]
    assert result["epoch"].iloc[:2].tolist() == [
        pd.Timestamp(value) for value in expected[:2]
    ]
    assert pd.isna(result["epoch"].iloc[-1])
