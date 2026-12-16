import unittest

import test_zeitgeist  # exposes scripts on import path
import fb_context


class FacebookContext(unittest.TestCase):
    def test_who_a_post_was_with_where_and_how_they_felt(self):
        cases = {
            'Ada Example is with Bob Smith and 3 others.': 'With Bob Smith and 3 others',
            'Ada Example was with Bob Smith.': 'With Bob Smith',
            'Ada Example is at Green Lake Park.': 'At Green Lake Park',
            'Ada Example is feeling blessed.': 'Feeling blessed',
            'Ada Example is celebrating with Bob Smith.': 'Celebrating with Bob Smith',
            'Abdol Reza Fathi posted to Sanaz Askarzadeh': 'Posted to Sanaz Askarzadeh',
        }
        for author, note in cases.items():
            self.assertEqual(fb_context.parse(author), {'kind': None, 'shared': None, 'companies': [], 'people': [], 'photos': [], 'videos': 0, 'note': note}, author)

    def test_plain_author_and_unrelated_text_have_no_context(self):
        for author in ('Ada Example', 'Ada Example Accounts with a verified badge', '', None, 'The Karen Carpenter Appreciation Society · Join'):
            self.assertIsNone(fb_context.parse(author), author)

    def test_names_that_contain_keywords_are_not_misread(self):
        self.assertIsNone(fb_context.parse('Ada With Example'))
        self.assertIsNone(fb_context.parse('Quinn Atwater'))


if __name__ == '__main__':
    unittest.main()
