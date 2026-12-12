"""Caps that keep one account or a burst from tying up the API's threads (EGM review B1, B2, S1)."""

import gc
import threading
import unittest
from unittest import mock

from app.api import chat
from app.core.inflight import InFlightLimiter
from app.core.middleware import is_expensive
from app.workers import ingestion_worker


class CloseAfterTests(unittest.TestCase):
    def test_slot_is_released_only_after_the_agent_stops_and_the_session_closes(self):
        limiter = InFlightLimiter(per_key=1, total=8)
        slot = limiter.acquire("alice")
        release_agent = threading.Event()
        agent = threading.Thread(target=release_agent.wait, daemon=True)
        agent.start()
        session = mock.MagicMock()
        with mock.patch.object(chat, "ai_slots", limiter):
            closer = threading.Thread(target=chat._close_after, args=(agent, session, slot), daemon=True)
            closer.start()
            closer.join(timeout=0.3)
            # Past the old 30 s timeout's spirit: still waiting, session open, slot held.
            session.close.assert_not_called()
            with self.assertRaises(Exception):
                limiter.acquire("alice")
            release_agent.set()
            closer.join(timeout=5)
        session.close.assert_called_once()
        limiter.acquire("alice")

    def test_no_agent_thread_still_closes_and_releases(self):
        limiter = InFlightLimiter(per_key=1, total=8)
        slot = limiter.acquire("alice")
        session = mock.MagicMock()
        with mock.patch.object(chat, "ai_slots", limiter):
            chat._close_after(None, session, slot)
        session.close.assert_called_once()
        limiter.acquire("alice")

    def test_a_stream_that_never_starts_frees_its_slot_when_collected(self):
        import weakref

        limiter = InFlightLimiter(per_key=1, total=8)
        slot = limiter.acquire("alice")

        def generate():
            yield "never reached"

        stream = generate()
        weakref.finalize(stream, limiter.release, slot)
        del stream
        gc.collect()
        limiter.acquire("alice")


class InlineSyncCapTests(unittest.TestCase):
    def test_a_job_without_a_free_permit_stays_queued(self):
        permits = threading.BoundedSemaphore(1)
        permits.acquire()  # someone else is syncing
        with mock.patch.object(ingestion_worker, "_inline_permits", permits), \
                mock.patch.object(ingestion_worker, "_process_claimed_job") as run_one:
            self.assertFalse(ingestion_worker.process_job_by_id("job-1"))
        run_one.assert_not_called()

    def test_the_permit_holder_drains_waiting_jobs_then_lets_go(self):
        permits = threading.BoundedSemaphore(1)
        with mock.patch.object(ingestion_worker, "_inline_permits", permits), \
                mock.patch.object(ingestion_worker, "_process_claimed_job", return_value=True) as run_one, \
                mock.patch.object(ingestion_worker, "process_one_job", side_effect=[True, True, False]) as run_next, \
                mock.patch.object(ingestion_worker, "_due_job_waiting", return_value=False):
            self.assertTrue(ingestion_worker.process_job_by_id("job-1"))
        run_one.assert_called_once_with("job-1")
        self.assertEqual(run_next.call_count, 3)
        self.assertTrue(permits.acquire(blocking=False))  # released


class ExpensiveRouteTests(unittest.TestCase):
    def test_mcp_search_and_experts_use_the_tight_budget(self):
        self.assertTrue(is_expensive("/api/mcp/search", "GET"))
        self.assertTrue(is_expensive("/api/mcp/experts", "GET"))
        self.assertFalse(is_expensive("/api/mcp/promises", "GET"))
        self.assertTrue(is_expensive("/api/chat/stream", "POST"))


if __name__ == "__main__":
    unittest.main()
