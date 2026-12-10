import queue
import threading
import unittest

from app.api.chat import _cancellable_emit, _close_after, _StreamCancelled
from app.services.agent_service import run_agent


class StreamCancelTests(unittest.TestCase):
    def test_emit_stops_the_agent_once_cancelled(self):
        outbox: queue.Queue = queue.Queue()
        cancelled = threading.Event()
        emit = _cancellable_emit(outbox, cancelled)

        emit("token", {"text": "a"})
        cancelled.set()
        with self.assertRaises(_StreamCancelled):
            emit("token", {"text": "b"})
        self.assertEqual(outbox.get_nowait(), ("token", {"text": "a"}))
        self.assertTrue(outbox.empty())

    def test_cancel_escapes_the_agent_loop(self):
        # run_agent only swallows AgentUnavailable, so a cancelled emit ends the run instead of
        # letting it keep calling Gemini.
        from unittest.mock import patch

        cancelled = threading.Event()
        cancelled.set()
        chunk = {"candidates": [{"content": {"role": "model", "parts": [{"text": "hi"}]}}]}
        with patch("app.services.agent_service._stream_gemini", return_value=iter([chunk])):
            with self.assertRaises(_StreamCancelled):
                run_agent("q", tools=object(), history=[], memory_note=None, emit=_cancellable_emit(queue.Queue(), cancelled))

    def test_close_after_waits_for_the_agent_then_closes(self):
        from unittest.mock import MagicMock

        release = threading.Event()
        agent = threading.Thread(target=release.wait, daemon=True)
        agent.start()
        session = MagicMock()
        closer = threading.Thread(target=_close_after, args=(agent, session), daemon=True)
        closer.start()
        closer.join(timeout=0.2)
        session.close.assert_not_called()  # still waiting on the agent, off the caller's thread
        release.set()
        closer.join(timeout=5)
        session.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
