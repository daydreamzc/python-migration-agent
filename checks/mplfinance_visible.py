import sys
sys.path.insert(0, "/repo/src")
import pandas as pd
import mplfinance as mpf

idx = pd.date_range("2024-02-02", periods=3)
frame = pd.DataFrame({"Open":1.,"High":3.,"Low":0.,"Close":2.}, index=idx)
try:
    mpf.plot(frame, alines=[("2024-02-02", 1.), ("2024-02-12", 2.)], returnfig=True)
except ValueError as err:
    assert "greater than" in str(err) and "2024-02-04" in str(err), str(err)
else:
    raise AssertionError("Expected an informative range error")
