import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns

frame = pd.DataFrame({"t": [1, 2, 3, 4, 5], "v": [4., np.inf, 6., -np.inf, np.nan]})
fig, ax = plt.subplots()
sns.lineplot(data=frame, x="t", y="v", ax=ax, errorbar=None)
assert list(ax.lines[0].get_xdata()) == [1, 3]
assert list(ax.lines[0].get_ydata()) == [4., 6.]
assert np.isposinf(frame.v.iloc[1])
