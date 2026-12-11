"""Tests for backdated entries, corrections, services and voice intents."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import intent, llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.babydaybook.actions import resolve_when
from custom_components.babydaybook.api import TYPE_BREASTFEEDING, TYPE_SLEEP
from custom_components.babydaybook.const import DOMAIN

from .fake_cloud import USER_UID, FakeCloud
from .test_integration import SLEEP, _setup

MINUTE = 60_000


def _now() -> int:
    return int(time.time() * 1000)


def _about(actual: int, expected: int) -> bool:
    return abs(actual - expected) < 5_000


async def _service(hass: HomeAssistant, name: str, **data: object) -> None:
    await hass.services.async_call(DOMAIN, name, data, blocking=True)


def _of_type(cloud: FakeCloud, action_type: str) -> list[dict]:
    return [a for a in cloud.actions("baby1") if a["type"] == action_type and not a.get("deleted")]


async def test_diaper_logged_in_the_past(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    await _service(hass, "log_diaper", kind="mixed", minutes_ago=25)
    (diaper,) = cloud.actions("baby1")
    assert (diaper["pee"], diaper["poo"]) == (1, 1)
    assert _about(diaper["startMillis"], _now() - 25 * MINUTE)


async def test_woke_up_ten_minutes_ago(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    await _service(hass, "fell_asleep", minutes_ago=90)
    assert hass.states.get(SLEEP).state == "on"
    await _service(hass, "woke_up", minutes_ago=10)
    assert hass.states.get(SLEEP).state == "off"
    (sleep,) = _of_type(cloud, TYPE_SLEEP)
    assert _about(sleep["startMillis"], _now() - 90 * MINUTE)
    assert _about(sleep["endMillis"], _now() - 10 * MINUTE)
    assert sleep["duration"] == sleep["endMillis"] - sleep["startMillis"]
    assert sleep["inProgress"] == 0


async def test_times_correct_existing_sleep(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    await _service(hass, "fell_asleep")
    await _service(hass, "fell_asleep", minutes_ago=40)  # running: moves the start
    (sleep,) = _of_type(cloud, TYPE_SLEEP)
    assert _about(sleep["startMillis"], _now() - 40 * MINUTE) and sleep["inProgress"] == 1

    await _service(hass, "woke_up")
    await _service(hass, "woke_up", minutes_ago=15)  # already ended: moves the end
    (sleep,) = _of_type(cloud, TYPE_SLEEP)
    assert _about(sleep["endMillis"], _now() - 15 * MINUTE)
    assert sleep["duration"] == sleep["endMillis"] - sleep["startMillis"]

    await _service(hass, "woke_up")  # no time, nothing running: nothing happens
    assert len(_of_type(cloud, TYPE_SLEEP)) == 1


async def test_impossible_times_are_refused(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    await _service(hass, "fell_asleep", minutes_ago=20)
    with pytest.raises(ServiceValidationError):  # woke before falling asleep
        await _service(hass, "woke_up", minutes_ago=30)
    with pytest.raises(ServiceValidationError):  # both ways of giving a time
        await _service(hass, "woke_up", minutes_ago=5, time="10:00")
    assert hass.states.get(SLEEP).state == "on"

    await _service(hass, "woke_up", minutes_ago=10)
    # An old finished sleep must not be stretched by a late "woke up".
    path = next(p for p in cloud.documents if "/dailyActions/" in p)
    old = cloud.get(path)
    cloud.put(path, {**old, "startMillis": old["startMillis"] - 600 * MINUTE,
                     "endMillis": old["endMillis"] - 600 * MINUTE}, stamp=True)
    with pytest.raises(ServiceValidationError):
        await _service(hass, "woke_up", minutes_ago=1)


async def test_breastfeeding_services(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    await _service(hass, "start_breastfeeding", side="left", minutes_ago=20)
    await _service(hass, "start_breastfeeding", side="right", minutes_ago=8)
    await _service(hass, "stop_breastfeeding", minutes_ago=2)
    (feed,) = _of_type(cloud, TYPE_BREASTFEEDING)
    assert _about(feed["leftDuration"], 12 * MINUTE)
    assert _about(feed["rightDuration"], 6 * MINUTE)
    assert feed["leftDuration"] + feed["rightDuration"] == feed["duration"]

    await _service(hass, "stop_breastfeeding", minutes_ago=1)  # correct the end
    (feed,) = _of_type(cloud, TYPE_BREASTFEEDING)
    assert _about(feed["rightDuration"], 7 * MINUTE)
    assert feed["leftDuration"] + feed["rightDuration"] == feed["duration"]


async def test_delete_last(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    await _service(hass, "log_diaper", kind="wet", minutes_ago=30)
    await _service(hass, "log_diaper", kind="dirty")
    await _service(hass, "delete_last", activity="diaper")
    remaining = [a for a in cloud.actions("baby1") if not a.get("deleted")]
    assert [(a["pee"], a["poo"]) for a in remaining] == [(1, 0)]
    assert hass.states.get("sensor.robin_last_diaper_change").attributes["wet"] is True


async def test_baby_is_matched_by_name(hass: HomeAssistant, cloud: FakeCloud) -> None:
    cloud.put(f"userData/{USER_UID}/createdBabies/baby2", {"babyUid": "baby2"})
    cloud.put("babyData/babyUid_baby2", {"uid": "baby2", "name": "Mila \U0001f33a"})
    await _setup(hass)
    with pytest.raises(ServiceValidationError, match="which baby"):
        await _service(hass, "log_diaper", kind="wet")
    with pytest.raises(ServiceValidationError, match="No baby called"):
        await _service(hass, "log_diaper", kind="wet", baby="Zoe")
    await _service(hass, "log_diaper", kind="wet", baby="mila")  # emoji and case ignored
    assert len(cloud.actions("baby2")) == 1 and not cloud.actions("baby1")


async def test_voice_intent(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    await _service(hass, "fell_asleep", minutes_ago=60)
    response = await intent.async_handle(
        hass, "test", "BabyDaybookWokeUp",
        {"baby": {"value": "Robin"}, "minutes_ago": {"value": 10}},
    )
    assert response.speech["plain"]["speech"].startswith("Stopped for Robin at ")
    (sleep,) = _of_type(cloud, TYPE_SLEEP)
    assert _about(sleep["endMillis"], _now() - 10 * MINUTE)

    with pytest.raises(intent.IntentHandleError):
        await intent.async_handle(
            hass, "test", "BabyDaybookLogDiaper",
            {"kind": {"value": "wet"}, "baby": {"value": "Nobody"}},
        )


async def test_intents_are_offered_to_ai_agents(hass: HomeAssistant, cloud: FakeCloud) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    await _setup(hass)
    api = await llm.async_get_api(
        hass, llm.LLM_API_ASSIST,
        llm.LLMContext(platform="test", context=None, language="en",
                       assistant="conversation", device_id=None),
    )
    tools = {tool.name: tool for tool in api.tools}
    for name in ("BabyDaybookLogDiaper", "BabyDaybookFellAsleep", "BabyDaybookWokeUp",
                 "BabyDaybookStartBreastfeeding", "BabyDaybookStopBreastfeeding",
                 "BabyDaybookDeleteLast"):
        assert name in tools
    assert "minutes_ago" in tools["BabyDaybookWokeUp"].description


def test_clock_times_mean_the_most_recent_occurrence(hass: HomeAssistant) -> None:
    now = dt_util.now()
    earlier = (now - timedelta(hours=2)).strftime("%H:%M")
    later = (now + timedelta(hours=2)).strftime("%H:%M")
    assert timedelta(hours=1, minutes=58) < dt_util.utcnow() - resolve_when(None, earlier) < timedelta(hours=2, minutes=2)
    assert timedelta(hours=21, minutes=58) < dt_util.utcnow() - resolve_when(None, later) < timedelta(hours=22, minutes=2)
    assert resolve_when(None, None) is None and resolve_when(0, None) is None


async def test_bottle(hass: HomeAssistant, cloud: FakeCloud) -> None:
    cloud.put(
        "babyData/babyUid_baby1/dailyActions/oldbottle",
        {"uid": "oldbottle", "babyUid": "baby1", "type": "bottle",
         "startMillis": _now() - 300 * MINUTE, "volume": 90.0, "groupUid": "formula"},
        stamp=True,
    )
    await _setup(hass)
    await _service(hass, "log_bottle", amount=120, minutes_ago=5)
    new = next(a for a in cloud.actions("baby1") if a["uid"] != "oldbottle")
    assert new["type"] == "bottle" and new["volume"] == 120.0
    assert isinstance(new["volume"], float)  # the app stores volumes as decimals
    assert new["groupUid"] == "formula"  # same feed type as the previous bottle
    assert _about(new["startMillis"], _now() - 5 * MINUTE)
    state = hass.states.get("sensor.robin_last_bottle")
    assert state.attributes["amount_ml"] == 120.0
    with pytest.raises(Exception):  # noqa: B017 - schema rejects absurd amounts
        await _service(hass, "log_bottle", amount=5000)


async def test_correct_diaper_and_note(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await _service(hass, "correct_diaper", kind="wet")  # nothing logged yet
    await _service(hass, "log_diaper", kind="wet")
    with pytest.raises(ServiceValidationError):
        await _service(hass, "correct_diaper")  # nothing to change
    await _service(hass, "correct_diaper", kind="mixed", minutes_ago=20)
    await _service(hass, "add_note", activity="diaper", note=" rash looks better ")
    (diaper,) = cloud.actions("baby1")
    assert (diaper["pee"], diaper["poo"]) == (1, 1)
    assert _about(diaper["startMillis"], _now() - 20 * MINUTE)
    assert diaper["notes"] == "rash looks better"
    attributes = hass.states.get("sensor.robin_last_diaper_change").attributes
    assert attributes["dirty"] is True and attributes["note"] == "rash looks better"


async def test_last_woke_up_sensor(hass: HomeAssistant, cloud: FakeCloud) -> None:
    await _setup(hass)
    entity = "sensor.robin_last_woke_up"
    assert hass.states.get(entity).state == "unknown"
    await _service(hass, "fell_asleep", minutes_ago=60)
    assert hass.states.get(entity).state == "unknown"
    await _service(hass, "woke_up", minutes_ago=10)
    woke = dt_util.parse_datetime(hass.states.get(entity).state)
    assert timedelta(minutes=9) < dt_util.utcnow() - woke < timedelta(minutes=11)
    await _service(hass, "fell_asleep")  # asleep again: the last wake-up stays
    assert dt_util.parse_datetime(hass.states.get(entity).state) == woke
    assert hass.states.get(entity).attributes["asleep_now"] is True


async def _history(hass: HomeAssistant, **data: object) -> dict:
    return await hass.services.async_call(
        DOMAIN, "get_history", data, blocking=True, return_response=True
    )


async def test_history_returns_entries_oldest_first(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    await _setup(hass)
    await _service(hass, "fell_asleep", minutes_ago=300)
    await _service(hass, "woke_up", minutes_ago=240)
    await _service(hass, "log_diaper", kind="dirty", minutes_ago=200)
    await _service(hass, "log_bottle", amount=120, minutes_ago=100)
    await _service(hass, "fell_asleep", minutes_ago=30)

    result = await _history(hass, days=1)
    assert result["baby"] == "Robin"
    assert result["count"] == 4
    assert [e["activity"] for e in result["entries"]] == [
        "sleep",
        "diaper",
        "bottle",
        "sleep",
    ]
    nap, diaper, bottle, running = result["entries"]
    assert nap["duration_min"] == pytest.approx(60, abs=0.2)
    assert nap["end"] is not None and nap["in_progress"] is False
    assert diaper["kind"] == "dirty"
    assert bottle["amount_ml"] == 120
    assert running["in_progress"] is True and running["end"] is None


async def test_history_filters_by_activity_period_and_deleted(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    await _setup(hass)
    await _service(hass, "fell_asleep", minutes_ago=300)
    await _service(hass, "woke_up", minutes_ago=240)
    await _service(hass, "log_diaper", kind="wet", minutes_ago=200)
    await _service(hass, "log_diaper", kind="wet", minutes_ago=20)
    await _service(hass, "delete_last", activity="diaper")

    sleeps = await _history(hass, activity="sleep", days=1)
    assert [e["activity"] for e in sleeps["entries"]] == ["sleep"]

    diapers = await _history(hass, activity="diaper", days=1)
    assert diapers["count"] == 1

    recent = await _history(hass, start=dt_util.now() - timedelta(minutes=120))
    assert recent["count"] == 0

    with pytest.raises(ServiceValidationError):
        await _history(
            hass, start=dt_util.now(), end=dt_util.now() - timedelta(hours=1)
        )


async def test_history_includes_entries_logged_on_a_phone(
    hass: HomeAssistant, cloud: FakeCloud
) -> None:
    await _setup(hass)
    await _service(hass, "log_diaper", kind="wet", minutes_ago=50)
    cloud.put(
        "babyData/babyUid_baby1/dailyActions/phone1",
        {"uid": "phone1", "babyUid": "baby1", "type": "diaper_change",
         "startMillis": _now() - 90 * MINUTE, "pee": 1, "poo": 0},
        stamp=True,
    )
    result = await _history(hass, days=1)  # no poll in between
    starts = [e["start"] for e in result["entries"]]
    assert result["count"] == 2 and starts == sorted(starts)
