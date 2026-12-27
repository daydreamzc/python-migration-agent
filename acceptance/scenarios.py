"""Deterministic public-behavior checks. This file also runs inside the check container."""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    id: str
    label: str
    run: object
    args: tuple = ()
    expected_change: str = ""


def annotation(date, direction):
    import sys

    import matplotlib.pyplot as plt
    import pandas as pd

    sys.path.insert(0, "/repo/src")
    import mplfinance as mpf

    dates = pd.to_datetime(["2024-08-05", "2024-08-07", "2024-08-12"])
    frame = pd.DataFrame(
        {"Open": 2.0, "High": 4.0, "Low": 1.0, "Close": 3.0}, index=dates
    )
    line = [(date, 2.0), ("2024-08-07", 3.0)]
    try:
        _, axes = mpf.plot(frame, alines=line, returnfig=True)
        assert not direction, "out-of-range annotation was accepted"
        from matplotlib.collections import LineCollection

        assert any(
            len(points) == 2 and list(points[:, 1]) == [2.0, 3.0]
            for collection in axes[0].collections
            if isinstance(collection, LineCollection)
            for points in collection.get_segments()
        ), "annotation points missing"
    except ValueError as err:
        assert direction, str(err)
        assert all(
            text in str(err) for text in (direction, date, "2024-08-05", "2024-08-12")
        ), str(err)
    finally:
        plt.close("all")


def gain_to_pain(alias, canonical):
    import pandas as pd
    from quantstats.stats import gain_to_pain_ratio

    dates = pd.to_datetime(
        [
            "2018-02-04",
            "2018-05-18",
            "2018-08-21",
            "2018-12-13",
            "2019-04-02",
            "2019-10-09",
            "2020-06-04",
            "2021-07-17",
        ]
    )
    returns = pd.Series(
        [0.14, -0.04, -0.05, 0.13, -0.24, 0.11, 0.19, -0.31], index=dates
    )
    sums = returns.resample(canonical).sum()
    expected = sums.sum() / abs(sums[sums < 0].sum())
    actual = gain_to_pain_ratio(returns, resolution=alias)
    assert math.isclose(actual, expected, rel_tol=1e-10), (
        f"{alias}: {actual} != {expected}"
    )


def psar(values, expected, calendar, floating):
    import numpy as np
    import pandas as pd
    from ta.trend import PSARIndicator

    index = pd.date_range("2023-02-07", periods=len(values)) if calendar else None
    close = pd.Series(values, index=index, dtype="float64" if floating else "int64")
    high, low = close + 1, close - 1
    originals = [series.copy() for series in (high, low, close)]
    result = PSARIndicator(high, low, close).psar()
    assert result.index.equals(close.index), (
        f"index changed from {len(close)} to {len(result)} rows"
    )
    assert result.name == "psar", f"unexpected name: {result.name}"
    np.testing.assert_allclose(result, expected, rtol=1e-10)
    for series, original in zip((high, low, close), originals, strict=True):
        pd.testing.assert_series_equal(series, original)


def concat_index(kind):
    import numpy as np
    import pandas as pd
    import xarray as xr

    samples = {
        "text": ["a", "c"],
        "missing": ["anchor", None],
        "integer": [11, 4],
        "date": pd.date_range("2024-01-18", periods=2, tz="UTC").tz_localize(None),
    }
    index = pd.Index(samples[kind], name="label")
    out = xr.concat([xr.DataArray(3), xr.DataArray(7)], dim=index)
    assert out.values.tolist() == [3, 7], "concatenated data changed"
    assert out.label.to_index().equals(index), "coordinate labels changed"
    if isinstance(index.dtype, pd.StringDtype):
        assert isinstance(out.label.dtype, np.dtypes.StringDType), str(out.label.dtype)
        assert pd.isna(out.label.dtype.na_object), "missing-value sentinel changed"
    else:
        assert out.label.dtype == index.dtype, str(out.label.dtype)


def lineplot(x, y, expected_x, expected_y, expected_labels=()):
    import matplotlib.pyplot as plt
    import pandas as pd
    import seaborn as sns

    frame = pd.DataFrame({"x": x, "y": y})
    original = frame.copy(deep=True)
    fig, ax = plt.subplots()
    try:
        sns.lineplot(data=frame, x="x", y="y", ax=ax, errorbar=None)
        assert list(ax.lines[0].get_xdata()) == list(expected_x), (
            "plotted x values changed"
        )
        assert list(ax.lines[0].get_ydata()) == list(expected_y), (
            "plotted y values changed"
        )
        if expected_labels:
            assert [tick.get_text() for tick in ax.get_xticklabels()] == list(
                expected_labels
            )
        pd.testing.assert_frame_equal(frame, original)
    finally:
        plt.close(fig)


