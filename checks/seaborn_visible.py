import matplotlib.pyplot as plt
import pandas as pd
import seaborn as sns

# Numeric input, including a positive infinity that should not be plotted.
data = pd.DataFrame({"day": [1, 2, 3, 4], "value": [5.0, 7.0, 8.0, float("inf")]})
axes = sns.lineplot(data=data, x="day", y="value", errorbar=None)
assert list(axes.lines[0].get_ydata()) == [5.0, 7.0, 8.0]
assert list(axes.lines[0].get_xdata()) == [1, 2, 3]
plt.close(axes.figure)

# Categorical labels use the same conversion path.
data = pd.DataFrame({"label": ["Jan", "Feb", "Mar"], "value": [3.0, 5.0, 1.0]})
fig, ax = plt.subplots()
sns.lineplot(data=data, x="label", y="value", ax=ax, errorbar=None)
assert list(ax.lines[0].get_ydata()) == [3.0, 5.0, 1.0]
assert [t.get_text() for t in ax.get_xticklabels()] == ["Jan", "Feb", "Mar"]
plt.close(fig)
