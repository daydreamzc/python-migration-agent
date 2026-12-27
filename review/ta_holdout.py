import pandas as pd
import numpy as np
from ta.trend import PSARIndicator

for values in [[10,9,8,7,6,5,4,3], [12,18,11,9,8,12,7,6,5,9,7]]:
    s=pd.Series(values,index=pd.date_range("2024-05-01", periods=len(values)))
    initial=s.copy()
    def calc(x):
        return PSARIndicator(x+1,x-1,x).psar()
    expected=calc(s.reset_index(drop=True).astype(float))
    for sample in (s,s.astype(float)):
        output=calc(sample)
        assert output.index.equals(s.index)
        np.testing.assert_allclose(output, expected)
    pd.testing.assert_series_equal(s,initial)
