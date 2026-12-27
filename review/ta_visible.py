import pandas as pd
from ta.trend import PSARIndicator

price = pd.Series([10,11,12,13,14,15])
def calc(s):
    return PSARIndicator(high=s+1,low=s-1,close=s).psar()
expected = calc(price.astype(float))
pd.testing.assert_series_equal(calc(price),expected,check_dtype=False)
