import pandas as pd
from ta.volume import VolumePriceTrendIndicator

idx = pd.Index(list("abcdef"))
prices = pd.Series([None, 20., 10., None, None, 15.], index=idx)
original = prices.copy()
volume = pd.Series([7., 5., 20., 3., 11., 4.], index=idx)
vpt = VolumePriceTrendIndicator(prices, volume, dropnans=True).volume_price_trend()
expected = pd.Series([-10., -10., -10., -8.], index=idx[2:], name="vpt")
pd.testing.assert_series_equal(vpt, expected)
pd.testing.assert_series_equal(prices, original)
