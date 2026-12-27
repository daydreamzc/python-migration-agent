import pandas as pd
import seaborn as sns
import matplotlib.pyplot as plt

data = pd.DataFrame({"label": ["Jan", "Feb", "Mar"], "value": [3., 5., 1.]})
fig, ax = plt.subplots()
sns.lineplot(data=data, x="label", y="value", ax=ax, errorbar=None)
assert list(ax.lines[0].get_ydata()) == [3., 5., 1.]
assert [t.get_text() for t in ax.get_xticklabels()] == ["Jan", "Feb", "Mar"]
