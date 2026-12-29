"""The wind-down's hours: past midnight, and the day an evening's approval counts for."""
import time
import unittest
from unittest import mock

from tests import fake  # noqa: F401  (sets the scratch environment)
import scan


def at(text):
    return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))


class WindDownTest(unittest.TestCase):
    def hours(self, start, end):
        for name, value in (("WIND_DOWN_AT", start), ("WIND_DOWN_UNTIL", end)):
            patch = mock.patch.object(scan, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def check(self, answers):
        for clock, answer in answers.items():
            with self.subTest(clock=clock):
                self.assertEqual(scan.wind_down(at(f"2026-12-29 {clock}")), answer)

    def test_it_lasts_until_the_next_morning(self):
        self.hours("16:00", "6:00")
        self.check({"15:59": "no", "16:00": "yes", "23:59": "yes", "00:00": "yes",
                    "05:59": "yes", "06:00": "no", "12:00": "no"})

    def test_without_an_end_it_stops_at_midnight(self):
        for end in ("", "00:00"):
            self.hours("16:00", end)
            self.check({"16:00": "yes", "23:59": "yes", "00:00": "no", "05:00": "no"})

    def test_it_can_end_the_same_day(self):
        self.hours("16:00", "20:00")
        self.check({"15:59": "no", "16:00": "yes", "19:59": "yes", "20:00": "no", "03:00": "no"})
        self.assertEqual(scan.wind_down_day(at("2026-12-29 03:00")), "2026-12-29")

    def test_off_without_a_start(self):
        self.hours("", "06:00")
        self.check({"17:00": None, "03:00": None})
        self.assertEqual(scan.wind_down_day(at("2026-12-29 03:00")), "2026-12-29")

    def test_an_evenings_approval_lasts_until_that_wind_down_ends(self):
        self.hours("16:00", "06:00")
        days = {"2026-12-29 17:44": "2026-12-29", "2026-12-30 00:00": "2026-12-29",
                "2026-12-30 05:59": "2026-12-29", "2026-12-30 06:00": "2026-12-30",
                "2027-01-01 02:00": "2026-12-31"}
        for when, day in days.items():
            with self.subTest(when=when):
                self.assertEqual(scan.wind_down_day(at(when)), day)


if __name__ == "__main__":
    unittest.main()
