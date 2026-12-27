import pandas as pd
import numpy as np
from quantstats.stats import distribution

r = pd.Series([.1,.2,-.1], index=pd.to_datetime(["2024-01-31","2024-02-01","2024-02-29"]))
out = distribution(r, compounded=True, prepare_returns=False)
np.testing.assert_allclose(out["Monthly"]["values"], [.1,.08])
np.testing.assert_allclose(out["Quarterly"]["values"], [.188])
np.testing.assert_allclose(out["Yearly"]["values"], [.188])
