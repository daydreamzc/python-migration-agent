import sys
sys.path.insert(0, "/repo/src")
import pandas as pd
import mplfinance as mpf
idx = pd.to_datetime(["2020-01-02","2020-01-06","2020-01-10"])
frame = pd.DataFrame({"Open":2.,"High":3.,"Low":0.,"Close":1.}, index=idx)
for d, reason in [("2019-12-30","less than"),("2020-02-01","greater than")]:
    try:
        mpf.plot(frame, alines=[(d, 2.), ("2020-01-06",1.)], returnfig=True)
    except ValueError as err:
        assert all(s in str(err) for s in [reason, d, "2020-01-02","2020-01-10"]), str(err)
    else:
        raise AssertionError("out-of-range accepted")
fig, axes = mpf.plot(frame, alines=[("2020-01-02",1.),("2020-01-08",2.)],returnfig=True)
assert len(axes)>0
