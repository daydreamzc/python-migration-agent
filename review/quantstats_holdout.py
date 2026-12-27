import pandas as pd
import numpy as np
from quantstats.stats import gain_to_pain_ratio

dates=pd.to_datetime(["2020-03-31","2020-06-30","2021-03-31","2021-04-30"])
r=pd.Series([.12,-.02,-.08,.03],index=dates)
for alias,ref in [("Q","QE"),("A","YE"),("M","ME"),("2Q","2QE"),("D","D")]:
    sums=r.resample(ref).sum()
    np.testing.assert_allclose(gain_to_pain_ratio(r,resolution=alias),sums.sum()/abs(sums[sums<0].sum()))
