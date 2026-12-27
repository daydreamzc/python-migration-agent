import numpy as np
import pandas as pd
import xarray as xr

item = xr.DataArray([0, 1], coords={"x": ["x1", "x2"]})
out = xr.concat([item, item], dim=pd.Index(["y1", "y2"], name="y"))
assert out.values.tolist() == [[0, 1], [0, 1]]
assert out.y.values.tolist() == ["y1", "y2"]
if pd.__version__.startswith("3."):
    assert isinstance(out.y.dtype, np.dtypes.StringDType), repr(out.y.dtype)
else:
    assert out.y.dtype == object
