import pandas as pd
import numpy as np
from quantstats.stats import distribution

r = pd.Series([.05,.1,-.2,.3],index=pd.to_datetime(["2023-12-31","2024-01-01","2024-03-31","2024-04-01"]))
out = distribution(r, compounded=False,prepare_returns=False)
for key,expected in {"Yearly":[.05,.2],"Quarterly":[.05,-.1,.3],"Monthly":[.05,.1,0.,-.2,.3]}.items():
    np.testing.assert_allclose(sorted(out[key]["values"]+out[key]["outliers"]), sorted(expected),atol=1e-12)