RISE = ((10, 11, 12, 13, 14), (10.0, 11.0, 9.0, 9.16, 9.4504))
# At bar 3, the projected value is 12.94. Bar 1's high is 19, so the
# two-bars-back clamp executes after the downtrend begins.
HIGH_CLAMP = ((12, 18, 11, 9, 8), (12.0, 18.0, 13.0, 19.0, 18.56))
TEXT_DTYPE = (
    "pandas 2 默认字符串索引用 object；pandas 3 映射为 NumPy StringDType 并保留缺失标记"
)
INF = float("inf")
NAN = float("nan")

CHECKS = {
    "mplfinance": (
        Check(
            "before_range",
            "早于首日的 ValueError 和日期范围",
            annotation,
            ("2024-08-01", "less than"),
        ),
        Check(
            "after_range",
            "晚于末日的 ValueError 和日期范围",
            annotation,
            ("2024-08-15", "greater than"),
        ),
        Check("in_range", "区间内的注释线保留坐标", annotation, ("2024-08-09", "")),
        Check("first_day", "首日可绘制", annotation, ("2024-08-05", "")),
        Check("last_day", "末日可绘制", annotation, ("2024-08-12", "")),
    ),
    "quantstats": (
        Check("daily", "日频 D", gain_to_pain, ("D", "D")),
        Check("month", "月底旧别名 M", gain_to_pain, ("M", "ME")),
        Check("quarter", "季末旧别名 Q", gain_to_pain, ("Q", "QE")),
        Check("year_a", "年末旧别名 A", gain_to_pain, ("A", "YE")),
        Check("year_y", "年末旧别名 Y", gain_to_pain, ("Y", "YE")),
        Check("multiple", "倍数周期 2Q", gain_to_pain, ("2Q", "2QE")),
        Check("anchored_quarter", "锚定季末 Q-MAR", gain_to_pain, ("Q-MAR", "QE-MAR")),
        Check("anchored_year", "锚定年末 Y-JUN", gain_to_pain, ("Y-JUN", "YE-JUN")),
        Check(
            "multiple_anchored",
            "倍数与锚定组合 2Q-JAN",
            gain_to_pain,
            ("2Q-JAN", "2QE-JAN"),
        ),
    ),
    "ta": (
        Check("rising_int", "上升走势、整型和普通索引", psar, (*RISE, False, False)),
        Check("rising_float", "上升走势、浮点和日期索引", psar, (*RISE, True, True)),
        Check(
            "clamp_int",
            "下降趋势前两期高点限制、整型日期索引",
            psar,
            (*HIGH_CLAMP, True, False),
        ),
        Check(
            "clamp_float",
            "下降趋势前两期高点限制、浮点日期索引",
            psar,
            (*HIGH_CLAMP, True, True),
        ),
    ),
    "xarray": (
        Check(
            "string_index", "字符串坐标、标签和值", concat_index, ("text",), TEXT_DTYPE
        ),
        Check(
            "missing_label",
            "字符串索引缺失标记与标签",
            concat_index,
            ("missing",),
            TEXT_DTYPE,
        ),
        Check("integer_index", "整数坐标类型、标签和值", concat_index, ("integer",)),
        Check("date_index", "日期坐标类型、标签和值", concat_index, ("date",)),
    ),
    "seaborn": (
        Check(
            "finite",
            "普通数值折线与输入保留",
            lineplot,
            ((1, 2, 3), (3.0, 2.0, 6.0), (1, 2, 3), (3.0, 2.0, 6.0)),
        ),
        Check(
            "positive_infinity",
            "剔除正无穷，保留输入值",
            lineplot,
            ((1, 2, 3), (3.0, INF, 6.0), (1, 3), (3.0, 6.0)),
        ),
        Check(
            "negative_infinity",
            "剔除负无穷，保留输入值",
            lineplot,
            ((1, 2, 3), (3.0, -INF, 6.0), (1, 3), (3.0, 6.0)),
        ),
        Check(
            "missing",
            "剔除缺失点，保留输入值",
            lineplot,
            ((1, 2, 3), (3.0, NAN, 6.0), (1, 3), (3.0, 6.0)),
        ),
        Check(
            "category",
            "文本横轴的标签与数值",
            lineplot,
            (
                ("Feb", "May", "Jun"),
                (3.0, 2.0, 6.0),
                (0, 1, 2),
                (3.0, 2.0, 6.0),
                ("Feb", "May", "Jun"),
            ),
        ),
    ),
}
