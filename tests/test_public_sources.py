import unittest
from unittest.mock import patch
import test_zeitgeist
import public_sources as p

FIX_CHANNEL, FIX_HANDLE = 'UC' + 'c' * 22, '@fixturechannel'   # a synthetic channel and its handle


class PublicSources(unittest.TestCase):
    def test_ignores_boosts_and_nonpublic_mastodon_posts(self):
        row = dict(created_at='2026-12-13T00:00:00Z', url='https://mastodon.social/@ada/123', content='<p>First<br>line</p><p>Second</p>', visibility='public')
        self.assertEqual(p.masto_rows('ada@mastodon.social', [row, {**row,'visibility':'private'}, {**row,'reblog':row}])[0][2], 'First\nline\n\nSecond')
        self.assertEqual(len(p.masto_rows('ada@mastodon.social', [row, {**row,'visibility':'private'}, {**row,'reblog':row}])), 1)

    def test_video_requires_matching_channel(self):
        text = '<meta property="og:title" content="One &amp; two"><meta itemprop="datePublished" content="2026-12-14T01:00:00+00:00"><script>"channelId":"' + FIX_CHANNEL + '"</script>'
        self.assertEqual(p.video('BGZPtfBEdTo', text, FIX_CHANNEL)[2], 'One & two')
        with self.assertRaises(ValueError):
            p.video('BGZPtfBEdTo', text.replace(FIX_CHANNEL, 'other'), FIX_CHANNEL)


class MastodonEach(unittest.TestCase):
    def test_an_unapproved_account_is_reported_and_the_approved_ones_still_read(self):
        def read(url):
            if '/lookup' in url:
                return '{"id":"7","username":"ada"}'
            return '[{"created_at":"2026-12-13T00:00:00Z","url":"https://mastodon.social/@ada/1","content":"<p>Hi</p>","visibility":"public"}]'
        with patch.object(p, 'read', read):
            rows, failures = p.mastodon_each(['ada@mastodon.social', 'jane@hachyderm.io'])
        self.assertEqual([r[0] for r in rows], ['ada@mastodon.social'])
        self.assertEqual(list(failures), ['jane@hachyderm.io'])

    def test_an_unreadable_approved_account_does_not_hide_the_others(self):
        def read(url):
            if 'bad' in url:
                raise OSError('down')
            if '/lookup' in url:
                return '{"id":"7","username":"ada"}'
            return '[{"created_at":"2026-12-13T00:00:00Z","url":"https://mastodon.social/@ada/1","content":"Hi","visibility":"public"}]'
        with patch.object(p, 'read', read):
            rows, failures = p.mastodon_each(['ada@mastodon.social', 'bad@mastodon.social'])
        self.assertEqual(len(rows), 1)
        self.assertEqual(list(failures), ['bad@mastodon.social'])

    def test_readable_accounts_are_only_those_on_approved_instances(self):
        self.assertTrue(p.mastodon_readable('ada@mastodon.social'))
        self.assertFalse(p.mastodon_readable('jane@hachyderm.io'))
        self.assertFalse(p.mastodon_readable('nohost'))




class YouTubeChannels(unittest.TestCase):
    PAGE = '<link rel="canonical" href="https://www.youtube.com/channel/{c}">"videoId":"AAAAAAAAAAA","videoId":"BBBBBBBBBBB"'
    VIDEO = '<meta property="og:title" content="Title {v}"><meta itemprop="datePublished" content="2026-12-14T01:00:00+00:00"><script>"channelId":"{c}"</script>'
    JANE = 'UC' + 'j' * 22

    def serve(self, pages):
        seen = []
        def read(url):
            seen.append(url)
            return pages[url]
        return seen, read

    def pages(self):
        pages = {}
        for handle, channel in ((FIX_HANDLE, FIX_CHANNEL), ('@janedoe', self.JANE)):
            pages[f'https://www.youtube.com/{handle}/videos'] = self.PAGE.format(c=channel)
        for v in ('AAAAAAAAAAA', 'BBBBBBBBBBB'):
            pages[p.YT_WATCH + v] = self.VIDEO.format(v=v, c=FIX_CHANNEL)
        return pages

    def test_each_channel_is_read_and_attributed_to_its_own_handle(self):
        pages = self.pages()
        jane = {p.YT_WATCH + v: self.VIDEO.format(v=v, c=self.JANE) for v in ('AAAAAAAAAAA', 'BBBBBBBBBBB')}
        seen, read = self.serve(pages)
        with patch.object(p, 'read', read):
            self.assertEqual({r[0] for r in p.youtube([FIX_HANDLE])}, {'fixturechannel'})
            seen.clear()
            pages.update(jane)
            rows = p.youtube(['@janedoe'])
        self.assertEqual({r[0] for r in rows}, {'janedoe'})
        self.assertEqual(sorted(r[3] for r in rows), [p.YT_WATCH + 'AAAAAAAAAAA', p.YT_WATCH + 'BBBBBBBBBBB'])
        self.assertIn('https://www.youtube.com/@janedoe/videos', seen)

    def test_a_channel_id_is_read_from_its_channel_page(self):
        pages = {f'https://www.youtube.com/channel/{self.JANE}/videos': self.PAGE.format(c=self.JANE),
                 **{p.YT_WATCH + v: self.VIDEO.format(v=v, c=self.JANE) for v in ('AAAAAAAAAAA', 'BBBBBBBBBBB')}}
        with patch.object(p, 'read', self.serve(pages)[1]):
            self.assertEqual({r[0] for r in p.youtube([self.JANE])}, {self.JANE})

    def test_a_video_from_another_channel_is_refused(self):
        pages = self.pages()
        pages[p.YT_WATCH + 'AAAAAAAAAAA'] = self.VIDEO.format(v='AAAAAAAAAAA', c='UC' + 'z' * 22)
        pages[p.YT_WATCH + 'BBBBBBBBBBB'] = self.VIDEO.format(v='BBBBBBBBBBB', c=self.JANE)
        with patch.object(p, 'read', self.serve(pages)[1]), self.assertRaises(ValueError):
            p.youtube(['@janedoe'])

    def test_a_handle_that_is_not_a_plain_account_is_refused(self):
        with self.assertRaises(ValueError):
            p.youtube(['@../evil'])

    def test_each_channel_is_read_independently(self):
        pages = self.pages()   # @janedoe's videos are missing, so only that channel fails
        with patch.object(p, 'read', self.serve(pages)[1]):
            rows, failures = p.youtube_each([FIX_HANDLE, '@janedoe'])
            self.assertEqual({r[0] for r in rows}, {'fixturechannel'})
            self.assertEqual(list(failures), ['@janedoe'])
            with self.assertRaises(ValueError):
                p.youtube([FIX_HANDLE, '@janedoe'])
