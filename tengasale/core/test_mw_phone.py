"""Malawi numbers: +265990870616 or 0990870616, never +265 0990870616."""
from django.test import SimpleTestCase

from core.templatetags.ts_filters import mw_phone, mw_tel, mw_wa


class MalawiPhoneTests(SimpleTestCase):
    def test_every_stored_form_shows_and_dials_the_same_number(self):
        for stored in ("990870616", "0990870616", "265990870616", "+265990870616", "+265 990 870 616"):
            self.assertEqual(mw_phone(stored), "+265990870616", stored)
            self.assertEqual(mw_tel(stored), "+265990870616", stored)
            self.assertEqual(mw_wa(stored), "265990870616", stored)

    def test_unrecognised_or_empty_is_not_dressed_up(self):
        self.assertEqual(mw_phone(""), "Not captured")
        self.assertEqual(mw_phone("12345"), "12345")
        self.assertEqual(mw_tel("12345"), "")
