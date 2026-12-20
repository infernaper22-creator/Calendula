"""Guard against the return of unbounded, potentially sensitive debug dumps."""
import inspect
import unittest

from app import dispatch
from app.scenarios.venus import Venus, impl
from app.handlers import load, note_archive

class AuditLoggingTests(unittest.TestCase):
    def test_request_log_contains_no_payload_or_raw_dump(self):
        src = inspect.getsource(dispatch._handle_decoded)
        self.assertIn('log.info("REQUEST %s", endpoint)', src)
        self.assertNotIn("debug_responses", src)
        self.assertNotIn("req_full", src)
        self.assertNotIn("payload=%s", src)

    def test_retired_verbose_traces_are_absent(self):
        for fn in (impl.roll_offers, impl.add_fragment, Venus.award_training_gains):
            src = inspect.getsource(fn)
            self.assertNotIn("print(", src)
            self.assertNotIn("venus DEBUG", src)
        self.assertNotIn("TRAINER NOTES HTTP RESPONSE", inspect.getsource(load))
        self.assertNotIn("NOTES INDEX RESPONSE", inspect.getsource(note_archive))
        self.assertNotIn("TRAINER NOTE RESPONSE", inspect.getsource(note_archive))
