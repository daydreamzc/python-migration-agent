from unittest.mock import Mock, patch

import pandas as pd
from pandas_datareader import DataReader
from pandas_datareader.oecd import OECDReader

payload = {
    "structure": {
        "dimensions": {
            "observation": [
                {
                    "name": "report month",
                    "role": "time",
                    "values": [
                        {"name": "2015-01"},
                        {"name": "2016-01"},
                        {"name": "2017-01"},
                        {"name": "2018-01"},
                    ],
                }
            ],
            "series": [
                {
                    "name": "series",
                    "values": [{"name": "a_numeric"}, {"name": "b_mixed"}],
                }
            ],
        }
    },
    "dataSets": [
        {
            "series": {
                "0": {
                    "observations": {
                        "0": ["5.5"],
                        "1": ["-2"],
                        "2": ["11.25"],
                        "3": ["6"],
                    }
                },
                "1": {
                    "observations": {"0": ["-"], "1": ["8"], "2": ["N/A"], "3": ["14"]}
                },
            }
        }
    ],
}
reader = OECDReader("local", start="2016-01-01", end="2017-01-01")
with patch.object(
    reader, "_get_response", return_value=Mock(json=Mock(return_value=payload))
):
    result = reader.read()
assert result.index.tolist() == [pd.Timestamp("2016-01-01"), pd.Timestamp("2017-01-01")]
assert result.index.name == "report month"
assert result["a_numeric"].tolist() == [-2.0, 11.25]
assert result["b_mixed"].tolist() == ["8", "N/A"]

with patch("pandas_datareader.data.EnigmaReader") as service:
    DataReader("local-fixture", "enigma", access_key="test-value")
    assert service.call_args.kwargs["api_key"] == "test-value"
