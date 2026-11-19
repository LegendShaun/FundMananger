from decimal import Decimal
import unittest

from simulation import correction_amounts


class CorrectionAmountTests(unittest.TestCase):
    def test_all_pairs_with_the_original_discounted_rate(self):
        expected = tuple(map(Decimal, ("100.15", "2", "50", "0.15")))
        for index in range(3):
            amounts = list(expected[:3])
            amounts[index] = ""
            with self.subTest(missing=index):
                self.assertEqual(correction_amounts(*amounts, rate="1.5", discount="1"), expected)

    def test_all_pairs_with_actual_fee(self):
        expected = tuple(map(Decimal, ("101", "2", "50", "1")))
        for index in range(3):
            amounts = list(expected[:3])
            amounts[index] = ""
            with self.subTest(missing=index):
                result = correction_amounts(*amounts, rate="1.5", discount="1", fixed_fee="1")
                self.assertEqual(result, expected)

    def test_rejects_fee_that_consumes_the_investment(self):
        with self.assertRaises(ValueError):
            correction_amounts("1", "2", "", rate="0", discount="10", fixed_fee="1")
