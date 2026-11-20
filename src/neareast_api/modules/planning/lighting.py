from datetime import timedelta
from zoneinfo import ZoneInfo

from astral import Observer, SunDirection
from astral.sun import azimuth, sun, time_at_elevation

KST = ZoneInfo("Asia/Seoul")


def localSolarTime(observer, travelDate, elevation, direction):
    moment = time_at_elevation(observer, elevation, travelDate, direction, KST)
    # Astral's elevation helper can return the next local date east of UTC.
    if moment.date() != travelDate:
        correctedDate = travelDate - (moment.date() - travelDate)
        moment = time_at_elevation(observer, elevation, correctedDate, direction, KST)
    if moment.date() != travelDate:
        raise ValueError("Solar event does not match the requested local date")
    return moment


def lightWindows(latitude, longitude, travelDate):
    observer = Observer(latitude=latitude, longitude=longitude)
    moments = sun(observer, date=travelDate, tzinfo=KST)
    morning = tuple(
        localSolarTime(observer, travelDate, elevation, SunDirection.RISING)
        for elevation in (-4, 6)
    )
    evening = tuple(
        localSolarTime(observer, travelDate, elevation, SunDirection.SETTING)
        for elevation in (6, -4)
    )
    blue = tuple(
        localSolarTime(observer, travelDate, elevation, SunDirection.SETTING)
        for elevation in (-4, -6)
    )
    intervals = {
        "sunrise": (
            moments["sunrise"] - timedelta(minutes=30),
            moments["sunrise"] + timedelta(minutes=30),
        ),
        "morning_golden": morning,
        "daylight": (moments["sunrise"], moments["sunset"]),
        "evening_golden": evening,
        "blue_hour": blue,
        "night": (moments["dusk"], moments["dusk"] + timedelta(hours=3)),
    }
    return {
        "date": travelDate.isoformat(),
        "timezone": "Asia/Seoul",
        "sunrise": moments["sunrise"].isoformat(),
        "sunset": moments["sunset"].isoformat(),
        "sunriseAzimuth": round(azimuth(observer, moments["sunrise"]), 1),
        "sunsetAzimuth": round(azimuth(observer, moments["sunset"]), 1),
        "windows": {
            name: {"startsAt": start.isoformat(), "endsAt": end.isoformat()}
            for name, (start, end) in intervals.items()
        },
        "basis": "astral_solar_calculation",
        "sourceUrl": "https://astral.readthedocs.io/en/latest/",
        "weatherChecked": False,
        "shootingDirectionChecked": False,
        "notice": "천문 계산에 따른 빛 시간대입니다. 구름·지형 가림·촬영 방향·개방 시간은 확인되지 않았습니다.",
    }
