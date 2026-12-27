from packaging.version import LegacyVersion


def release_label(value):
    return str(LegacyVersion(value))
