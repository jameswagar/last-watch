import sys, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import fb_time  # noqa: E402

PT = timezone(timedelta(hours=-8))
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=PT)  # Monday


def parse(text, now=NOW):
    d, p = fb_time.parse_age(text, now, PT)
    return (d.astimezone(PT).strftime('%Y-%m-%d %H:%M') if d else None), p


class Age(unittest.TestCase):
    def test_relative(self):
        self.assertEqual(parse('11 hours ago'), ('2026-12-14 01:00', 'relative'))
        self.assertEqual(parse('an hour ago'), ('2026-12-14 11:00', 'relative'))
        self.assertEqual(parse('2 days ago'), ('2026-12-12 12:00', 'relative'))
        self.assertEqual(parse('4d'), ('2026-12-10 12:00', 'relative'))
        self.assertEqual(parse('Just now'), ('2026-12-14 12:00', 'relative'))

    def test_absolute_dates_from_the_real_feed(self):
        self.assertEqual(parse('December 1 at 5:59 PM'), ('2026-12-01 17:59', 'minute'))
        self.assertEqual(parse('December 3 at 3:53 AM'), ('2026-12-03 03:53', 'minute'))
        self.assertEqual(parse('Monday, June 1, 2026 at 6:20 PM'), ('2026-06-01 18:20', 'minute'))
        self.assertEqual(parse('December 12, 2025'), ('2025-12-12 12:00', 'day'))
        self.assertEqual(parse('12:15 AM'.replace('12:15 AM', 'Dec 5 at 12:15 AM')), ('2026-12-05 00:15', 'minute'))

    def test_noon_midnight_and_narrow_nbsp(self):
        self.assertEqual(parse('December 3 at 12:05 PM'), ('2026-12-03 12:05', 'minute'))
        self.assertEqual(parse('December 3 at 12:05\u202fAM'), ('2026-12-03 00:05', 'minute'))

    def test_yesterday_and_weekday(self):
        self.assertEqual(parse('Yesterday at 5:01 PM'), ('2026-12-13 17:01', 'minute'.replace('minute', 'date')))
        self.assertEqual(parse('Saturday at 9:00 AM'), ('2026-12-12 09:00', 'minute'))
        self.assertEqual(parse('Monday'), ('2026-12-07 12:00', 'day'))

    def test_year_rollover_for_dates_without_a_year(self):
        jan = datetime(2027, 1, 3, 9, 0, tzinfo=PT)
        self.assertEqual(parse('December 30 at 8:00 PM', jan), ('2026-12-30 20:00', 'minute'))

    def test_linkedin_short_ages_include_months_and_years(self):
        self.assertEqual(parse('2w'), ('2026-11-30 12:00', 'relative'))
        self.assertEqual(parse('3mo'), ('2026-09-15 12:00', 'relative'))
        self.assertEqual(parse('1yr'), ('2025-12-14 12:00', 'relative'))
        self.assertEqual(parse('5m'), ('2026-12-14 11:55', 'relative'))

    def test_unknown_text_is_none_not_now(self):
        for text in ('', None, 'Sponsored', 'Edited', 'February 30', '0:00 / 0:00'):
            self.assertEqual(fb_time.parse_age(text, NOW, PT), (None, None))


if __name__ == '__main__':
    unittest.main()
