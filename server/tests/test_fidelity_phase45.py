import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from app import region, custom_support
from app.simulation.race_engine import skill_table as table
from app.simulation import race_simulator as sim


class Fidelity45(unittest.TestCase):
    def setUp(self):
        table._context_table.cache_clear()
        self.addCleanup(table._context_table.cache_clear)

    def test_table_context_isolation_and_reuse(self):
        with patch.object(table, 'build_table', side_effect=lambda: {'context': table.table_context()}) as build:
            with region.use_region('global'):
                token = custom_support.CURRENT_PACK.set('a')
                try:
                    a = table.skills()
                    self.assertIs(a, table.skills())
                    custom_support.CURRENT_PACK.set('b')
                    b = table.skills()
                    self.assertIsNot(a, b)
                    custom_support.CURRENT_PACK.set('a')
                    self.assertIs(a, table.skills())
                    with region.use_region('jp'):
                        self.assertIsNot(a, table.skills())
                    self.assertIs(a, table.skills())
                finally:
                    custom_support.CURRENT_PACK.reset(token)
            self.assertEqual(build.call_count, 3)

    def test_private_export(self):
        with tempfile.TemporaryDirectory() as d, patch.object(table, 'skills', return_value={'1': {'rarity': 6}}):
            path = Path(d) / 'worker' / 'skills.json'
            self.assertEqual(table.ensure_file(path), path)
            self.assertEqual(json.loads(path.read_text()), {'1': {'rarity': 6}})

    def test_worker_restarts_only_when_context_changes(self):
        first, second = MagicMock(), MagicMock()
        first.poll.return_value = second.poll.return_value = None
        with patch.object(sim, '_rs_proc', None), patch.object(sim, '_rs_context', None), patch.object(sim, '_rs_directory', None), patch.object(table, 'table_context', return_value=('global','a')) as context, patch.object(table, 'skills', return_value={'a': 1}), patch.object(sim.subprocess, 'Popen', side_effect=[first, second]) as spawn:
            try:
                self.assertIs(sim._rs_worker(), first)
                path = Path(spawn.call_args.kwargs['env']['UMA_RACE_SKILL_TABLE'])
                self.assertTrue(path.exists())
                self.assertIs(sim._rs_worker(), first)
                context.return_value = ('jp','b')
                self.assertIs(sim._rs_worker(), second)
                self.assertFalse(path.exists())
                first.kill.assert_called_once()
                first.stdin.close.assert_called_once()
                self.assertEqual(spawn.call_count, 2)
            finally:
                sim._rs_kill_worker()

    def test_launch_failure_cleans_export(self):
        paths = []
        def fail(*args, **kwargs):
            paths.append(Path(kwargs['env']['UMA_RACE_SKILL_TABLE']))
            raise OSError('injected')
        with patch.object(sim, '_rs_proc', None), patch.object(sim, '_rs_context', None), patch.object(sim, '_rs_directory', None), patch.object(table, 'skills', return_value={}), patch.object(sim.subprocess, 'Popen', side_effect=fail):
            with self.assertRaises(OSError):
                sim._rs_worker()
            self.assertFalse(paths[0].parent.exists())
