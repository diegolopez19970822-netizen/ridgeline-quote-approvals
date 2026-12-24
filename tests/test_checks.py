import unittest
from datetime import datetime

from ridgeline.checks import SPLIT_STOCK, check_lines
from ridgeline.config import Settings
from ridgeline.flags import (
    LOW_CONFIDENCE, NOT_IN_STOCK_API, OUT_OF_STOCK, PARTIAL_STOCK, STALE_STOCK, STOCK_UNAVAILABLE,
)
from ridgeline.rules import Rules
from ridgeline.stock_client import StockResult, StockStatus

RULES = Rules.load(Settings().rules_file)
READ_AT = "2026-10-12T08:00:00-05:00"


def found(**warehouses):
    return StockResult("P", StockStatus.FOUND, warehouses, datetime.fromisoformat(READ_AT))


def line(quantity=10, confidence=0.97, number=1):
    return {"line": number, "part_number": "P", "quantity": quantity, "extraction_confidence": confidence}


def codes(stock, *lines, now="2026-10-12T09:30:00-05:00"):
    flags, warnings = check_lines(list(lines) or [line()], {"P": stock}, datetime.fromisoformat(now), RULES)
    return [f.code for f in flags], [w.code for w in warnings]


class CheckLinesTest(unittest.TestCase):
    def test_enough_stock(self):
        self.assertEqual(codes(found(DAL=10, PHX=0)), ([], []))

    def test_confidence_limit(self):
        self.assertEqual(codes(found(DAL=10), line(confidence=0.85)), ([], []))
        self.assertEqual(codes(found(DAL=10), line(confidence=0.849)), ([LOW_CONFIDENCE], []))

    def test_out_of_stock(self):
        self.assertEqual(codes(found(DAL=0, PHX=0)), ([OUT_OF_STOCK], []))

    def test_partial_stock(self):
        self.assertEqual(codes(found(DAL=5, PHX=4)), ([PARTIAL_STOCK], []))

    def test_same_part_on_two_lines_shares_the_stock(self):
        lines = line(6, number=1), line(6, number=2)
        self.assertEqual(codes(found(DAL=11), *lines), ([PARTIAL_STOCK, PARTIAL_STOCK], []))
        self.assertEqual(codes(found(DAL=12), *lines), ([], []))

    def test_split_stock_is_only_a_warning(self):
        self.assertEqual(codes(found(DAL=5, PHX=5)), ([], [SPLIT_STOCK]))

    def test_not_found_and_unavailable_are_different(self):
        self.assertEqual(codes(StockResult("P", StockStatus.NOT_FOUND)), ([NOT_IN_STOCK_API], []))
        flags, _ = check_lines([line()], {"P": StockResult("P", StockStatus.UNAVAILABLE)},
                               datetime.fromisoformat(READ_AT), RULES)
        self.assertEqual([(f.code, f.message) for f in flags],
                         [(STOCK_UNAVAILABLE, "stock unavailable after retries")])

    def test_stock_is_stale_only_after_24_hours(self):
        self.assertEqual(codes(found(DAL=10), now="2026-10-13T08:00:00-05:00"), ([], []))
        self.assertEqual(codes(found(DAL=10), now="2026-10-13T08:00:01-05:00"), ([STALE_STOCK], []))


if __name__ == "__main__":
    unittest.main()
