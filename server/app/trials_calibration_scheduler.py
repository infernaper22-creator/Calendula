"""One detached-from-HTTP calibration check per process, every 12 hours."""
import asyncio
import logging
from pathlib import Path
import subprocess
import sys

log=logging.getLogger("uma-server")


def _calibration_needed():
    """Read the regional config off the HTTP event loop (file I/O and RLock)."""
    from . import config
    return (config.get("team_trials_auto_calibration", True)
            and config.get("team_trials_simulated_ranking", True)
            and config.get("team_trials_reference_scores") is None)


async def monitor():
    from . import region
    tool=Path(__file__).resolve().parents[1]/"tools/calibrate_team_trials.py"
    await asyncio.sleep(30)
    while True:
        proc=None
        try:
            if await asyncio.to_thread(_calibration_needed):
                # The CLI inherits the actual regional master override.
                from . import master_data
                import os
                env={**os.environ,"UMA_REGION":region.PROCESS_REGION,
                     "MASTER_MDB_PATH":str(master_data.MASTER_MDB_PATH.resolve())}
                proc=await asyncio.create_subprocess_exec(sys.executable,str(tool),"--auto",
                         cwd=str(tool.parents[1]),env=env)
                await proc.wait()
        except asyncio.CancelledError:
            # Let the isolated child finish rather than kill the manager during
            # atomic publication. It cannot touch account state.
            raise
        except Exception:
            log.exception("Team Trials calibration check failed")
        await asyncio.sleep(12*3600)
