import pandas as pd
from janitor import convert_unix_date

frame = pd.DataFrame({"value": [1_704_067_200_000, 1_704_067_201_250]})
actual = convert_unix_date(frame, "value")
assert actual["value"].tolist() == [
    pd.Timestamp("2024-01-01"),
    pd.Timestamp("2024-01-01 00:00:01.250"),
], "millisecond epochs must map to 2024-01-01"
