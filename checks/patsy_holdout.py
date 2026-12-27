import numpy as np
import pandas as pd
from patsy import build_design_matrices, dmatrix

# Missing strings, new observations and explicit Categorical ordering.
frame = pd.DataFrame(
    {"g": ["West", None, "East", "West"], "x": [1.0, 2.0, 3.0, 4.0]}, index=[8, 6, 5, 4]
)
out = dmatrix("g + x", frame, return_type="dataframe")
assert out.index.tolist() == [8, 5, 4]
assert list(out.columns) == ["Intercept", "g[T.West]", "x"]
np.testing.assert_array_equal(out.to_numpy(), [[1, 1, 1], [1, 0, 3], [1, 1, 4]])
next_batch = pd.DataFrame({"g": ["East", "West", None], "x": [0.0, 9.0, 7.0]})
[rebuilt] = build_design_matrices([out.design_info], next_batch)
np.testing.assert_array_equal(rebuilt, [[1, 0, 0], [1, 1, 9]])
ordered = pd.DataFrame({"g": pd.Categorical(["z", "a"], categories=["z", "a"])})
assert dmatrix("g", ordered).design_info.column_names == ["Intercept", "g[T.a]"]
