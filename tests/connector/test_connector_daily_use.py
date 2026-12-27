"""What assistants need every day: the user's own clock, questions as search text, pages that fit in every language."""
from __future__ import annotations

from datetime import datetime

from meetmerge.connector.tools import _clean_date, _weight, local_time


def test_times_are_those_of_the_users_clock(env):
    row = env.ok("list_meetings", {"limit": 1})["meetings"][0]
    when = datetime.fromisoformat(row["started_at"])
    assert when.tzinfo is not None and when == datetime.fromisoformat("2026-12-04T12:00:00+00:00")
    day = when.date().isoformat()
    assert row["id"] in [m["id"] for m in env.ok("list_meetings", {"date_from": day, "date_to": day})["meetings"]]
    assert local_time("") == ""


def test_a_day_is_a_day_of_the_users_calendar():
    start, end = (datetime.fromisoformat(_clean_date("2026-12-25", n).replace("Z", "+00:00")).astimezone() for n in ("date_from", "date_to"))
    assert (start.hour, start.minute, end.hour, end.minute) == (0, 0, 23, 59) and start.date() == end.date()
    assert _clean_date("2026-12-25T10:00:00+05:00", "date_from") == "2026-12-25T05:00:00Z"


def test_a_whole_question_still_finds_the_meeting(env):
    for tool, key in (("search_meetings", "results"), ("search", "results")):
        hits = env.ok(tool, {"query": "what did the Acme people say about the report and zebras last week"})[key]
        assert hits and "Acme" in hits[0]["title"], tool
    assert env.ok("search_meetings", {"query": "zebras unicorns"})["results"] == []


def test_other_alphabets_take_more_room():
    assert _weight("hello") == 5 and _weight("سلام") == 12
