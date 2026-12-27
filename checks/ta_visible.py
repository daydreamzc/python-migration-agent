import pandas as pd
from ta.volume import VolumePriceTrendIndicator

idx = pd.date_range("2020-01-01", periods=4)
price = pd.Series([10., None, 12., 6.], index=idx)
actual = VolumePriceTrendIndicator(price, pd.Series(100., index=idx)).volume_price_trend()
expected = pd.Series([float("nan"), 0., 20., -30.], index=idx, name="vpt")
pd.testing.assert_series_equal(actual, expected)
