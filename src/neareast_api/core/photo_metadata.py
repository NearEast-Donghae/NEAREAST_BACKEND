import io
import math
import re
from datetime import date, datetime

from PIL import Image


def parseCapture(value, offset=None):
    """A partial source date never becomes an invented midnight or first day."""
    text = str(value or "").strip()
    result = {
        "capturedAt": None,
        "capturedDate": None,
        "capturedTime": None,
        "capturedTimezone": None,
        "capturedAtPrecision": "unknown",
    }
    compact = re.fullmatch(r"(\d{4})(\d{2})?(\d{2})?", text)
    if compact:
        year, month, day = compact.groups()
        if month in (None, "00"):
            if day not in (None, "00"):
                return result
            text = year
        elif day in (None, "00"):
            text = f"{year}-{month}"
        else:
            text = f"{year}-{month}-{day}"
    if re.match(r"^\d{4}:\d{2}:\d{2} ", text):
        text = text[:10].replace(":", "-") + text[10:]
    try:
        if re.fullmatch(r"\d{4}", text):
            date(int(text), 1, 1)
            result.update(capturedDate=text, capturedAtPrecision="year")
        elif re.fullmatch(r"\d{4}-\d{2}", text):
            date.fromisoformat(text + "-01")
            result.update(capturedDate=text, capturedAtPrecision="month")
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            date.fromisoformat(text)
            result.update(capturedDate=text, capturedAtPrecision="day")
        elif re.fullmatch(
            r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?", text
        ):
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if stamp.tzinfo is None and offset and re.fullmatch(r"[+-]\d{2}:\d{2}", offset):
                stamp = datetime.fromisoformat(text + offset)
            precision = "second" if re.search(r"[T ]\d{2}:\d{2}:\d{2}", text) else "minute"
            result.update(
                capturedDate=stamp.date().isoformat(),
                capturedTime=stamp.time().isoformat(),
                capturedAtPrecision=precision,
            )
            if stamp.tzinfo is not None:
                result.update(capturedAt=stamp, capturedTimezone=stamp.strftime("%z"))
    except ValueError:
        return {
            "capturedAt": None,
            "capturedDate": None,
            "capturedTime": None,
            "capturedTimezone": None,
            "capturedAtPrecision": "unknown",
        }
    return result


def readImageMetadata(imageBytes):
    with Image.open(io.BytesIO(imageBytes)) as picture:
        exif = picture.getexif()
        details = exif.get_ifd(34665)
        original = str(details.get(36867) or exif.get(36867) or "").strip()
        offset = str(details.get(36881) or exif.get(36881) or "").strip()
        capture = parseCapture(original, offset)
        result = {
            **capture,
            "capturedAtText": original or None,
            "captureEvidence": {"method": "exif", "original": original, "offset": offset or None}
            if original
            else {},
        }
        gps = exif.get_ifd(34853)
        try:
            coordinates = []
            for key, refKey, positive, negative in [(2, 1, "N", "S"), (4, 3, "E", "W")]:
                ref = gps[refKey]
                ref = ref.decode("ascii") if isinstance(ref, bytes) else ref
                if ref not in (positive, negative):
                    raise ValueError("Invalid GPS reference")
                degrees, minutes, seconds = [float(part) for part in gps[key]]
                if degrees < 0 or not 0 <= minutes < 60 or not 0 <= seconds < 60:
                    raise ValueError("Invalid GPS angle")
                value = (degrees + minutes / 60 + seconds / 3600) * (1 if ref == positive else -1)
                coordinates.append(value)
            latitude, longitude = coordinates
            if (
                all(math.isfinite(v) for v in coordinates)
                and -90 <= latitude <= 90
                and -180 <= longitude <= 180
                and coordinates != [0, 0]
            ):
                result.update(
                    cameraLatitude=latitude,
                    cameraLongitude=longitude,
                    locationStatus="approximate",
                    locationMethod="exif",
                )
        except (KeyError, ValueError, TypeError, ZeroDivisionError, UnicodeError):
            pass
        return result
