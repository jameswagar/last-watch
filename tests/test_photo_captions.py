import unittest

import test_zeitgeist
import photo_captions


class Captions(unittest.TestCase):
    def test_caption_survives_signed_url_rotation_and_stays_text_only(self):
        card = '<a href="https://media.licdn.com/dms/image/v2/A/feedshare-shrink_160/a?e=2&amp;t=fresh" target="_blank">View photo</a>'
        key = 'media.licdn.com/dms/image/v2/A/feedshare-shrink_160/a'
        annotated = photo_captions.annotate(card, {key: 'A & <B>'})
        self.assertRegex(annotated, r'<span class="photo-description" id="photo-[0-9a-f]+"><br><strong>Image description:</strong> A &amp; &lt;B&gt;</span>')
        self.assertEqual(photo_captions.annotate(annotated, {key: 'A & <B>'}), annotated)

    def test_unknown_and_non_attachment_links_are_unchanged(self):
        card = '<a href="https://example.com/media/image.jpg">View</a><a href="https://pbs.twimg.com/media/unknown">View</a>'
        self.assertEqual(photo_captions.annotate(card, {}), card)
