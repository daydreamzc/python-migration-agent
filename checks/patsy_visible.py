import numpy as np
import pandas as pd
from patsy import dmatrix

frame = pd.DataFrame({"group": ["beta", "alpha", "beta"], "x": [3.0, 0.0, 2.0]})
result = dmatrix("group + x", frame, return_type="dataframe")
assert list(result) == ["Intercept", "group[T.beta]", "x"]
np.testing.assert_array_equal(result.to_numpy(), [[1, 1, 3], [1, 0, 0], [1, 1, 2]])
