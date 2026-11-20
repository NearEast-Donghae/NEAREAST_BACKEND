import io

import pytest
from PIL import Image

from neareast_api.core.photo_metadata import parseCapture, readImageMetadata


@pytest.mark.parametrize(
    "original,expected,precision",
    [
        ("202200", "2022", "year"),
        ("201405", "2014-05", "month"),
        ("20240229", "2024-02-29", "day"),
        ("2024-02-29", "2024-02-29", "day"),
    ],
)
def testPartialSourceDatesNeverInventTime(original, expected, precision):
    parsed = parseCapture(original)
    assert parsed["capturedDate"] == expected
    assert parsed["capturedAtPrecision"] == precision
    assert parsed["capturedAt"] is None and parsed["capturedTime"] is None


def testExifLocalTimeDoesNotInventTimezone():
    parsed = parseCapture("2022:07:16 17:08:24")
    assert parsed["capturedDate"] == "2022-07-16"
    assert parsed["capturedTime"] == "17:08:24"
    assert parsed["capturedAt"] is None and parsed["capturedTimezone"] is None
    aware = parseCapture("2022:07:16 17:08:24", "+09:00")
    assert aware["capturedAt"].isoformat() == "2022-07-16T17:08:24+09:00"


@pytest.mark.parametrize("original", ["202213", "20230229", "20240015", "circa 1900", ""])
def testInvalidCaptureIsNotFabricated(original):
    assert parseCapture(original)["capturedAtPrecision"] == "unknown"


def testUploadOriginalExifIsReadBeforeReencoding():
    image = Image.new("RGB", (32, 32))
    exif = Image.Exif()
    exif[36867] = "2025:06:17 09:31:02"
    exif[36881] = "+09:00"
    stream = io.BytesIO()
    image.save(stream, "JPEG", exif=exif)
    parsed = readImageMetadata(stream.getvalue())
    assert parsed["capturedTime"] == "09:31:02"
    assert parsed["captureEvidence"]["method"] == "exif"
    assert parsed["capturedAt"].isoformat() == "2025-06-17T09:31:02+09:00"
