import numpy as np
import pandas as pd
import xarray as xr

for index in [pd.Index(["p", None], name="k"), pd.Index([13, 17], name="k"),
              pd.date_range("2024-01-01", periods=2, name="k")]:
    arr = xr.concat([xr.DataArray(1), xr.DataArray(2)], dim=index)
    assert arr.k.to_index().equals(index)
    if isinstance(index.dtype, pd.StringDtype):
        assert isinstance(arr.k.dtype, np.dtypes.StringDType) and pd.isna(arr.k.dtype.na_object)
    else:
        assert arr.k.dtype == index.dtype
