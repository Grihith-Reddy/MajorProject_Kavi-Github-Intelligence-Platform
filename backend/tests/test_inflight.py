import time
import unittest
from unittest import mock

from fastapi import HTTPException

from app.core import inflight
from app.core.inflight import InFlightLimiter


class InFlightLimiterTests(unittest.TestCase):
    def test_one_account_cannot_hold_more_than_its_share(self):
        limiter = InFlightLimiter(per_key=2, total=8)
        limiter.acquire("alice")
        limiter.acquire("alice")
        with self.assertRaises(HTTPException) as caught:
            limiter.acquire("alice")
        self.assertEqual(caught.exception.status_code, 429)
        # Someone else is unaffected.
        limiter.acquire("bob")

    def test_server_wide_cap_applies_across_accounts(self):
        limiter = InFlightLimiter(per_key=2, total=3)
        for key in ("a", "b", "c"):
            limiter.acquire(key)
        with self.assertRaises(HTTPException) as caught:
            limiter.acquire("d")
        self.assertEqual(caught.exception.status_code, 429)

    def test_release_frees_the_slot_and_hold_releases_on_error(self):
        limiter = InFlightLimiter(per_key=1, total=8)
        slot = limiter.acquire("alice")
        limiter.release(slot)
        limiter.release(slot)  # a second release is harmless
        with self.assertRaises(RuntimeError):
            with limiter.hold("alice"):
                raise RuntimeError("agent failed")
        limiter.acquire("alice")

    def test_a_leaked_slot_expires(self):
        limiter = InFlightLimiter(per_key=1, total=8)
        limiter.acquire("alice")
        later = time.monotonic() + inflight.SLOT_TTL_SECONDS + 1
        with mock.patch.object(inflight.time, "monotonic", return_value=later):
            limiter.acquire("alice")


if __name__ == "__main__":
    unittest.main()
