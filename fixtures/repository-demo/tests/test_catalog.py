from catalog import release_label


def test_release_label():
    assert release_label("2.3.4") == "2.3.4"
    assert release_label("10.0.0") == "10.0.0"
