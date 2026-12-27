from unittest.mock import Mock, patch

import pandas as pd
from pandas_datareader.oecd import OECDReader

payload = {
    "structure": {
        "dimensions": {
            "observation": [
                {
                    "name": "period",
                    "role": "time",
                    "values": [
                        {"name": "2019-01"},
                        {"name": "2020-01"},
                        {"name": "2021-01"},
                    ],
                }
            ],
            "series": [{"name": "measure", "values": [{"name": "activity"}]}],
        }
    },
    "dataSets": [
        {"series": {"0": {"observations": {"0": ["3"], "1": ["11"], "2": ["19"]}}}}
    ],
}
reader = OECDReader("local", start="2020-01-01", end="2020-12-31")
with patch.object(
    reader, "_get_response", return_value=Mock(json=Mock(return_value=payload))
):
    result = reader.read()
assert result.index.tolist() == [pd.Timestamp("2020-01-01")], (
    "requested date window was ignored"
)
assert result.index.name == "period" and result["activity"].tolist() == [11]
