import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app import trials_benchmark as b
from app.simulation import race_simulator

class ResumeTests(unittest.TestCase):
    def test_rng_json_roundtrip(self):
        rng = random.Random(42)
        rng.random()
        saved = json.loads(json.dumps(rng.getstate()))
        other = random.Random()
        other.setstate(b._tuple_tree(saved))
        self.assertEqual(rng.getrandbits(63), other.getrandbits(63))

    def test_partial_checkpoint_survives_interrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'checkpoint.json'
            def interrupt(*args, partial=None, save_partial=None):
                save_partial({'roster':[{'rank_score':123}], 'slots':[{}], 'rng':random.Random(1).getstate()})
                raise KeyboardInterrupt
            with patch.object(b.ts, '_current_term_state'), patch.object(race_simulator, 'run_races'), patch.object(b, 'train_team', side_effect=interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    b.run(5, 1, 2, 1, 42, checkpoint=path, fingerprint='a'*64)
            self.assertEqual(len(json.loads(path.read_text())['partial_teams']['entry:0']['roster']),1)
            def resume(*args, partial=None, save_partial=None):
                self.assertEqual(partial['roster'][0]['rank_score'],123)
                raise KeyboardInterrupt
            with patch.object(b.ts, '_current_term_state'), patch.object(race_simulator, 'run_races'), patch.object(b, 'train_team', side_effect=resume):
                with self.assertRaises(KeyboardInterrupt):
                    b.run(5, 1, 2, 1, 42, checkpoint=path, fingerprint='a'*64)
