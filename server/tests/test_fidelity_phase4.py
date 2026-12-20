import unittest
from unittest.mock import patch
from app.simulation import race_simulator as rs, race_exact_engine as exact
from app.handlers import team_stadium as ts
from app import trials_calibration as tc
import tempfile
from pathlib import Path
import json

class Phase4(unittest.TestCase):
    def test_seed_controls_gates(self):
        with patch.object(rs, '_course_data', return_value={'1': {}}), patch.object(exact, 'run_simulation', return_value={'frames': [], 'results': []}) as engine, patch.object(rs, '_final_stretch_overtakes', return_value=[]):
            for _ in range(2):
                rs.run_simulation([{}, {}, {}], 1, 1, 1, 1, seed=42, gate_count=18)
            self.assertEqual(engine.call_args_list[0].args[6], engine.call_args_list[1].args[6])
            rs.run_simulation([{}, {}, {}], 1, 1, 1, 1, seed=42, gate_count=18, gate_assignment=[17, 0, 5])
            self.assertEqual(engine.call_args.args[6], [17, 0, 5])
    def test_invalid_gates(self):
        with patch.object(rs, '_course_data', return_value={'1': {}}):
            for gates in ([0,0], [0,18], [0], [0,-1]):
                with self.assertRaises(ValueError):
                    rs.run_simulation([{}, {}], 1, 1, 1, 1, seed=42, gate_count=18, gate_assignment=gates)
    def test_historical_class(self):
        st={'term_id':20261221,'team_class':6,'weekly_history':{'20261214':{'team_class':5,'best_point':100}}}
        with patch.object(ts, '_term_id', return_value=20261221), patch.object(ts.state_store,'all_states_for_key',return_value={}), patch.object(ts,'_population_entries',return_value=[]) as pop:
            entries=ts._leaderboard(1,st,term=20261214)
            self.assertEqual(entries[0]['team_class'],5)
            pop.assert_called_once_with(20261214,5)
    def test_calibration_invalid_fingerprint(self):
        with tempfile.TemporaryDirectory() as d, patch.object(tc,'derive',return_value={}):
            doc=dict(schema=tc.SCHEMA,model=tc.MODEL,region='global',source='local_simulation',scenario_id=5,anchors={},samples={},measured_term=20261214,effective_term=20261221,fingerprint='z'*64)
            p=Path(d)/tc.ARTIFACT
            p.write_text(json.dumps(doc))
            self.assertIsNone(tc.load_artifact(d,'global'))
            doc['fingerprint']='a'*64
            p.write_text(json.dumps(doc))
            self.assertIsNotNone(tc.load_artifact(d,'global'))
