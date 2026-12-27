import pandas as pd
import numpy as np
from quantstats.stats import gain_to_pain_ratio

returns = pd.Series([.10,-.05,.02], index=pd.to_datetime(["2022-01-31","2022-02-28","2022-03-31"]))
np.testing.assert_allclose(gain_to_pain_ratio(returns, resolution="M"), 1.4)
