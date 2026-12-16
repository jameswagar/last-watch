import unittest
import test_zeitgeist
import clean_links as links

class CleanLinks(unittest.TestCase):
    def test_render_bare_links_preserves_paragraphs_and_functional_queries(self):
        page = '<p style="white-space:pre-wrap">A\n\nyoutu.be/abcdefghijk?si=share&amp;t=30). &lt;b&gt;</p>'
        self.assertEqual(links.decorate(page), '<p style="white-space:pre-wrap">A\n\n<a href="https://youtu.be/abcdefghijk?t=30" target="_blank" rel="noopener noreferrer">youtu.be/abcdefghijk?t=30</a>). &lt;b&gt;</p>')

    def test_linkedin_duplicate_preview_title_is_removed_without_touching_post_text(self):
        body = '<p style="white-space:pre-wrap">Go team!\nGo team!\nhttps://lnkd.in/example\nResearch &amp; market news\nResearch &amp; market news\npublisher.example</p>'
        linkedin = '<article data-update="a" data-network="linkedin">' + body + '</article>'
        other = '<article data-update="b" data-network="bluesky">' + body + '</article>'
        page = links.decorate(linkedin + other)
        first, second = page.split('</article>', 1)
        self.assertEqual(first.count('Research &amp; market news'), 1)
        self.assertEqual(second.count('Research &amp; market news'), 2)
        self.assertIn('Go team!\nGo team!', first)
        self.assertIn('href="https://lnkd.in/example"', first)
        self.assertIn('href="https://publisher.example"', first)
        self.assertEqual(links.decorate(page), page)

    def test_mixed_body_linkifies_only_text_outside_existing_anchors(self):
        page = '<p style="white-space:pre-wrap"><a href="https://example.org/post">example.org/post</a> · https://lnkd.in/ev2iP4j7\n&lt;b&gt;</p>'
        result = links.decorate(page)
        self.assertIn('href="https://lnkd.in/ev2iP4j7"', result)
        self.assertEqual(result.count('<a '), 2)
        self.assertTrue(result.endswith('\n&lt;b&gt;</p>'))
        self.assertEqual(links.decorate(result), result)

    def test_existing_signed_media_and_action_links_stay_intact(self):
        page = '<a href="https://media.licdn.com/dms/image/a?e=2&amp;t=sig">Photo</a><a href="beeper://focus">Beeper</a>'
        self.assertEqual(links.decorate(page), page)
        self.assertEqual(links.clean('https://www.youtube.com/watch?v=foo&si=bar&utm_source=x#p'), 'https://www.youtube.com/watch?v=foo#p')
        self.assertEqual(links.clean('https://example.org/path?x=a%20b&fbclid=abc&x=c#tag'), 'https://example.org/path?x=a%20b&x=c#tag')

    def test_bluesky_facets_use_utf8_byte_offsets(self):
        text = '🔥 youtu.be/abcdefghijk?...'
        facet = {'index': {'byteStart': 5, 'byteEnd': len(text.encode())}, 'features': [{'$type': 'app.bsky.richtext.facet#link', 'uri': 'https://youtu.be/abcdefghijk?si=x&t=40'}]}
        self.assertEqual(links.expand_facets(text,[facet]), '🔥 https://youtu.be/abcdefghijk?t=40')
